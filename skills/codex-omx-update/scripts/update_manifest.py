#!/usr/bin/env python3
"""Persist and validate a Codex/OMX update run without executing external commands."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if os.name == "nt":
    import msvcrt
else:
    import fcntl


SCHEMA_VERSION = 1
SESSION_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
SEQUENCES = {
    "stable": ["codex_update", "codex_doctor", "omx_update_stable", "omx_doctor"],
    "dev": ["codex_preview_update", "codex_doctor", "omx_update_dev", "omx_doctor"],
}
COMMANDS = {
    "codex_update": ["codex", "update"],
    "codex_preview_update": ["<existing-method Codex preview update>"],
    "codex_doctor": ["codex", "doctor"],
    "omx_update_stable": ["omx", "update", "--stable"],
    "omx_update_dev": ["omx", "update", "--dev"],
    "omx_doctor": ["omx", "doctor"],
}


class ManifestError(ValueError):
    """An update action would violate the manifest's safety gates."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_manifest(mode: str, force: bool) -> dict[str, Any]:
    if mode not in SEQUENCES:
        raise ManifestError("mode must be stable or dev")
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": now(),
        "updated_at": now(),
        "mode": mode,
        "force": bool(force),
        "inventory_complete": False,
        "inventory_evidence": None,
        "installations": {},
        "targets": [],
        "update_steps": [],
        "resume_attempts": [],
        "events": [{"at": now(), "kind": "created", "mode": mode, "force": bool(force)}],
    }


def _event(manifest: dict[str, Any], kind: str, **fields: Any) -> None:
    manifest["events"].append({"at": now(), "kind": kind, **fields})
    manifest["updated_at"] = now()


def _require_timestamp(value: Any, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{label} must be an ISO timestamp with timezone")
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ManifestError(f"{label} must be an ISO timestamp with timezone") from error
    if timestamp.tzinfo is None:
        raise ManifestError(f"{label} must include a timezone")


def _target(manifest: dict[str, Any], session_id: str) -> dict[str, Any]:
    matches = [item for item in manifest["targets"] if item["session_id"] == session_id]
    if len(matches) != 1:
        raise ManifestError("session ID must identify exactly one recorded target")
    return matches[0]


def add_target(
    manifest: dict[str, Any], *, session_id: str, runtime: str, cwd: str,
    tmux_session: str, window_index: str, window_name: str, pane: str,
    disposition: str, evidence: str, observed_at: str,
    stop_method: str | None = None,
) -> None:
    if manifest.get("inventory_complete"):
        raise ManifestError("inventory is sealed; create a new manifest to change the target set")
    if not SESSION_ID.fullmatch(session_id):
        raise ManifestError("target must use a full session UUID")
    if runtime not in {"codex", "omx"}:
        raise ManifestError("runtime must be positively identified as codex or omx")
    if not Path(cwd).is_absolute():
        raise ManifestError("original cwd must be absolute")
    if not all(value.strip() for value in (tmux_session, window_index, window_name)):
        raise ManifestError("tmux session and window index/name are required")
    if not re.fullmatch(r"%[0-9]+", pane):
        raise ManifestError("pane must be an exact tmux pane locator")
    if disposition not in {"stop_pending", "stopped", "completed", "closed", "blocked"}:
        raise ManifestError("disposition must be stop_pending, stopped, completed, closed, or blocked")
    if not evidence.strip() or not observed_at.strip():
        raise ManifestError("a source evidence reference and timestamp are required")
    _require_timestamp(observed_at, "observed-at")
    if any(item["session_id"] == session_id for item in manifest["targets"]):
        raise ManifestError("duplicate root session ID")
    if disposition == "stop_pending" and stop_method not in {"graceful-exit"} and not (
        stop_method and stop_method.startswith("force:") and len(stop_method) > len("force:")
    ):
        raise ManifestError("stop_pending requires graceful-exit or a specific force:<method>")
    if disposition == "stopped" and stop_method != "already-stopped":
        raise ManifestError("active stop actions must be recorded as stop_pending before they run")
    if disposition == "stop_pending" and stop_method and stop_method.startswith("force:") and not manifest["force"]:
        raise ManifestError("a force interrupt cannot be recorded unless --force was requested")
    if disposition in {"completed", "closed", "blocked"} and stop_method:
        raise ManifestError("stop method is valid only for a pending or already-stopped target")
    manifest["targets"].append({
        "session_id": session_id,
        "runtime": runtime,
        "cwd": cwd,
        "tmux_session": tmux_session,
        "window_index": window_index,
        "window_name": window_name,
        "pane": pane,
        "disposition": disposition,
        "evidence": evidence,
        "observed_at": observed_at,
        "stop_method": stop_method,
        "stop_result_evidence": None,
        "stop_result_at": None,
        "resume_state": "not_started",
    })
    _event(manifest, "target_recorded", session_id=session_id, disposition=disposition,
           stop_method=stop_method)


def finish_stop(
    manifest: dict[str, Any], *, session_id: str, disposition: str,
    evidence: str, observed_at: str,
) -> None:
    target = _target(manifest, session_id)
    if target["disposition"] != "stop_pending":
        raise ManifestError("stop completion requires a persisted stop_pending intent")
    if disposition not in {"stopped", "stop_blocked"}:
        raise ManifestError("stop completion must be stopped or stop_blocked")
    if not evidence.strip() or not observed_at.strip():
        raise ManifestError("post-action stop evidence and timestamp are required")
    _require_timestamp(observed_at, "observed-at")
    if target.get("stop_result_evidence") is not None or target.get("stop_result_at") is not None:
        raise ManifestError("stop intent already has a completion result")
    target["disposition"] = disposition
    target["stop_result_evidence"] = evidence
    target["stop_result_at"] = observed_at
    _event(manifest, "stop_finished", session_id=session_id, disposition=disposition,
           evidence=evidence, observed_at=observed_at)


def record_installation(
    manifest: dict[str, Any], *, tool: str, method: str, scope: str,
    version: str, evidence: str,
) -> None:
    if manifest.get("inventory_complete") or manifest.get("update_steps"):
        raise ManifestError("install provenance must be recorded before the stop barrier is sealed or updates start")
    if tool not in {"codex", "omx"} or tool in manifest["installations"]:
        raise ManifestError("tool must be codex or omx and recorded only once")
    if not all(value.strip() for value in (method, scope, version, evidence)):
        raise ManifestError("install method, scope, version, and evidence are required")
    manifest["installations"][tool] = {
        "method": method,
        "scope": scope,
        "pre_version": version,
        "evidence": evidence,
        "recorded_at": now(),
    }
    _event(manifest, "installation_recorded", tool=tool, method=method, scope=scope, pre_version=version)


def seal_inventory(manifest: dict[str, Any], evidence: str) -> None:
    if manifest.get("inventory_complete"):
        raise ManifestError("inventory is already sealed")
    if not evidence.strip():
        raise ManifestError("inventory coverage evidence is required")
    if set(manifest.get("installations", {})) != {"codex", "omx"}:
        raise ManifestError("record both Codex and OMX install method/scope/version before sealing inventory")
    blocked = [item["session_id"] for item in manifest["targets"]
               if item["disposition"] in {"blocked", "stop_pending", "stop_blocked"}]
    if blocked:
        raise ManifestError("cannot seal inventory with blocked/unknown targets")
    manifest["inventory_complete"] = True
    manifest["inventory_evidence"] = evidence
    _event(manifest, "inventory_sealed", target_count=len(manifest["targets"]), evidence=evidence)


def next_update_step(manifest: dict[str, Any]) -> str | None:
    sequence = SEQUENCES[manifest["mode"]]
    steps = manifest["update_steps"]
    if any(step["status"] == "failed" for step in steps):
        return None
    passed = [step for step in steps if step["status"] == "passed"]
    index = len(passed)
    return sequence[index] if index < len(sequence) else None


def start_update(manifest: dict[str, Any], *, pre_version: str, command: list[str] | None = None) -> dict[str, Any]:
    if not manifest.get("inventory_complete"):
        raise ManifestError("all-target stop barrier is not sealed")
    if any(step["status"] == "started" for step in manifest["update_steps"]):
        raise ManifestError("an update step has an unresolved started record; reconcile it before retrying")
    expected = next_update_step(manifest)
    if expected is None:
        raise ManifestError("update sequence is failed or already complete")
    if not pre_version.strip():
        raise ManifestError("record the current version before each update/doctor command")
    expected_command = command or COMMANDS[expected]
    if expected == "codex_preview_update":
        installation = manifest.get("installations", {}).get("codex", {})
        if installation.get("method") != "npm":
            raise ManifestError("Codex preview update is supported only for an existing npm installation")
        scope = installation.get("scope", "")
        if not command or len(command) < 3 or command[0] != "npm" or command[1] not in {"install", "i"}:
            raise ManifestError("Codex preview step must use the recorded npm installation method")
        if command.count("@openai/codex@alpha") != 1:
            raise ManifestError("Codex preview step must select exactly @openai/codex@alpha")
        global_flags = [part for part in command[2:] if part in {"-g", "--global"}]
        prefixes: list[str] = []
        for index, part in enumerate(command[2:], start=2):
            if part == "--prefix":
                if index + 1 >= len(command):
                    raise ManifestError("Codex preview prefix is missing its value")
                prefixes.append(command[index + 1])
            elif part.startswith("--prefix="):
                prefixes.append(part.partition("=")[2])
        if scope == "global":
            scope_matches = len(global_flags) == 1 and not prefixes
        elif isinstance(scope, str) and scope.startswith("prefix:"):
            recorded_prefix = scope.removeprefix("prefix:")
            scope_matches = (Path(recorded_prefix).is_absolute() and len(global_flags) == 1
                             and prefixes == [recorded_prefix])
        else:
            scope_matches = False
        if not scope_matches:
            raise ManifestError("Codex preview command must preserve the recorded npm install scope")
    elif command is not None and command != COMMANDS[expected]:
        raise ManifestError("this sequence step must use its supported command")
    step = {"name": expected, "command": expected_command, "pre_version": pre_version,
            "started_at": now(), "status": "started"}
    manifest["update_steps"].append(step)
    _event(manifest, "update_started", step=expected, command=step["command"])
    return step


def finish_update(manifest: dict[str, Any], *, exit_code: int, post_version: str) -> None:
    started = [step for step in manifest["update_steps"] if step["status"] == "started"]
    if len(started) != 1:
        raise ManifestError("exactly one update step must be awaiting its result")
    if not post_version.strip():
        raise ManifestError("record the observed post-command version or explicit unknown marker")
    step = started[0]
    step["exit_code"] = int(exit_code)
    step["post_version"] = post_version
    step["finished_at"] = now()
    step["status"] = "passed" if exit_code == 0 else "failed"
    _event(manifest, "update_finished", step=step["name"], exit_code=int(exit_code), status=step["status"])


def updates_complete(manifest: dict[str, Any]) -> bool:
    return [step["name"] for step in manifest["update_steps"] if step["status"] == "passed"] == SEQUENCES[manifest["mode"]]


def start_resume(manifest: dict[str, Any], session_id: str) -> dict[str, Any]:
    if not updates_complete(manifest):
        raise ManifestError("resume is gated on every requested update and doctor step succeeding")
    target = _target(manifest, session_id)
    if target["disposition"] != "stopped":
        raise ManifestError("only a target stopped by this run can be resumed")
    if target["resume_state"] != "not_started" or any(
        item["session_id"] == session_id for item in manifest["resume_attempts"]
    ):
        raise ManifestError("resume already started or completed; reconcile the manifest, do not retry")
    argv = ["omx", "resume", session_id] if target["runtime"] == "omx" else ["codex", "resume", session_id]
    target["resume_state"] = "intent_recorded"
    target["resume_intent_at"] = now()
    attempt = {"session_id": session_id, "cwd": target["cwd"], "argv": argv, "status": "started", "started_at": now()}
    manifest["resume_attempts"].append(attempt)
    _event(manifest, "resume_intent", session_id=session_id, cwd=target["cwd"], argv=argv)
    return attempt


def finish_resume(
    manifest: dict[str, Any], *, session_id: str, exit_code: int,
    verified_session_id: str | None, verified_cwd: str | None,
) -> None:
    target = _target(manifest, session_id)
    attempts = [item for item in manifest["resume_attempts"] if item["session_id"] == session_id and item["status"] == "started"]
    if target["resume_state"] != "intent_recorded" or len(attempts) != 1:
        raise ManifestError("one matching resume intent must exist")
    attempt = attempts[0]
    same_identity = verified_session_id == session_id and verified_cwd == target["cwd"]
    if exit_code == 0 and same_identity:
        attempt["status"] = "verified"
        target["resume_state"] = "verified"
    else:
        attempt["status"] = "unknown"
        target["resume_state"] = "unknown"
    attempt["exit_code"] = int(exit_code)
    attempt["verified_session_id"] = verified_session_id
    attempt["verified_cwd"] = verified_cwd
    attempt["finished_at"] = now()
    _event(manifest, "resume_finished", session_id=session_id, exit_code=int(exit_code), status=attempt["status"])


def _codex_home() -> Path:
    raw = os.environ.get("CODEX_HOME")
    home = Path(raw).expanduser() if raw else Path.home() / ".codex"
    if not home.is_absolute():
        raise ManifestError("CODEX_HOME must be absolute")
    return home.resolve()


def _repository_root(cwd: Path | None = None) -> Path | None:
    current = (cwd or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _validate_manifest_path(path: Path, *, create_directory: bool = False) -> Path:
    if not path.is_absolute():
        raise ManifestError("manifest path must be absolute")
    if path.is_symlink():
        raise ManifestError("manifest path must not be a symlink")
    home = _codex_home()
    managed_dir = home / "omx-update"
    if managed_dir.is_symlink():
        raise ManifestError("CODEX_HOME/omx-update must not be a symlink")
    resolved_dir = managed_dir.resolve(strict=False)
    resolved_path = path.resolve(strict=False)
    if resolved_path.parent != resolved_dir:
        raise ManifestError("manifest must be a direct child of CODEX_HOME/omx-update")
    repo = _repository_root()
    if repo is not None and _is_within(resolved_path, repo):
        raise ManifestError("manifest must be outside the active repository")
    if create_directory and not managed_dir.exists():
        managed_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not managed_dir.is_dir():
        raise ManifestError("private CODEX_HOME/omx-update directory does not exist")
    if os.name != "nt" and managed_dir.stat().st_mode & 0o077:
        raise ManifestError("CODEX_HOME/omx-update must be owner-only (0700)")
    return resolved_path


@contextmanager
def _manifest_lock(path: Path):
    """Serialize complete manifest read/modify/write operations across processes."""
    path = _validate_manifest_path(path)
    lock_path = path.with_name(f".{path.name}.lock")
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(lock_path, flags, 0o600)
    locked = False
    try:
        if os.name != "nt" and os.fstat(fd).st_mode & 0o077:
            raise ManifestError("manifest lock must be private to the current user")
        if os.name == "nt":
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"0")
                os.fsync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX)
        locked = True
        yield
    finally:
        try:
            if locked:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _write_new(path: Path, manifest: dict[str, Any]) -> None:
    path = _validate_manifest_path(path, create_directory=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    directory_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _save(path: Path, manifest: dict[str, Any]) -> None:
    path = _validate_manifest_path(path)
    if path.is_symlink() or not path.is_file():
        raise ManifestError("manifest must be an existing regular file, not a symlink")
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(temp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temp.exists():
            temp.unlink()


def _load(path: Path) -> dict[str, Any]:
    path = _validate_manifest_path(path)
    if path.is_symlink() or not path.is_file():
        raise ManifestError("manifest must be an existing regular file, not a symlink")
    if os.name != "nt" and path.stat().st_mode & 0o077:
        raise ManifestError("manifest permissions must be private to the current user")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise ManifestError("unsupported or malformed manifest schema")
    _validate_manifest(manifest)
    return manifest


def _validate_manifest(manifest: dict[str, Any]) -> None:
    if (manifest.get("mode") not in SEQUENCES or not isinstance(manifest.get("force"), bool)
            or not isinstance(manifest.get("inventory_complete"), bool)
            or not isinstance(manifest.get("installations"), dict)
            or not isinstance(manifest.get("targets"), list)
            or not isinstance(manifest.get("update_steps"), list)
            or not isinstance(manifest.get("resume_attempts"), list)
            or not isinstance(manifest.get("events"), list)):
        raise ManifestError("malformed manifest fields")
    ids: list[str] = []
    for item in manifest["targets"]:
        if not isinstance(item, dict):
            raise ManifestError("malformed target record")
        session_id = item.get("session_id")
        if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
            raise ManifestError("target record is missing a full session UUID")
        if (item.get("runtime") not in {"codex", "omx"}
                or not isinstance(item.get("cwd"), str) or not Path(item["cwd"]).is_absolute()
                or not all(isinstance(item.get(key), str) and item[key].strip()
                           for key in ("tmux_session", "window_index", "window_name"))
                or not isinstance(item.get("pane"), str) or not re.fullmatch(r"%[0-9]+", item["pane"])
                or item.get("disposition") not in {"stop_pending", "stopped", "stop_blocked", "completed", "closed", "blocked"}
                or not isinstance(item.get("evidence"), str) or not item["evidence"].strip()):
            raise ManifestError("malformed target identity or evidence")
        _require_timestamp(item.get("observed_at"), "observed-at")
        disposition = item["disposition"]
        stop_method = item.get("stop_method")
        result_evidence = item.get("stop_result_evidence")
        result_at = item.get("stop_result_at")
        if (result_evidence is None) != (result_at is None):
            raise ManifestError("stop result evidence and timestamp must be recorded together")
        if disposition == "stop_pending":
            valid_method = stop_method == "graceful-exit" or (
                isinstance(stop_method, str) and stop_method.startswith("force:")
                and len(stop_method) > len("force:")
            )
            if not valid_method or result_evidence is not None:
                raise ManifestError("pending stop must contain an action intent and no completion result")
            if stop_method.startswith("force:") and not manifest["force"]:
                raise ManifestError("pending force stop is not authorized by the manifest")
        elif disposition == "stopped":
            if stop_method == "already-stopped":
                if result_evidence is not None:
                    raise ManifestError("pre-existing stopped target cannot contain an action result")
            elif stop_method == "graceful-exit" or (
                isinstance(stop_method, str) and stop_method.startswith("force:")
                and len(stop_method) > len("force:")
            ):
                # Schema-v1 manifests created before two-phase stop records used
                # the target evidence/timestamp as their final stop observation.
                legacy_final_stop = "stop_result_evidence" not in item and "stop_result_at" not in item
                if legacy_final_stop:
                    result_evidence, result_at = item["evidence"], item["observed_at"]
                if not isinstance(result_evidence, str) or not result_evidence.strip():
                    raise ManifestError("stopped active target is missing post-action evidence")
                _require_timestamp(result_at, "stop-result-at")
                if stop_method.startswith("force:") and not manifest["force"]:
                    raise ManifestError("completed force stop is not authorized by the manifest")
            else:
                raise ManifestError("stopped target is missing a valid stop method")
        elif disposition == "stop_blocked":
            valid_method = stop_method == "graceful-exit" or (
                isinstance(stop_method, str) and stop_method.startswith("force:")
                and len(stop_method) > len("force:")
            )
            if not valid_method or not isinstance(result_evidence, str) or not result_evidence.strip():
                raise ManifestError("blocked stop is missing action intent or post-action evidence")
            _require_timestamp(result_at, "stop-result-at")
            if stop_method.startswith("force:") and not manifest["force"]:
                raise ManifestError("blocked force stop is not authorized by the manifest")
        elif stop_method is not None or result_evidence is not None:
            raise ManifestError("non-stop target cannot contain stop action state")
        ids.append(session_id)
    if len(set(ids)) != len(ids):
        raise ManifestError("duplicate target records")
    if manifest["inventory_complete"] and (not manifest.get("inventory_evidence")
                                             or set(manifest["installations"]) != {"codex", "omx"}
                                             or any(item["disposition"] in {"blocked", "stop_pending", "stop_blocked"}
                                                    for item in manifest["targets"])):
        raise ManifestError("sealed inventory has missing coverage or a blocked target")
    sequence = SEQUENCES[manifest["mode"]]
    if manifest["update_steps"] and not manifest["inventory_complete"]:
        raise ManifestError("update history exists before inventory sealing")
    expected_prefix = sequence[:len(manifest["update_steps"])]
    actual = [step.get("name") for step in manifest["update_steps"] if isinstance(step, dict)]
    if len(actual) != len(manifest["update_steps"]) or actual != expected_prefix:
        raise ManifestError("update history is not a valid ordered prefix")
    if any(step.get("status") not in {"started", "passed", "failed"} for step in manifest["update_steps"]):
        raise ManifestError("malformed update status")
    if any(step.get("status") == "started" for step in manifest["update_steps"][:-1]):
        raise ManifestError("an earlier update step is unresolved")
    if any(step.get("status") == "failed" for step in manifest["update_steps"][:-1]):
        raise ManifestError("update history continues after a failed step")
    if manifest["resume_attempts"] and not updates_complete(manifest):
        raise ManifestError("resume history exists before update completion")
    resume_ids: list[str] = []
    for attempt in manifest["resume_attempts"]:
        if (not isinstance(attempt, dict) or attempt.get("status") not in {"started", "verified", "unknown"}
                or attempt.get("session_id") not in ids):
            raise ManifestError("malformed resume attempt")
        resume_ids.append(attempt.get("session_id"))
    if len(set(resume_ids)) != len(resume_ids):
        raise ManifestError("duplicate resume attempts are not allowed")
    attempt_by_id = {attempt["session_id"]: attempt for attempt in manifest["resume_attempts"]}
    for item in manifest["targets"]:
        attempt = attempt_by_id.get(item["session_id"])
        if (item.get("resume_state") not in {"not_started", "intent_recorded", "verified", "unknown"}
                or (item["resume_state"] == "not_started") != (attempt is None)
                or (attempt is not None and item["resume_state"] != ("intent_recorded" if attempt["status"] == "started" else attempt["status"]))):
            raise ManifestError("target resume state does not match resume history")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    create = commands.add_parser("create")
    create.add_argument("manifest", type=Path)
    create.add_argument("--mode", choices=sorted(SEQUENCES), required=True)
    create.add_argument("--force", action="store_true")
    target = commands.add_parser("target")
    target.add_argument("manifest", type=Path)
    target.add_argument("--session-id", required=True)
    target.add_argument("--runtime", choices=["codex", "omx"], required=True)
    target.add_argument("--cwd", required=True)
    target.add_argument("--tmux-session", required=True)
    target.add_argument("--window-index", required=True)
    target.add_argument("--window-name", required=True)
    target.add_argument("--pane", required=True)
    target.add_argument("--disposition", choices=["stop-pending", "stopped", "completed", "closed", "blocked"], required=True)
    target.add_argument("--evidence", required=True)
    target.add_argument("--observed-at", required=True)
    target.add_argument("--stop-method")
    finish_stop_parser = commands.add_parser("finish-stop")
    finish_stop_parser.add_argument("manifest", type=Path)
    finish_stop_parser.add_argument("--session-id", required=True)
    finish_stop_parser.add_argument("--disposition", choices=["stopped", "stop-blocked"], required=True)
    finish_stop_parser.add_argument("--evidence", required=True)
    finish_stop_parser.add_argument("--observed-at", required=True)
    seal = commands.add_parser("seal-inventory")
    seal.add_argument("manifest", type=Path)
    seal.add_argument("--evidence", required=True)
    installation = commands.add_parser("installation")
    installation.add_argument("manifest", type=Path)
    installation.add_argument("--tool", choices=["codex", "omx"], required=True)
    installation.add_argument("--method", required=True)
    installation.add_argument("--scope", required=True)
    installation.add_argument("--version", required=True)
    installation.add_argument("--evidence", required=True)
    start_update_parser = commands.add_parser("start-update")
    start_update_parser.add_argument("manifest", type=Path)
    start_update_parser.add_argument("--pre-version", required=True)
    start_update_parser.add_argument("--command-json", help="Exact JSON argv for the Codex preview install method")
    finish_update_parser = commands.add_parser("finish-update")
    finish_update_parser.add_argument("manifest", type=Path)
    finish_update_parser.add_argument("--exit-code", type=int, required=True)
    finish_update_parser.add_argument("--post-version", required=True)
    resume = commands.add_parser("start-resume")
    resume.add_argument("manifest", type=Path)
    resume.add_argument("--session-id", required=True)
    finish_resume_parser = commands.add_parser("finish-resume")
    finish_resume_parser.add_argument("manifest", type=Path)
    finish_resume_parser.add_argument("--session-id", required=True)
    finish_resume_parser.add_argument("--exit-code", type=int, required=True)
    finish_resume_parser.add_argument("--verified-session-id")
    finish_resume_parser.add_argument("--verified-cwd")
    show = commands.add_parser("show")
    show.add_argument("manifest", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.action == "create":
            _write_new(args.manifest, new_manifest(args.mode, args.force))
            result: Any = {"created": str(args.manifest), "mode": args.mode, "force": args.force}
        else:
            with _manifest_lock(args.manifest):
                manifest = _load(args.manifest)
                if args.action == "target":
                    disposition = args.disposition.replace("-", "_")
                    add_target(manifest, session_id=args.session_id, runtime=args.runtime, cwd=args.cwd,
                               tmux_session=args.tmux_session, window_index=args.window_index,
                               window_name=args.window_name, pane=args.pane, disposition=disposition, evidence=args.evidence,
                               observed_at=args.observed_at, stop_method=args.stop_method)
                    result = {"recorded": args.session_id, "disposition": args.disposition}
                elif args.action == "finish-stop":
                    disposition = args.disposition.replace("-", "_")
                    finish_stop(manifest, session_id=args.session_id, disposition=disposition,
                                evidence=args.evidence, observed_at=args.observed_at)
                    result = {"recorded": args.session_id, "disposition": args.disposition}
                elif args.action == "installation":
                    record_installation(manifest, tool=args.tool, method=args.method, scope=args.scope,
                                        version=args.version, evidence=args.evidence)
                    result = manifest["installations"][args.tool]
                elif args.action == "seal-inventory":
                    seal_inventory(manifest, args.evidence)
                    result = {"inventory_complete": True, "target_count": len(manifest["targets"])}
                elif args.action == "start-update":
                    command = json.loads(args.command_json) if args.command_json else None
                    if command is not None and (not isinstance(command, list) or not all(isinstance(part, str) for part in command)):
                        raise ManifestError("command-json must be a JSON string array")
                    result = start_update(manifest, pre_version=args.pre_version, command=command)
                elif args.action == "finish-update":
                    finish_update(manifest, exit_code=args.exit_code, post_version=args.post_version)
                    result = manifest["update_steps"][-1]
                elif args.action == "start-resume":
                    result = start_resume(manifest, args.session_id)
                elif args.action == "finish-resume":
                    finish_resume(manifest, session_id=args.session_id, exit_code=args.exit_code,
                                  verified_session_id=args.verified_session_id, verified_cwd=args.verified_cwd)
                    result = next(item for item in manifest["resume_attempts"] if item["session_id"] == args.session_id)
                elif args.action == "show":
                    result = manifest
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                    return 0
                _validate_manifest(manifest)
                _save(args.manifest, manifest)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ManifestError, OSError, json.JSONDecodeError) as error:
        print(f"update manifest: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
