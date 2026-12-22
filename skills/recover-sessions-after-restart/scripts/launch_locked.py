#!/usr/bin/env python3
"""Atomically claim and hand off one Orca tmux window for a recovered session."""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import uuid
from pathlib import Path

try:
    import fcntl
except ImportError:  # Fail closed on platforms without flock.
    fcntl = None


class ClaimError(Exception):
    pass


def _validate_command(command: list[str], session_id: str) -> str:
    if command == ["omx", "resume", session_id]:
        return "omx"
    if (len(command) == 5 and command[0:2] == ["omx", "-w"]
            and command[2] and command[3:] == ["resume", session_id]):
        return "omx"
    if command == ["codex", "resume", session_id]:
        return "codex"
    raise ClaimError("unsupported resume command; refusing arbitrary launch argv")


def _process_snapshot() -> dict[int, tuple[int, str]]:
    try:
        result = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,command="], check=True,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ClaimError(f"acceptance-unverified: cannot inspect pane process tree: {exc}") from exc
    processes = {}
    for line in result.stdout.splitlines():
        fields = line.strip().split(None, 2)
        if len(fields) != 3:
            continue
        try:
            pid, ppid = int(fields[0]), int(fields[1])
        except ValueError:
            continue
        processes[pid] = (ppid, fields[2])
    return processes


def _verify_runtime_process(pane_pid: str, runtime_path: Path, session_id: str) -> None:
    try:
        root_pid = int(pane_pid)
    except ValueError as exc:
        raise ClaimError("acceptance-unverified: invalid pane PID") from exc
    processes = _process_snapshot()
    if root_pid not in processes:
        raise ClaimError("acceptance-unverified: pane PID is absent from process snapshot")
    descendants = {root_pid}
    changed = True
    while changed:
        changed = False
        for pid, (ppid, _) in processes.items():
            if ppid in descendants and pid not in descendants:
                descendants.add(pid)
                changed = True
    for pid in descendants:
        try:
            argv = shlex.split(processes[pid][1])
        except ValueError:
            continue
        if str(runtime_path) in argv and "resume" in argv and session_id in argv:
            return
    raise ClaimError("acceptance-unverified: requested runtime, resume verb, and exact session ID are not present in the pane process tree")


def _verify_idle_shell(pane_pid: str) -> None:
    """Require the captured pane PID itself to be the idle /bin/sh we launched."""
    processes = _process_snapshot()
    try:
        root_pid = int(pane_pid)
    except ValueError as exc:
        raise ClaimError("acceptance-unverified: invalid pane PID") from exc
    process = processes.get(root_pid)
    if process is None:
        raise ClaimError("acceptance-unverified: pane PID is absent from process snapshot")
    try:
        argv = shlex.split(process[1])
    except ValueError as exc:
        raise ClaimError("acceptance-unverified: malformed pane process command") from exc
    if argv not in (["/bin/sh"], ["/bin/sh", "/bin/sh"]):
        raise ClaimError("acceptance-unverified: pane PID is not the required /bin/sh process")


def _codex_root() -> Path:
    configured = os.environ.get("CODEX_HOME")
    root = Path(configured).expanduser() if configured else Path.home() / ".codex"
    if not root.is_absolute():
        raise ClaimError("CODEX_HOME must be absolute")
    try:
        resolved = root.resolve(strict=True)
    except OSError as exc:
        raise ClaimError(f"CODEX_HOME cannot be resolved: {exc}") from exc
    if not resolved.is_dir():
        raise ClaimError("CODEX_HOME is not a directory")
    return resolved


def _validated_session_path(session_id: str, supplied: str, root: Path) -> Path:
    path = Path(supplied).expanduser()
    if not path.is_absolute():
        raise ClaimError("session path must be absolute")
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise ClaimError("session path must resolve beneath the canonical CODEX_HOME") from exc
    try:
        if not stat.S_ISREG(resolved.stat().st_mode):
            raise ClaimError("session path must resolve to a regular file")
    except OSError as exc:
        raise ClaimError(f"cannot inspect resolved session path: {exc}") from exc
    name = resolved.name
    suffix = next((s for s in (".jsonl.gz", ".jsonl.zst", ".jsonl") if name.endswith(s)), None)
    if suffix is None:
        raise ClaimError("unsupported Scout session path suffix")
    stem = name[:-len(suffix)]
    if stem != session_id and not stem.endswith("-" + session_id):
        raise ClaimError("session path does not end with the exact full session ID")
    return resolved


def _validated_cwd(supplied: str) -> str:
    if "\x00" in supplied:
        raise ClaimError("NUL is not allowed in session cwd")
    path = Path(supplied)
    if not path.is_absolute():
        raise ClaimError("session cwd must be absolute")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise ClaimError(f"session cwd cannot be resolved: {exc}") from exc
    if not resolved.is_dir():
        raise ClaimError("session cwd must resolve to an existing directory")
    return supplied


def _private_lock_dir(root: Path):
    lock_dir = root / "session-recovery-locks"
    try:
        lock_dir.mkdir(mode=0o700, exist_ok=True)
        info = lock_dir.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise ClaimError("lock directory is not an owned real directory")
        if stat.S_IMODE(info.st_mode) != 0o700:
            raise ClaimError("lock directory must have mode 0700")
    except OSError as exc:
        raise ClaimError(f"cannot safely create/check lock directory: {exc}") from exc
    return lock_dir


def _locked(session_id: str, root: Path):
    if fcntl is None or not hasattr(fcntl, "flock"):
        raise ClaimError("fcntl.flock is unavailable; refusing unlocked launch")
    if not hasattr(os, "O_NOFOLLOW"):
        raise ClaimError("O_NOFOLLOW is unavailable; refusing unsafe lock path")
    lock_dir = _private_lock_dir(root)
    digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
    path = lock_dir / f"{digest}.lock"
    fd = None
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ClaimError("lock file is not an owned regular file")
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise ClaimError("lock file must have mode 0600")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ClaimError("another recovery launch holds this session ID lock") from exc
        return fd
    except OSError as exc:
        if fd is not None:
            os.close(fd)
        raise ClaimError(f"cannot safely open/acquire session ID lock: {exc}") from exc
    except ClaimError:
        if fd is not None:
            os.close(fd)
        raise


def _tmux(*args: str) -> str:
    try:
        result = subprocess.run(["tmux", *args], check=True, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return result.stdout.rstrip("\n")
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", "")
        raise ClaimError(f"tmux command failed ({args[0]}): {detail or exc}") from exc


def _ensure_orca() -> None:
    try:
        _tmux("has-session", "-t", "=Orca")
        return
    except ClaimError:
        pass
    try:
        sessions = _tmux("list-sessions", "-F", "#{session_name}").splitlines()
    except ClaimError as exc:
        detail = str(exc).lower()
        # A missing server means no sessions exist. Other tmux errors are not
        # evidence of absence and must not trigger session creation.
        if not any(marker in detail for marker in ("no server running", "no current server")):
            raise
        sessions = []
    if "Orca" in sessions:
        _tmux("has-session", "-t", "=Orca")
        return
    # Confirmed absent: create only the exact named session. A concurrent
    # creator may win; verify exact Orca and continue without touching it.
    try:
        _tmux("new-session", "-d", "-s", "Orca", "-n", "scout-control", "/bin/sh")
    except ClaimError:
        _tmux("has-session", "-t", "=Orca")
        return
    _tmux("has-session", "-t", "=Orca")


def claim(session_id: str, session_path: str, session_cwd: str,
          window_base: str, command: list[str]) -> dict:
    try:
        canonical_id = str(uuid.UUID(session_id))
    except (ValueError, AttributeError) as exc:
        raise ClaimError("session ID must be a canonical full UUID") from exc
    if session_id != canonical_id:
        raise ClaimError("session ID must be a canonical full UUID")
    runtime = _validate_command(command, session_id)
    runtime_executable = shutil.which(runtime)
    if not runtime_executable:
        raise ClaimError(f"acceptance-unverified: cannot resolve requested runtime {runtime}")
    runtime_path = Path(os.path.abspath(runtime_executable))
    if "\x00" in session_id or "\x00" in session_path:
        raise ClaimError("NUL is not allowed in session identity or path")
    root = _codex_root()
    _validated_session_path(session_id, session_path, root)
    launch_cwd = _validated_cwd(session_cwd)
    fd = _locked(session_id, root)
    try:
        _ensure_orca()
        safe_base = "".join(c if c.isalnum() or c in "-_" else "-" for c in window_base).strip("-")
        safe_base = (safe_base or "recovery")[:35]
        windows = _tmux("list-windows", "-t", "=Orca", "-F", "#{window_name}\t#{@codex_session_id}")
        occupied = set()
        for line in windows.splitlines():
            parts = line.split("\t", 1)
            occupied.add(parts[0])
            if len(parts) == 2 and parts[1] == session_id:
                return {"status": "duplicate", "session_id": session_id, "window": parts[0]}

        # Keep the requested readable slug when available; add the smallest
        # numeric suffix only when another window already owns that name.
        window_name = safe_base
        number = 2
        while window_name in occupied:
            window_name = f"{safe_base}-{number}"
            number += 1

        # Keep a failed preflight in a temporary namespace so a retry can
        # claim the same session without deleting a window.
        pending_name = "scout-pending-" + uuid.uuid4().hex
        window_id = _tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", "=Orca",
                          "-c", launch_cwd, "-n", pending_name, "/bin/sh")
        if not window_id.startswith("@") or not window_id[1:].isdigit():
            raise ClaimError("could not verify the newly created window ID")
        target = f"=Orca:{window_id}"
        pane_id = _tmux("display-message", "-p", "-t", target, "#{pane_id}")
        if not pane_id.startswith("%"):
            raise ClaimError("could not verify the newly created pane ID")
        pane_pid = _tmux("display-message", "-p", "-t", pane_id, "#{pane_pid}")
        if not pane_pid.isdigit():
            raise ClaimError("could not verify the newly created pane PID")
        idle_command = _tmux("display-message", "-p", "-t", pane_id, "#{pane_current_command}")
        if idle_command not in {"sh", "dash", "bash"}:
            raise ClaimError("new recovery pane is not the required /bin/sh; command was not sent")
        _verify_idle_shell(pane_pid)

        shell_command = shlex.join(command)
        buffer_name = "scout-recovery-" + uuid.uuid4().hex
        _tmux("set-buffer", "-b", buffer_name, "--", shell_command)
        buffered = _tmux("show-buffer", "-b", buffer_name)
        if buffered != shell_command:
            raise ClaimError("tmux buffer verification mismatch; command was not sent")
        _tmux("rename-window", "-t", target, window_name)
        _tmux("set-option", "-w", "-t", target, "@codex_session_id", session_id)
        _tmux("send-keys", "-t", pane_id, "C-u")
        _tmux("paste-buffer", "-t", pane_id, "-b", buffer_name, "-p", "-d")
        _tmux("send-keys", "-t", pane_id, "Enter")
        captured = _tmux("capture-pane", "-p", "-t", pane_id, "-S", "-20")
        _verify_runtime_process(pane_pid, runtime_path, session_id)
        return {"status": "created", "session_id": session_id, "cwd": launch_cwd,
                "window": window_name, "pane": pane_id, "command_accepted": True,
                "pane_evidence": captured[-500:]}
    finally:
        os.close(fd)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--session-path", required=True)
    parser.add_argument("--cwd", required=True, help="exact recorded session working directory")
    parser.add_argument("--window-name", required=True, help="readable title; sanitized and numbered only on conflict")
    parser.add_argument("command", nargs=argparse.REMAINDER,
                        help="fixed runtime argv after --, with exact session ID as final positional argument")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    try:
        result = claim(args.session_id, args.session_path, args.cwd, args.window_name, command)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "created" else 3
    except ClaimError as exc:
        print(json.dumps({"status": "skip", "session_id": args.session_id, "reason": str(exc)}, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
