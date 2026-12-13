import json
import argparse
import contextlib
import io
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-session-scout/scripts/codex-session-scout"
SID = "abcdef01-1234-5678-90ab-abcdef012345"


def extract_id_from_path_for_test(name):
    return name.removeprefix("rollout-").removesuffix(".jsonl")


class CommandsTests(unittest.TestCase):
    def test_default_profile_contains_finds_motivating_command_with_redacted_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "default-codex-home"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            sid = "abcdef14-1234-5678-90ab-abcdef012345"
            timestamp = datetime.now(timezone.utc).isoformat()
            events = [
                {"type": "session_meta", "payload": {"id": sid, "cwd": "/tmp/default-profile-work", "timestamp": timestamp}},
                {"type": "response_item", "timestamp": timestamp, "payload": {"type": "function_call", "name": "exec_command", "call_id": "default-call", "arguments": json.dumps({"cmd": "nvm install 24.22.1 --token=defaultSecret"})}},
                {"type": "response_item", "timestamp": timestamp, "payload": {"type": "CommandExecution", "id": "default-call", "status": "completed", "exit_code": 0, "aggregated_output": '{"token":"resultSecret","message":"hello"}'}},
            ]
            path = directory / f"rollout-{sid}.jsonl"
            path.write_text("\n".join(json.dumps(event) for event in events) + "\n")
            env = {**os.environ, "CODEX_HOME": str(home)}
            result = subprocess.run([sys.executable, str(SCRIPT), "commands", "--contains", "nvm install 24.22.1", "--format", "json"],
                                    env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(len(report["events"]), 1, result.stdout)
            event = report["events"][0]
            for key in ("session_id", "profile", "timestamp", "cwd", "tool", "command", "outcome", "source", "result_source", "result"):
                self.assertTrue(event.get(key), key)
            self.assertEqual(event["session_id"], sid)
            self.assertEqual(event["profile"], str(home))
            self.assertEqual(event["cwd"], "/tmp/default-profile-work")
            self.assertEqual(event["outcome"], "success")
            self.assertIn("--token=[REDACTED]", event["command"])
            self.assertIn("hello", event["result"])
            self.assertNotIn("defaultSecret", result.stdout)
            self.assertNotIn("resultSecret", result.stdout)

    def test_contains_finds_quote_escaped_command_in_jsonl_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "default-codex-home"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            sid = "abcdef15-1234-5678-90ab-abcdef012345"
            timestamp = datetime.now(timezone.utc).isoformat()
            events = [
                {"type": "session_meta", "payload": {"id": sid, "cwd": "/tmp/work", "timestamp": timestamp}},
                {"type": "response_item", "timestamp": timestamp, "payload": {"type": "function_call", "name": "exec_command", "call_id": "quoted", "arguments": json.dumps({"cmd": 'echo "hello"'})}},
            ]
            (directory / f"rollout-{sid}.jsonl").write_text("\n".join(json.dumps(event) for event in events) + "\n")
            env = {**os.environ, "CODEX_HOME": str(home)}
            result = subprocess.run([sys.executable, str(SCRIPT), "commands", "--contains", 'echo "hello"', "--format", "json"],
                                    env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = json.loads(result.stdout)["events"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["command"], 'echo "hello"')

    def test_contains_falls_back_to_exact_scan_when_ripgrep_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "default-codex-home"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            sid = "abcdef16-1234-5678-90ab-abcdef012345"
            timestamp = datetime.now(timezone.utc).isoformat()
            events = [
                {"type": "session_meta", "payload": {"id": sid, "cwd": "/tmp/work", "timestamp": timestamp}},
                {"type": "response_item", "timestamp": timestamp, "payload": {"type": "function_call", "name": "exec_command", "call_id": "fallback", "arguments": json.dumps({"cmd": "nvm install 24.22.1"})}},
            ]
            (directory / f"rollout-{sid}.jsonl").write_text("\n".join(json.dumps(event) for event in events) + "\n")
            module = runpy.run_path(str(SCRIPT))
            module["run_commands"].__globals__["_literal_command_candidates"] = lambda paths, query: None
            args = argparse.Namespace(codex_home=[str(home)], source="all", all_history=False, lookback=21 * 86400,
                                     contains="nvm install 24.22.1", install_only=False, limit=1, format="json")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                exit_code = module["run_commands"](args)
            report = json.loads(output.getvalue())
            self.assertEqual(exit_code, 1)
            self.assertEqual(report["events"][0]["command"], "nvm install 24.22.1")
            self.assertTrue(any(warning["kind"] == "query_prefilter_unavailable" for warning in report["warnings"]))

    def test_basic_auth_and_url_userinfo_are_redacted_in_command_and_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            sid = "abcdef17-1234-5678-90ab-abcdef012345"
            timestamp = datetime.now(timezone.utc).isoformat()
            command = "curl -u alice:hunter2 --user=bob:otherSecret https://example.test/users/alice/repo"
            result_text = "git clone https://alice:ghp_abc@example.test/repo; visited https://example.test/users/alice/repo"
            events = [
                {"type": "session_meta", "payload": {"id": sid, "cwd": "/tmp/work", "timestamp": timestamp}},
                {"type": "response_item", "timestamp": timestamp, "payload": {"type": "function_call", "name": "exec_command", "call_id": "auth", "arguments": json.dumps({"cmd": command})}},
                {"type": "response_item", "timestamp": timestamp, "payload": {"type": "CommandExecution", "id": "auth", "status": "completed", "exit_code": 0, "aggregated_output": result_text}},
            ]
            (directory / f"rollout-{sid}.jsonl").write_text("\n".join(json.dumps(event) for event in events) + "\n")
            env = {**os.environ, "CODEX_HOME": str(home)}
            proc = subprocess.run([sys.executable, str(SCRIPT), "commands", "--contains", "curl -u", "--format", "json"],
                                  env=env, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(len(report["events"]), 1, proc.stdout)
            row = report["events"][0]
            for secret in ("hunter2", "otherSecret", "ghp_abc"):
                self.assertNotIn(secret, proc.stdout)
            self.assertIn("-u [REDACTED]", row["command"])
            self.assertIn("--user=[REDACTED]", row["command"])
            self.assertIn("https://[REDACTED]@example.test/repo", row["result"])
            self.assertIn("https://example.test/users/alice/repo", row["command"])
            self.assertIn("https://example.test/users/alice/repo", row["result"])

    def test_nested_structured_command_output_redacts_string_leaves(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            sid = "abcdef18-1234-5678-90ab-abcdef012345"
            timestamp = datetime.now(timezone.utc).isoformat()
            output = {
                "metadata": {
                    "header": "Authorization: Bearer nestedHeaderSecret",
                    "message": "uploaded with ghp_abcdefghijklmnopqrstuvwxyz0123456789",
                },
                "events": [{"note": "nested leaf remains visible"}],
            }
            events = [
                {"type": "session_meta", "payload": {"id": sid, "cwd": "/tmp/work", "timestamp": timestamp}},
                {"type": "response_item", "timestamp": timestamp, "payload": {"type": "function_call", "name": "exec_command", "call_id": "nested-auth", "arguments": json.dumps({"cmd": "npm ci"})}},
                {"type": "response_item", "timestamp": timestamp, "payload": {"type": "CommandExecution", "id": "nested-auth", "status": "completed", "exit_code": 0, "aggregated_output": json.dumps(output)}},
            ]
            (directory / f"rollout-{sid}.jsonl").write_text("\n".join(json.dumps(event) for event in events) + "\n")
            env = {**os.environ, "CODEX_HOME": str(home)}
            proc = subprocess.run([sys.executable, str(SCRIPT), "commands", "--contains", "npm ci", "--format", "json"],
                                  env=env, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            row = json.loads(proc.stdout)["events"][0]
            self.assertNotIn("nestedHeaderSecret", proc.stdout)
            self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz0123456789", proc.stdout)
            self.assertIn("[REDACTED]", row["result"])
            self.assertIn("nested leaf remains visible", row["result"])

    def test_nested_structured_values_redact_all_github_token_prefixes(self):
        redact = runpy.run_path(str(SCRIPT))["redact_command_evidence"]
        prefixes = ("ghp_", "github_pat_", "gho_", "ghu_", "ghs_", "ghr_")
        tokens = [prefix + "payload_with_underscores_and-hyphens_123" for prefix in prefixes]
        tokens.append("ghs_APPID_JWT.header_segment.payload_segment.signature_segment")
        for token in tokens:
            with self.subTest(token_prefix=token.split("_", 1)[0]):
                value = {"metadata": [{"note": f"nested token {token} remains private"}]}
                redacted = redact(value)
                self.assertNotIn(token, redacted)
                self.assertNotIn("header_segment", redacted)
                self.assertNotIn("payload_segment", redacted)
                self.assertNotIn("signature_segment", redacted)
                self.assertIn("[REDACTED]", redacted)

    def test_explicit_lookback_and_all_history_are_wired_through_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex"
            old = datetime.now(timezone.utc) - timedelta(days=45)
            directory = home / "sessions" / old.strftime("%Y") / old.strftime("%m") / old.strftime("%d")
            directory.mkdir(parents=True)
            sid = "abcdef19-1234-5678-90ab-abcdef012345"
            events = [
                {"type": "session_meta", "payload": {"id": sid, "cwd": "/tmp/work", "timestamp": old.isoformat()}},
                {"type": "response_item", "timestamp": old.isoformat(), "payload": {"type": "function_call", "name": "exec_command", "call_id": "old-command", "arguments": json.dumps({"cmd": "npm ci"})}},
            ]
            path = directory / f"rollout-{sid}.jsonl"
            path.write_text("\n".join(json.dumps(event) for event in events) + "\n")
            os.utime(path, (old.timestamp(), old.timestamp()))
            env = {**os.environ, "CODEX_HOME": str(home)}

            default = subprocess.run([sys.executable, str(SCRIPT), "commands", "--format", "json"],
                                     env=env, text=True, capture_output=True)
            self.assertEqual(default.returncode, 0, default.stderr)
            self.assertEqual(json.loads(default.stdout)["events"], [])

            widened = subprocess.run([sys.executable, str(SCRIPT), "commands", "--lookback", "90d", "--format", "json"],
                                     env=env, text=True, capture_output=True)
            self.assertEqual(widened.returncode, 0, widened.stderr)
            self.assertEqual([row["session_id"] for row in json.loads(widened.stdout)["events"]], [sid])

            all_history = subprocess.run([sys.executable, str(SCRIPT), "commands", "--all-history", "--format", "json"],
                                         env=env, text=True, capture_output=True)
            self.assertEqual(all_history.returncode, 0, all_history.stderr)
            self.assertEqual([row["session_id"] for row in json.loads(all_history.stdout)["events"]], [sid])

    def test_command_search_coexists_with_index_cli_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            sid = "abcdef20-1234-5678-90ab-abcdef012345"
            timestamp = datetime.now(timezone.utc).isoformat()
            events = [
                {"type": "session_meta", "payload": {"id": sid, "cwd": str(home), "timestamp": timestamp}},
                {"type": "response_item", "timestamp": timestamp, "payload": {"type": "function_call", "name": "exec_command", "call_id": "shared-cli", "arguments": json.dumps({"cmd": "npm ci"})}},
            ]
            (directory / f"rollout-{sid}.jsonl").write_text("\n".join(json.dumps(event) for event in events) + "\n")
            env = {**os.environ, "CODEX_HOME": str(home)}

            command = subprocess.run([sys.executable, str(SCRIPT), "commands", "--contains", "npm ci", "--format", "json"],
                                     env=env, text=True, capture_output=True)
            self.assertEqual(command.returncode, 0, command.stderr)
            self.assertEqual([row["session_id"] for row in json.loads(command.stdout)["events"]], [sid])

            indexed = subprocess.run([sys.executable, str(SCRIPT), "index", "update", "--source", "sessions"],
                                     env=env, text=True, capture_output=True)
            self.assertEqual(indexed.returncode, 0, indexed.stderr)

            search = subprocess.run([sys.executable, str(SCRIPT), "search", "npm ci", "--source", "sessions", "--mode", "exact"],
                                    env=env, text=True, capture_output=True)
            self.assertEqual(search.returncode, 0, search.stderr)
            self.assertIn(sid, search.stdout)

            command_after_index = subprocess.run([sys.executable, str(SCRIPT), "commands", "--contains", "npm ci", "--format", "json"],
                                                 env=env, text=True, capture_output=True)
            self.assertEqual(command_after_index.returncode, 0, command_after_index.stderr)
            self.assertEqual([row["session_id"] for row in json.loads(command_after_index.stdout)["events"]], [sid])

    def test_recent_events_profiles_redaction_results_and_old_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            homes = [Path(tmp) / "one", Path(tmp) / "two"]
            now = datetime.now(timezone.utc).isoformat()
            recent = homes[0] / "sessions" / "2026" / "12" / "09"
            old = homes[0] / "sessions" / "2026" / "10" / "01"
            other = homes[1] / "sessions" / "2026" / "12" / "09"
            for directory in (recent, old, other):
                directory.mkdir(parents=True)
            def write(directory, sid, timestamp, command, status=None, output=None):
                path = directory / f"rollout-{sid}.jsonl"
                events = [
                    {"type": "session_meta", "payload": {"id": sid, "cwd": "/tmp/work", "timestamp": timestamp}},
                    {"type": "response_item", "timestamp": timestamp, "payload": {"type": "function_call", "name": "exec_command", "call_id": "c1", "arguments": json.dumps({"cmd": command})}},
                ]
                if status is not None:
                    events.append({"type": "response_item", "timestamp": timestamp, "payload": {"type": "CommandExecution", "id": "c1", "status": status, "exit_code": 1 if status == "failed" else 0, "aggregated_output": output}})
                path.write_text("\n".join(json.dumps(event) for event in events) + "\n")
                return path
            write(recent, SID, now,
                  "nvm install 24.22.1 OPENAI_API_KEY=sk-OPENAISECRET AWS_SECRET_ACCESS_KEY=awsSECRET --token=argSECRET --note=safe",
                  "failed",
                  '{"token":"jsonSECRET","normal":"hello","Authorization":"Bearer jsonBearerSECRET"} Authorization: Bearer headerSECRET')
            old_path = write(old, "abcdef02-1234-5678-90ab-abcdef012345", "2026-10-01T00:00:00+00:00", "npm ci", "completed")
            os.utime(old_path, (1, 1))
            write(other, "abcdef03-1234-5678-90ab-abcdef012345", now, "npm ci")
            env = {**os.environ, "CODEX_HOME": str(homes[0])}
            result = subprocess.run([sys.executable, str(SCRIPT), "commands", "--codex-home", str(homes[0]), "--codex-home", str(homes[1]), "--format", "json"], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = json.loads(result.stdout)["events"]
            self.assertEqual({row["session_id"] for row in rows}, {SID, "abcdef03-1234-5678-90ab-abcdef012345"}, result.stdout)
            event = next(row for row in rows if row["session_id"] == SID)
            self.assertEqual(event["outcome"], "failure")
            self.assertTrue(event["install_heuristic"])
            self.assertIn("/tmp/work", event["cwd"])
            self.assertIn("[REDACTED]", event["command"])
            self.assertIn("--note=safe", event["command"])
            self.assertIn("hello", event["result"])
            for secret in ("OPENAISECRET", "awsSECRET", "argSECRET", "jsonSECRET", "jsonBearerSECRET", "headerSECRET"):
                self.assertNotIn(secret, result.stdout)
            self.assertIn("call_id", event["source"])
            self.assertEqual(event["result_source"]["line"], 3)
            self.assertIn("partial V2", event["coverage_warning"])

            filtered = subprocess.run([sys.executable, str(SCRIPT), "commands", "--contains", "NVM INSTALL 24.22.1",
                                       "--codex-home", str(homes[0]), "--codex-home", str(homes[1]), "--format", "json"],
                                      env=env, text=True, capture_output=True)
            filtered_report = json.loads(filtered.stdout)
            self.assertEqual(filtered.returncode, 0, filtered.stderr)
            self.assertEqual([row["session_id"] for row in filtered_report["events"]], [SID])
            installs = subprocess.run([sys.executable, str(SCRIPT), "commands", "--install-only", "--limit", "1",
                                       "--codex-home", str(homes[0]), "--codex-home", str(homes[1]), "--format", "json"],
                                      env=env, text=True, capture_output=True)
            install_rows = json.loads(installs.stdout)["events"]
            self.assertEqual(installs.returncode, 0, installs.stderr)
            self.assertEqual(len(install_rows), 1)
            self.assertTrue(install_rows[0]["install_heuristic"])

    def test_recent_zero_byte_index_fallback_candidate_is_not_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex"
            path = home / "sessions" / "2026" / "12" / "09" / "rollout-abcdef04-1234-5678-90ab-abcdef012345.jsonl"
            path.parent.mkdir(parents=True)
            path.touch()
            (home / "session_index.jsonl").write_text(json.dumps({"id": "abcdef04-1234-5678-90ab-abcdef012345", "updated_at": datetime.now(timezone.utc).isoformat()}) + "\n")
            env = {**os.environ, "CODEX_HOME": str(home)}
            result = subprocess.run([sys.executable, str(SCRIPT), "commands", "--format", "json"], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["events"], [])
            self.assertEqual(report["candidate_sessions"], 1)

    def test_scan_error_is_explicit_partial_result_not_zero_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            (directory / "rollout-abcdef05-1234-5678-90ab-abcdef012345.jsonl.gz").write_bytes(b"not a gzip stream")
            env = {**os.environ, "CODEX_HOME": str(home)}
            result = subprocess.run([sys.executable, str(SCRIPT), "commands", "--format", "json"], env=env, text=True, capture_output=True)
            report = json.loads(result.stdout)
            self.assertEqual(result.returncode, 1)
            self.assertTrue(report["partial"])
            self.assertEqual(report["events"], [])
            self.assertTrue(any(warning["kind"] == "read_error" for warning in report["warnings"]))

    def test_malformed_profile_index_is_explicit_partial_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            (directory / "rollout-abcdef12-1234-5678-90ab-abcdef012345.jsonl").write_text("")
            (home / "session_index.jsonl").write_text("{malformed index\n")
            env = {**os.environ, "CODEX_HOME": str(home)}
            result = subprocess.run([sys.executable, str(SCRIPT), "commands", "--format", "json"], env=env, text=True, capture_output=True)
            report = json.loads(result.stdout)
            self.assertEqual(result.returncode, 1)
            self.assertTrue(report["partial"])
            self.assertTrue(any(warning["kind"] == "malformed_index" for warning in report["warnings"]))

    def test_explicit_profiles_keep_same_id_index_metadata_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            homes = [Path(tmp) / "one", Path(tmp) / "two"]
            sid = "abcdef06-1234-5678-90ab-abcdef012345"
            now = datetime.now(timezone.utc).isoformat()
            for home, title in zip(homes, ("Profile One", "Profile Two")):
                directory = home / "sessions" / "2026" / "12" / "09"
                directory.mkdir(parents=True)
                events = [
                    {"type": "session_meta", "payload": {"id": sid, "cwd": "/tmp/work", "timestamp": now, "agent_role": "main-agent", "agent_path": "/root"}},
                    {"type": "response_item", "timestamp": now, "payload": {"type": "function_call", "name": "exec_command", "call_id": "same", "arguments": json.dumps({"cmd": "npm ci"})}},
                ]
                (directory / f"rollout-{sid}.jsonl").write_text("\n".join(json.dumps(event) for event in events) + "\n")
                (home / "session_index.jsonl").write_text(json.dumps({"id": sid, "thread_name": title, "updated_at": now}) + "\n")
            env = {**os.environ, "CODEX_HOME": str(homes[0])}
            args = [sys.executable, str(SCRIPT), "commands", "--format", "json"]
            for home in homes:
                args.extend(("--codex-home", str(home)))
            result = subprocess.run(args, env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = json.loads(result.stdout)["events"]
            self.assertEqual({row["title"] for row in rows}, {"Profile One", "Profile Two"})
            self.assertEqual({row["profile"] for row in rows}, {str(home) for home in homes})

    def test_zero_byte_index_fallback_is_profile_local_for_same_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            homes = [Path(tmp) / "one", Path(tmp) / "two"]
            sid = "abcdef07-1234-5678-90ab-abcdef012345"
            now = datetime.now(timezone.utc)
            for home, updated in zip(homes, (now.isoformat(), "2026-01-01T00:00:00+00:00")):
                directory = home / "sessions" / "2026" / "12" / "09"
                directory.mkdir(parents=True)
                (directory / f"rollout-{sid}.jsonl").touch()
                (home / "session_index.jsonl").write_text(json.dumps({"id": sid, "thread_name": str(home.name), "updated_at": updated}) + "\n")
            args = [sys.executable, str(SCRIPT), "commands", "--format", "json"]
            for home in homes:
                args.extend(("--codex-home", str(home)))
            result = subprocess.run(args, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["candidate_sessions"], 1)

    def test_child_session_events_are_omitted_without_validated_ownership_projection(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            now = datetime.now(timezone.utc).isoformat()
            parent_id = "abcdef08-1234-5678-90ab-abcdef012345"
            child_id = "abcdef09-1234-5678-90ab-abcdef012345"
            parent = {"type": "session_meta", "payload": {"id": parent_id, "cwd": "/tmp/work", "timestamp": now}}
            child = {"type": "session_meta", "payload": {"id": child_id, "cwd": "/tmp/work", "timestamp": now,
                                                               "source": {"subagent": {"thread_spawn": {"parent_thread_id": parent_id, "agent_role": "explore"}}}}}
            command = {"type": "response_item", "timestamp": now, "payload": {"type": "function_call", "name": "exec_command", "call_id": "child-call", "arguments": json.dumps({"cmd": "nvm install 24.22.1"})}}
            (directory / f"rollout-{parent_id}.jsonl").write_text(json.dumps(parent) + "\n")
            (directory / f"rollout-{child_id}.jsonl").write_text(json.dumps(child) + "\n" + json.dumps(command) + "\n")
            env = {**os.environ, "CODEX_HOME": str(home)}
            result = subprocess.run([sys.executable, str(SCRIPT), "commands", "--format", "json"], env=env, text=True, capture_output=True)
            report = json.loads(result.stdout)
            self.assertEqual(result.returncode, 1)
            self.assertTrue(report["partial"])
            self.assertEqual(report["events"], [])
            self.assertTrue(any(warning["kind"] == "child_session_skipped" for warning in report["warnings"]))

    def test_literal_prefilter_receives_only_recent_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            now = datetime.now(timezone.utc).isoformat()
            sid_recent = "abcdef10-1234-5678-90ab-abcdef012345"
            sid_old = "abcdef11-1234-5678-90ab-abcdef012345"
            event = {"type": "response_item", "timestamp": now, "payload": {"type": "function_call", "name": "exec_command", "call_id": "c", "arguments": json.dumps({"cmd": "nvm install 24.22.1"})}}
            recent = directory / f"rollout-{sid_recent}.jsonl"
            old = directory / f"rollout-{sid_old}.jsonl"
            for path, sid, timestamp in ((recent, sid_recent, now), (old, sid_old, "2026-01-01T00:00:00+00:00")):
                path.write_text(json.dumps({"type": "session_meta", "payload": {"id": sid, "cwd": "/tmp/work", "timestamp": timestamp}}) + "\n" + json.dumps(event) + "\n")
            os.utime(old, (1, 1))
            module = runpy.run_path(str(SCRIPT))
            seen = []
            def spy(paths, query):
                seen.extend(path.resolve() for path in paths)
                return {path.resolve() for path in paths}
            module["run_commands"].__globals__["_literal_command_candidates"] = spy
            args = argparse.Namespace(codex_home=[str(home)], source="all", all_history=False, lookback=21 * 86400,
                                     contains="nvm install 24.22.1", install_only=False, limit=1, format="json")
            with contextlib.redirect_stdout(io.StringIO()):
                module["run_commands"](args)
            self.assertEqual(seen, [recent.resolve()])

    def test_duplicate_cross_turn_call_ids_keep_commands_unpaired(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            sid = "abcdef13-1234-5678-90ab-abcdef012345"
            now = datetime.now(timezone.utc).isoformat()
            events = [
                {"type": "session_meta", "payload": {"id": sid, "cwd": "/tmp/work", "timestamp": now}},
                {"type": "response_item", "timestamp": now, "payload": {"type": "function_call", "name": "exec_command", "call_id": "reused", "turn_id": "turn-a", "arguments": json.dumps({"cmd": "npm ci"})}},
                {"type": "response_item", "timestamp": now, "payload": {"type": "function_call", "name": "exec_command", "call_id": "reused", "turn_id": "turn-b", "arguments": json.dumps({"cmd": "nvm install 24.22.1"})}},
                {"type": "response_item", "timestamp": now, "payload": {"type": "CommandExecution", "id": "reused", "turn_id": "turn-b", "status": "completed", "exit_code": 0, "aggregated_output": "success"}},
            ]
            (directory / f"rollout-{sid}.jsonl").write_text("\n".join(json.dumps(event) for event in events) + "\n")
            env = {**os.environ, "CODEX_HOME": str(home)}
            result = subprocess.run([sys.executable, str(SCRIPT), "commands", "--format", "json"], env=env, text=True, capture_output=True)
            report = json.loads(result.stdout)
            self.assertEqual(result.returncode, 1)
            self.assertEqual({row["command"] for row in report["events"]}, {"npm ci", "nvm install 24.22.1"})
            self.assertTrue(all(row["outcome"] == "unknown" and row["result"] is None for row in report["events"]))
            self.assertTrue(all(row["result_source"] is None for row in report["events"]))
            self.assertTrue(any(warning["kind"] == "conflicting_call_id" for warning in report["warnings"]))

    def test_all_history_contains_limit_stops_before_prefiltering_older_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex"
            directory = home / "sessions" / "2026" / "12" / "09"
            directory.mkdir(parents=True)
            now = datetime.now(timezone.utc).isoformat()
            paths = []
            for index in range(17):
                sid = f"abcdef{index:02d}-1234-5678-90ab-abcdef012345"
                path = directory / f"rollout-{sid}.jsonl"
                events = [
                    {"type": "session_meta", "payload": {"id": sid, "cwd": "/tmp/work", "timestamp": now}},
                    {"type": "response_item", "timestamp": now, "payload": {"type": "function_call", "name": "exec_command", "call_id": f"c{index}", "arguments": json.dumps({"cmd": "nvm install 24.22.1"})}},
                ]
                path.write_text("\n".join(json.dumps(event) for event in events) + "\n")
                os.utime(path, (200 - index, 200 - index))
                paths.append(path)
            newest_batch, older_file = paths[:16], paths[16]
            module = runpy.run_path(str(SCRIPT))
            seen = []
            def spy(candidate_paths, query):
                seen.extend(path.resolve() for path in candidate_paths)
                return {path.resolve() for path in candidate_paths}
            module["run_commands"].__globals__["_literal_command_candidates"] = spy
            args = argparse.Namespace(codex_home=[str(home)], source="all", all_history=True, lookback=21 * 86400,
                                     contains="nvm install 24.22.1", install_only=False, limit=1, format="json")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                module["run_commands"](args)
            report = json.loads(output.getvalue())
            self.assertEqual(len(report["events"]), 1)
            self.assertEqual(report["events"][0]["session_id"], extract_id_from_path_for_test(newest_batch[0].name))
            self.assertEqual(seen, [path.resolve() for path in newest_batch])
            self.assertNotIn(older_file.resolve(), seen)


if __name__ == "__main__":
    unittest.main()
