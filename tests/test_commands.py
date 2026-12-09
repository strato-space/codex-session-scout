import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-session-scout/scripts/codex-session-scout"
SID = "abcdef01-1234-5678-90ab-abcdef012345"


class CommandsTests(unittest.TestCase):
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
            write(recent, SID, now, "nvm install 24.22.1 --token=secret", "failed", "token=secret failed")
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
            self.assertNotIn("secret", result.stdout)
            self.assertIn("call_id", event["source"])
            self.assertEqual(event["result_source"]["line"], 3)
            self.assertIn("partial V2", event["coverage_warning"])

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


if __name__ == "__main__":
    unittest.main()
