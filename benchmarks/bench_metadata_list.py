#!/usr/bin/env python3
"""Reproducible sanitized raw-vs-metadata-indexed list benchmark."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import platform
import re
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-session-scout/scripts/codex-session-scout"
loader = importlib.machinery.SourceFileLoader("scout_metadata_bench", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
SCOUT = importlib.util.module_from_spec(spec)
loader.exec_module(SCOUT)


def run(sessions_count: int, matches_count: int, repeats: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="scout-metadata-list-bench-") as temp:
        root = Path(temp)
        sessions = root / "sessions"
        archive = root / "archive"
        sessions.mkdir()
        archive.mkdir()
        index_path = root / "metadata.sqlite"
        for i in range(sessions_count):
            cwd = f"/sanitized/repo-match/{i}" if i < matches_count else f"/sanitized/other/{i}"
            path = sessions / f"rollout-fixture-{i:05d}.jsonl"
            path.write_text(
                json.dumps({
                    "type": "session_meta",
                    "payload": {"id": f"fixture-session-{i:05d}", "cwd": cwd, "agent_type": "user", "timestamp": "2026-12-27T00:00:00Z",
                                "git": {"repository_url": "https://example.invalid/sanitized/repo-match.git"} if i < matches_count else {}},
                }) + "\n" + json.dumps({
                    "type": "event_msg",
                    "payload": {"type": "user_message", "message": f"sanitized fixture session {i}"},
                }) + "\n",
                encoding="utf-8",
            )

        with patch.object(SCOUT, "DEFAULT_SESSIONS_DIR", str(sessions)), patch.object(SCOUT, "DEFAULT_ARCHIVED_DIR", str(archive)):
            index_args = SCOUT.build_parser().parse_args([
                "index", "metadata-update", "--sessions", "live", "--index-file", str(index_path)
            ])
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                if index_args.func(index_args) != 0:
                    raise RuntimeError("could not build synthetic metadata index")

            original_session_info = SCOUT.session_info

            def measure(use_index: bool, filter_kind: str):
                header_reads = []
                diagnostic = []

                def counted_session_info(*args, **kwargs):
                    header_reads.append(args[0])
                    return original_session_info(*args, **kwargs)

                db_path = index_path if use_index else root / "missing-index.sqlite"
                start = time.perf_counter()
                with patch.object(SCOUT, "session_info", side_effect=counted_session_info):
                    records = SCOUT.collect_sessions(
                        source="live",
                        include_untitled=False,
                        query=None,
                        regexes=[],
                        cwd_query="repo-match" if filter_kind == "cwd" else None,
                        cwd_regexes=[],
                        repo_query="repo-match" if filter_kind == "repo" else None,
                        repo_regexes=[],
                        fulltext_query=None,
                        fulltext_regexes=[],
                        now=datetime.now(timezone.utc),
                        running_window_seconds=300,
                        active_within_seconds=None,
                        metadata_profile="default",
                        metadata_index_file=str(db_path),
                        metadata_diagnostic=diagnostic,
                    )
                elapsed = time.perf_counter() - start
                return elapsed, len(header_reads), sorted(record["id"] for record in records), diagnostic[0]

            filter_results = {}
            for filter_kind in ("cwd", "repo"):
                raw_runs = [measure(False, filter_kind) for _ in range(repeats)]
                indexed_runs = [measure(True, filter_kind) for _ in range(repeats)]
                expected = raw_runs[0][2]
                if any(row[2] != expected for row in (*raw_runs, *indexed_runs)):
                    raise AssertionError(f"raw and indexed {filter_kind} result IDs differ")
                stat_match = re.search(r"\((\d+) file/directory stats\)", indexed_runs[0][3])
                if not stat_match:
                    raise AssertionError(f"indexed freshness stat count missing: {indexed_runs[0][3]}")
                filter_results[filter_kind] = {
                    "raw_candidates_per_query": sessions_count,
                    "indexed_candidates_per_query": len(expected),
                    "matches": len(expected),
                    "result_ids_equal": True,
                    "raw_header_reads": raw_runs[0][1],
                    "indexed_header_reads": indexed_runs[0][1],
                    "freshness_file_directory_stat_checks": int(stat_match.group(1)),
                    "raw_median_ms": round(statistics.median(row[0] for row in raw_runs) * 1000, 3),
                    "indexed_median_ms": round(statistics.median(row[0] for row in indexed_runs) * 1000, 3),
                    "raw_diagnostic": raw_runs[0][3],
                    "indexed_diagnostic": indexed_runs[0][3],
                }
            return {
                "python": sys.version.split()[0],
                "platform": platform.platform(),
                "synthetic_corpus_sessions": sessions_count,
                "runs_per_mode": repeats,
                "filters": filter_results,
            }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", type=int, default=2000, help="Synthetic session count (default: 2000).")
    parser.add_argument("--matches", type=int, default=10, help="Matching cwd count (default: 10).")
    parser.add_argument("--runs", type=int, default=5, help="Queries timed per mode (default: 5).")
    args = parser.parse_args()
    if args.sessions <= 0 or args.matches < 0 or args.matches > args.sessions or args.runs <= 0:
        parser.error("require sessions > 0, 0 <= matches <= sessions, and runs > 0")
    print(json.dumps(run(args.sessions, args.matches, args.runs), indent=2))
