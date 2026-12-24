import subprocess
import sys
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-session-scout/scripts/codex-session-scout"


class CliArgumentErrorTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            text=True,
            capture_output=True,
            check=False,
        )

    def test_invalid_columns_list_bad_values_and_corrected_invocation(self):
        result = self.run_cli(
            "list", "--columns", "id,title,status,source,last_activity", "--query", "worker"
        )

        self.assertEqual(result.returncode, 2)
        self.assertIn("Invalid column(s): source, last_activity", result.stderr)
        self.assertIn("Valid columns: live, age, status, agent_type, id, cwd, repo, path, title", result.stderr)
        self.assertIn(
            "codex-session-scout list --columns id,title,status --query worker", result.stderr
        )

    def test_top_level_and_list_help_document_common_column_values_and_examples(self):
        top_level = self.run_cli("--help")
        list_help = self.run_cli("list", "--help")

        self.assertEqual(top_level.returncode, 0, top_level.stderr)
        self.assertEqual(list_help.returncode, 0, list_help.stderr)
        for help_text in (top_level.stdout, list_help.stdout):
            self.assertIn("--view ops", help_text)
            self.assertIn("--columns id,title", help_text)
            self.assertIn("live, age, status, agent_type, id, cwd, repo, path, title", help_text)


if __name__ == "__main__":
    unittest.main()
