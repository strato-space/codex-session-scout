import gzip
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
        for suffix in ("-wal", "-shm", "-journal"):
            Path(str(self.db) + suffix).write_text("sanitized sidecar", encoding="utf-8")
        self.assertEqual(self.invoke("index", "clear"), 0)
        self.assertFalse(self.db.exists())
        self.assertFalse(any(Path(str(self.db) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")))

    def test_update_removes_deleted_session_from_index(self):
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "unique session needle phrase", "--source", "sessions")
            self.assertEqual(len(json.loads(stream.getvalue())), 1)

        self.session.unlink()
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "unique session needle phrase", "--source", "sessions")
            self.assertEqual(json.loads(stream.getvalue()), [])

    def test_update_indexes_gzipped_session(self):
        compressed_path = self.sessions / "rollout-compressed-session.jsonl.gz"
        records = [
            {"type": "session_meta", "payload": {"id": "compressed-session-1", "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "compressed session search marker"}},
        ]
        with gzip.open(compressed_path, "wt", encoding="utf-8") as stream:
            stream.write("".join(json.dumps(record) + "\n" for record in records))

        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "compressed session search marker", "--source", "sessions")
            results = json.loads(stream.getvalue())
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["session_id"], "compressed-session-1")

    def test_malformed_compressed_session_update_preserves_existing_index(self):
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        malformed = self.sessions / "rollout-malformed-session.jsonl.gz"
        malformed.write_bytes(b"not a gzip stream")

        with patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 2)
            self.assertIn("Partial index coverage", err.getvalue())
            self.assertIn(str(malformed), err.getvalue())

        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "unique session needle phrase", "--source", "sessions")
            self.assertEqual(len(json.loads(stream.getvalue())), 1)

    def _assert_malformed_metadata_indexes_readable_content(self, action):
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "unique session needle phrase", "--source", "sessions")
            original = json.loads(stream.getvalue())
        self.assertEqual(original[0]["session_id"], "sanitized-session-1")
        self.assertEqual(original[0]["repo_root"], str(self.repo.resolve()))

        malformed_metadata = "{invalid first-line metadata\n"
        readable_event = {"type": "event_msg", "payload": {"type": "user_message", "message": "readable metadata fallback marker"}}
        self.session.write_text(malformed_metadata + json.dumps(readable_event) + "\n", encoding="utf-8")
        with patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(self.invoke("index", action, "--source", "sessions"), 2)
            self.assertIn("Partial index coverage", err.getvalue())
            self.assertIn("session metadata", err.getvalue())
            self.assertIn("1 source metadata warning(s)", err.getvalue())

        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.assertEqual(self.invoke("search", "readable metadata fallback marker", "--source", "sessions"), 0)
            result = json.loads(stream.getvalue())
        self.assertEqual(len(result), 1)
        self.assertIsNone(result[0]["session_id"])
        self.assertIsNone(result[0]["repo_root"])

    def test_update_metadata_warning_indexes_readable_content_without_stale_attribution(self):
        self._assert_malformed_metadata_indexes_readable_content("update")

    def test_rebuild_metadata_warning_indexes_readable_content_without_stale_attribution(self):
        self._assert_malformed_metadata_indexes_readable_content("rebuild")

    def _assert_incomplete_metadata_preserves_readable_content(self, action):
        cases = (
            ("missing_payload", {"type": "session_meta"}, None, None),
            ("non_object_payload", {"type": "session_meta", "payload": []}, None, None),
            ("missing_id", {"type": "session_meta", "payload": {"cwd": str(self.repo)}}, None, str(self.repo.resolve())),
            ("empty_id", {"type": "session_meta", "payload": {"id": "", "cwd": str(self.repo)}}, None, str(self.repo.resolve())),
            ("whitespace_id", {"type": "session_meta", "payload": {"id": " \t ", "cwd": str(self.repo)}}, None, str(self.repo.resolve())),
            ("non_string_id", {"type": "session_meta", "payload": {"id": 17, "cwd": str(self.repo)}}, None, str(self.repo.resolve())),
            ("missing_cwd", {"type": "session_meta", "payload": {"id": "valid-session-id"}}, "valid-session-id", None),
            ("empty_cwd", {"type": "session_meta", "payload": {"id": "valid-session-id", "cwd": ""}}, "valid-session-id", None),
            ("whitespace_cwd", {"type": "session_meta", "payload": {"id": "valid-session-id", "cwd": " \t "}}, "valid-session-id", None),
            ("non_string_cwd", {"type": "session_meta", "payload": {"id": "valid-session-id", "cwd": 17}}, "valid-session-id", None),
        )
        for case_name, metadata, expected_id, expected_repo in cases:
            with self.subTest(action=action, case=case_name):
                baseline_query = f"valid metadata baseline {case_name}"
                self.write_session(baseline_query)
                self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
                with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
                    self.assertEqual(self.invoke("search", baseline_query, "--source", "sessions"), 0)
                    baseline = json.loads(stream.getvalue())
                self.assertEqual(baseline[0]["session_id"], "sanitized-session-1")
                self.assertEqual(baseline[0]["repo_root"], str(self.repo.resolve()))

                query = f"readable incomplete metadata {case_name}"
                readable_event = {"type": "event_msg", "payload": {"type": "user_message", "message": query}}
                self.session.write_text(
                    json.dumps(metadata) + "\n" + json.dumps(readable_event) + "\n",
                    encoding="utf-8",
                )
                with patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
                    self.assertEqual(self.invoke("index", action, "--source", "sessions"), 2)
                    self.assertIn("Partial index coverage", err.getvalue())
                    self.assertIn("source metadata warning(s)", err.getvalue())
                with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
                    self.assertEqual(self.invoke("search", query, "--source", "sessions"), 0)
                    results = json.loads(stream.getvalue())
                self.assertEqual(len(results), 1)
                self.assertEqual(results[0]["session_id"], expected_id)
                self.assertEqual(results[0]["repo_root"], expected_repo)

    def test_update_incomplete_metadata_warns_and_preserves_valid_fields(self):
        self._assert_incomplete_metadata_preserves_readable_content("update")

    def test_rebuild_incomplete_metadata_warns_and_preserves_valid_fields(self):
        self._assert_incomplete_metadata_preserves_readable_content("rebuild")

    def _assert_untrusted_metadata_type_clears_attribution(self, action):
        cases = (
            ("wrong_type", {"type": "event_msg", "payload": {"id": "plausible-session-id", "cwd": str(self.repo)}}),
            ("missing_type", {"payload": {"id": "plausible-session-id", "cwd": str(self.repo)}}),
        )
        for case_name, untrusted_first_record in cases:
            with self.subTest(action=action, case=case_name):
                self.write_session(f"valid metadata provenance baseline {case_name}")
                self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
                query = f"readable untrusted metadata {case_name}"
                readable_event = {"type": "event_msg", "payload": {"type": "user_message", "message": query}}
                self.session.write_text(
                    json.dumps(untrusted_first_record) + "\n" + json.dumps(readable_event) + "\n",
                    encoding="utf-8",
                )

                with patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
                    self.assertEqual(self.invoke("index", action, "--source", "sessions"), 2)
                    self.assertIn("Partial index coverage", err.getvalue())
                    self.assertIn("source metadata warning(s)", err.getvalue())
                with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
                    self.assertEqual(self.invoke("search", query, "--source", "sessions"), 0)
                    results = json.loads(stream.getvalue())
                self.assertEqual(len(results), 1)
                self.assertIsNone(results[0]["session_id"])
                self.assertIsNone(results[0]["repo_root"])

    def test_update_untrusted_metadata_record_type_warns_and_clears_attribution(self):
        self._assert_untrusted_metadata_type_clears_attribution("update")

    def test_rebuild_untrusted_metadata_record_type_warns_and_clears_attribution(self):
        self._assert_untrusted_metadata_type_clears_attribution("rebuild")

    def test_update_refreshes_metadata_on_unchanged_source_digest(self):
        query = "unchanged untrusted metadata remains searchable"
        untrusted_first_record = {
            "type": "event_msg",
            "payload": {"id": "plausible-session-id", "cwd": str(self.repo)},
        }
        readable_event = {"type": "event_msg", "payload": {"type": "user_message", "message": query}}
        self.session.write_text(
            json.dumps(untrusted_first_record) + "\n" + json.dumps(readable_event) + "\n",
            encoding="utf-8",
        )
        with patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 2)
            self.assertIn("Partial index coverage", err.getvalue())
        db = SCOUT.sqlite3.connect(self.db)
        try:
            db.execute(
                "UPDATE docs SET session_id=?, repo_root=? WHERE profile=? AND kind=? AND source_path=?",
                ("stale-session-id", str(self.repo.resolve()), "default", "session", str(self.session)),
            )
            db.commit()
            digest_before = db.execute(
                "SELECT digest FROM sources WHERE profile=? AND kind=? AND source_path=?",
                ("default", "session", str(self.session)),
            ).fetchone()[0]
        finally:
            db.close()

        with patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            with patch("sys.stdout", new_callable=__import__("io").StringIO) as out:
                self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 2)
                self.assertIn("Partial index coverage", err.getvalue())
                self.assertIn("Indexed 0; unchanged 1", out.getvalue())
        db = SCOUT.sqlite3.connect(self.db)
        try:
            metadata = db.execute(
                "SELECT session_id, repo_root FROM docs WHERE profile=? AND kind=? AND source_path=? LIMIT 1",
                ("default", "session", str(self.session)),
            ).fetchone()
            digest_after = db.execute(
                "SELECT digest FROM sources WHERE profile=? AND kind=? AND source_path=?",
                ("default", "session", str(self.session)),
            ).fetchone()[0]
        finally:
            db.close()
        self.assertEqual(metadata, ("", ""))
        self.assertEqual(digest_after, digest_before)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.assertEqual(self.invoke("search", query, "--source", "sessions"), 0)
            results = json.loads(stream.getvalue())
        self.assertEqual(len(results), 1)
        self.assertIsNone(results[0]["session_id"])
        self.assertIsNone(results[0]["repo_root"])

    def test_index_update_all_without_repo_fails_before_opening_db(self):
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        before = self.db.read_bytes()
        self.write_session("new candidate marker")
        with patch.object(SCOUT, "_open_index") as open_index, \
             patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(self.invoke("index", "update", "--source", "all"), 2)
            open_index.assert_not_called()
            self.assertIn("--repo", err.getvalue())
        self.assertEqual(self.db.read_bytes(), before)

    def test_cli_reports_index_directory_creation_error(self):
        with patch.object(Path, "mkdir", side_effect=PermissionError("injected directory denial")), \
             patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 2)
        self.assertIn("Unable to create local search index directory", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_cli_removes_new_index_when_permissions_cannot_be_set(self):
        with patch.object(SCOUT.sqlite3, "connect") as connect, \
             patch.object(SCOUT.os, "chmod", side_effect=PermissionError("injected chmod denial")), \
             patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 2)
            connect.assert_not_called()
        self.assertIn("Unable to set restrictive permissions", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        self.assertFalse(self.db.exists())
        for suffix in ("-wal", "-shm", "-journal"):
            self.assertFalse(Path(str(self.db) + suffix).exists())

    def test_cli_preserves_existing_index_when_permissions_cannot_be_set(self):
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        original = self.db.read_bytes()
        with patch.object(SCOUT.sqlite3, "connect") as connect, \
             patch.object(SCOUT.os, "chmod", side_effect=PermissionError("injected chmod denial")), \
             patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 2)
            connect.assert_not_called()
        self.assertIn("Unable to set restrictive permissions", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        self.assertEqual(self.db.read_bytes(), original)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "unique session needle phrase", "--source", "sessions")
            self.assertEqual(len(json.loads(stream.getvalue())), 1)

    def test_long_lines_are_chunked_with_column_references(self):
        # Exercise a token and a phrase crossing the 12k storage boundary.
        self.write_session("x" * 11995 + " boundarytoken boundaryphrase" + " y" * 20)
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "boundarytoken", "--source", "sessions")
            records = json.loads(stream.getvalue())
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["line"], 2)
        self.assertGreater(records[0]["column"], 12000)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.assertEqual(self.invoke("search", '"boundarytoken boundaryphrase"', "--source", "sessions"), 0)
            self.assertTrue(json.loads(stream.getvalue()))
        with patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(self.invoke("search", "x" * 2001), 2)
            self.assertIn("2000-character", err.getvalue())

    def test_column_points_to_token_not_substring(self):
        self.write_session("catalog cat")
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "cat", "--source", "sessions")
            result = json.loads(stream.getvalue())[0]
        self.assertEqual(result["column"], result["text"].rindex("cat") + 1)

    def test_exact_phrase_omits_unproven_column(self):
        self.write_session("foo no bar foo bar")
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "foo bar", "--source", "sessions")
            results = json.loads(stream.getvalue())
        self.assertEqual(len(results), 1)
        self.assertNotIn("column", results[0])

    def test_overlapping_chunks_deduplicate_before_result_limit(self):
        self.write_session("x" * 10990 + " overlapneedle" + " y" * 20)
        with self.session.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"type":"event_msg", "payload":{"message":"overlapneedle second result"}}) + "\n")
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "overlapneedle", "--source", "sessions", "--limit", "2")
            results = json.loads(stream.getvalue())
        self.assertEqual(len(results), 2)
        self.assertEqual({row["line"] for row in results}, {2, 3})

    def test_common_query_consumes_bounded_batches_until_limit(self):
        class Cursor:
            def __init__(self):
                self.rows = [("session", "/same", "", "", 1, 1, "commonword") for _ in range(100)]
                self.rows.extend([("session", "/other", "", "", 2, 1, "commonword")])
                self.rows.extend([("session", f"/tail-{i}", "", "", i + 3, 1, "commonword") for i in range(500)])
                self.position = 0
                self.batch_sizes = []
                self.rows_read = 0
            def fetchmany(self, size):
                self.batch_sizes.append(size)
                batch = self.rows[self.position:self.position + size]
                self.position += len(batch)
                self.rows_read += len(batch)
                return batch
        class FakeDb:
            def __init__(self): self.cursor = Cursor()
            def execute(self, query, params): return self.cursor
            def close(self): pass
        fake = FakeDb()
        parsed = SCOUT.build_parser().parse_args(["search", "commonword", "--limit", "2", "--index-file", str(self.db)])
        with patch.object(SCOUT, "_open_index", return_value=fake), patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.assertEqual(parsed.func(parsed), 0)
            results = json.loads(stream.getvalue())
        self.assertEqual([row["path"] for row in results], ["/same", "/other"])
        self.assertEqual(fake.cursor.batch_sizes, [128])
        self.assertEqual(fake.cursor.rows_read, 128)
        self.assertLess(fake.cursor.rows_read, len(fake.cursor.rows))

    def test_negative_search_limit_is_rejected(self):
        with patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(self.invoke("search", "commonword", "--limit", "-1"), 2)
        self.assertIn("--limit must be zero or greater", err.getvalue())

    def test_rebuild_coverage_error_rolls_back_old_index(self):
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        original_read_bytes = Path.read_bytes
        def guarded_read(path):
            if path == self.session:
                raise PermissionError("injected")
            return original_read_bytes(path)
        with patch.object(Path, "read_bytes", guarded_read), patch("sys.stderr", new_callable=__import__("io").StringIO):
            self.assertEqual(self.invoke("index", "rebuild", "--source", "sessions"), 2)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "unique session needle phrase", "--source", "sessions")
            self.assertTrue(json.loads(stream.getvalue()))

    def test_schema_migration_invalidates_digests_and_reindexes(self):
        db = SCOUT.sqlite3.connect(self.db)
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(profile,kind,source_id,source_path,session_id,repo_root,line,body)")
        db.execute("CREATE TABLE sources(profile TEXT,kind TEXT,source_id TEXT,source_path TEXT,digest TEXT, PRIMARY KEY(profile,kind,source_id,source_path))")
        db.execute("INSERT INTO docs VALUES(?,?,?,?,?,?,?,?)", ("default","session","live",str(self.session),"sanitized-session-1","",2,'{"message":"legacy default session"}'))
        db.execute("INSERT INTO docs VALUES(?,?,?,?,?,?,?,?)", ("other","session","live",str(self.session),"sanitized-session-1","",2,'{"message":"legacy other profile"}'))
        db.execute("INSERT INTO docs VALUES(?,?,?,?,?,?,?,?)", ("default","code",str(self.repo),str(self.repo / "notes.md"),"",str(self.repo),1,"legacy code retained"))
        db.execute("INSERT INTO sources VALUES(?,?,?,?,?)", ("default","session","live",str(self.session),"same-digest"))
        db.execute("INSERT INTO sources VALUES(?,?,?,?,?)", ("other","session","live",str(self.session),"same-digest"))
        db.execute("INSERT INTO sources VALUES(?,?,?,?,?)", ("default","code",str(self.repo),str(self.repo / "notes.md"),"same-digest"))
        db.commit(); db.close()
        # Scoped update migrates and refreshes only the selected source/profile;
        # the remaining legacy rows survive until their own explicit update.
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "other profile", "--profile", "other", "--source", "sessions")
            self.assertEqual(len(json.loads(stream.getvalue())), 1)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "legacy code retained", "--source", "code")
            self.assertEqual(len(json.loads(stream.getvalue())), 1)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.assertEqual(self.invoke("index", "update", "--profile", "other", "--source", "sessions"), 0)
            self.assertIn("Indexed 1; unchanged 0", stream.getvalue())
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.assertEqual(self.invoke("index", "update", "--source", "code", "--repo", str(self.repo)), 0)
            self.assertIn("Indexed 1; unchanged 0", stream.getvalue())

    def test_unreadable_source_reports_partial_and_preserves_old_index(self):
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        self.write_session("new unreadable marker")
        original_read_bytes = Path.read_bytes
        def guarded_read(path):
            if path == self.session:
                raise PermissionError("sanitized permission denial")
            return original_read_bytes(path)
        with patch.object(Path, "read_bytes", guarded_read), patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 2)
            self.assertIn("Partial index coverage", err.getvalue())
            self.assertIn(str(self.session), err.getvalue())
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "unique session needle phrase", "--source", "sessions")
            self.assertEqual(len(json.loads(stream.getvalue())), 1)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "new unreadable marker", "--source", "sessions")
            self.assertEqual(json.loads(stream.getvalue()), [])

    def test_profiles_are_isolated_and_source_files_remain_readonly(self):
        before = self.session.read_bytes()
        self.assertEqual(self.invoke("index", "update", "--profile", "one", "--source", "sessions"), 0)
        self.assertEqual(self.invoke("search", "needle", "--profile", "default"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "needle", "--profile", "one")
            self.assertTrue(json.loads(stream.getvalue()))
        self.assertEqual(self.session.read_bytes(), before)

    def test_open_index_reports_missing_fts5(self):
        class NoFts:
            def execute(self, query):
                if "fts5" in query:
                    raise SCOUT.sqlite3.OperationalError("no such module: fts5")
                return []
            def close(self):
                pass
        with patch.object(SCOUT.sqlite3, "connect", return_value=NoFts()):
            with self.assertRaisesRegex(RuntimeError, "FTS5 is unavailable"):
                SCOUT._open_index(self.db)

    def test_cli_reports_fts_initialization_failure_and_scan_fulltext_remains_available(self):
        class NoFts:
            def execute(self, query):
                if "fts5" in query.lower():
                    raise SCOUT.sqlite3.OperationalError("no such module: fts5")
                return []
            def close(self):
                pass

        argv = ["codex-session-scout", "index", "update", "--source", "sessions", "--index-file", str(self.db)]
        with patch.object(SCOUT.sqlite3, "connect", return_value=NoFts()), \
             patch("sys.argv", argv), \
             patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(SCOUT.main(), 2)
        self.assertIn("SQLite FTS5 is unavailable", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

        with patch("sys.argv", ["codex-session-scout", "list", "--source", "live", "--fulltext", "unique session needle phrase", "--format", "json"]), \
             patch("sys.stdout", new_callable=__import__("io").StringIO) as output:
            self.assertEqual(SCOUT.main(), 0)
        self.assertIn("sanitized-session-1", output.getvalue())

    def test_non_fts_sqlite_error_preserves_actionable_diagnostic(self):
        class LockedIndex:
            def execute(self, query):
                if query == "PRAGMA journal_mode=DELETE":
                    raise SCOUT.sqlite3.OperationalError("database is locked")
                return []
            def close(self):
                pass
        with patch.object(SCOUT.sqlite3, "connect", return_value=LockedIndex()):
            with self.assertRaisesRegex(RuntimeError, "database is locked"):
                SCOUT._open_index(self.db)


if __name__ == "__main__":
    unittest.main()
