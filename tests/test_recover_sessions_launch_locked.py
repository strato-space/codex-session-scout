import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
HELPER = REPO / "skills/recover-sessions-after-restart/scripts/launch_locked.py"

FAKE_TMUX = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
state_file = Path(os.environ["FAKE_TMUX_STATE"])
state = json.loads(state_file.read_text())
args = sys.argv[1:]
state["calls"].append(args)
def save(): state_file.write_text(json.dumps(state))
def find_window(target):
    if state.get("pending_decoy_name"):
        name = state.pop("pending_decoy_name")
        state["windows"].insert(0, {"name": name, "id": "decoy-session",
                                    "window_id": "@90", "pane": "%90", "pane_pid": "190",
                                    "command": "/bin/sh"})
        save()
    target_id = target.rsplit(":", 1)[-1]
    if target_id.startswith("%"):
        return next(w for w in state["windows"] if w.get("pane") == target_id)
    if target_id.startswith("@"):
        return next(w for w in state["windows"] if w.get("window_id") == target_id)
    return next(w for w in state["windows"] if w["name"] == target_id)
if args[0] == "has-session":
    save()
    if not state.get("orca", False): sys.exit(1)
elif args[0] == "new-session":
    save()
    if state.get("orca", False): sys.exit(1)
    state["control_window"] = {"name": args[args.index("-n") + 1], "command": args[-1]}
    state["orca"] = True
    save()
    if state.get("race_create"): sys.exit(1)
elif args[0] == "list-sessions":
    save()
    if state.get("fail_list_sessions"):
        print("server temporarily unavailable", file=sys.stderr)
        sys.exit(1)
    names = list(state.get("sessions", []))
    if state.get("orca") and "Orca" not in names: names.append("Orca")
    for name in names: print(name)
elif args[0] == "list-windows":
    for window in state["windows"]: print(window["name"] + "\t" + window.get("id", ""))
    save()
elif args[0] == "new-window":
    name = args[args.index("-n") + 1]
    next_id = max([int(w.get("window_id", "@0")[1:]) for w in state["windows"]
                   if w.get("window_id", "@0")[1:].isdigit()] or [0]) + 1
    window_id = "@" + str(next_id)
    pane_id = "%" + str(next_id)
    pane_pid = str(100 + next_id - 1)
    if state.get("insert_same_name_decoy"):
        state["pending_decoy_name"] = name
    state["windows"].append({"name": name, "id": "", "window_id": window_id,
                             "pane": pane_id, "pane_pid": pane_pid, "command": args[-1]})
    state["active_pane_id"] = pane_id
    state["active_pane_pid"] = pane_pid
    state["entered"] = False
    save()
    if "-P" in args:
        print(state.get("new_window_id_output", window_id))
elif args[0] == "set-option":
    save()
    if state.get("fail_marker"): sys.exit(1)
    target = args[args.index("-t") + 1]
    find_window(target)["id"] = args[-1]
    state["marker_target"] = target
    save()
elif args[0] == "display-message":
    save()
    target = args[args.index("-t") + 1]
    if args[-1] == "#{pane_id}": print(find_window(target)["pane"])
    elif args[-1] == "#{pane_pid}": print(find_window(target)["pane_pid"])
    elif args[-1] == "#{pane_current_command}":
        print(state.get("after_pane_command", state.get("runtime", "omx")) if state.get("entered") else state.get("idle_pane_command", "sh"))
elif args[0] == "rename-window":
    save()
    if state.get("fail_rename"): sys.exit(1)
    target = args[args.index("-t") + 1]
    find_window(target)["name"] = args[-1]
    state["rename_target"] = target
    save()
elif args[0] == "set-buffer":
    save()
    buffer_name = args[args.index("-b") + 1]
    state.setdefault("buffers", {})[buffer_name] = args[args.index("--") + 1]
    state["buffer_name"] = buffer_name
    state["buffer"] = state["buffers"][buffer_name]
    state["runtime"] = state["buffer"].split()[0]
    save()
elif args[0] == "show-buffer":
    save()
    if state.get("fail_show"): sys.exit(1)
    buffer_name = args[args.index("-b") + 1]
    print(state.get("buffers", {}).get(buffer_name, "") + ("wrong" if state.get("buffer_mismatch") else ""))
elif args[0] == "send-keys":
    save()
    if args[-1] == "Enter": state["entered"] = True
    state["handoff_targets"] = state.get("handoff_targets", []) + [args[args.index("-t") + 1]]
    save()
elif args[0] == "paste-buffer":
    save()
    state["pasted"] = True
    state["handoff_targets"] = state.get("handoff_targets", []) + [args[args.index("-t") + 1]]
    save()
elif args[0] == "capture-pane":
    target = args[args.index("-t") + 1]
    state.setdefault("capture_pane_targets", []).append(target)
    save()
    if target != state.get("active_pane_id"): sys.exit(2)
    print(state.get("capture", "accepted"))
else:
    sys.exit(2)
'''

FAKE_PS = r'''#!/usr/bin/env python3
import json, os, shlex
from pathlib import Path
state = json.loads(Path(os.environ["FAKE_TMUX_STATE"]).read_text())
root_pid = int(state.get("active_pane_pid", "100"))
if not state.get("entered"):
    print(state.get("idle_ps_output", f"{root_pid} 1 /bin/sh"), end="")
elif "ps_output" in state:
    print(state["ps_output"], end="")
elif state.get("after_pane_command") in ("/bin/sh", "/bin/dash", "sh", "dash"):
    print(f"{root_pid} 1 /bin/sh")
else:
    argv = shlex.split(state["buffer"])
    cli = str(Path(__file__).parent / argv[0])
    print(f"{root_pid} 1 /bin/sh")
    print(f"{root_pid + 1} {root_pid} node " + shlex.join([cli, *argv[1:]]))
'''


class LockedLauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.codex_home = self.root / "codex"
        self.codex_home.mkdir()
        self.cwd = self.root / "working"
        self.cwd.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        tmux = self.bin / "tmux"
        tmux.write_text(FAKE_TMUX)
        tmux.chmod(0o700)
        fake_ps = self.bin / "ps"
        fake_ps.write_text(FAKE_PS)
        fake_ps.chmod(0o700)
        for runtime in ("omx", "codex"):
            executable = self.bin / runtime
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o700)
        self.state = self.root / "tmux.json"
        self.reset_state()
        self.env = os.environ.copy()
        self.env.update({"CODEX_HOME": str(self.codex_home), "FAKE_TMUX_STATE": str(self.state),
                         "PATH": str(self.bin) + os.pathsep + self.env.get("PATH", "")})

    def tearDown(self):
        self.tmp.cleanup()

    def reset_state(self, **overrides):
        state = {"orca": True, "windows": [], "calls": []}
        state.update(overrides)
        self.state.write_text(json.dumps(state))

    def launch(self, sid, extra=(), path=None, label="A title; $(bad)", argv=None, cwd=None):
        path = path or str(self.codex_home / "sessions" / f"{sid}.jsonl")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).touch(exist_ok=True)
        return subprocess.run([sys.executable, str(HELPER), "--session-id", sid,
                               "--session-path", path, "--window-name", label, "--cwd", cwd or str(self.cwd),
                               "--", *(argv or ["omx", "resume", sid])], env=self.env,
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def state_now(self):
        return json.loads(self.state.read_text())

    def test_missing_cwd_argument_rejected_before_tmux(self):
        sid = "00000000-0000-4000-8000-000000000001"
        path = self.codex_home / "sessions" / f"{sid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        result = subprocess.run([sys.executable, str(HELPER), "--session-id", sid,
                                 "--session-path", str(path), "--window-name", "title",
                                 "--", "omx", "resume", sid], env=self.env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--cwd", result.stderr)
        self.assertEqual(self.state_now()["calls"], [])

    def test_invalid_cwd_values_do_not_create_window(self):
        sid = "00000000-0000-4000-8000-000000000002"
        regular = self.root / "not-directory"
        regular.touch()
        for cwd in (str(self.root / "missing"), str(regular), "relative-cwd"):
            self.reset_state()
            result = self.launch(sid, cwd=cwd)
            self.assertNotEqual(result.returncode, 0, cwd)
            self.assertFalse(any(c[0] == "new-window" for c in self.state_now()["calls"]), cwd)

    def test_symlink_cwd_is_preserved(self):
        sid = "00000000-0000-4000-8000-000000000003"
        link = self.root / "cwd-link"
        link.symlink_to(self.cwd, target_is_directory=True)
        result = self.launch(sid, cwd=str(link))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["cwd"], str(link))
        call = next(c for c in self.state_now()["calls"] if c[0] == "new-window")
        self.assertEqual(call[call.index("-c") + 1], str(link))

    def test_concurrent_same_id_creates_one_window(self):
        sid = "11111111-1111-4111-8111-111111111111"
        barrier = threading.Barrier(2)
        results = []
        def run():
            barrier.wait()
            results.append(self.launch(sid))
        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        self.assertEqual(len(self.state_now()["windows"]), 1)
        self.assertEqual(sum(r.returncode == 0 for r in results), 1)
        rejected = next(r for r in results if r.returncode != 0)
        self.assertIn(json.loads(rejected.stdout or rejected.stderr)["status"], ("duplicate", "skip"))

    def test_distinct_ids_create_independent_windows(self):
        self.assertEqual(self.launch("22222222-2222-4222-8222-222222222222").returncode, 0)
        self.assertEqual(self.launch("33333333-3333-4333-8333-333333333333").returncode, 0)
        self.assertEqual(len(self.state_now()["windows"]), 2)

    def test_absent_orca_is_created_and_creation_race_is_verified(self):
        self.reset_state(orca=False)
        result = self.launch("44444444-4444-4444-8444-444444444444")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.state_now()
        self.assertTrue(state["orca"])
        self.assertEqual(sum(call[0] == "new-session" for call in state["calls"]), 1)
        self.assertEqual(state["control_window"], {"name": "scout-control", "command": "/bin/sh"})

        self.reset_state(orca=False, race_create=True)
        result = self.launch("55555555-5555-4555-8555-555555555555")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.state_now()
        self.assertTrue(state["orca"])
        self.assertEqual(len(state["windows"]), 1)

    def test_existing_orca_is_not_disturbed(self):
        self.reset_state(orca=True, session_data={"created_by_other": True})
        result = self.launch("66666666-6666-4666-8666-666666666666")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.state_now()
        self.assertEqual(state["session_data"], {"created_by_other": True})
        self.assertFalse(any(call[0] == "new-session" for call in state["calls"]))
        self.assertEqual(state["windows"][0]["command"], "/bin/sh")

    def test_allowed_idle_labels_require_exact_pane_pid_shell_identity(self):
        sid = "77777777-7777-4777-8777-777777777777"
        for label, identity in (("sh", "/bin/sh"), ("dash", "/bin/sh /bin/sh"), ("bash", "/bin/sh /bin/sh")):
            self.reset_state(idle_pane_command=label, idle_ps_output=f"100 1 {identity}\n")
            result = self.launch(sid)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_mismatched_idle_pid_fails_before_buffer_or_handoff(self):
        self.reset_state(idle_pane_command="bash", idle_ps_output="100 1 /bin/bash\n200 1 /bin/sh\n")
        result = self.launch("77777777-7777-4777-8777-777777777777")
        self.assertEqual(result.returncode, 2)
        calls = self.state_now()["calls"]
        self.assertFalse(any(c[0] in ("set-buffer", "show-buffer", "send-keys", "paste-buffer") for c in calls))

    def test_missing_exact_idle_pid_does_not_match_unrelated_shell(self):
        self.reset_state(idle_pane_command="sh", idle_ps_output="200 1 /bin/sh\n")
        result = self.launch("78787878-7878-4787-8787-787878787878")
        self.assertEqual(result.returncode, 2)
        calls = self.state_now()["calls"]
        self.assertFalse(any(c[0] in ("set-buffer", "show-buffer", "send-keys", "paste-buffer") for c in calls))

    def test_malformed_unsupported_and_unknown_idle_identity_fail_closed(self):
        for label, evidence in (("sh", "100 1 /bin/sh -x\n"),
                                ("sh", '100 1 "/bin/sh\n'),
                                ("sh", "not-a-process-row\n"),
                                ("fish", "100 1 /bin/sh\n"),
                                ("/usr/local/bin/bash", "100 1 /bin/sh\n")):
            self.reset_state(idle_pane_command=label, idle_ps_output=evidence)
            result = self.launch("79797979-7979-4797-8797-797979797979")
            self.assertEqual(result.returncode, 2)
            calls = self.state_now()["calls"]
            self.assertFalse(any(c[0] in ("set-buffer", "show-buffer", "send-keys", "paste-buffer") for c in calls))

    def test_identity_mismatch_pending_window_does_not_suppress_valid_retry(self):
        sid = "80808080-8080-4080-8080-808080808080"
        unrelated = {"name": "operator-window", "id": "other-session"}
        self.reset_state(windows=[unrelated.copy()], idle_pane_command="bash",
                         idle_ps_output="100 1 /bin/bash\n200 1 /bin/sh\n")

        failed = self.launch(sid)
        self.assertEqual(failed.returncode, 2)
        first = self.state_now()
        self.assertEqual(len(first["windows"]), 2)
        pending = next(w for w in first["windows"] if w.get("window_id") == "@1")
        self.assertTrue(pending["name"].startswith("scout-pending-"))
        self.assertEqual(pending.get("id", ""), "")
        self.assertTrue(pending["name"].startswith("scout-pending-"))
        self.assertEqual(first["windows"][0], unrelated)
        self.assertFalse(any(c[0] in ("set-buffer", "show-buffer", "send-keys", "paste-buffer")
                             for c in first["calls"]))

        # The second window receives pane PID 101; its exact PID evidence is now valid.
        first["idle_pane_command"] = "bash"
        first["idle_ps_output"] = "101 1 /bin/sh /bin/sh\n"
        self.state.write_text(json.dumps(first))
        retried = self.launch(sid)
        self.assertEqual(retried.returncode, 0, retried.stderr)
        second = self.state_now()
        self.assertEqual(len(second["windows"]), 3)
        self.assertEqual(second["windows"][0], unrelated)
        handoff = [c for c in second["calls"] if c[0] in ("send-keys", "paste-buffer")]
        self.assertEqual([c[-1] for c in handoff if c[0] == "send-keys"], ["C-u", "Enter"])
        self.assertEqual(sum(c[0] == "paste-buffer" for c in handoff), 1)
        final = next(w for w in second["windows"] if w.get("id") == sid)
        self.assertEqual(final["name"], "A-title----bad")

        duplicate = self.launch(sid)
        self.assertEqual(duplicate.returncode, 3)
        third = self.state_now()
        self.assertEqual(len(third["windows"]), 3)
        self.assertEqual(len([c for c in third["calls"] if c[0] in ("send-keys", "paste-buffer")]), 3)
        self.assertEqual(third["windows"][0], unrelated)

    def test_pending_windows_are_ignored_but_final_marker_is_duplicate(self):
        sid = "81818181-8181-4181-8181-818181818181"
        pending = {"name": "scout-pending-old-1234", "id": ""}
        self.reset_state(windows=[pending.copy()])
        result = self.launch(sid)
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.state_now()
        self.assertEqual(state["windows"][0], pending)
        self.assertTrue(any(w.get("id") == sid for w in state["windows"]))

        self.reset_state(windows=[pending.copy(), {"name": "final", "id": sid}])
        duplicate = self.launch(sid)
        self.assertEqual(duplicate.returncode, 3)
        self.assertEqual(len(self.state_now()["windows"]), 2)

    def test_same_name_decoy_is_untouched_by_id_targeted_operations(self):
        sid = "82828282-8282-4282-8282-828282828282"
        unrelated = {"name": "operator-window", "id": "operator-session"}
        self.reset_state(windows=[unrelated.copy()], insert_same_name_decoy=True)
        result = self.launch(sid)
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.state_now()
        helper = next(w for w in state["windows"] if w.get("window_id") == "@1")
        decoy = next(w for w in state["windows"] if w.get("window_id") == "@90")
        self.assertEqual(helper["name"], "A-title----bad")
        self.assertEqual(helper.get("id"), sid)
        self.assertTrue(decoy["name"].startswith("scout-pending-"))
        self.assertEqual(decoy["id"], "decoy-session")
        self.assertEqual(next(w for w in state["windows"] if w["name"] == "operator-window"), unrelated)
        window_target = f"=Orca:{helper['window_id']}"
        pane_id = helper["pane"]
        self.assertRegex(helper["window_id"], r"^@[0-9]+$")
        self.assertRegex(pane_id, r"^%[0-9]+$")
        self.assertEqual(state["marker_target"], window_target)
        self.assertEqual(state["rename_target"], window_target)
        display_message_calls = [call for call in state["calls"] if call[0] == "display-message"]
        expected_queries = {"#{pane_id}", "#{pane_pid}", "#{pane_current_command}"}
        self.assertEqual(len(display_message_calls), len(expected_queries))
        self.assertEqual({call[-1] for call in display_message_calls}, expected_queries)
        display_targets = {
            call[-1]: call[call.index("-t") + 1]
            for call in display_message_calls
        }
        self.assertEqual(display_targets["#{pane_id}"], window_target)
        for query in ("#{pane_pid}", "#{pane_current_command}"):
            self.assertEqual(display_targets[query], pane_id)
        self.assertEqual(state["capture_pane_targets"], [pane_id])
        for call in state["calls"]:
            if call[0] in ("set-option", "rename-window"):
                self.assertEqual(call[call.index("-t") + 1], window_target)
            elif call[0] == "capture-pane":
                self.assertEqual(call[call.index("-t") + 1], pane_id)
            elif call[0] in ("send-keys", "paste-buffer"):
                self.assertEqual(call[call.index("-t") + 1], pane_id)

    def test_new_window_id_output_must_be_unambiguous(self):
        self.reset_state(new_window_id_output="@one\n")
        result = self.launch("83838383-8383-4383-8383-838383838383")
        self.assertEqual(result.returncode, 2)
        state = self.state_now()
        self.assertEqual(len(state["windows"]), 1)
        self.assertTrue(state["windows"][0]["name"].startswith("scout-pending-"))
        self.assertFalse(any(c[0] in ("set-buffer", "show-buffer", "rename-window", "set-option",
                                     "send-keys", "paste-buffer") for c in state["calls"]))

    def test_isolated_tmux_id_capture_and_promotion_preserve_same_name_decoy(self):
        tmux = shutil.which("tmux")
        if not tmux:
            self.skipTest("tmux is unavailable")
        sid = "84848484-8484-4484-8484-848484848484"
        with tempfile.TemporaryDirectory() as tmp:
            socket = Path(tmp) / "tmux.sock"
            env = os.environ.copy()
            env.pop("TMUX", None)

            def tmux_call(*args, check=True):
                return subprocess.run([tmux, "-S", str(socket), "-f", "/dev/null", *args],
                                      env=env, text=True, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, check=check, timeout=5)

            try:
                tmux_call("new-session", "-d", "-s", "Orca", "-n", "control", "/bin/sh")
                pending_name = "scout-pending-integration"
                created_id = tmux_call("new-window", "-d", "-P", "-F", "#{window_id}",
                                       "-t", "=Orca", "-n", pending_name, "/bin/sh").stdout.strip()
                self.assertRegex(created_id, r"^@[0-9]+$")
                target = f"=Orca:{created_id}"
                pane_id = tmux_call("display-message", "-p", "-t", target,
                                    "#{pane_id}").stdout.strip()
                self.assertRegex(pane_id, r"^%[0-9]+$")
                pane_pid = tmux_call("display-message", "-p", "-t", pane_id,
                                     "#{pane_pid}").stdout.strip()
                self.assertTrue(pane_pid.isdigit())

                decoy_id = tmux_call("new-window", "-d", "-P", "-F", "#{window_id}",
                                     "-t", "=Orca", "-n", pending_name, "/bin/sh").stdout.strip()
                self.assertRegex(decoy_id, r"^@[0-9]+$")
                self.assertNotEqual(created_id, decoy_id)
                tmux_call("set-option", "-w", "-t", target, "@codex_session_id", sid)
                final_name = "recovery-" + hashlib.sha256(sid.encode()).hexdigest()
                tmux_call("rename-window", "-t", target, final_name)

                rows = tmux_call("list-windows", "-t", "=Orca", "-F",
                                 "#{window_id}\t#{window_name}\t#{@codex_session_id}").stdout.splitlines()
                observed = {row.split("\t", 2)[0]: row.split("\t", 2)[1:] for row in rows}
                self.assertEqual(observed[created_id], [final_name, sid])
                self.assertEqual(observed[decoy_id], [pending_name, ""])
            finally:
                tmux_call("kill-server", check=False)

    def test_marker_prevents_duplicate_and_name_is_plain_slug_when_available(self):
        sid = "88888888-8888-4888-8888-888888888888"
        self.reset_state(windows=[{"name": "existing", "id": sid}])
        self.assertEqual(self.launch(sid).returncode, 3)
        safe = re.sub(r"[^A-Za-z0-9_-]", "-", "A title; $(bad)").strip("-")[:35]
        self.reset_state()
        result = self.launch(sid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(next(w for w in self.state_now()["windows"] if w.get("id") == sid)["name"], safe)

    def test_name_conflicts_receive_smallest_available_numeric_suffix(self):
        windows = [
            {"name": "check-beads-compat", "id": "other-session"},
            {"name": "check-beads-compat-2", "id": "another-session"},
        ]
        self.reset_state(windows=windows)
        sid = "88888888-8888-4888-8888-888888888888"
        result = self.launch(sid, label="check-beads-compat")
        self.assertEqual(result.returncode, 0, result.stderr)
        created = next(w for w in self.state_now()["windows"] if w.get("id") == sid)
        self.assertEqual(created["name"], "check-beads-compat-3")

        self.reset_state(windows=[{"name": "check-beads-compat", "id": "other-session"},
                                  {"name": "check-beads-compat-3", "id": "third-session"}])
        result = self.launch(sid, label="check-beads-compat")
        self.assertEqual(result.returncode, 0, result.stderr)
        created = next(w for w in self.state_now()["windows"] if w.get("id") == sid)
        self.assertEqual(created["name"], "check-beads-compat-2")

    def test_rollout_path_compression_variants_and_mismatch(self):
        sid = "12345678-1234-1234-1234-123456789abc"
        for suffix in (".jsonl", ".jsonl.gz", ".jsonl.zst"):
            self.reset_state()
            path = self.codex_home / "sessions" / f"rollout-2026-11-21T09-00-00-{sid}{suffix}"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            result = self.launch(sid, path=str(path))
            self.assertEqual(result.returncode, 0, result.stderr)
        self.reset_state()
        result = self.launch(sid, path=str(self.codex_home / "sessions" / f"rollout-{sid[:-1]}x.jsonl"))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.state_now()["windows"], [])

    def test_relative_and_outside_session_paths_fail_closed(self):
        sid = "99999999-9999-4999-8999-999999999999"
        outside = self.root / f"rollout-{sid}.jsonl"
        outside.touch()
        result = self.launch(sid, path=str(outside))
        self.assertEqual(result.returncode, 2)
        result = subprocess.run([sys.executable, str(HELPER), "--session-id", sid,
                                 "--session-path", "relative/rollout-path-id.jsonl",
                                 "--window-name", "title", "--cwd", str(self.cwd), "--", "omx", "resume", sid],
                                env=self.env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stderr)["reason"], "session path must be absolute")
        self.assertEqual(self.state_now()["calls"], [])

    def test_directory_with_session_suffix_fails_closed(self):
        sid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        directory = self.codex_home / "sessions" / f"rollout-{sid}.jsonl"
        directory.mkdir(parents=True)
        result = self.launch(sid, path=str(directory))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.state_now()["calls"], [])

    def test_abbreviated_session_id_and_matching_path_fail_before_tmux(self):
        abbreviated = "12345678"
        path = self.codex_home / "sessions" / f"rollout-{abbreviated}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        result = self.launch(abbreviated, path=str(path))
        self.assertEqual(result.returncode, 2)
        self.assertIn("canonical full UUID", json.loads(result.stderr)["reason"])
        self.assertEqual(self.state_now()["calls"], [])

    def test_argv_is_safely_quoted(self):
        sid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        resume_argv = ["omx", "-w", "/tmp/work tree;'quotes';$()", "resume", sid]
        result = self.launch(sid, argv=resume_argv)
        self.assertEqual(result.returncode, 0, result.stderr)
        command = next(c[-1] for c in self.state_now()["calls"] if c[0] == "set-buffer")
        import shlex
        self.assertEqual(shlex.split(command), resume_argv)
        calls = self.state_now()["calls"]
        self.assertIn(["send-keys", "-t", "%1", "C-u"], calls)
        self.assertIn(["paste-buffer", "-t", "%1", "-b", next(c[2] for c in calls if c[0] == "set-buffer"), "-p", "-d"], calls)
        self.assertIn(["send-keys", "-t", "%1", "Enter"], calls)

    def test_codex_resume_form_is_supported(self):
        sid = "15151515-1515-4515-8515-151515151515"
        result = self.launch(sid, argv=["codex", "resume", sid])
        self.assertEqual(result.returncode, 0, result.stderr)
        command = next(c[-1] for c in self.state_now()["calls"] if c[0] == "set-buffer")
        self.assertEqual(command, f"codex resume {sid}")

    def test_node_wrapper_process_evidence_for_omx_worktree_and_codex(self):
        cases = (
            ("18181818-1818-4818-8818-181818181818", ["omx", "-w", "tree", "resume", "18181818-1818-4818-8818-181818181818"]),
            ("19191919-1919-4919-8919-191919191919", ["codex", "resume", "19191919-1919-4919-8919-191919191919"]),
        )
        for sid, argv in cases:
            result = self.launch(sid, argv=argv)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_arbitrary_command_is_rejected_before_tmux(self):
        sid = "16161616-1616-4616-8616-161616161616"
        result = self.launch(sid, argv=["echo", "resume", sid])
        self.assertEqual(result.returncode, 2)
        self.assertIn("unsupported resume command", json.loads(result.stderr)["reason"])
        self.assertEqual(self.state_now()["calls"], [])

    def test_runtime_mismatch_is_acceptance_unverified(self):
        sid = "17171717-1717-4717-8717-171717171717"
        other_cli = self.bin / "codex"
        self.reset_state(ps_output=f"100 1 /bin/sh\n101 100 node {other_cli} resume {sid}\n")
        result = self.launch(sid, argv=["omx", "resume", sid])
        self.assertEqual(result.returncode, 2)
        self.assertIn("acceptance-unverified", json.loads(result.stderr)["reason"])

    def test_missing_runtime_process_evidence_is_acceptance_unverified(self):
        sid = "20202020-2020-4020-8020-202020202020"
        self.reset_state(ps_output="100 1 /bin/sh\n")
        result = self.launch(sid)
        self.assertEqual(result.returncode, 2)
        self.assertIn("acceptance-unverified", json.loads(result.stderr)["reason"])

    def test_buffer_preflight_precedes_promotion_and_marker_precedes_handoff(self):
        result = self.launch("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.state_now()["calls"]
        set_buffer = next(i for i, call in enumerate(calls) if call[0] == "set-buffer")
        show_buffer = next(i for i, call in enumerate(calls) if call[0] == "show-buffer")
        rename = next(i for i, call in enumerate(calls) if call[0] == "rename-window")
        marker = next(i for i, call in enumerate(calls) if call[0] == "set-option")
        first_handoff = min(i for i, call in enumerate(calls)
                            if call[0] in ("send-keys", "paste-buffer"))
        self.assertLess(set_buffer, show_buffer)
        self.assertLess(show_buffer, rename)
        self.assertLess(rename, marker)
        self.assertLess(marker, first_handoff)
        self.assertEqual(first_handoff, marker + 1)
        buffer_name = calls[set_buffer][calls[set_buffer].index("-b") + 1]
        self.assertRegex(buffer_name, r"^scout-recovery-[0-9a-f]{32}$")
        self.assertEqual(calls[show_buffer][calls[show_buffer].index("-b") + 1], buffer_name)
        self.assertNotIn("-t", calls[set_buffer])
        self.assertNotIn("-t", calls[show_buffer])

    def test_shell_path_is_not_accepted_as_handoff(self):
        for shell_path in ("/bin/sh", "/bin/dash"):
            self.reset_state(after_pane_command=shell_path)
            result = self.launch("dddddddd-dddd-4ddd-8ddd-dddddddddddd")
            self.assertEqual(result.returncode, 2)
            self.assertIn("acceptance-unverified", json.loads(result.stderr)["reason"])

    def test_marker_failure_never_sends_or_enters(self):
        self.reset_state(fail_marker=True)
        sid = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
        result = self.launch(sid)
        self.assertEqual(result.returncode, 2)
        state = self.state_now()
        self.assertEqual(len(state["windows"]), 1)
        self.assertEqual(state["windows"][0]["name"], "A-title----bad")
        self.assertEqual(state["windows"][0].get("id", ""), "")
        self.assertFalse(any(c[0] in ("send-keys", "paste-buffer") for c in state["calls"]))
        self.assertFalse(state.get("entered"))

        retried = self.launch(sid)
        self.assertEqual(retried.returncode, 2, retried.stderr)
        retry_state = self.state_now()
        self.assertEqual(len(retry_state["windows"]), 2)
        self.assertEqual(next(w for w in retry_state["windows"] if w.get("window_id") == "@2")["name"],
                         "A-title----bad-2")
        self.assertFalse(any(c[0] in ("send-keys", "paste-buffer") for c in retry_state["calls"]))

    def test_rename_failure_leaves_pending_without_marker_or_handoff(self):
        self.reset_state(fail_rename=True)
        result = self.launch("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")
        self.assertEqual(result.returncode, 2)
        state = self.state_now()
        self.assertEqual(len(state["windows"]), 1)
        self.assertTrue(state["windows"][0]["name"].startswith("scout-pending-"))
        self.assertEqual(state["windows"][0].get("id", ""), "")
        self.assertFalse(any(c[0] in ("send-keys", "paste-buffer") for c in state["calls"]))

    def test_buffer_mismatch_or_error_never_sends_or_enters(self):
        for overrides in ({"buffer_mismatch": True}, {"fail_show": True}):
            self.reset_state(**overrides)
            result = self.launch("ffffffff-ffff-4fff-8fff-ffffffffffff")
            self.assertEqual(result.returncode, 2)
            state = self.state_now()
            self.assertFalse(any(c[0] in ("send-keys", "paste-buffer") for c in state["calls"]))
            self.assertFalse(state.get("entered"))
            self.assertTrue(state["windows"][0]["name"].startswith("scout-pending-"))
            self.assertEqual(state["windows"][0].get("id", ""), "")
            self.assertFalse(any(c[0] in ("rename-window", "set-option") for c in state["calls"]))

    def test_lock_contention_and_safe_orca_creation(self):
        import fcntl
        sid = "12121212-1212-4212-8212-121212121212"
        lock_dir = self.codex_home / "session-recovery-locks"
        lock_dir.mkdir(mode=0o700)
        path = lock_dir / (hashlib.sha256(sid.encode()).hexdigest() + ".lock")
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.launch(sid).returncode, 2)
            self.assertEqual(self.state_now()["windows"], [])
        finally:
            os.close(fd)
        self.reset_state(orca=False)
        self.assertEqual(self.launch("13131313-1313-4313-8313-131313131313").returncode, 0)
        self.assertTrue(self.state_now()["orca"])

    def test_non_absence_list_sessions_error_never_creates_orca(self):
        self.reset_state(orca=False, fail_list_sessions=True)
        result = self.launch("21212121-2121-4121-8121-212121212121")
        self.assertEqual(result.returncode, 2)
        calls = self.state_now()["calls"]
        self.assertTrue(any(call[0] == "list-sessions" for call in calls))
        self.assertFalse(any(call[0] == "new-session" for call in calls))

    def test_lock_file_symlink_fails_before_tmux(self):
        sid = "22222222-2222-4222-8222-222222222222"
        lock_dir = self.codex_home / "session-recovery-locks"
        lock_dir.mkdir(mode=0o700)
        target = self.root / "attacker-lock-target"
        target.touch()
        link = lock_dir / (hashlib.sha256(sid.encode()).hexdigest() + ".lock")
        link.symlink_to(target)
        self.assertEqual(self.launch(sid).returncode, 2)
        self.assertEqual(self.state_now()["calls"], [])

    def test_relative_codex_home_fails_before_tmux(self):
        sid = "23232323-2323-4323-8323-232323232323"
        self.env["CODEX_HOME"] = "relative-codex-home"
        self.assertEqual(self.launch(sid).returncode, 2)
        self.assertEqual(self.state_now()["calls"], [])

    def test_insecure_lock_directory_fails_closed(self):
        lock_dir = self.codex_home / "session-recovery-locks"
        lock_dir.mkdir(mode=0o700)
        lock_dir.chmod(0o755)
        self.assertEqual(self.launch("14141414-1414-4414-8414-141414141414").returncode, 2)
        self.assertEqual(self.state_now()["windows"], [])


if __name__ == "__main__":
    unittest.main()
