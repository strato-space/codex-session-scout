import gzip
import importlib.machinery
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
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

    def captured_search(self, *args):
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stdout, \
             patch("sys.stderr", new_callable=__import__("io").StringIO) as stderr:
            code = self.invoke("search", *args)
            output = stdout.getvalue()
            return code, json.loads(output) if output.strip() else [], stderr.getvalue()

    def captured_list(self, *args):
        parsed = SCOUT.build_parser().parse_args(["list", *args, "--index-file", str(self.db), "--format", "json"])
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stdout, \
             patch("sys.stderr", new_callable=__import__("io").StringIO) as stderr:
            code = parsed.func(parsed)
            return code, json.loads(stdout.getvalue()), stderr.getvalue()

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

    def test_metadata_filtered_list_uses_candidates_and_verifies_full_snapshot(self):
        other = self.sessions / "other.jsonl"
        other.write_text("".join(json.dumps(row) + "\n" for row in [
            {"type": "session_meta", "payload": {"id": "sanitized-session-2", "cwd": str(self.root / "elsewhere")}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "outside"}},
        ]), encoding="utf-8")
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        original_info = SCOUT.session_info
        calls = []
        def counted_info(*args, **kwargs):
            calls.append(args[0])
            return original_info(*args, **kwargs)
        with patch.object(SCOUT, "session_info", side_effect=counted_info):
            code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in records], ["sanitized-session-1"])
        self.assertEqual(len(calls), 1)
        self.assertIn("metadata index used", diagnostic)
        self.assertIn("stats", diagnostic)
        calls.clear()
        with patch.object(SCOUT, "session_info", side_effect=counted_info):
            code, repeated, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in repeated], ["sanitized-session-1"])
        self.assertEqual(len(calls), 1)
        code, repo_records, diagnostic = self.captured_list("--repo", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in repo_records], ["sanitized-session-1"])
        self.assertIn("metadata index used", diagnostic)

        # A non-hit file changes to a hit. Full file manifest validation must force raw scanning.
        other.write_text("".join(json.dumps(row) + "\n" for row in [
            {"type": "session_meta", "payload": {"id": "sanitized-session-2", "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "now inside"}},
        ]), encoding="utf-8")
        calls.clear()
        with patch.object(SCOUT, "session_info", side_effect=counted_info):
            code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual({row["id"] for row in records}, {"sanitized-session-1", "sanitized-session-2"})
        self.assertEqual(len(calls), 2)
        self.assertIn("freshness changed; raw metadata scan used", diagnostic)

    def test_metadata_update_reads_headers_without_creating_or_indexing_docs(self):
        with patch.object(SCOUT, "_index_source_file", side_effect=AssertionError("metadata refresh must not read/index bodies")):
            self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        db = sqlite3.connect(self.db)
        try:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn("session_metadata", tables)
            self.assertIn("metadata_coverage", tables)
            self.assertNotIn("docs", tables)
            self.assertNotIn("sources", tables)
        finally:
            db.close()
        code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in records], ["sanitized-session-1"])
        self.assertIn("metadata index used", diagnostic)

    def test_metadata_update_marks_header_read_race_partial_and_list_falls_back(self):
        new_cwd = self.root / "new-cwd"
        new_cwd.mkdir()
        original_read = SCOUT._read_session_header_metadata
        changed = []

        def rewrite_after_header(path):
            result = original_read(path)
            if Path(path) == self.session and not changed:
                changed.append(True)
                self.session.write_text("".join(json.dumps(row) + "\n" for row in [
                    {"type": "session_meta", "payload": {"id": "sanitized-session-1", "cwd": str(new_cwd)}},
                    {"type": "event_msg", "payload": {"type": "user_message", "message": "new cwd after header read"}},
                ]), encoding="utf-8")
            return result

        with patch.object(SCOUT, "_read_session_header_metadata", side_effect=rewrite_after_header), \
             patch("sys.stderr", new_callable=__import__("io").StringIO) as stderr:
            self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 2)
        self.assertIn("changed while reading metadata", stderr.getvalue())
        code, records, diagnostic = self.captured_list("--cwd", new_cwd.name)
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in records], ["sanitized-session-1"])
        self.assertIn("metadata coverage is incomplete; raw metadata scan used", diagnostic)

    def test_metadata_filtered_list_rejects_complete_outside_root_candidate(self):
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        outside = self.root / "outside-codex-home" / "candidate.jsonl"
        outside.parent.mkdir()
        outside.write_text("".join(json.dumps(row) + "\n" for row in [
            {"type": "session_meta", "payload": {"id": "outside-candidate-id", "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "outside root"}},
        ]), encoding="utf-8")
        fingerprint = SCOUT._stat_fingerprint(outside)
        db = SCOUT._open_metadata_index(self.db)
        try:
            db.execute("DELETE FROM session_metadata WHERE profile='default' AND source_id='live'")
            db.execute(
                "INSERT INTO session_metadata VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("default", "live", str(outside), "outside-candidate-id", str(self.repo), "", *fingerprint),
            )
            db.commit()
        finally:
            db.close()
        code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in records], ["sanitized-session-1"])
        self.assertIn("outside its selected source root; raw metadata scan used", diagnostic)

    def test_metadata_filtered_list_treats_invalid_candidate_path_as_raw_fallback(self):
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        db = SCOUT._open_metadata_index(self.db)
        try:
            db.execute("UPDATE session_metadata SET source_path=NULL WHERE profile='default' AND source_id='live'")
            db.commit()
        finally:
            db.close()
        code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in records], ["sanitized-session-1"])
        self.assertIn("invalid path; raw metadata scan used", diagnostic)

    def test_metadata_filtered_list_treats_invalid_directory_path_as_raw_fallback(self):
        for bad_path in (None, "\0invalid"):
            self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
            db = SCOUT._open_metadata_index(self.db)
            try:
                db.execute(
                    "INSERT INTO session_directories VALUES(?,?,?,?,?,?,?,?)",
                    ("default", "live", bad_path, None, None, None, None, None),
                )
                db.commit()
            finally:
                db.close()
            code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
            self.assertEqual(code, 0)
            self.assertEqual([row["id"] for row in records], ["sanitized-session-1"])
            self.assertIn("directory manifest contains an invalid path; raw metadata scan used", diagnostic)

    def test_metadata_filtered_list_treats_nonstring_cwd_repo_as_raw_fallback(self):
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        for field, query_flag, warning in (
            ("cwd", "--cwd", "invalid cwd"),
            ("repo", "--repo", "invalid repo"),
        ):
            db = SCOUT._open_metadata_index(self.db)
            try:
                db.execute(
                    f"UPDATE session_metadata SET {field}=? WHERE profile='default' AND source_id='live'",
                    (sqlite3.Binary(b"malformed"),),
                )
                db.commit()
            finally:
                db.close()
            code, records, diagnostic = self.captured_list(query_flag, self.repo.name)
            self.assertEqual(code, 0)
            self.assertEqual([row["id"] for row in records], ["sanitized-session-1"], f"{field}: {diagnostic}")
            self.assertIn(f"{warning}; raw metadata scan used", diagnostic)
            self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)

    def test_exact_lookup_skips_invalid_metadata_path_and_uses_compatibility_scan(self):
        session_id = "018f0000-0000-7000-8000-000000000007"
        custom = self.sessions / "invalid-metadata-path-target.jsonl"
        custom.write_text(json.dumps({"type": "session_meta", "payload": {"id": session_id, "cwd": str(self.repo)}}) + "\n", encoding="utf-8")
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        db = SCOUT._open_metadata_index(self.db)
        try:
            db.execute("UPDATE session_metadata SET source_path=NULL WHERE profile='default' AND session_id=?", (session_id,))
            db.commit()
        finally:
            db.close()
        original_iter = SCOUT.iter_session_paths
        with patch.object(SCOUT, "iter_session_paths", wraps=original_iter) as iter_paths:
            self.assertEqual(SCOUT.find_session_by_id("live", session_id, index_file=str(self.db)), custom)
            self.assertGreater(iter_paths.call_count, 0)

    def test_metadata_filtered_list_detects_directory_addition_and_deletion(self):
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        added = self.sessions / "added.jsonl"
        added.write_text("".join(json.dumps(row) + "\n" for row in [
            {"type": "session_meta", "payload": {"id": "sanitized-session-added", "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "added"}},
        ]), encoding="utf-8")
        code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual({row["id"] for row in records}, {"sanitized-session-1", "sanitized-session-added"})
        self.assertIn("directory freshness changed; raw metadata scan used", diagnostic)
        added.unlink()
        code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in records], ["sanitized-session-1"])
        self.assertIn("directory freshness changed; raw metadata scan used", diagnostic)

    def test_metadata_list_rechecks_directories_after_candidate_selection(self):
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        added = self.sessions / "arrived-during-validation.jsonl"
        original_stat = SCOUT._stat_fingerprint
        inserted = []

        def add_after_first_directory_stat(path):
            value = original_stat(path)
            if Path(path) == self.sessions and not inserted:
                inserted.append(True)
                added.write_text("".join(json.dumps(row) + "\n" for row in [
                    {"type": "session_meta", "payload": {"id": "sanitized-session-race-add", "cwd": str(self.repo)}},
                    {"type": "event_msg", "payload": {"type": "user_message", "message": "arrived"}},
                ]), encoding="utf-8")
            return value

        with patch.object(SCOUT, "_stat_fingerprint", side_effect=add_after_first_directory_stat):
            code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual({row["id"] for row in records}, {"sanitized-session-1", "sanitized-session-race-add"})
        self.assertIn("directory changed during validation; raw metadata scan used", diagnostic)

    def test_metadata_list_rechecks_nonhit_files_after_candidate_selection(self):
        nonhit = self.sessions / "a-nonhit.jsonl"
        nonhit.write_text("".join(json.dumps(row) + "\n" for row in [
            {"type": "session_meta", "payload": {"id": "sanitized-session-race-file", "cwd": str(self.root / "elsewhere")}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "initial"}},
        ]), encoding="utf-8")
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        original_stat = SCOUT._stat_fingerprint
        changed = []

        def mutate_after_first_file_stat(path):
            value = original_stat(path)
            if Path(path) == nonhit and not changed:
                changed.append(True)
                nonhit.write_text("".join(json.dumps(row) + "\n" for row in [
                    {"type": "session_meta", "payload": {"id": "sanitized-session-race-file", "cwd": str(self.repo)}},
                    {"type": "event_msg", "payload": {"type": "user_message", "message": "now matching"}},
                ]), encoding="utf-8")
            return value

        with patch.object(SCOUT, "_stat_fingerprint", side_effect=mutate_after_first_file_stat):
            code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual({row["id"] for row in records}, {"sanitized-session-1", "sanitized-session-race-file"})
        self.assertIn("metadata file changed during validation; raw metadata scan used", diagnostic)

    def test_metadata_update_reconciles_moved_and_deleted_sessions(self):
        moving = self.sessions / "moving.jsonl"
        moving.write_text("".join(json.dumps(row) + "\n" for row in [
            {"type": "session_meta", "payload": {"id": "sanitized-session-move", "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "moving"}},
        ]), encoding="utf-8")
        deleted = self.sessions / "deleted.jsonl"
        deleted.write_text("".join(json.dumps(row) + "\n" for row in [
            {"type": "session_meta", "payload": {"id": "sanitized-session-delete", "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "deleted"}},
        ]), encoding="utf-8")
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "all"), 0)
        archived_move = self.archive / moving.name
        moving.rename(archived_move)
        deleted.unlink()
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "all"), 0)
        code, records, diagnostic = self.captured_list("--source", "all", "--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual({row["id"] for row in records}, {"sanitized-session-1", "sanitized-session-move"})
        moved_record = next(row for row in records if row["id"] == "sanitized-session-move")
        self.assertEqual(moved_record["source"], "archived")
        self.assertIn("metadata index used", diagnostic)

    def test_metadata_filtered_list_falls_back_when_index_missing_or_corrupt(self):
        code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in records], ["sanitized-session-1"])
        self.assertIn("raw metadata scan used", diagnostic)

    def test_zero_byte_and_index_only_metadata_preserve_unknown_cwd_behavior(self):
        zero_id = "018f0000-0000-7000-8000-000000000002"
        only_id = "018f0000-0000-7000-8000-000000000003"
        zero_path = self.sessions / f"rollout-{zero_id}.jsonl"
        zero_path.write_bytes(b"")
        index_entries = self.sessions.parent / "session_index.jsonl"
        updated = datetime.now(timezone.utc).isoformat()
        index_entries.write_text("".join(json.dumps(row) + "\n" for row in [
            {"id": zero_id, "thread_name": "Zero byte title", "updated_at": updated},
            {"id": only_id, "thread_name": "Index only title", "updated_at": updated},
        ]), encoding="utf-8")
        with patch("sys.stderr", new_callable=__import__("io").StringIO) as stderr:
            self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 2)
        self.assertIn("Partial metadata coverage", stderr.getvalue())

        code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in records], ["sanitized-session-1"])
        self.assertIn("coverage is incomplete; raw metadata scan used", diagnostic)

        code, all_records, _ = self.captured_list("--all-history")
        self.assertEqual(code, 0)
        by_id = {row["id"]: row for row in all_records}
        self.assertIn(zero_id, by_id)
        self.assertIn(only_id, by_id)
        self.assertEqual(by_id[zero_id]["cwd"], "")
        self.assertEqual(by_id[only_id]["cwd"], "")
        self.assertEqual(by_id[zero_id]["recovery_kind"], "zero_byte")
        self.assertEqual(by_id[only_id]["recovery_kind"], "index_only")
        self.db.write_bytes(b"not a sqlite index")
        code, records, diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in records], ["sanitized-session-1"])
        self.assertIn("raw metadata scan used", diagnostic)

    def test_exact_session_lookup_probes_direct_paths_without_tree_enumeration(self):
        session_id = "018f0000-0000-7000-8000-000000000001"
        exact = self.sessions / f"rollout-{session_id}.jsonl"
        exact.write_text(json.dumps({"type": "session_meta", "payload": {"id": session_id}}) + "\n", encoding="utf-8")
        with patch.object(Path, "rglob", side_effect=AssertionError("broad enumeration is forbidden")):
            self.assertEqual(SCOUT.find_session_by_id("live", session_id), exact)

    def test_exact_session_lookup_uses_fresh_metadata_path_without_enumeration(self):
        session_id = "018f0000-0000-7000-8000-000000000004"
        custom = self.sessions / "nonstandard-layout-name.jsonl"
        custom.write_text("".join(json.dumps(row) + "\n" for row in [
            {"type": "session_meta", "payload": {"id": session_id, "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "custom path"}},
        ]), encoding="utf-8")
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        with patch.object(Path, "rglob", side_effect=AssertionError("broad enumeration is forbidden")), \
             patch.object(SCOUT, "iter_session_paths", side_effect=AssertionError("compatibility enumeration is forbidden")):
            self.assertEqual(
                SCOUT.find_session_by_id("live", session_id, profile="default", index_file=str(self.db)), custom
            )

        # A stale indexed candidate must fall through to the compatibility scan.
        custom.write_text(custom.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        original_iter = SCOUT.iter_session_paths
        with patch.object(SCOUT, "iter_session_paths", wraps=original_iter) as iter_paths:
            self.assertEqual(
                SCOUT.find_session_by_id("live", session_id, profile="default", index_file=str(self.db)), custom
            )
            self.assertGreater(iter_paths.call_count, 0)

    def test_exact_session_lookup_rejects_metadata_path_outside_selected_root(self):
        session_id = "018f0000-0000-7000-8000-000000000005"
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        external = self.root / "other-codex-home" / "nonstandard.jsonl"
        external.parent.mkdir()
        external.write_text(json.dumps({"type": "session_meta", "payload": {"id": session_id, "cwd": str(self.repo)}}) + "\n", encoding="utf-8")
        fingerprint = SCOUT._stat_fingerprint(external)
        db = SCOUT._open_metadata_index(self.db)
        try:
            db.execute(
                "INSERT OR REPLACE INTO session_metadata VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("default", "live", str(external), session_id, str(self.repo), "", *fingerprint),
            )
            db.commit()
        finally:
            db.close()
        original_iter = SCOUT.iter_session_paths
        with patch.object(SCOUT, "iter_session_paths", wraps=original_iter) as iter_paths:
            self.assertIsNone(SCOUT.find_session_by_id("live", session_id, index_file=str(self.db)))
            self.assertGreater(iter_paths.call_count, 0)

    def test_exact_session_lookup_keeps_in_root_symlink_alias(self):
        session_id = "018f0000-0000-7000-8000-000000000006"
        external = self.root / "external-target.jsonl"
        external.write_text(json.dumps({"type": "session_meta", "payload": {"id": session_id, "cwd": str(self.repo)}}) + "\n", encoding="utf-8")
        alias = self.sessions / "nonstandard-symlink-alias.jsonl"
        alias.symlink_to(external)
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        with patch.object(SCOUT, "iter_session_paths", side_effect=AssertionError("compatibility enumeration is forbidden")):
            self.assertEqual(SCOUT.find_session_by_id("live", session_id, index_file=str(self.db)), alias)

    def test_metadata_candidate_read_pins_snapshot_during_concurrent_update(self):
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        journal_db = sqlite3.connect(self.db)
        try:
            journal_db.execute("PRAGMA journal_mode=WAL")
        finally:
            journal_db.close()
        writer_ready = threading.Event()
        writer_done = threading.Event()
        writer_errors = []
        class ReadProxy:
            def __init__(self, db, db_path):
                self.db = db
                self.db_path = db_path
                self.started_writer = False
            def execute(self, query, params=()):
                cursor = self.db.execute(query, params)
                if "SELECT scope,status,files_seen FROM metadata_coverage" in query and not self.started_writer:
                    self.started_writer = True
                    def write_update():
                        writer_db = sqlite3.connect(self.db_path, timeout=5)
                        try:
                            writer_db.execute("BEGIN IMMEDIATE")
                            writer_ready.set()
                            writer_db.execute("UPDATE metadata_coverage SET status='partial' WHERE scope='sessions:live'")
                            writer_db.execute("DELETE FROM session_metadata WHERE source_id='live'")
                            writer_db.commit()
                        except Exception as exc:
                            writer_errors.append(exc)
                        finally:
                            writer_db.close()
                            writer_done.set()
                    self.thread = threading.Thread(target=write_update)
                    self.thread.start()
                    if not writer_ready.wait(2):
                        raise TimeoutError("writer did not reach commit")
                return cursor
            def close(self):
                self.db.close()
                if hasattr(self, "thread"):
                    self.thread.join(3)

        def open_proxy(path, *, readonly=False):
            # Use a normal connection for this WAL concurrency fixture so the
            # writer can commit while the reader retains its stable snapshot.
            return ReadProxy(sqlite3.connect(path), self.db)

        with patch.object(SCOUT, "_open_index", side_effect=open_proxy):
            candidates, diagnostic, _ = SCOUT.load_fresh_metadata_candidates(
                [("live", self.sessions)], self.repo.name, [], None, [], index_file=str(self.db)
            )
        self.assertIsNotNone(candidates, diagnostic)
        self.assertEqual([row[2] for row in candidates], ["sanitized-session-1"])
        self.assertIn("metadata index used", diagnostic)
        self.assertTrue(writer_done.wait(3))
        self.assertFalse(writer_errors)

    def test_update_indexes_gzipped_session(self):
        compressed_path = self.sessions / "rollout-compressed-session.jsonl.gz"
        records = [
            {"type": "session_meta", "payload": {"id": "compressed-session-1", "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "compressed session search marker"}},
        ]
        with gzip.open(compressed_path, "wt", encoding="utf-8") as stream:
            stream.write("".join(json.dumps(record) + "\n" for record in records))

        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        with patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
            self.invoke("search", "compressed session search marker", "--source", "sessions")
            results = json.loads(stream.getvalue())
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["session_id"], "compressed-session-1")

    def test_raw_search_bypasses_index_and_matches_gzip_session_source(self):
        compressed_path = self.sessions / "rollout-compressed-raw.jsonl.gz"
        records = [
            {"type": "session_meta", "payload": {"id": "compressed-raw-1", "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "raw parity compressed marker"}},
        ]
        with gzip.open(compressed_path, "wt", encoding="utf-8") as stream:
            stream.write("".join(json.dumps(record) + "\n" for record in records))
        with patch.object(SCOUT, "_open_index", side_effect=AssertionError("raw search opened index")):
            code, results, stderr = self.captured_search("raw parity compressed marker", "--raw", "--source", "sessions")
        self.assertEqual(code, 0)
        self.assertEqual(results[0]["session_id"], "compressed-raw-1")
        self.assertIn("indexes_bypassed=true", stderr)

    def test_raw_code_search_matches_explicitly_indexed_repo(self):
        self.assertEqual(self.invoke("index", "update", "--source", "code", "--repo", str(self.repo)), 0)
        raw_code, raw, raw_coverage = self.captured_search(
            "unique code needle path", "--raw", "--source", "code", "--repo", str(self.repo)
        )
        indexed_code, indexed, indexed_coverage = self.captured_search(
            "unique code needle path", "--source", "code", "--repo", self.repo.name
        )
        self.assertEqual(raw_code, 0)
        self.assertEqual(indexed_code, 0)
        self.assertEqual([(x["path"], x["line"]) for x in raw], [(x["path"], x["line"]) for x in indexed])
        self.assertIn("indexes_bypassed=true", raw_coverage)
        self.assertIn("complete_snapshot", indexed_coverage)

    @unittest.skipUnless(shutil.which("zstd"), "zstd CLI is required for supported .jsonl.zst parity")
    def test_raw_index_parity_includes_zstd_session_source(self):
        zstd_path = self.sessions / "rollout-zstd-parity.jsonl.zst"
        content = "\n".join((
            json.dumps({"type": "session_meta", "payload": {"id": "zstd-parity-1", "cwd": str(self.repo)}}),
            json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "zstd parity source marker"}}),
        )) + "\n"
        encoded = subprocess.run(["zstd", "-q", "-c"], input=content.encode(), capture_output=True, check=True).stdout
        zstd_path.write_bytes(encoded)
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        raw_code, raw, _ = self.captured_search("zstd parity source marker", "--raw", "--source", "sessions")
        indexed_code, indexed, _ = self.captured_search("zstd parity source marker", "--source", "sessions")
        self.assertEqual(raw_code, 0)
        self.assertEqual(indexed_code, 0)
        self.assertEqual([(x["path"], x["line"], x["session_id"]) for x in raw],
                         [(x["path"], x["line"], x["session_id"]) for x in indexed])

    def test_raw_index_parity_includes_symlinked_plain_and_gzip_logs(self):
        external = self.root / "external-session-targets"
        external.mkdir()
        plain_target = external / "rollout-symlink-plain.jsonl"
        gzip_target = external / "rollout-symlink-gzip.jsonl.gz"
        plain_records = [
            {"type": "session_meta", "payload": {"id": "symlink-plain-1", "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "symlink parity marker"}},
        ]
        gzip_records = [
            {"type": "session_meta", "payload": {"id": "symlink-gzip-1", "cwd": str(self.repo)}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "symlink parity marker"}},
        ]
        plain_target.write_text("".join(json.dumps(row) + "\n" for row in plain_records), encoding="utf-8")
        with gzip.open(gzip_target, "wt", encoding="utf-8") as stream:
            stream.write("".join(json.dumps(row) + "\n" for row in gzip_records))
        alias_dir = self.sessions / "linked"
        alias_dir.mkdir()
        plain_link = alias_dir / plain_target.name
        gzip_link = alias_dir / gzip_target.name
        plain_link.symlink_to(plain_target)
        gzip_link.symlink_to(gzip_target)

        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "live"), 0)
        raw_code, raw, _ = self.captured_search("symlink parity marker", "--raw", "--source", "sessions")
        indexed_code, indexed, _ = self.captured_search("symlink parity marker", "--source", "sessions")
        self.assertEqual(raw_code, 0)
        self.assertEqual(indexed_code, 0)
        self.assertEqual({row["path"] for row in raw}, {str(plain_link), str(gzip_link)})
        self.assertEqual(sorted((row["path"], row["line"], row["session_id"]) for row in raw),
                         sorted((row["path"], row["line"], row["session_id"]) for row in indexed))
        list_code, listed, list_diagnostic = self.captured_list("--cwd", self.repo.name)
        self.assertEqual(list_code, 0)
        self.assertTrue({"symlink-plain-1", "symlink-gzip-1"}.issubset({row["id"] for row in listed}))
        self.assertIn("metadata index used", list_diagnostic)

    def test_rebuild_live_scope_preserves_archived_index_entries(self):
        archived = self.archive / "rollout-archived-scope.jsonl"
        archived.write_text("\n".join((
            json.dumps({"type": "session_meta", "payload": {"id": "archived-scope-1", "cwd": str(self.repo)}}),
            json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "archived scope marker"}}),
        )) + "\n", encoding="utf-8")
        self.assertEqual(self.invoke("index", "metadata-update", "--sessions", "all"), 0)
        self.assertEqual(self.invoke("index", "update", "--source", "sessions", "--sessions", "all"), 0)
        self.assertEqual(self.invoke("index", "rebuild", "--source", "sessions", "--sessions", "live"), 0)
        db = SCOUT._open_metadata_index(self.db)
        try:
            metadata_ids = {row[0] for row in db.execute(
                "SELECT session_id FROM session_metadata WHERE source_id='archived'"
            )}
            self.assertIn("archived-scope-1", metadata_ids)
        finally:
            db.close()
        code, results, stderr = self.captured_search("archived scope marker", "--source", "sessions")
        self.assertEqual(code, 0)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["session_id"], "archived-scope-1")
        self.assertIn('"scope":"sessions:archived"', stderr)

    def test_indexed_coverage_warns_that_source_freshness_is_unverified(self):
        self.assertEqual(self.invoke("index", "update", "--source", "sessions", "--sessions", "all"), 0)
        code, results, stderr = self.captured_search("unique session needle phrase", "--source", "sessions")
        self.assertEqual(code, 0)
        self.assertEqual(len(results), 1)
        self.assertIn('"status":"complete_snapshot"', stderr)
        self.assertIn('"scope":"sessions:live"', stderr)
        self.assertIn('"freshness":"unverified_since_last_explicit_refresh"', stderr)
        self.assertIn("search --raw", stderr)

    def test_stale_index_warning_and_explicit_refresh_restore_raw_parity_across_changes(self):
        self.write_session("parity marker original")
        self.assertEqual(self.invoke("index", "update", "--source", "sessions", "--sessions", "all"), 0)

        added = self.sessions / "rollout-added-parity.jsonl"
        added.write_text("\n".join((
            json.dumps({"type": "session_meta", "payload": {"id": "added-parity-1", "cwd": str(self.repo)}}),
            json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "parity marker addition"}}),
        )) + "\n", encoding="utf-8")
        self.write_session("parity marker edited")
        raw_code, raw_before, raw_stderr = self.captured_search("parity marker", "--raw", "--source", "sessions", "--sessions", "all")
        indexed_code, indexed_before, indexed_stderr = self.captured_search("parity marker", "--source", "sessions")
        self.assertEqual(raw_code, 0)
        self.assertEqual(indexed_code, 0)
        self.assertEqual(len(raw_before), 2)
        self.assertEqual(len(indexed_before), 1)
        self.assertIn("unverified_since_last_explicit_refresh", indexed_stderr)
        self.assertIn("indexes_bypassed=true", raw_stderr)

        self.assertEqual(self.invoke("index", "update", "--source", "sessions", "--sessions", "all"), 0)
        raw_code, raw_after, _ = self.captured_search("parity marker", "--raw", "--source", "sessions", "--sessions", "all")
        indexed_code, indexed_after, _ = self.captured_search("parity marker", "--source", "sessions")
        identity = lambda rows: sorted((row["path"], row["line"], row["session_id"]) for row in rows)
        self.assertEqual(raw_code, 0)
        self.assertEqual(indexed_code, 0)
        self.assertEqual(identity(raw_after), identity(indexed_after))

        moved = self.archive / "rollout-moved-parity.jsonl"
        self.session.rename(moved)
        self.assertEqual(self.invoke("index", "update", "--source", "sessions", "--sessions", "all"), 0)
        raw_code, raw_moved, _ = self.captured_search("parity marker", "--raw", "--source", "sessions", "--sessions", "all")
        indexed_code, indexed_moved, _ = self.captured_search("parity marker", "--source", "sessions")
        self.assertEqual(raw_code, 0)
        self.assertEqual(indexed_code, 0)
        self.assertEqual(identity(raw_moved), identity(indexed_moved))
        self.assertEqual(len(raw_moved), 2)

        added.unlink()
        self.assertEqual(self.invoke("index", "update", "--source", "sessions", "--sessions", "all"), 0)
        raw_code, raw_deleted, _ = self.captured_search("parity marker", "--raw", "--source", "sessions", "--sessions", "all")
        indexed_code, indexed_deleted, _ = self.captured_search("parity marker", "--source", "sessions")
        self.assertEqual(raw_code, 0)
        self.assertEqual(indexed_code, 0)
        self.assertEqual(identity(raw_deleted), identity(indexed_deleted))
        self.assertEqual(len(raw_deleted), 1)

    def test_missing_and_corrupt_index_fail_visibly_while_raw_remains_available(self):
        code, results, stderr = self.captured_search("unique session needle phrase", "--source", "sessions")
        self.assertEqual(code, 2)
        self.assertEqual(results, [])
        self.assertIn("index update", stderr)
        self.assertIn("search --raw", stderr)
        self.assertEqual(self.captured_search("unique session needle phrase", "--raw", "--source", "sessions")[0], 0)

        self.db.write_bytes(b"not sqlite data")
        code, results, stderr = self.captured_search("unique session needle phrase", "--source", "sessions")
        self.assertEqual(code, 2)
        self.assertEqual(results, [])
        self.assertIn("corrupt", stderr)
        self.assertIn("index rebuild", stderr)
        with patch("sys.stderr", new_callable=__import__("io").StringIO) as rebuild_err:
            self.assertEqual(self.invoke("index", "rebuild", "--source", "sessions"), 2)
        self.assertIn("index clear", rebuild_err.getvalue())
        self.assertIn("index rebuild", rebuild_err.getvalue())
        self.assertEqual(self.db.read_bytes(), b"not sqlite data")
        self.assertEqual(self.captured_search("unique session needle phrase", "--raw", "--source", "sessions")[0], 0)

    def test_partial_update_persists_degraded_coverage_for_indexed_search(self):
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        original_read_bytes = Path.read_bytes
        def guarded_read(path):
            if path == self.session:
                raise PermissionError("injected partial update")
            return original_read_bytes(path)
        with patch.object(Path, "read_bytes", guarded_read), patch("sys.stderr", new_callable=__import__("io").StringIO):
            self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 2)
        code, results, stderr = self.captured_search("unique session needle phrase", "--source", "sessions")
        self.assertEqual(code, 2)
        self.assertTrue(results)
        self.assertIn('"status":"partial"', stderr)
        self.assertIn('"warning_count":1', stderr)
        self.assertIn("coverage is incomplete or unknown", stderr)
        self.assertIn("search --raw", stderr)

    def test_unknown_coverage_fails_visibly_instead_of_claiming_success(self):
        self.assertEqual(self.invoke("index", "update", "--source", "sessions"), 0)
        db = SCOUT.sqlite3.connect(self.db)
        db.execute("DROP TABLE index_coverage")
        db.commit(); db.close()
        code, results, stderr = self.captured_search("unique session needle phrase", "--source", "sessions")
        self.assertEqual(code, 2)
        self.assertTrue(results)
        self.assertIn('"status":"unknown_or_unrecorded"', stderr)
        self.assertIn("coverage is incomplete or unknown", stderr)
        self.assertIn("search --raw", stderr)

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
            self.assertEqual(self.invoke("search", "readable metadata fallback marker", "--source", "sessions"), 2)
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
                    self.assertEqual(self.invoke("search", query, "--source", "sessions"), 2)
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
                    self.assertEqual(self.invoke("search", query, "--source", "sessions"), 2)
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
            self.assertEqual(self.invoke("search", query, "--source", "sessions"), 2)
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
        with patch.object(SCOUT, "_open_index", return_value=fake), \
             patch.object(SCOUT, "_report_index_coverage", return_value="complete_snapshot"), \
             patch("sys.stdout", new_callable=__import__("io").StringIO) as stream:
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

    def test_clear_waits_for_inflight_update_and_leaves_index_absent(self):
        update_entered_open = threading.Event()
        release_update = threading.Event()
        clear_started = threading.Event()
        clear_finished = threading.Event()
        update_result = []
        clear_result = []
        original_open_index = SCOUT._open_index

        def delayed_open_index(path, *, readonly=False):
            update_entered_open.set()
            if not release_update.wait(5):
                raise TimeoutError("test did not release updater")
            return original_open_index(path, readonly=readonly)

        update_args = SCOUT.build_parser().parse_args([
            "index", "update", "--source", "sessions", "--index-file", str(self.db)
        ])
        clear_args = SCOUT.build_parser().parse_args(["index", "clear", "--index-file", str(self.db)])

        def update():
            update_result.append(update_args.func(update_args))

        def clear():
            clear_started.set()
            clear_result.append(clear_args.func(clear_args))
            clear_finished.set()

        with patch.object(SCOUT, "_open_index", delayed_open_index):
            updater = threading.Thread(target=update)
            updater.start()
            self.assertTrue(update_entered_open.wait(3), "update did not enter the index open phase")
            clearer = threading.Thread(target=clear)
            clearer.start()
            self.assertTrue(clear_started.wait(3), "clear thread did not start")
            self.assertFalse(clear_finished.wait(0.1), "clear must wait for the in-flight update lock")
            release_update.set()
            updater.join(5)
            clearer.join(5)

        self.assertFalse(updater.is_alive())
        self.assertFalse(clearer.is_alive())
        self.assertEqual(update_result, [0])
        self.assertEqual(clear_result, [0])
        self.assertFalse(self.db.exists())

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
        self.assertEqual(self.invoke("search", "needle", "--profile", "default"), 2)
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
