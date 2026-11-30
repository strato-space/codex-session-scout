#!/usr/bin/env python3
"""Compare full-text list latency with the pinned pre-change matcher.

The benchmark generates sanitized session JSONL files in a temporary CODEX_HOME,
then runs the public CLI in fresh processes. It prints aggregate timing/result
metadata only; no session contents are emitted.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
CLI_RELATIVE_PATH = Path("skills/codex-session-scout/scripts/codex-session-scout")
CLI_PATH = REPO_ROOT / CLI_RELATIVE_PATH
QUERIES = (
    "https://github.com/openai/codex/issues/28058",
    "scout-9",
    "quick lane recovery",
    "identifier-2500",
)
STABLE_RESULT_FIELDS = (
    "id",
    "title",
    "thread_name",
    "preview",
    "cwd",
    "repo",
    "agent_type",
    "agent_nickname",
    "status",
    "source",
    "started_at",
    "last_activity_at",
    "path",
    "recovery_kind",
)
# `age` and `live_age` are derived from the current clock and intentionally
# excluded from stable equality; all persisted result/metadata fields remain.
FILLER = "sanitized filler event token alphabetic text for reproducible benchmark. " * 22
SESSION_TIMESTAMP = "2026-11-29T12:00:00Z"
SESSION_MTIME = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc).timestamp()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref", default="a20529c", help="Git ref containing the pre-change CLI.")
    parser.add_argument("--runs", type=int, default=5, help="Randomized paired repetitions per query.")
    parser.add_argument("--files", type=int, default=7000, help="Number of synthetic sessions (minimum 2).")
    parser.add_argument("--large-bytes", type=int, default=512_000,
                        help="Approximate extra text bytes in one large JSONL session.")
    parser.add_argument("--seed", type=int, default=20261130, help="Pair-order randomization seed.")
    parser.add_argument("--minimum-speedup", type=float, default=1.5,
                        help="Required median repeated-query speedup ratio.")
    parser.add_argument("--maximum-cold-regression", type=float, default=0.10,
                        help="Maximum candidate-vs-baseline fresh-process regression fraction.")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if args.files < 2:
        parser.error("--files must be at least 2")
    if args.large_bytes < 0:
        parser.error("--large-bytes must be zero or greater")
    return args


def create_session(home: Path, project: Path, index: int, archived: bool, large_bytes: int) -> Path:
    session_id = str(uuid.UUID(int=index + 1))
    root_kind = "archived_sessions" if archived else "sessions"
    directory = home / root_kind / "2026" / "11" / "29"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"rollout-2026-11-29T12-00-00-{session_id}.jsonl"

    query_terms: list[str] = []
    if index % 700 == 0:
        query_terms.append(QUERIES[0])
    if index % 900 == 0:
        query_terms.append(QUERIES[1])
    if index % 1100 == 0:
        query_terms.append(QUERIES[2])
    if index == 2500:
        query_terms.append(QUERIES[3])
    message = f"Sanitized benchmark session {index}. " + " ".join(query_terms)
    if index == 2500 and large_bytes:
        message += "\n" + ("large sanitized filler " * ((large_bytes // 23) + 1))

    records = [
        {
            "type": "session_meta",
            "payload": {
                "id": session_id,
                "timestamp": SESSION_TIMESTAMP,
                "cwd": str(project),
                "git": {"repository_url": "https://example.invalid/repo"},
                "thread_source": "user",
            },
        },
        {
            "type": "event_msg",
            "timestamp": SESSION_TIMESTAMP,
            "payload": {"type": "user_message", "message": message},
        },
        *(
            {
                "type": "event_msg",
                "timestamp": SESSION_TIMESTAMP,
                "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "text": FILLER}},
            },
            {
                "type": "event_msg",
                "timestamp": SESSION_TIMESTAMP,
                "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "text": FILLER}},
            },
        ),
        {
            "type": "event_msg",
            "timestamp": SESSION_TIMESTAMP,
            "payload": {"type": "task_complete", "last_agent_message": "Sanitized finished."},
        },
    ]
    path.write_text("".join(json.dumps(record, separators=(",", ":")) + "\n" for record in records),
                    encoding="utf-8")
    os.utime(path, (SESSION_MTIME, SESSION_MTIME))
    return path


def create_corpus(home: Path, file_count: int, large_bytes: int) -> tuple[int, int]:
    project = home.parent / "project"
    (project / ".git").mkdir(parents=True)
    live_count = file_count - max(1, file_count // 5)
    for index in range(file_count):
        create_session(home, project, index, archived=index >= live_count, large_bytes=large_bytes)
    paths = list((home / "sessions").rglob("*.jsonl")) + list((home / "archived_sessions").rglob("*.jsonl"))
    return len(paths), sum(path.stat().st_size for path in paths)


def baseline_script_for(ref: str, destination: Path) -> Path:
    result = subprocess.run(
        ["git", "show", f"{ref}:{CLI_RELATIVE_PATH.as_posix()}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"Could not read baseline {ref}: {result.stderr.strip()}")
    destination.write_text(result.stdout, encoding="utf-8")
    return destination


def run_query(script: Path, home: Path, query: str) -> tuple[float, list[dict]]:
    command = [
        sys.executable,
        str(script),
        "list",
        "--source",
        "all",
        "--format",
        "json",
        "--view",
        "paths",
        "--include-untitled",
        "--fulltext",
        query,
        "--limit",
        "10000",
    ]
    environment = {**os.environ, "CODEX_HOME": str(home)}
    started = time.perf_counter()
    completed = subprocess.run(command, capture_output=True, text=True, env=environment, check=False, timeout=120)
    elapsed = time.perf_counter() - started
    if completed.returncode:
        raise RuntimeError(f"CLI failed ({completed.returncode}): {completed.stderr.strip()[:300]}")
    raw = json.loads(completed.stdout)
    stable = sorted((stable_result_record(record) for record in raw), key=lambda record: record["id"])
    return elapsed, stable


def stable_result_record(record: dict) -> dict:
    """Project stable result/metadata fields; exclude time-derived age fields."""
    return {field: record.get(field) for field in STABLE_RESULT_FIELDS}


def median(values: list[float]) -> float:
    return statistics.median(values)


def median_absolute_deviation(values: list[float]) -> float:
    center = median(values)
    return median([abs(value - center) for value in values])


def summarize(values: list[float]) -> dict:
    return {
        "median_seconds": round(median(values), 6),
        "mad_seconds": round(median_absolute_deviation(values), 6),
        "min_seconds": round(min(values), 6),
        "max_seconds": round(max(values), 6),
        "runs_seconds": [round(value, 6) for value in values],
    }


def main() -> int:
    args = parse_args()
    rng = random.Random(args.seed)
    with tempfile.TemporaryDirectory(prefix="scout-fulltext-benchmark-") as temp_dir:
        temp = Path(temp_dir)
        home = temp / ".codex"
        home.mkdir()
        file_count, byte_count = create_corpus(home, args.files, args.large_bytes)
        baseline = baseline_script_for(args.baseline_ref, temp / "baseline_cli.py")
        candidate = CLI_PATH
        all_baseline: list[float] = []
        all_candidate: list[float] = []
        per_query_speedups: list[float] = []
        cold_regressions: list[float] = []

        rg_version = subprocess.run(["rg", "--version"], capture_output=True, text=True, check=False)
        rg_line = rg_version.stdout.splitlines()[0] if rg_version.stdout else "unavailable"
        print(json.dumps({
            "corpus_files": file_count,
            "corpus_bytes": byte_count,
            "query_count": len(QUERIES),
            "paired_repetitions_per_query": args.runs,
            "large_session_extra_bytes": args.large_bytes,
            "python": sys.version.split()[0],
            "ripgrep": rg_line,
            "baseline_ref": args.baseline_ref,
            "cache": "none",
            "timing": "fresh CLI subprocess per query; one cold pair, one warmup pair, then randomized paired repeats",
        }, sort_keys=True))

        for query in QUERIES:
            pair = [(baseline, "baseline"), (candidate, "candidate")]
            rng.shuffle(pair)
            cold: dict[str, tuple[float, list[dict]]] = {}
            for script, label in pair:
                cold[label] = run_query(script, home, query)
            if cold["baseline"][1] != cold["candidate"][1]:
                raise AssertionError(f"Cold stable result/metadata mismatch for {query!r}")
            cold_regression = cold["candidate"][0] / cold["baseline"][0] - 1
            cold_regressions.append(cold_regression)

            warm_pair = [(baseline, "baseline"), (candidate, "candidate")]
            rng.shuffle(warm_pair)
            warm: dict[str, tuple[float, list[dict]]] = {}
            for script, label in warm_pair:
                warm[label] = run_query(script, home, query)
            if warm["baseline"][1] != warm["candidate"][1]:
                raise AssertionError(f"Warmup stable result/metadata mismatch for {query!r}")

            baseline_times: list[float] = []
            candidate_times: list[float] = []
            for _ in range(args.runs):
                pair = [(baseline, "baseline"), (candidate, "candidate")]
                rng.shuffle(pair)
                observed: dict[str, tuple[float, list[dict]]] = {}
                for script, label in pair:
                    observed[label] = run_query(script, home, query)
                if observed["baseline"][1] != observed["candidate"][1]:
                    raise AssertionError(f"Repeated stable result/metadata mismatch for {query!r}")
                baseline_times.append(observed["baseline"][0])
                candidate_times.append(observed["candidate"][0])

            speedup = median(baseline_times) / median(candidate_times)
            per_query_speedups.append(speedup)
            all_baseline.extend(baseline_times)
            all_candidate.extend(candidate_times)
            digest = hashlib.sha256(
                json.dumps(cold["baseline"][1], sort_keys=True).encode("utf-8")
            ).hexdigest()[:16]
            print(json.dumps({
                "query": query,
                "hit_count": len(cold["baseline"][1]),
                "cold_process_baseline_seconds": round(cold["baseline"][0], 6),
                "cold_process_candidate_seconds": round(cold["candidate"][0], 6),
                "cold_regression_fraction": round(cold_regression, 6),
                "baseline_repeated": summarize(baseline_times),
                "candidate_repeated": summarize(candidate_times),
                "median_speedup": round(speedup, 3),
                "exact_stable_result_metadata_equal": True,
                "excluded_dynamic_fields": ["age", "live_age"],
                "stable_result_digest": digest,
            }, sort_keys=True))

        overall_speedup = median(all_baseline) / median(all_candidate)
        worst_cold_regression = max(cold_regressions)
        passed = overall_speedup >= args.minimum_speedup and worst_cold_regression <= args.maximum_cold_regression
        print(json.dumps({
            "overall_median_speedup": round(overall_speedup, 3),
            "median_per_query_speedup": round(median(per_query_speedups), 3),
            "minimum_per_query_speedup": round(min(per_query_speedups), 3),
            "worst_cold_regression_fraction": round(worst_cold_regression, 6),
            "required_speedup": args.minimum_speedup,
            "maximum_cold_regression": args.maximum_cold_regression,
            "performance_gate_pass": passed,
            "exact_stable_result_metadata_equal_all_runs": True,
            "excluded_dynamic_fields": ["age", "live_age"],
            "baseline_repeated": summarize(all_baseline),
            "candidate_repeated": summarize(all_candidate),
        }, sort_keys=True))
        return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
