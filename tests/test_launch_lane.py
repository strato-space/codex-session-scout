import importlib.util
import importlib.machinery
import json
import io
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/codex-session-scout/scripts/codex-session-scout"
LOADER = importlib.machinery.SourceFileLoader("scout_cli", str(SCRIPT))
SPEC = importlib.util.spec_from_loader("scout_cli", LOADER)
SCOUT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SCOUT)


def completed(stdout=b"", stderr=b"", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class LaunchLaneInputTests(unittest.TestCase):
    def run_input(self, value):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "launch-lane", "--input-json", "-", "--json"],
            input=json.dumps(value), text=True, capture_output=True,
        )

    def test_invalid_input_emits_exact_failure_envelope_without_task_bytes(self):
        result = self.run_input({"task": "private shell $(touch nope)"})
        self.assertNotEqual(result.returncode, 0)
        report = json.loads(result.stdout)
        self.assertEqual(report["stage"], "input")
        self.assertFalse(report["ok"])
        self.assertNotIn("touch nope", result.stdout)
        self.assertEqual(set(report), {
            "ok", "stage", "completed_stages", "repository_path", "main_worktree_path", "issue_id",
            "session_id", "worktree_path", "launch_cwd", "branch_name", "tmux_target", "mode",
            "accepted", "started", "failure",
        })

    def test_schema_boundaries_and_json_boolean_priority(self):
        base = {"repository": "/does/not/exist", "task": " ", "slug": "a1234567", "mode": "exec"}
        for slug in ("short-1", "UpperCase1", "a__bcdefg", "-abcdefg", "abcdefg-"):
            value = dict(base, slug=slug)
            self.assertEqual(SCOUT._validate_launch_input(value)[1] is not None, True, slug)
        for slug in ("a1234567", "ab1234567890123456"):
            self.assertIsNone(SCOUT._validate_launch_input(dict(base, slug=slug))[1])
        self.assertIsNotNone(SCOUT._validate_launch_input(dict(base, beads={"title": "x", "priority": True}))[1])
        self.assertIsNotNone(SCOUT._validate_launch_input(dict(base, mode=""))[1])

    def test_payload_preserves_unicode_shell_syntax_and_whitespace_exactly(self):
        task = "  λ; $(echo nope) `x`\nline\n"
        self.assertEqual(SCOUT._launch_payload(task, None), task.encode("utf-8"))
        issue = {"id": "scout-43", "title": "T: λ"}
        expected = "scout-43: T: λ\n\n".encode() + task.encode()
        self.assertEqual(SCOUT._launch_payload(task, issue), expected)

    def test_nested_directory_maps_under_worktree_root(self):
        root = "/repo/main"
        worktree, launch, branch = SCOUT._launch_paths(root, root, "/repo/main/sub/dir", "scout-432")
        self.assertEqual(worktree, "/repo/main.omx-worktrees/launch-scout-432")
        self.assertEqual(launch, worktree + "/sub/dir")
        self.assertEqual(branch, "feat/scout-432")

    def test_tui_fails_closed_when_fresh_complete_snapshot_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Scout Test", "-c", "user.email=scout@example.invalid", "commit", "--allow-empty", "-qm", "init"], check=True)
            value = {"repository": str(repo), "task": "literal task", "slug": "scout-432", "mode": "tui"}
            result = self.run_input(value)
            report = json.loads(result.stdout)
            self.assertEqual(report["stage"], "preflight")
            self.assertEqual(report["failure"]["code"], "session_snapshot_incomplete")
            self.assertFalse(report["accepted"])

    def test_repository_selector_must_name_git_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / "nested").mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Scout Test", "-c", "user.email=scout@example.invalid", "commit", "--allow-empty", "-qm", "init"], check=True)
            result = self.run_input({"repository": str(repo / "nested"), "task": "x", "slug": "scout-432", "mode": "exec"})
            report = json.loads(result.stdout)
            self.assertEqual(report["stage"], "repository")
            self.assertIn("repository must identify", report["failure"]["message"])

    def test_invalid_beads_config_is_structured_beads_stage_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / ".beads").mkdir()
            (repo / ".beads/config.yaml").write_bytes(b"issue-prefix: \xff\n")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Scout Test", "-c", "user.email=scout@example.invalid", "commit", "--allow-empty", "-qm", "init"], check=True)
            result = self.run_input({"repository": str(repo), "task": "x", "slug": "scout-432", "mode": "exec", "beads": {"title": "x"}})
            report = json.loads(result.stdout)
            self.assertEqual(report["stage"], "beads")
            self.assertFalse(report["ok"])

    def test_directory_outside_repository_is_rejected_by_nested_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            outside = Path(tmp) / "outside"
            repo.mkdir(); outside.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Scout Test", "-c", "user.email=scout@example.invalid", "commit", "--allow-empty", "-qm", "init"], check=True)
            # A directory selector resolves to its containing repository; use a symlink
            # nested in the repo to verify canonicalization cannot escape unnoticed.
            (repo / "escape").symlink_to(outside, target_is_directory=True)
            result = self.run_input({"directory": str(repo / "escape"), "task": "x", "slug": "scout-432", "mode": "exec"})
            report = json.loads(result.stdout)
            self.assertEqual(report["stage"], "repository")

    def test_fallback_start_time_provenance_is_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout-abcdef12-1234-1234-1234-123456789abc.jsonl"
            sid = "abcdef12-1234-1234-1234-123456789abc"
            path.write_text(json.dumps({"type": "session_meta", "payload": {"id": sid, "cwd": "/w"}}) + "\n")
            from_index = SCOUT.session_info(path, "live", {sid: {"updated_at": "2026-12-30T12:00:00Z"}})
            self.assertEqual(SCOUT.record_json(from_index)["start_time_source"], "index_updated_at")
            from_activity = SCOUT.session_info(path, "live", {})
            self.assertEqual(SCOUT.record_json(from_activity)["start_time_source"], "last_activity_at")


class LaunchLaneBeadsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name)
        (self.repo / ".beads").mkdir()
        (self.repo / ".beads/config.yaml").write_text('issue-prefix: "scout"\nno-db: true\n')
        (self.repo / ".beads/issues.jsonl").write_text("")

    def tearDown(self):
        self.temp.cleanup()

    def resolve(self, data, responses):
        with patch.object(SCOUT, "_launch_cmd", side_effect=responses) as run:
            value, error = SCOUT._resolve_launch_beads(str(self.repo), data)
        return value, error, run

    def write_issues(self, issues):
        (self.repo / ".beads/issues.jsonl").write_text("".join(json.dumps(issue, ensure_ascii=False) + "\n" for issue in issues))

    def test_exact_title_type_priority_reuses_without_create(self):
        issues = [{"id": "scout-9", "title": "Σ exact", "issue_type": "feature", "priority": 2}]
        self.write_issues(issues)
        value, error, run = self.resolve({"task": "new body", "beads": {"title": "Σ exact", "type": "enhancement", "priority": "P2"}}, [])
        self.assertIsNone(error)
        self.assertEqual(value["id"], "scout-9")
        self.assertEqual(run.call_count, 0)

    def test_exact_unicode_title_does_not_normalize_and_duplicates_are_ambiguous(self):
        decomposed = "e\u0301"
        issues = [{"id": "scout-1", "title": "é", "issue_type": "task", "priority": 2}]
        self.write_issues(issues)
        created = {"id": "scout-2", "title": decomposed, "issue_type": "task", "priority": 2}
        value, error, run = self.resolve({"task": "t", "beads": {"title": decomposed}}, [completed(b"scout-2\n"), completed(json.dumps(created).encode())])
        self.assertIsNone(error)
        self.assertEqual(value["id"], "scout-2")
        self.assertEqual(run.call_count, 2)
        duplicates = [dict(issues[0]), dict(issues[0], id="scout-2")]
        self.write_issues(duplicates)
        value, error, run = self.resolve({"task": "t", "beads": {"title": "é"}}, [])
        self.assertIsNone(value)
        self.assertIn("multiple", error)
        self.assertEqual(run.call_count, 0)

    def test_explicit_id_requires_prefix_and_all_supplied_fields(self):
        issue = {"id": "scout-9", "title": "Title", "issue_type": "task", "priority": 3}
        self.write_issues([issue])
        value, error, _ = self.resolve({"task": "t", "beads": {"id": "scout-9", "type": "feature"}}, [])
        self.assertIsNone(value)
        self.assertIn("does not match", error)
        value, error, _ = self.resolve({"task": "t", "beads": {"id": "other-9"}}, [])
        self.assertIsNone(value)
        self.assertIn("prefix", error)

    def test_zero_matches_creates_defaults_and_exact_description_bytes(self):
        created = {"id": "scout-10", "title": "New λ", "issue_type": "task", "priority": 2}
        responses = [completed(b"scout-10\n"), completed(json.dumps(created).encode())]
        value, error, run = self.resolve({"task": "body $(literal)\n", "beads": {"title": "New λ"}}, responses)
        self.assertIsNone(error)
        self.assertEqual(value, created)
        create_call = run.call_args_list[0]
        self.assertIn("--type", create_call.args[0])
        self.assertIn("task", create_call.args[0])
        self.assertEqual(create_call.kwargs["input_bytes"], "body $(literal)\n".encode())

    def test_configured_beads_required_and_unconfigured_object_rejected(self):
        value, error, _ = self.resolve({"task": "x"}, [])
        self.assertIsNone(value)
        self.assertIn("requires", error)
        config = self.repo / ".beads/config.yaml"
        config.unlink()
        value, error = SCOUT._resolve_launch_beads(str(self.repo), {"task": "x", "beads": {"title": "x"}})
        self.assertIsNone(value)
        self.assertIn("not configured", error)

    def test_config_read_errors_are_reported_as_beads_failures(self):
        config = self.repo / ".beads/config.yaml"
        config.write_bytes(b"issue-prefix: \xff\n")
        value, error = SCOUT._resolve_launch_beads(str(self.repo), {"task": "x", "beads": {"title": "x"}})
        self.assertIsNone(value)
        self.assertIn("cannot read configured Beads settings", error)
        config.write_text('issue-prefix: "scout"\nno-db: true\n', encoding="utf-8")
        original_read_text = Path.read_text
        def guarded_read(path, *args, **kwargs):
            if path == config:
                raise PermissionError("fixture denied")
            return original_read_text(path, *args, **kwargs)
        with patch.object(Path, "read_text", guarded_read):
            value, error = SCOUT._resolve_launch_beads(str(self.repo), {"task": "x", "beads": {"title": "x"}})
        self.assertIsNone(value)
        self.assertIn("fixture denied", error)

    def test_configured_jsonl_reuse_and_bd_create_are_repository_scoped(self):
        import shutil
        if not shutil.which("bd"):
            self.skipTest("bd CLI is not installed")
        issue = {"id": "scout-4", "title": "Exact title", "description": "old", "status": "closed", "priority": 2, "issue_type": "task"}
        (self.repo / ".beads/issues.jsonl").write_text(json.dumps(issue) + "\n")
        value, error = SCOUT._resolve_launch_beads(str(self.repo), {"task": "new", "beads": {"title": "Exact title"}})
        self.assertIsNone(error)
        self.assertEqual(value["id"], "scout-4")
        (self.repo / ".beads/issues.jsonl").write_text("")
        value, error = SCOUT._resolve_launch_beads(str(self.repo), {"task": "body bytes", "beads": {"title": "New title"}})
        self.assertIsNone(error)
        self.assertTrue(value["id"].startswith("scout-"))
        self.assertEqual(value["description"], "body bytes")
        created_lines = (self.repo / ".beads/issues.jsonl").read_text().splitlines()
        self.assertTrue(any(json.loads(line)["id"] == value["id"] for line in created_lines))


class LaunchLaneTmuxTests(unittest.TestCase):
    def test_reconciliation_is_one_session_exact_slug_and_unique_only(self):
        with patch.object(SCOUT, "_launch_cmd", return_value=completed(b"@12\tscout-432\n@13\tother\n")) as run:
            self.assertEqual(SCOUT._reconcile_launch_window("session-A", "scout-432"), "@12")
            self.assertEqual(run.call_args.args[0], ["tmux", "list-windows", "-t", "session-A", "-F", "#{window_id}\t#{window_name}"])
        with patch.object(SCOUT, "_launch_cmd", return_value=completed(b"@12\tscout-432\n@14\tscout-432\n")):
            self.assertIsNone(SCOUT._reconcile_launch_window("session-A", "scout-432"))
        with patch.object(SCOUT, "_launch_cmd", side_effect=subprocess.TimeoutExpired("tmux", 5)):
            self.assertIsNone(SCOUT._reconcile_launch_window("session-A", "scout-432"))

    def test_record_json_exposes_timestamp_and_root_provenance(self):
        from datetime import datetime, timezone
        record = {
            "id": "full-id", "title": "x", "thread_name": "", "preview": "", "cwd": "/w", "repo": "",
            "agent_type": "", "agent_nickname": "", "status": "running", "source": "live", "age": "", "live_age": "",
            "started_at": datetime.now(timezone.utc), "last_activity_at": datetime.now(timezone.utc), "path": None,
            "start_time_source": "session_meta", "parent_thread_id": "", "is_subagent": False,
        }
        output = SCOUT.record_json(record)
        self.assertEqual(output["start_time_source"], "session_meta")
        self.assertIsNone(output["parent_thread_id"])
        self.assertFalse(output["is_subagent"])


class LaunchLaneWorkflowTests(unittest.TestCase):
    def make_repo(self, parent, nested=False):
        repo = Path(parent) / "repo"
        repo.mkdir()
        if nested:
            (repo / "subdir").mkdir()
            (repo / "subdir/seed.txt").write_text("seed")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Scout Test", "-c", "user.email=scout@example.invalid", "commit", "--allow-empty", "-qm", "init"], check=True)
        return repo.resolve()

    def invoke(self, repo, data, snapshots, tmux_behavior=None):
        expected_worktree = f"{repo}.omx-worktrees/launch-{data['slug']}"
        tmux_behavior = {"launch_cwd": expected_worktree + ("/subdir" if "directory" in data else ""), **(tmux_behavior or {})}
        input_path = Path(tempfile.mkdtemp()) / "input.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")
        args = type("Args", (), {"input_json": str(input_path)})()
        calls = []
        payload_files = []

        def fake(command, *, cwd=None, input_bytes=None, timeout=20):
            command = list(command)
            calls.append(command)
            if command[0] == "git":
                if command[-2:] == ["branch", "--show-current"] and tmux_behavior.get("branch_readback") is not None:
                    return completed((tmux_behavior["branch_readback"] + "\n").encode())
                return SCOUT._real_launch_cmd(command, cwd=cwd, input_bytes=input_bytes, timeout=timeout)
            if command[0] != "tmux":
                raise AssertionError(command)
            op = command[1]
            if op == "list-windows":
                if tmux_behavior.get("reconcile_rows") is not None and command[-1] == "#{window_id}\t#{window_name}":
                    return completed(tmux_behavior["reconcile_rows"].encode())
                names = tmux_behavior.get("collision_names", []) if tmux_behavior else []
                rows = "".join(f"@{i+1}\t{name}\n" for i, name in enumerate(names)) if command[-1] != "#{window_name}" else "".join(f"{name}\n" for name in names)
                return completed(rows.encode())
            if op == "list-sessions":
                return completed(tmux_behavior.get("sessions_output", b"session-A\n"), tmux_behavior.get("sessions_stderr", b""), tmux_behavior.get("sessions_returncode", 0))
            if op == "new-window":
                if tmux_behavior.get("create_timeout"):
                    raise subprocess.TimeoutExpired("tmux new-window", 20)
                return completed(tmux_behavior.get("create_output", b"@10\n"), returncode=tmux_behavior.get("create_returncode", 0))
            if op == "new-session":
                if tmux_behavior.get("create_timeout"):
                    raise subprocess.TimeoutExpired("tmux new-session", 20)
                return completed(tmux_behavior.get("create_output", b"@10\n"), returncode=tmux_behavior.get("create_returncode", 0))
            if op == "display-message":
                if command[-1] == "#{window_id}":
                    return completed(tmux_behavior.get("last_window", "@10\n").encode())
                if command[-1] == "#{pane_current_path}":
                    return completed((tmux_behavior["launch_cwd"] + "\n").encode())
            if op == "send-keys":
                if len(command) > 4 and "omx exec" in command[4]:
                    launch_cmd = command[4]
                    match = re.search(r"< ([^;]+);", launch_cmd)
                    payload_path = Path(shlex.split(match.group(1))[0])
                    payload_files.append(payload_path)
                    tmux_behavior["payload_path"] = payload_path
                    if tmux_behavior is not None:
                        tmux_behavior["payload"] = payload_path.read_bytes()
                        tmux_behavior["shell_command"] = launch_cmd
                    if tmux_behavior.get("raise_send"):
                        raise subprocess.TimeoutExpired("tmux send-keys", 10)
                    status_match = re.search(r" > ([^;]+)$", launch_cmd)
                    status_path = Path(shlex.split(status_match.group(1))[0])
                    tmux_behavior["status_path"] = status_path
                    if tmux_behavior.get("status_present", True):
                        status_path.write_text(tmux_behavior.get("status_text", "0\n"), encoding="ascii")
                    return completed(returncode=tmux_behavior.get("exec_send_returncode", 0))
                if tmux_behavior.get("raise_tui_send"):
                    raise subprocess.TimeoutExpired("tmux send-keys", 10)
                return completed(returncode=tmux_behavior.get("tui_send_returncode", 0))
            if op == "capture-pane":
                sid = "12345678-1234-1234-1234-123456789abc"
                pane = tmux_behavior.get("pane_text", f'{{"type":"thread.started","thread_id":"{sid}"}}\n{{"type":"turn.completed","status":"completed"}}\n[scout-exit-status=0]\n')
                return completed(pane.encode())
            if op == "set-option":
                if tmux_behavior.get("marker_raise") == "set":
                    raise PermissionError("fixture marker set failure")
                return completed()
            if op == "show-options":
                if tmux_behavior.get("marker_raise") == "show":
                    raise subprocess.TimeoutExpired("tmux show-options", 5)
                if tmux_behavior.get("marker_bytes") is not None:
                    return completed(tmux_behavior["marker_bytes"])
                return completed(tmux_behavior.get("marker", "12345678-1234-1234-1234-123456789abc\n").encode())
            raise AssertionError(command)

        # Retain the real implementation before replacing the module helper.
        SCOUT._real_launch_cmd = SCOUT._launch_cmd
        behavior = tmux_behavior
        output = io.StringIO()
        try:
            with patch.object(SCOUT, "_launch_cmd", side_effect=fake), patch.object(SCOUT, "_launch_session_snapshot", side_effect=snapshots), patch.dict(os.environ, {"TMUX": "", "TMUX_PANE": ""}, clear=False), redirect_stdout(output):
                code = SCOUT.run_launch_lane(args)
        finally:
            del SCOUT._real_launch_cmd
            input_path.unlink(missing_ok=True)
        return code, json.loads(output.getvalue()), calls, behavior

    def test_mocked_tui_preflight_reaches_exact_acceptance_limitation(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, nested=True)
            data = {"directory": str(repo / "subdir"), "task": "TUI body", "slug": "scout-432", "mode": "tui"}
            code, report, calls, _ = self.invoke(repo, data, [([], None)])
            self.assertNotEqual(code, 0)
            self.assertEqual(report["stage"], "tui_acceptance")
            self.assertEqual(report["failure"]["limitation"], "No supported pane observation API proves reviewed hooks, exact submitted content, cleared composer, and assistant activity.")
            self.assertEqual(report["launch_cwd"], report["worktree_path"] + "/subdir")
            self.assertTrue(any(c[1] == "new-window" and c[c.index("-c") + 1] == report["launch_cwd"] for c in calls if c[0] == "tmux"))
            self.assertFalse(report["accepted"])
            self.assertFalse(report["started"])
            self.assertNotIn("set-option", [c[1] for c in calls if c[0] == "tmux"])

    def test_tui_dispatch_nonzero_and_timeout_return_structured_unstarted_failure(self):
        for behavior in ({"tui_send_returncode": 1}, {"raise_tui_send": True}):
            with self.subTest(behavior=behavior), tempfile.TemporaryDirectory() as tmp:
                repo = self.make_repo(tmp)
                data = {"repository": str(repo), "task": "TUI body", "slug": "scout-432", "mode": "tui"}
                code, report, calls, _ = self.invoke(repo, data, [([], None)], behavior)
                self.assertNotEqual(code, 0)
                self.assertEqual(report["stage"], "tui_acceptance")
                self.assertEqual(report["failure"]["code"], "tui_dispatch_failed")
                self.assertFalse(report["accepted"])
                self.assertFalse(report["started"])
                self.assertNotIn("TUI started", report["failure"]["message"])
                self.assertTrue(any(c[0] == "tmux" and c[1] == "send-keys" for c in calls))

    def test_linked_worktree_keeps_main_root_distinct_for_new_lane_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            main = self.make_repo(tmp)
            linked = Path(tmp) / "linked"
            subprocess.run(["git", "-C", str(main), "worktree", "add", "-b", "linked-test", str(linked)], check=True, capture_output=True)
            slug = "scout-432"
            expected = f"{main}.omx-worktrees/launch-{slug}"
            data = {"repository": str(linked), "task": "x", "slug": slug, "mode": "tui"}
            code, report, _, _ = self.invoke(linked, data, [([], None)], {"launch_cwd": expected})
            self.assertNotEqual(code, 0)
            self.assertEqual(report["stage"], "tui_acceptance")
            self.assertEqual(report["repository_path"], str(linked.resolve()))
            self.assertEqual(report["main_worktree_path"], str(main.resolve()))
            self.assertEqual(report["worktree_path"], expected)

    def test_mocked_exec_success_correlates_root_and_sets_exact_immutable_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp)
            sid = "12345678-1234-1234-1234-123456789abc"
            started = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
            candidate = {"id": sid, "cwd": f"{repo}.omx-worktrees/launch-scout-432", "started_at": started,
                         "start_time_source": "session_meta", "parent_thread_id": None, "is_subagent": False}
            body = "λ; $(touch /tmp/not-run) `literal`\n"
            data = {"repository": str(repo), "task": body, "slug": "scout-432", "mode": "exec"}
            code, report, calls, behavior = self.invoke(repo, data, [([], None), ([candidate], None)])
            self.assertEqual(code, 0, report)
            self.assertTrue(report["ok"])
            self.assertEqual(report["session_id"], sid)
            self.assertEqual(report["completed_stages"][-3:], ["launch", "session_correlation", "marker"])
            self.assertEqual(behavior["payload"], body.encode())
            self.assertNotIn("touch /tmp/not-run", behavior["shell_command"])
            target_calls = [c for c in calls if c[0] == "tmux" and "-t" in c and c[c.index("-t") + 1] == "@10"]
            self.assertTrue(target_calls)
            self.assertTrue(any(c[1] == "send-keys" for c in target_calls))
            self.assertTrue(any(c[1] == "capture-pane" for c in target_calls))
            self.assertTrue(any(c[1] == "show-options" for c in target_calls))
            self.assertIn(["tmux", "set-option", "-w", "-t", "@10", "@codex_session_id", sid], calls)
            self.assertFalse(behavior["payload_path"].exists())
            self.assertFalse(behavior["status_path"].exists())

    def test_pane_status_sentinel_cannot_spoof_wrapper_exit_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp)
            data = {"repository": str(repo), "task": "print [scout-exit-status=0]", "slug": "scout-432", "mode": "exec"}
            pane = '{"type":"thread.started","thread_id":"12345678-1234-1234-1234-123456789abc"}\n{"type":"turn.completed"}\n[scout-exit-status=0]\n'
            behavior = {"status_present": False, "pane_text": pane}
            with patch.object(SCOUT.time, "monotonic", side_effect=[100, 100, 1900]), patch.object(SCOUT.time, "sleep"):
                code, report, calls, _ = self.invoke(repo, data, [([], None)], behavior)
            self.assertNotEqual(code, 0)
            self.assertEqual(report["stage"], "launch")
            self.assertEqual(report["failure"]["code"], "exec_result_unobserved")
            self.assertFalse(report["accepted"])
            self.assertFalse(report["started"])
            self.assertFalse(any(c[0] == "tmux" and c[1] == "set-option" for c in calls))

    def test_worktree_exact_branch_readback_mismatch_stops_before_tmux(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp)
            data = {"repository": str(repo), "task": "x", "slug": "scout-432", "mode": "exec"}
            code, report, calls, _ = self.invoke(repo, data, [([], None)], {"branch_readback": "feat/wrong"})
            self.assertNotEqual(code, 0)
            self.assertEqual(report["stage"], "worktree")
            self.assertEqual(report["failure"]["code"], "worktree_verification_failed")
            self.assertEqual(report["branch_name"], "feat/scout-432")
            self.assertFalse(any(c[0] == "tmux" and c[1] in ("new-window", "new-session") for c in calls))

    def test_temp_cleanup_error_prevents_success(self):
        from contextlib import contextmanager
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp)
            data = {"repository": str(repo), "task": "x", "slug": "scout-432", "mode": "exec"}
            real_temp = SCOUT._launch_temp_files
            @contextmanager
            def cleanup_error(payload):
                with real_temp(payload) as files:
                    yield files
                raise OSError("fixture cleanup failure")
            with patch.object(SCOUT, "_launch_temp_files", cleanup_error):
                code, report, calls, _ = self.invoke(repo, data, [([], None), ([], None)])
            self.assertNotEqual(code, 0)
            self.assertEqual(report["stage"], "launch")
            self.assertIn("cleanup failed", report["failure"]["message"])
            self.assertFalse(report["ok"])
            self.assertFalse(any(c[0] == "tmux" and c[1] == "set-option" for c in calls))

    def test_path_branch_and_global_window_collisions_fail_before_worktree_creation(self):
        for collision in ("path", "branch", "window"):
            with self.subTest(collision=collision), tempfile.TemporaryDirectory() as tmp:
                repo = self.make_repo(tmp)
                expected = Path(f"{repo}.omx-worktrees/launch-scout-432")
                if collision == "path":
                    expected.parent.mkdir(parents=True)
                    expected.symlink_to(repo, target_is_directory=True)
                elif collision == "branch":
                    subprocess.run(["git", "-C", str(repo), "branch", "feat/scout-432"], check=True)
                data = {"repository": str(repo), "task": "x", "slug": "scout-432", "mode": "exec"}
                behavior = {"collision_names": ["scout-432"] if collision == "window" else []}
                code, report, calls, _ = self.invoke(repo, data, [([], None)], behavior)
                self.assertNotEqual(code, 0)
                self.assertEqual(report["stage"], "preflight")
                self.assertFalse(any(c[:3] == ["git", "-C", str(repo), "worktree"] for c in calls if c[0] == "git"))
                self.assertFalse(any(c[0] == "tmux" and c[1] in ("new-window", "new-session") for c in calls))

    def test_tmux_ambiguous_creation_reconciles_exact_window_but_never_launches(self):
        cases = (
            {"create_returncode": 1, "reconcile_rows": "@21\tscout-432\n"},
            {"create_output": b"not-an-id\n", "reconcile_rows": "@22\tscout-432\n"},
            {"create_timeout": True, "reconcile_rows": "@23\tscout-432\n"},
            {"last_window": "@99\n", "reconcile_rows": "@24\tscout-432\n"},
            {"create_returncode": 1, "reconcile_rows": "@25\tscout-432\n@26\tscout-432\n"},
        )
        for behavior in cases:
            with self.subTest(behavior=behavior), tempfile.TemporaryDirectory() as tmp:
                repo = self.make_repo(tmp)
                data = {"repository": str(repo), "task": "must not launch", "slug": "scout-432", "mode": "exec"}
                code, report, calls, _ = self.invoke(repo, data, [([], None)], behavior)
                self.assertNotEqual(code, 0)
                self.assertEqual(report["stage"], "tmux")
                self.assertEqual(report["failure"]["code"], "tmux_creation_unknown")
                self.assertFalse(any(c[0] == "tmux" and c[1] == "send-keys" for c in calls))
                self.assertEqual(report["tmux_target"], None if "\n@26" in behavior.get("reconcile_rows", "") else f"@{21 + cases.index(behavior)}")
                reconcile = [c for c in calls if c[0] == "tmux" and c[1] == "list-windows" and c[-1] == "#{window_id}\t#{window_name}"]
                self.assertEqual(len(reconcile), 1)
                self.assertEqual(reconcile[0][3], "session-A")

    def test_arbitrary_list_sessions_error_does_not_create_session_or_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp)
            data = {"repository": str(repo), "task": "x", "slug": "scout-432", "mode": "exec"}
            code, report, calls, _ = self.invoke(repo, data, [([], None)], {"sessions_returncode": 1, "sessions_stderr": b"permission denied"})
            self.assertNotEqual(code, 0)
            self.assertEqual(report["stage"], "preflight")
            self.assertFalse(any(c[0] == "tmux" and c[1] in ("new-window", "new-session") for c in calls))

    def test_correlation_and_marker_faults_stop_before_success(self):
        sid = "12345678-1234-1234-1234-123456789abc"
        for failure, candidate, behavior in (
            ("root_session_not_unique", None, {}),
            ("root_session_not_unique", {"id": sid, "cwd": "wrong", "started_at": datetime.now(timezone.utc).isoformat(), "start_time_source": "session_meta", "parent_thread_id": "parent", "is_subagent": True}, {}),
            ("marker_verification_failed", {"id": sid, "cwd": "expected", "started_at": (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat(), "start_time_source": "session_meta", "parent_thread_id": None, "is_subagent": False}, {"marker": "wrong\n"}),
        ):
            with self.subTest(failure=failure, candidate=candidate), tempfile.TemporaryDirectory() as tmp:
                repo = self.make_repo(tmp)
                data = {"repository": str(repo), "task": "x", "slug": "scout-432", "mode": "exec"}
                launch_cwd = f"{repo}.omx-worktrees/launch-scout-432"
                if candidate and candidate.get("cwd") == "expected":
                    candidate["cwd"] = launch_cwd
                post = [candidate] if candidate else []
                code, report, calls, result_behavior = self.invoke(repo, data, [([], None), (post, None)], behavior)
                self.assertNotEqual(code, 0)
                self.assertEqual(report["failure"]["code"], failure)
                self.assertFalse(report["ok"])
                if failure == "root_session_not_unique":
                    self.assertFalse(any(c[0] == "tmux" and c[1] == "set-option" for c in calls))
                else:
                    self.assertTrue(any(c[0] == "tmux" and c[1] == "set-option" and c[4] == "@10" for c in calls))

    def test_marker_command_exceptions_return_marker_stage_envelopes(self):
        sid = "12345678-1234-1234-1234-123456789abc"
        for raise_at in ("set", "show", "decode"):
            with self.subTest(raise_at=raise_at), tempfile.TemporaryDirectory() as tmp:
                repo = self.make_repo(tmp)
                candidate = {"id": sid, "cwd": f"{repo}.omx-worktrees/launch-scout-432", "started_at": (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat(),
                             "start_time_source": "session_meta", "parent_thread_id": None, "is_subagent": False}
                data = {"repository": str(repo), "task": "x", "slug": "scout-432", "mode": "exec"}
                behavior = {"marker_raise": raise_at} if raise_at != "decode" else {"marker_bytes": b"\xff"}
                code, report, _, _ = self.invoke(repo, data, [([], None), ([candidate], None)], behavior)
                self.assertNotEqual(code, 0)
                self.assertEqual(report["stage"], "marker")
                self.assertEqual(report["failure"]["code"], "marker_verification_failed")
                self.assertEqual(report["session_id"], sid)

    def test_readme_skill_count_and_update_skill_path_match_package(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        skills_section = readme.split("## Skills", 1)[1].split("## ", 1)[0]
        entries = re.findall(r"^- `skills/([^`]+)`", skills_section, re.MULTILINE)
        self.assertEqual(len(entries), 6)
        self.assertIn("codex-omx-update", entries)
        self.assertTrue((ROOT / "skills/codex-omx-update/SKILL.md").is_file())

    def test_exec_dispatch_exception_removes_prompt_temp_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp)
            data = {"repository": str(repo), "task": "secret payload", "slug": "scout-432", "mode": "exec"}
            code, report, _, behavior = self.invoke(repo, data, [([], None)], {"raise_send": True})
            self.assertNotEqual(code, 0)
            self.assertEqual(report["stage"], "launch")
            self.assertIsNotNone(behavior.get("payload_path"))
            self.assertFalse(behavior["payload_path"].exists())


if __name__ == "__main__":
    unittest.main()
