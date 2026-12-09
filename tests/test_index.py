import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-session-scout/scripts/codex-session-scout"
LOADER = importlib.machinery.SourceFileLoader("scout_index_module", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
SCOUT = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(SCOUT)


class LocalIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sessions = self.root / "sessions"
        self.archive = self.root / "archive"
        self.sessions.mkdir()
        self.archive.mkdir()
        self.home = self.root / "codex-home"
        self.home.mkdir()
        self.db = self.home / "index.sqlite"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.repo / "notes.md").write_text("unique code needle path", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "notes.md"], check=True)
        self.session = self.sessions / "session.jsonl"
        self.write_session("unique session needle phrase")
        self.patches = [
            patch.object(SCOUT, "DEFAULT_SESSIONS_DIR", str(self.sessions)),
            patch.object(SCOUT, "DEFAULT_ARCHIVED_DIR", str(self.archive)),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def write_session(self, message):
        records = [
            {"type": "session_meta", "payload": {"id": "sanitized-session-1", "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": message}},
        ]
        self.session.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    def invoke(self, *args):
        parsed = SCOUT.build_parser().parse_args([*args, "--index-file", str(self.db)])
        return parsed.func(parsed)

    def test_explicit_incremental_update_filters_and_clear(self):
        # Search and legacy scan do not create an index.
        self.assertEqual(self.invoke("search", "unique"), 2)
        self.assertFalse(self.db.exists())
        self.assertEqual(self.invoke("index", "update", "--source", "all", "--repo", str(self.repo)), 0)
        self.assertTrue(self.db.exists())
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.invoke("search", "unique", "--mode", "keywords"), 0)
        output = []
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "unique", "--source", "sessions")
            output = json.loads(stream.getvalue())
        self.assertTrue(any(x["session_id"] == "sanitized-session-1" for x in output))
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "needle", "--source", "code", "--repo", self.repo.name)
            code = json.loads(stream.getvalue())
        self.assertEqual(len(code), 1)
        self.assertEqual(Path(code[0]["path"]), (self.repo / "notes.md").resolve())
        # Changed content is visible after explicit update, deleted code disappears.
        self.write_session("changed session marker")
        (self.repo / "notes.md").unlink()
        self.assertEqual(self.invoke("index", "update", "--source", "all", "--repo", str(self.repo)), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "changed", "--source", "sessions")
            self.assertEqual(len(json.loads(stream.getvalue())), 1)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "needle", "--source", "code")
            self.assertEqual(json.loads(stream.getvalue()), [])
        self.assertEqual(self.invoke("index", "rebuild", "--source", "sessions"), 0)
        self.assertEqual(self.invoke("index", "clear"), 0)
        self.assertFalse(self.db.exists())

    def test_profiles_are_isolated_and_source_files_remain_readonly(self):
        before = self.session.read_bytes()
        self.assertEqual(self.invoke("index", "update", "--profile", "one", "--source", "sessions"), 0)
        self.assertEqual(self.invoke("search", "needle", "--profile", "default"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "needle", "--profile", "one")
            self.assertTrue(json.loads(stream.getvalue()))
        self.assertEqual(self.session.read_bytes(), before)

    def test_missing_fts5_is_reported_without_breaking_scan_search(self):
        class NoFts:
            def execute(self, query):
                if "fts5" in query:
                    raise SCOUT.sqlite3.OperationalError("no such module: fts5")
            def close(self):
                pass
        with patch.object(SCOUT.sqlite3, "connect", return_value=NoFts()):
            with self.assertRaisesRegex(RuntimeError, "FTS5 is unavailable"):
                SCOUT._open_index(self.db)


if __name__ == "__main__":
    unittest.main()
