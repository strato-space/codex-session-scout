import importlib.machinery
import importlib.util
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import io
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-session-scout/scripts/codex-session-scout"
LOADER = importlib.machinery.SourceFileLoader("codex_session_scout_test_module", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
SCOUT = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(SCOUT)


class FullTextSearchTests(unittest.TestCase):
    """Sanitized fixtures for exact, fresh full-text search behavior."""

    NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="scout fulltext ")
        self.root = Path(self.temp.name)
        self.home = self.root / ".codex"
        self.live = self.home / "sessions"
        self.archived = self.home / "archived_sessions"
        self.project = self.root / "sample project"
        (self.project / ".git").mkdir(parents=True)
        self.live.mkdir(parents=True)
        self.archived.mkdir(parents=True)
        self._patches = [
            patch.object(SCOUT, "DEFAULT_SESSIONS_DIR", str(self.live)),
            patch.object(SCOUT, "DEFAULT_ARCHIVED_DIR", str(self.archived)),
        ]
        for item in self._patches:
            item.start()
            self.addCleanup(item.stop)

    def tearDown(self):
        self.temp.cleanup()

    def write_session(self, root, session_id, message, *, large=False, compressed_gzip=False):
        suffix = ".jsonl.gz" if compressed_gzip else ".jsonl"
        path = root / "2026" / "11" / "29" / f"rollout-2026-11-29T12-00-00-{session_id}{suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        if large:
            message = "Large workspace session\n" + ("sanitized filler data " * 24000) + message
        records = [
            {
                "type": "session_meta",
                "payload": {
                    "id": session_id,
                    "timestamp": "2026-11-29T12:00:00Z",
                    "cwd": str(self.project),
                    "git": {"repository_url": "https://example.invalid/project"},
                    "thread_source": "user",
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-11-29T12:00:01Z",
                "payload": {"type": "user_message", "message": message},
            },
            {
                "type": "event_msg",
                "timestamp": "2026-11-29T12:00:02Z",
                "payload": {"type": "task_complete", "last_agent_message": "Sanitized final."},
            },
        ]
        serialized = "".join(json.dumps(record, separators=(",", ":")) + "\n" for record in records)
        if compressed_gzip:
            with gzip.open(path, "wt", encoding="utf-8") as stream:
                stream.write(serialized)
        else:
            path.write_text(serialized, encoding="utf-8")
        stamp = time.time() - 3600
        os.utime(path, (stamp, stamp))
        return path

    def write_zstd_session(self, root, session_id, message):
        uncompressed = self.write_session(root, session_id, message)
        compressed = uncompressed.with_name(uncompressed.name + ".zst")
        with compressed.open("wb") as output:
            subprocess.run(["zstd", "-q", "-c", str(uncompressed)], stdout=output, check=True)
        uncompressed.unlink()
        return compressed

    def run_list(self, *args):
        env = {**os.environ, "CODEX_HOME": str(self.home)}
        return subprocess.run(
            [sys.executable, str(SCRIPT), "list", "--format", "json", "--view", "paths",
             "--include-untitled", "--limit", "10000", *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
            check=False,
        )

    def test_url_identifier_large_file_sources_filters_and_metadata(self):
        live_url_id = "11111111-1111-4111-8111-111111111111"
        live_large_id = "22222222-2222-4222-8222-222222222222"
        archived_url_id = "33333333-3333-4333-8333-333333333333"
        self.write_session(self.live, live_url_id,
                           "URL recovery session\nhttps://github.com/openai/codex/issues/28058 scout-9",
                           compressed_gzip=True)
        self.write_session(self.live, live_large_id,
                           "Identifier recovery phrase: scout-issue-9127 quick lane recovery", large=True)
        self.write_session(self.archived, archived_url_id,
                           "Archived URL session\nhttps://github.com/openai/codex/issues/28058 issue-15")

        all_sources = self.run_list("--source", "all", "--fulltext",
                                    "https://github.com/openai/codex/issues/28058")
        self.assertEqual(all_sources.returncode, 0, all_sources.stderr)
        url_records = json.loads(all_sources.stdout)
        self.assertEqual({record["id"] for record in url_records}, {live_url_id, archived_url_id})
        self.assertEqual({record["source"] for record in url_records}, {"live", "archived"})
        for record in url_records:
            self.assertTrue(record["title"])
            self.assertEqual(record["cwd"], str(self.project))
            self.assertEqual(record["repo"], "https://example.invalid/project")
            self.assertEqual(record["agent_type"], "user")
            self.assertEqual(record["status"], "completed")
            self.assertTrue(record["path"])
            self.assertTrue(record["started_at"])
            self.assertTrue(record["last_activity_at"])

        filtered = self.run_list(
            "--source", "all",
            "--fulltext", "https://github.com/openai/codex/issues/28058",
            "--query", "URL",
            "--regex", "session",
            "--cwd-regex", "sample project",
            "--repo-regex", r"example\.invalid/project",
            "--status", "completed",
            "--active-within", "2h",
        )
        self.assertEqual(filtered.returncode, 0, filtered.stderr)
        self.assertEqual({record["id"] for record in json.loads(filtered.stdout)},
                         {live_url_id, archived_url_id})

        too_old = self.run_list(
            "--source", "all",
            "--fulltext", "https://github.com/openai/codex/issues/28058",
            "--active-within", "15m",
        )
        self.assertEqual(too_old.returncode, 0, too_old.stderr)
        self.assertEqual(json.loads(too_old.stdout), [])

        live_only = self.run_list("--source", "live", "--fulltext",
                                  "https://github.com/openai/codex/issues/28058")
        self.assertEqual(live_only.returncode, 0, live_only.stderr)
        self.assertEqual({record["id"] for record in json.loads(live_only.stdout)}, {live_url_id})

        large_identifier = self.run_list("--source", "all", "--fulltext", "SCOUT-ISSUE-9127",
                                         "--query", "Large workspace session", "--cwd", str(self.project),
                                         "--repo", "example.invalid/project", "--status", "completed")
        self.assertEqual(large_identifier.returncode, 0, large_identifier.stderr)
        large_records = json.loads(large_identifier.stdout)
        self.assertEqual([record["id"] for record in large_records], [live_large_id])
        self.assertEqual(large_records[0]["title"], "Large workspace session")

        combined_literal_regex = self.run_list(
            "--source", "all", "--fulltext", "https://github.com/openai/codex/issues/28058",
            "--fulltext-regex", "issue-15",
        )
        self.assertEqual(combined_literal_regex.returncode, 0, combined_literal_regex.stderr)
        self.assertEqual({record["id"] for record in json.loads(combined_literal_regex.stdout)},
                         {archived_url_id})

        regex_or = self.run_list("--source", "all", "--fulltext-regex", "scout-9",
                                 "--fulltext-regex", "issue-15")
        self.assertEqual(regex_or.returncode, 0, regex_or.stderr)
        self.assertEqual({record["id"] for record in json.loads(regex_or.stdout)},
                         {live_url_id, archived_url_id})

    def test_fresh_scans_reflect_added_changed_and_deleted_logs(self):
        first_id = "44444444-4444-4444-8444-444444444444"
        second_id = "55555555-5555-4555-8555-555555555555"
        first_path = self.write_session(self.live, first_id, "freshness original marker")
        initial = self.run_list("--source", "all", "--fulltext", "freshness original marker")
        self.assertEqual(initial.returncode, 0, initial.stderr)
        self.assertEqual({row["id"] for row in json.loads(initial.stdout)}, {first_id})

        second_path = self.write_session(self.archived, second_id, "freshness replacement marker")
        added = self.run_list("--source", "all", "--fulltext", "freshness replacement marker")
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertEqual({row["id"] for row in json.loads(added.stdout)}, {second_id})

        self.write_session(self.live, first_id, "freshness replacement marker")
        old_query = self.run_list("--source", "all", "--fulltext", "freshness original marker")
        new_query = self.run_list("--source", "all", "--fulltext", "freshness replacement marker")
        self.assertEqual(old_query.returncode, 0, old_query.stderr)
        self.assertEqual(new_query.returncode, 0, new_query.stderr)
        self.assertEqual(json.loads(old_query.stdout), [])
        self.assertEqual({row["id"] for row in json.loads(new_query.stdout)}, {first_id, second_id})

        first_path.unlink()
        second_path.unlink()
        deleted = self.run_list("--source", "all", "--fulltext", "freshness replacement marker")
        self.assertEqual(deleted.returncode, 0, deleted.stderr)
        self.assertEqual(json.loads(deleted.stdout), [])

    def test_list_and_fulltext_default_to_24h_with_explicit_override(self):
        recent_id = "66666666-6666-4666-8666-666666666666"
        older_id = "77777777-7777-4777-8777-777777777777"
        archived_id = "88888888-8888-4888-8888-888888888888"
        self.write_session(self.live, recent_id, "activity window marker")
        older = self.write_session(self.live, older_id, "activity window marker")
        archived = self.write_session(self.archived, archived_id, "activity window marker")
        old_stamp = time.time() - (8 * 24 * 60 * 60)
        archived_stamp = time.time() - (9 * 24 * 60 * 60)
        os.utime(older, (old_stamp, old_stamp))
        os.utime(archived, (archived_stamp, archived_stamp))

        default = self.run_list("--source", "all")
        self.assertEqual(default.returncode, 0, default.stderr)
        self.assertEqual({row["id"] for row in json.loads(default.stdout)}, {recent_id})

        fulltext_default = self.run_list(
            "--source", "all", "--fulltext", "activity window marker",
        )
        self.assertEqual(fulltext_default.returncode, 0, fulltext_default.stderr)
        self.assertEqual({row["id"] for row in json.loads(fulltext_default.stdout)},
                         {recent_id})
        regex_default = self.run_list(
            "--source", "all", "--fulltext-regex", "activity window marker",
        )
        self.assertEqual(regex_default.returncode, 0, regex_default.stderr)
        self.assertEqual({row["id"] for row in json.loads(regex_default.stdout)},
                         {recent_id})

        unscoped = self.run_list("--source", "all", "--all-history", "--fulltext", "activity window marker")
        self.assertEqual(unscoped.returncode, 2)
        self.assertIn("requires a cwd or repo filter", unscoped.stderr)
        scoped = self.run_list("--source", "all", "--all-history", "--cwd", str(self.project),
                               "--fulltext", "activity window marker")
        self.assertEqual(scoped.returncode, 0, scoped.stderr)
        self.assertEqual({row["id"] for row in json.loads(scoped.stdout)},
                         {recent_id, older_id, archived_id})

        explicit_window = self.run_list("--source", "all", "--active-within", "30d")
        self.assertEqual(explicit_window.returncode, 0, explicit_window.stderr)
        self.assertEqual({row["id"] for row in json.loads(explicit_window.stdout)},
                         {recent_id, older_id, archived_id})

        all_history = self.run_list("--source", "all", "--all-history")
        self.assertEqual(all_history.returncode, 0, all_history.stderr)
        self.assertEqual({row["id"] for row in json.loads(all_history.stdout)},
                         {recent_id, older_id, archived_id})

        conflicting_options = self.run_list(
            "--active-within", "30d", "--all-history",
        )
        self.assertEqual(conflicting_options.returncode, 2)

    def test_recent_index_activity_overrides_old_zero_byte_file_mtime(self):
        session_id = "98989898-9898-4898-8898-989898989898"
        path = self.live / "2026" / "11" / "20" / f"rollout-{session_id}.jsonl"
        path.parent.mkdir(parents=True)
        path.touch()
        old_stamp = time.time() - 30 * 24 * 60 * 60
        os.utime(path, (old_stamp, old_stamp))
        index_path = self.home / "session_index.jsonl"
        index_path.write_text(json.dumps({
            "id": session_id,
            "thread_name": "indexed recent zero-byte session",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }) + "\n")

        result = self.run_list("--source", "live", "--active-within", "7d")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({row["id"] for row in json.loads(result.stdout)}, {session_id})

        status_result = self.run_list(
            "--source", "live", "--active-within", "7d", "--status", "running",
        )
        self.assertEqual(status_result.returncode, 0, status_result.stderr)
        self.assertEqual({row["id"] for row in json.loads(status_result.stdout)}, {session_id})

    def test_all_source_fulltext_emits_newest_first_as_matches_are_found(self):
        older_id = "12121212-1212-4212-8212-121212121212"
        newer_id = "13131313-1313-4313-8313-131313131313"
        older = self.write_session(self.archived, older_id, "ordered marker")
        newer = self.write_session(self.live, newer_id, "ordered marker")
        old_stamp = time.time() - 7200
        new_stamp = time.time() - 3600
        os.utime(older, (old_stamp, old_stamp))
        os.utime(newer, (new_stamp, new_stamp))
        seen = []
        records = SCOUT.collect_sessions(
            source="all", include_untitled=True, query=None, regexes=[], cwd_query=None,
            cwd_regexes=[], repo_query=None, repo_regexes=[], fulltext_query="ordered marker",
            fulltext_regexes=[], now=self.NOW, running_window_seconds=300,
            fulltext_timeout=180, on_match=lambda row: seen.append(row["id"]),
        )
        self.assertEqual(seen, [newer_id, older_id])
        self.assertEqual([row["id"] for row in records], seen)

    def test_all_source_fulltext_uses_ascending_path_for_equal_mtimes(self):
        first_id = "10101010-1010-4010-8010-101010101010"
        second_id = "20202020-2020-4020-8020-202020202020"
        first = self.write_session(self.archived, first_id, "tie marker")
        second = self.write_session(self.live, second_id, "tie marker")
        same_stamp = time.time() - 3600
        os.utime(first, (same_stamp, same_stamp))
        os.utime(second, (same_stamp, same_stamp))

        seen = []
        SCOUT.collect_sessions(
            source="all", include_untitled=True, query=None, regexes=[], cwd_query=None,
            cwd_regexes=[], repo_query=None, repo_regexes=[], fulltext_query="tie marker",
            fulltext_regexes=[], now=self.NOW, running_window_seconds=300,
            fulltext_timeout=180, on_match=lambda row: seen.append(row["id"]),
        )

        self.assertEqual(seen, [first_id, second_id])
        candidates = list(SCOUT.iter_newest_first_session_paths(
            [("archived", self.archived), ("live", self.live)], deadline=None,
        ))
        self.assertEqual([str(path) for _, path in candidates], sorted((str(first), str(second))))

    def test_all_source_timeout_preserves_streamed_results_and_advises_narrowing(self):
        parser = SCOUT.build_parser()
        match_id = "14141414-1414-4414-8414-141414141414"
        later_id = "18181818-1818-4818-8818-181818181818"
        newest = self.write_session(self.live, match_id, "incremental marker")
        older = self.write_session(self.archived, later_id, "nonmatching content")
        newest_stamp = time.time() - 1800
        older_stamp = time.time() - 3600
        os.utime(newest, (newest_stamp, newest_stamp))
        os.utime(older, (older_stamp, older_stamp))
        args = parser.parse_args(
            ["list", "--source", "all", "--fulltext", "incremental marker", "--format", "json"]
        )
        self.assertEqual(args.fulltext_timeout, 180)
        original_matcher = SCOUT.session_text_matches
        def timeout_on_older(path, *matcher_args, **matcher_kwargs):
            if path == older:
                raise SCOUT.FullTextTimeout
            return original_matcher(path, *matcher_args, **matcher_kwargs)
        args.func = SCOUT.run_list
        with patch.object(SCOUT, "rg_file_matches", side_effect=AssertionError("all-source search used rg")), \
             patch.object(SCOUT, "session_text_matches", side_effect=timeout_on_older), \
             patch("sys.stdout", new_callable=io.StringIO) as stdout, \
             patch("sys.stderr", new_callable=io.StringIO) as stderr:
            code = SCOUT.run_list(args)
        self.assertEqual(code, 124)
        self.assertEqual([row["id"] for row in json.loads(stdout.getvalue())], [match_id])
        self.assertIn("--cwd", stderr.getvalue())
        self.assertIn("--active-within", stderr.getvalue())
        self.assertIn("--source live", stderr.getvalue())
        self.assertIn("more distinctive phrase", stderr.getvalue())

    def test_all_source_timeout_expires_during_candidate_iteration(self):
        self.write_session(self.archived, "16161616-1616-4616-8616-161616161616", "unrelated")
        with patch.object(SCOUT, "rg_file_matches", return_value=None), \
             patch.object(SCOUT.time, "monotonic", side_effect=[0.0, 0.0, 2.0]):
            with self.assertRaises(SCOUT.FullTextTimeout):
                SCOUT.collect_sessions(
                    source="all", include_untitled=True, query=None, regexes=[], cwd_query=None,
                    cwd_regexes=[], repo_query=None, repo_regexes=[], fulltext_query="missing",
                    fulltext_regexes=[], now=self.NOW, running_window_seconds=300,
                    fulltext_timeout=1,
                )

    def test_compressed_tail_read_observes_deadline_after_prior_match_streams(self):
        first_id = "19191919-1919-4919-8919-191919191919"
        later_id = "20202020-2020-4020-8020-202020202020"
        newest = self.write_session(self.live, first_id, "compressed tail marker")
        older = self.write_session(
            self.archived, later_id, "compressed tail marker", large=True, compressed_gzip=True,
        )
        newest_stamp = time.time() - 1800
        older_stamp = time.time() - 3600
        os.utime(newest, (newest_stamp, newest_stamp))
        os.utime(older, (older_stamp, older_stamp))
        args = SCOUT.build_parser().parse_args(
            ["list", "--source", "all", "--fulltext", "compressed tail marker",
             "--format", "json", "--fulltext-timeout", "10"]
        )
        original_tail = SCOUT.tail_session_event
        original_monotonic = time.monotonic
        tail_context = {"path": None, "deadline": None, "checks": 0}

        def tail_with_deadline(path, deadline=None):
            if path == older:
                tail_context.update(path=path, deadline=deadline, checks=0)
            try:
                return original_tail(path, deadline)
            finally:
                if path == older:
                    tail_context["path"] = None

        def clock_during_tail():
            if tail_context["path"] == older:
                tail_context["checks"] += 1
                if tail_context["checks"] >= 2:
                    return tail_context["deadline"] + 1
            return original_monotonic()

        with patch.object(SCOUT, "tail_session_event", side_effect=tail_with_deadline), \
             patch.object(SCOUT.time, "monotonic", side_effect=clock_during_tail), \
             patch("sys.stdout", new_callable=io.StringIO) as stdout, \
             patch("sys.stderr", new_callable=io.StringIO) as stderr:
            code = SCOUT.run_list(args)
        self.assertEqual(code, 124)
        self.assertEqual([row["id"] for row in json.loads(stdout.getvalue())], [first_id])
        self.assertIn("timed out", stderr.getvalue())

    def test_all_source_timeout_is_checked_during_candidate_enumeration(self):
        for index in range(260):
            (self.live / f"candidate-{index}.jsonl").touch()
        clock_calls = 0
        def clock():
            nonlocal clock_calls
            clock_calls += 1
            return 2.0 if clock_calls >= 4 else 0.0
        with patch.object(SCOUT, "rg_file_matches", side_effect=AssertionError("unexpected")), \
             patch.object(SCOUT.time, "monotonic", side_effect=clock):
            with self.assertRaises(SCOUT.FullTextTimeout):
                SCOUT.collect_sessions(
                    source="all", include_untitled=True, query=None, regexes=[], cwd_query=None,
                    cwd_regexes=[], repo_query=None, repo_regexes=[], fulltext_query="missing",
                    fulltext_regexes=[], now=self.NOW, running_window_seconds=300,
                    fulltext_timeout=1,
                )

    def test_interruption_closes_partial_json_without_losing_matches(self):
        args = SCOUT.build_parser().parse_args(
            ["list", "--source", "all", "--fulltext", "marker", "--format", "json"]
        )
        record = {
            "id": "17171717-1717-4717-8717-171717171717", "title": "match", "thread_name": "",
            "preview": "", "cwd": "", "repo": "", "agent_type": "", "agent_nickname": "",
            "status": "stale", "source": "live", "age": "", "live_age": "",
            "started_at": self.NOW, "last_activity_at": self.NOW, "path": None, "recovery_kind": "",
        }
        def partial_then_interrupt(*_args, on_match=None, **_kwargs):
            on_match(record)
            raise KeyboardInterrupt
        with patch.object(SCOUT, "collect_sessions", side_effect=partial_then_interrupt), \
             patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(SCOUT.run_list(args), 130)
        self.assertEqual([row["id"] for row in json.loads(stdout.getvalue())], [record["id"]])

    def test_live_fulltext_retains_existing_collection_path(self):
        session_id = "15151515-1515-4515-8515-151515151515"
        self.write_session(self.live, session_id, "live unchanged marker")
        result = self.run_list("--source", "live", "--fulltext", "live unchanged marker")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([row["id"] for row in json.loads(result.stdout)], [session_id])

    @unittest.skipUnless(shutil.which("zstd"), "zstd required to validate compressed fallback")
    def test_fulltext_search_keeps_zstd_python_fallback(self):
        session_id = "99999999-9999-4999-8999-999999999999"
        self.write_zstd_session(self.live, session_id, "zstd fallback query marker")
        result = self.run_list("--source", "all", "--fulltext", "zstd fallback query marker")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({record["id"] for record in json.loads(result.stdout)}, {session_id})

    @unittest.skipUnless(shutil.which("rg"), "ripgrep required to validate the fast path")
    def test_live_fulltext_materializes_only_ripgrep_hits(self):
        match_id = "66666666-6666-4666-8666-666666666666"
        self.write_session(self.live, match_id, "unique fast-path needle")
        self.write_session(self.live, "77777777-7777-4777-8777-777777777777", "unrelated session")
        self.write_session(self.archived, "88888888-8888-4888-8888-888888888888", "another unrelated session")

        with patch.object(SCOUT, "session_info", wraps=SCOUT.session_info) as session_info:
            records = SCOUT.collect_sessions(
                source="live",
                include_untitled=True,
                query=None,
                regexes=[],
                cwd_query=None,
                cwd_regexes=[],
                repo_query=None,
                repo_regexes=[],
                fulltext_query="unique fast-path needle",
                fulltext_regexes=[],
                now=self.NOW,
                running_window_seconds=300,
            )

        self.assertEqual([record["id"] for record in records], [match_id])
        self.assertEqual(session_info.call_count, 1)

    @unittest.skipUnless(shutil.which("rg"), "ripgrep required to validate config isolation")
    def test_ripgrep_user_config_does_not_change_fulltext_candidates(self):
        session_id = "ab000007-0000-4000-8000-000000000007"
        self.write_session(self.live, session_id, "config isolation marker")
        config = self.root / "ripgrep.conf"
        config.write_text("--glob=!*.jsonl\n", encoding="utf-8")
        configured_env = {**os.environ, "RIPGREP_CONFIG_PATH": str(config)}

        # Prove this fixture config would exclude the session if Scout inherited it.
        configured_rg = subprocess.run(
            ["rg", "-l", "--fixed-strings", "config isolation marker", str(self.live)],
            capture_output=True,
            text=True,
            env=configured_env,
            timeout=10,
            check=False,
        )
        self.assertEqual(configured_rg.returncode, 1, configured_rg.stderr)

        with patch.dict(os.environ, {"RIPGREP_CONFIG_PATH": str(config)}):
            result = self.run_list("--source", "live", "--fulltext", "config isolation marker")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([record["id"] for record in json.loads(result.stdout)], [session_id])

    @unittest.skipUnless(shutil.which("rg"), "ripgrep required to validate the fast path")
    def test_leading_dash_fulltext_queries_are_literal_data(self):
        session_id = "ab000008-0000-4000-8000-000000000008"
        matching = self.write_session(self.live, session_id, "Literal options -n and --files are present.")
        self.write_session(self.live, "ab000009-0000-4000-8000-000000000009", "Unrelated session content.")

        for query in ("-n", "--files"):
            with self.subTest(query=query):
                candidate_paths = SCOUT.rg_file_matches([("live", self.live)], query, [])
                self.assertEqual(candidate_paths, {matching.resolve()})

                result = self.run_list("--source", "live", f"--fulltext={query}")

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([record["id"] for record in json.loads(result.stdout)], [session_id])

    def test_unmapped_ripgrep_hit_preserves_conservative_full_scan(self):
        session_id = "abcdefab-cdef-4abc-8def-abcdefabcdef"
        self.write_session(self.live, session_id, "in-root fallback marker")
        outside_hit = self.write_session(
            self.root / "outside-requested-roots",
            "12345678-1234-4234-8234-123456789abc",
            "in-root fallback marker",
        )

        # An unowned rg path forces iter_fulltext_candidate_paths() to request
        # the conservative full scan. The exact Python matcher must still find
        # the matching session inside the selected source roots.
        with patch.object(SCOUT, "rg_file_matches", return_value={outside_hit.resolve()}):
            records = SCOUT.collect_sessions(
                source="live",
                include_untitled=True,
                query=None,
                regexes=[],
                cwd_query=None,
                cwd_regexes=[],
                repo_query=None,
                repo_regexes=[],
                fulltext_query="in-root fallback marker",
                fulltext_regexes=[],
                now=self.NOW,
                running_window_seconds=300,
            )

        self.assertEqual([record["id"] for record in records], [session_id])

    def test_fulltext_ripgrep_candidates_exclude_unsupported_session_suffixes(self):
        supported_id = "ab000005-0000-4000-8000-000000000005"
        unsupported_id = "ab000006-0000-4000-8000-000000000006"
        supported = self.write_session(self.live, supported_id, "supported suffix marker")
        unsupported_jsonl = self.write_session(self.live, unsupported_id, "supported suffix marker")
        unsupported = unsupported_jsonl.with_suffix(".txt")
        unsupported_jsonl.rename(unsupported)

        with patch.object(SCOUT, "rg_file_matches", return_value={supported.resolve(), unsupported.resolve()}):
            records = SCOUT.collect_sessions(
                source="live",
                include_untitled=True,
                query=None,
                regexes=[],
                cwd_query=None,
                cwd_regexes=[],
                repo_query=None,
                repo_regexes=[],
                fulltext_query="supported suffix marker",
                fulltext_regexes=[],
                now=self.NOW,
                running_window_seconds=300,
            )

        self.assertEqual([record["id"] for record in records], [supported_id])
        self.assertEqual(
            (records[0]["title"], records[0]["cwd"], records[0]["repo"],
             records[0]["agent_type"], records[0]["status"], records[0]["source"]),
            ("supported suffix marker", str(self.project), "https://example.invalid/project",
             "user", "completed", "live"),
        )

    @unittest.skipUnless(shutil.which("rg"), "ripgrep required to validate the candidate fast path")
    def test_fulltext_keeps_symlinked_plain_and_gzip_session_candidates(self):
        plain_id = "ab000008-0000-4000-8000-000000000008"
        gzip_id = "ab000009-0000-4000-8000-000000000009"
        external = self.root / "external-session-targets"
        plain_target = self.write_session(external, plain_id, "symlink candidate marker")
        gzip_target = self.write_session(external, gzip_id, "symlink candidate marker", compressed_gzip=True)
        alias_dir = self.live / "linked"
        alias_dir.mkdir()
        plain_link = alias_dir / plain_target.name
        gzip_link = alias_dir / gzip_target.name
        plain_link.symlink_to(plain_target)
        gzip_link.symlink_to(gzip_target)

        result = self.run_list("--source", "all", "--fulltext", "symlink candidate marker")

        self.assertEqual(result.returncode, 0, result.stderr)
        records = json.loads(result.stdout)
        self.assertEqual({record["id"] for record in records}, {plain_id, gzip_id})
        self.assertEqual({record["source"] for record in records}, {"live"})
        self.assertEqual({record["path"] for record in records}, {str(plain_link), str(gzip_link)})

    @unittest.skipUnless(shutil.which("rg"), "ripgrep required to validate the candidate fast path")
    def test_casefold_expansion_matches_in_both_directions_with_exact_metadata(self):
        expansion_id = "ab000001-0000-4000-8000-000000000001"
        folded_query_id = "ab000002-0000-4000-8000-000000000002"
        expansion_path = self.write_session(self.live, expansion_id, "Unicode expansion fixture ßß")
        # Keep the source codepoints literal in the JSONL so the baseline's raw
        # Python casefold matcher sees the same data as a non-escaped rollout.
        expansion_path.write_text(expansion_path.read_text(encoding="utf-8").replace("\\u00df", "ß"),
                                  encoding="utf-8")
        self.write_session(self.live, folded_query_id, "Unicode reverse fixture ss")

        expanded = self.run_list("--source", "all", "--fulltext", "ssss")
        reverse = self.run_list("--source", "all", "--fulltext", "ß")
        self.assertEqual(expanded.returncode, 0, expanded.stderr)
        self.assertEqual(reverse.returncode, 0, reverse.stderr)

        expected = {
            expansion_id: ("Unicode expansion fixture ßß", str(self.project),
                           "https://example.invalid/project", "user", "completed", "live"),
            folded_query_id: ("Unicode reverse fixture ss", str(self.project),
                              "https://example.invalid/project", "user", "completed", "live"),
        }
        for result, expected_ids in ((expanded, [expansion_id]),
                                     (reverse, [expansion_id, folded_query_id])):
            with self.subTest(expected_ids=expected_ids):
                rows = json.loads(result.stdout)
                self.assertEqual([row["id"] for row in rows], expected_ids)
                for row in rows:
                    self.assertEqual(
                        (row["title"], row["cwd"], row["repo"], row["agent_type"], row["status"], row["source"]),
                        expected[row["id"]],
                    )

    @unittest.skipUnless(shutil.which("rg"), "ripgrep required to validate regex candidate behavior")
    def test_fulltext_regex_preserves_python_unicode_word_boundary_semantics(self):
        session_id = "ab000007-0000-4000-8000-000000000007"
        path = self.write_session(self.live, session_id, "combining boundary fixture \u0301X")
        # JSON serialization escapes non-ASCII characters by default; store the
        # actual combining mark so ripgrep and Python evaluate the same text.
        path.write_text(path.read_text(encoding="utf-8").replace("\\u0301", "\u0301"),
                        encoding="utf-8")

        result = self.run_list("--source", "all", "--fulltext-regex", r"\bX")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([row["id"] for row in json.loads(result.stdout)], [session_id])

    @unittest.skipUnless(shutil.which("rg"), "ripgrep required to validate traversal behavior")
    def test_fulltext_includes_hidden_and_ignored_session_paths_with_metadata(self):
        ignored_id = "ab000003-0000-4000-8000-000000000003"
        hidden_id = "ab000004-0000-4000-8000-000000000004"
        (self.live / ".git").mkdir()
        (self.live / ".gitignore").write_text("ignored/\n", encoding="utf-8")
        self.write_session(self.live / "ignored", ignored_id, "Ignored traversal fixture")
        self.write_session(self.live / ".hidden", hidden_id, "Hidden traversal fixture")

        result = self.run_list("--source", "all", "--fulltext", "traversal fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)
        self.assertEqual({row["id"] for row in rows}, {ignored_id, hidden_id})
        self.assertEqual(
            {row["id"]: (row["title"], row["cwd"], row["repo"], row["agent_type"], row["status"], row["source"])
             for row in rows},
            {
                ignored_id: ("Ignored traversal fixture", str(self.project),
                             "https://example.invalid/project", "user", "completed", "live"),
                hidden_id: ("Hidden traversal fixture", str(self.project),
                            "https://example.invalid/project", "user", "completed", "live"),
            },
        )

    def test_python_fallback_when_ripgrep_is_missing_or_errors(self):
        session_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.write_session(self.live, session_id, "fallback-only sanitized marker")

        # Missing rg and an rg execution error both select the conservative
        # Python scan; neither should turn a valid search into an empty result.
        for which_result, run_result in ((None, None), ("rg", subprocess.CompletedProcess([], 2, "", ""))):
            with self.subTest(rg_available=which_result is not None, error=run_result is not None):
                with patch.object(SCOUT.shutil, "which", return_value=which_result):
                    with patch.object(SCOUT.subprocess, "run", return_value=run_result) as run:
                        records = SCOUT.collect_sessions(
                            source="live",
                            include_untitled=True,
                            query=None,
                            regexes=[],
                            cwd_query=None,
                            cwd_regexes=[],
                            repo_query=None,
                            repo_regexes=[],
                            fulltext_query="fallback-only sanitized marker",
                            fulltext_regexes=[],
                            now=self.NOW,
                            running_window_seconds=300,
                        )
                self.assertEqual([row["id"] for row in records], [session_id])
                if which_result is None:
                    run.assert_not_called()
                else:
                    run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
