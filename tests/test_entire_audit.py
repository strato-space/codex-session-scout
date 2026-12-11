import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-session-scout/scripts/codex-session-scout"
LOCAL = "11111111-1111-4111-8111-111111111111"
REMOTE = "22222222-2222-4222-8222-222222222222"
PARTIAL = "33333333-3333-4333-8333-333333333333"


class EntireAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.home = self.root / "codex"
        sessions = self.home / "sessions" / "2026" / "12" / "01"
        sessions.mkdir(parents=True)
        (sessions / f"rollout-{LOCAL}.jsonl").write_text(json.dumps({"type": "session_meta", "payload": {"id": LOCAL, "cwd": str(self.repo)}}) + "\n{}\n")
        (sessions / f"rollout-{PARTIAL}.jsonl").write_text(json.dumps({"type": "session_meta", "payload": {"id": PARTIAL, "cwd": str(self.repo)}}) + '\n{"type":"response","text":"BODY_SENTINEL"}\n{broken')
        missing_cwd = self.root / "deleted-repo"
        (sessions / "rollout-55555555-5555-4555-8555-555555555555.jsonl").write_text(json.dumps({"type": "session_meta", "payload": {"id": "55555555-5555-4555-8555-555555555555", "cwd": str(missing_cwd)}}) + "\n")
        other = self.root / "other"
        other.mkdir()
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        (sessions / "rollout-44444444-4444-4444-8444-444444444444.jsonl").write_text(json.dumps({"type": "session_meta", "payload": {"id": "44444444-4444-4444-8444-444444444444", "cwd": str(other)}}) + "\n")
        self.bin = self.root / "bin"
        self.bin.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_audit(self, entire_script=None):
        env = dict(os.environ)
        env["PATH"] = str(self.bin) + os.pathsep + "/usr/bin:/bin:/usr/sbin:/sbin"
        env["ENTIRE_CALL_LOG"] = str(self.root / "entire-calls.log")
        if entire_script:
            path = self.bin / "entire"
            path.write_text("#!/bin/sh\n" + entire_script)
            path.chmod(0o755)
        result = subprocess.run(
            [str(SCRIPT), "entire-audit", "--repo", str(self.repo), "--codex-home", str(self.home)],
            capture_output=True, text=True, env=env,
        )
        return result, json.loads(result.stdout)

    def test_inventory_match_gap_and_dry_run_categories(self):
        script = f'''echo "$PWD|$*" >> "$ENTIRE_CALL_LOG"
case "$*" in
  "--version") echo "Entire CLI 0.13.5" ;;
  "checkpoint list --help") echo "--json --no-pager" ;;
  "import codex --help") echo "--dry-run --session --path" ;;
  "checkpoint list --json --no-pager") echo '[{{"session_id":"{LOCAL}"}},{{"session_id":"{REMOTE}"}}]' ;;
  *"--session {LOCAL}") echo "Would import 1 turn(s) from 1 session(s) (1 already imported)." ;;
  *) exit 9 ;;
esac
'''
        result, report = self.run_audit(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        cats = report["categories"]
        self.assertEqual(cats["captured"], [LOCAL])
        self.assertEqual(cats["imported"], [LOCAL])
        self.assertEqual(cats["missing"], [REMOTE])
        self.assertEqual(report["sources"]["local_session_ids"], 2)
        self.assertEqual(report["sources"]["partial_or_unattributed_files"], 2)
        self.assertEqual(cats["unknown"], [PARTIAL, "55555555-5555-4555-8555-555555555555"])
        self.assertNotIn("BODY_SENTINEL", result.stdout)
        self.assertFalse(report["exhaustive"])
        calls = (self.root / "entire-calls.log").read_text().splitlines()
        roots = {line.split("|", 1)[0] for line in calls}
        self.assertEqual(len(roots), 1)
        self.assertEqual(Path(roots.pop()).resolve(), self.repo.resolve())
        dry_run = next(line for line in calls if "--dry-run" in line)
        self.assertIn("--path " + str(self.home / "sessions"), dry_run)
        self.assertIn("--dry-run", dry_run)

    def test_missing_entire_reports_unknown_without_ids_leaked_in_text(self):
        result, report = self.run_audit()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["categories"]["unknown"], [LOCAL, PARTIAL, "55555555-5555-4555-8555-555555555555"])
        self.assertIn("unknown", report["sources"]["entire_inventory"])

    def test_unrecognized_inventory_schema_is_not_treated_as_empty_inventory(self):
        script = '''case "$*" in
  "--version") echo "Entire CLI 0.13.5" ;;
  "checkpoint list --help") echo "--json --no-pager" ;;
  "import codex --help") echo "--dry-run --session --path" ;;
  "checkpoint list --json --no-pager") echo '[{"unexpected":"shape"}]' ;;
  *) exit 9 ;;
esac
'''
        _, report = self.run_audit(script)
        self.assertIn("unknown", report["sources"]["entire_inventory"])
        self.assertEqual(report["categories"]["unknown"], [LOCAL, PARTIAL, "55555555-5555-4555-8555-555555555555"])

    def test_malformed_inventory_containers_or_entries_do_not_produce_known_empty(self):
        malformed = ('{"items":"oops"}', '{"sessions":[{"unexpected":"shape"}]}')
        for inventory in malformed:
            with self.subTest(inventory=inventory):
                script = f'''case "$*" in
  "--version") echo "Entire CLI 0.13.5" ;;
  "checkpoint list --help") echo "--json --no-pager" ;;
  "import codex --help") echo "--dry-run --session --path" ;;
  "checkpoint list --json --no-pager") printf '%s\\n' {shlex.quote(inventory)} ;;
  *) exit 9 ;;
esac
'''
                _, report = self.run_audit(script)
                self.assertIn("unknown", report["sources"]["entire_inventory"])
                self.assertEqual(report["categories"]["unlinked"], [])
                self.assertEqual(report["categories"]["unknown"], [LOCAL, PARTIAL, "55555555-5555-4555-8555-555555555555"])

    def test_unsupported_version_reports_unknown(self):
        script = '''case "$*" in
  "--version") echo "Entire CLI 0.13.6" ;;
  *) exit 9 ;;
esac
'''
        _, report = self.run_audit(script)
        self.assertIn("unknown", report["sources"]["entire_inventory"])
        self.assertEqual(report["categories"]["unknown"], [LOCAL, PARTIAL, "55555555-5555-4555-8555-555555555555"])

    def test_empty_or_failed_preview_does_not_claim_availability(self):
        for preview_case in ("empty", "failed"):
            with self.subTest(preview_case=preview_case):
                preview_response = "exit 1" if preview_case == "failed" else "exit 0"
                script = f'''case "$*" in
  "--version") echo "Entire CLI 0.13.5" ;;
  "checkpoint list --help") echo "--json --no-pager" ;;
  "import codex --help") echo "--dry-run --session --path" ;;
  "checkpoint list --json --no-pager") echo '[{{"session_id":"{LOCAL}"}}]' ;;
  *"--dry-run"*) {preview_response} ;;
  *) exit 9 ;;
esac
'''
                _, report = self.run_audit(script)
                self.assertIn("unknown", report["sources"]["import_preview"])
                self.assertEqual(report["sources"]["import_preview_summaries_recognized"], 0)
                self.assertEqual(report["categories"]["unknown"], [LOCAL, PARTIAL, "55555555-5555-4555-8555-555555555555"])


if __name__ == "__main__":
    unittest.main()
