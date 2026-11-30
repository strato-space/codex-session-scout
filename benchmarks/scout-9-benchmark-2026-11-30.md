# scout-9 synthetic benchmark result — 2026-11-30

This report records one reproducible run of [`bench_fulltext.py`](bench_fulltext.py). The fixture is synthetic and contains no private session content.

## Method

- Baseline: immutable `a20529c` implementation, extracted with `git show` by the harness.
- Candidate: current `list --fulltext` implementation.
- Environment: Python 3.9.6; ripgrep 16.0.0.
- Corpus: 7,000 JSONL sessions, 28,805,542 bytes total; 5,600 live and 1,400 archived; one session includes about 512,000 extra text bytes. No session index, query cache, or persistent search cache.
- Queries: `https://github.com/openai/codex/issues/28058`, `scout-9`, `quick lane recovery`, and `identifier-2500`.
- Each query was run in fresh CLI subprocesses: one initial paired process, one unmeasured warmup pair, then five paired repetitions in randomized baseline/candidate order. The OS file cache was not flushed; “cold” below means a fresh CLI process before the per-query warmup, not a guaranteed cold-storage read.
- Historical result records were compared after every pair using the then-selected `STABLE_RESULT_FIELDS` projection. That projection omitted `agent_nickname` and dynamic age fields; equality in these first two runs is limited to that projection and is not full stable-result/metadata equality.
- Repeated-query medians use the five measured pairs; dispersion is median absolute deviation (MAD). Speedup is baseline median divided by candidate median.

## Results

| Query | Hits | Baseline repeated median (MAD) | Candidate repeated median (MAD) | Speedup | Fresh-process baseline → candidate | Candidate regression |
|---|---:|---:|---:|---:|---:|---:|
| GitHub issue URL | 10 | 5.998 s (0.606 s) | 0.563 s (0.130 s) | 10.661× | 7.030 s → 0.510 s | −92.8% |
| `scout-9` | 8 | 3.507 s (0.166 s) | 0.363 s (0.086 s) | 9.656× | 3.791 s → 0.357 s | −90.6% |
| `quick lane recovery` | 7 | 4.328 s (1.123 s) | 0.320 s (0.018 s) | 13.524× | 8.328 s → 0.320 s | −96.2% |
| `identifier-2500` | 1 | 3.135 s (0.069 s) | 0.331 s (0.068 s) | 9.478× | 5.556 s → 0.304 s | −94.5% |

- Median across all paired repetitions: **12.411×** speedup.
- Median of per-query speedups: **10.159×**; minimum per-query speedup: **9.478×**.
- Maximum fresh-process regression: **−90.6%** (candidate faster for all four queries).
- Historical performance checks: ≥1.5× repeated-query median speedup and ≤10% fresh-process regression — **PASS**. The equality check passed only for the historical selected projection, not full stable metadata.

Reproduce with `python3 benchmarks/bench_fulltext.py`. The harness exits nonzero if stable result/metadata equality fails or the performance gate is not met. Small custom `--files`/`--runs` values are useful for smoke testing but are not substitutes for the default benchmark gate.

## Post-compatibility-fix rerun

This integrated run preserves the original measurements above and records the candidate after Unicode casefold candidate expansion, hidden/ignored traversal, and exact Python candidate rechecking. Both earlier runs used a projection that omitted `agent_nickname` and dynamic age fields. Their equality claims cover only the fields selected at that time; they are not full stable-result/metadata equality or full gate evidence. Exactness is superseded by the final `Stable-metadata projection rerun` below.

- Command: `python3 benchmarks/bench_fulltext.py --baseline-ref a20529c --runs 5 --files 7000 --large-bytes 4194304`.
- Environment: Python 3.9.6; ripgrep 16.0.0.
- Corpus: 7,000 synthetic JSONL sessions; 32,487,865 bytes (~32.49 MB decimal); 5,600 live and 1,400 archived; one session includes 4,194,304 extra text bytes. Cacheless; raw query, casefolded query, and Unicode casefold-expansion candidates are exact-rechecked.
- Timing: five randomized paired repetitions per query, with fresh CLI processes, one cold pair and one warmup pair. Fresh-process timings are not guaranteed cold physical-storage measurements.
- Historical selected-projection equality: **true for all runs**; this does not establish equality for omitted fields and is superseded by the final stable-metadata projection rerun.

| Query | Hits | Baseline repeated median | Candidate repeated median | Speedup | Fresh-process baseline → candidate | Candidate regression |
|---|---:|---:|---:|---:|---:|---:|
| GitHub issue URL | 10 | 2.500 s | 0.623 s | 4.014× | 2.491 s → 0.638 s | −74.4% |
| `scout-9` | 8 | 2.466 s | 0.618 s | 3.989× | 2.457 s → 0.626 s | −74.5% |
| `quick lane recovery` | 7 | 2.419 s | 0.627 s | 3.857× | 2.463 s → 0.609 s | −75.3% |
| `identifier-2500` | 1 | 2.439 s | 0.652 s | 3.738× | 2.436 s → 0.647 s | −73.4% |

- Median of per-query speedups: **3.923×**; minimum per-query speedup: **3.738×**; overall median speedup: **3.902×**.
- Worst fresh-process regression: **−73.4%** (candidate faster for every query).
- Historical performance checks: ≥1.5× repeated-query median speedup and ≤10% fresh-process regression — **PASS**. The equality check passed only for the historical selected projection, not full stable metadata.


## Stable-metadata projection rerun

This earlier stable-metadata run is retained as historical evidence; the later integrated rerun below is the current end-to-end benchmark result.

The benchmark projection was tightened to include `agent_nickname` and explicitly exclude only time-derived `age` and `live_age`; the equality claim below is exact over every other stable result/metadata field.

- Command: `python3 benchmarks/bench_fulltext.py --baseline-ref a20529c --runs 5 --files 7000 --large-bytes 4194304`.
- Environment: Python 3.9.6; ripgrep 16.0.0.
- Corpus: 7,000 synthetic JSONL sessions; 32,487,865 bytes (~32.49 MB decimal); 5,600 live and 1,400 archived; large-session extra text 4,194,304 bytes.
- Timing: five randomized paired repetitions per query, fresh CLI subprocesses; one initial pair and one warmup pair. Fresh process does not mean cold physical storage.
- Stable result/metadata equality: **true for all runs**, including `agent_nickname`; excluded dynamic fields: `age`, `live_age`.

| Query | Hits | Baseline repeated median | Candidate repeated median | Speedup | Fresh-process baseline → candidate | Candidate regression |
|---|---:|---:|---:|---:|---:|---:|
| GitHub issue URL | 10 | 2.562 s | 0.647 s | 3.958× | 2.656 s → 1.485 s | −44.1% |
| `scout-9` | 8 | 2.766 s | 0.692 s | 3.994× | 2.536 s → 0.628 s | −75.2% |
| `quick lane recovery` | 7 | 2.716 s | 0.641 s | 4.238× | 2.771 s → 0.689 s | −75.1% |
| `identifier-2500` | 1 | 3.686 s | 0.704 s | 5.232× | 3.821 s → 1.516 s | −60.3% |

- Median of per-query speedups: **4.116×**; minimum per-query speedup: **3.958×**; overall median speedup: **4.077×**.
- Worst fresh-process regression: **−44.1%** (candidate faster for every query).
- Gate: ≥1.5× repeated-query median speedup, stable result/metadata equality, and ≤10% fresh-process regression — **PASS**.

## Final integrated rerun

This run measures the integrated implementation after the Unicode-regex compatibility fix, symlink candidate coverage, and final stable-metadata comparison. It supersedes earlier timing results. The corpus is synthetic and contains no private session content.

- Command: `python3 benchmarks/bench_fulltext.py --baseline-ref a20529c --runs 5 --files 7000 --large-bytes 4194304`.
- Environment: Python 3.9.6; ripgrep 16.0.0.
- Corpus: 7,000 synthetic JSONL sessions; 32,487,865 bytes (~32.49 MB decimal); one session includes 4,194,304 extra text bytes. Search remains cacheless.
- Timing: five randomized paired repetitions per query, fresh CLI subprocesses; one initial pair, one warmup pair, then measured repetitions. Fresh processes do not guarantee cold physical-storage reads.
- Stable result/metadata equality: **true for every run**, including `agent_nickname`; the only excluded time-derived fields are `age` and `live_age`.

| Query | Hits | Baseline repeated median (MAD) | Candidate repeated median (MAD) | Speedup | Fresh-process baseline → candidate | Candidate regression |
|---|---:|---:|---:|---:|---:|---:|
| GitHub issue URL | 10 | 2.967 s (0.042 s) | 1.188 s (0.062 s) | 2.496× | 3.247 s → 1.319 s | −59.4% |
| `scout-9` | 8 | 2.889 s (0.049 s) | 1.091 s (0.052 s) | 2.648× | 4.004 s → 1.219 s | −69.5% |
| `quick lane recovery` | 7 | 2.987 s (0.092 s) | 1.136 s (0.073 s) | 2.630× | 2.843 s → 1.073 s | −62.2% |
| `identifier-2500` | 1 | 3.240 s (0.142 s) | 1.131 s (0.043 s) | 2.866× | 3.549 s → 1.150 s | −67.6% |

- Overall median speedup: **2.641×**; median of per-query speedups: **2.639×**; minimum per-query speedup: **2.496×**.
- Worst fresh-process regression: **−59.4%** (candidate faster for every query).
- Gate: ≥1.5× repeated-query median speedup, stable result/metadata equality, and ≤10% fresh-process regression — **PASS**.

## Content-free local-corpus diagnostic

This separate diagnostic compared the baseline and candidate against a local corpus of 101 supported `.jsonl` files (106,467,260 bytes). It ran five randomized paired repetitions per query, each in fresh CLI subprocesses. Comparison stayed in memory; only aggregate counts and timings were emitted. No session identifiers, message text, file paths, or raw match details were emitted or persisted.

Focused URL, issue-ID, phrase, and identifier queries each returned zero hits. Stable result/metadata equality was exact for every pair, but these misses establish timing and path coverage only—not hit-result correctness. Synthetic benchmark cases and unit fixtures cover hit exactness.

| Query class | Hits | Baseline median (MAD) | Candidate median (MAD) | Speedup |
|---|---:|---:|---:|---:|
| URL | 0 | 1.115777 s (0.023885 s) | 0.505647 s (0.004204 s) | 2.207× |
| Issue ID | 0 | 1.076233 s (0.011797 s) | 0.511135 s (0.017992 s) | 2.106× |
| Phrase | 0 | 1.081264 s (0.014404 s) | 0.499373 s (0.005715 s) | 2.165× |
| Identifier | 0 | 1.086148 s (0.018734 s) | 0.502939 s (0.021098 s) | 2.160× |

- Median per-query speedup: **2.1625×**.
- Separate selectivity diagnostic, using generic labels rather than historical user queries: 1 hit **2.103×**, 17 hits **1.329×**, 44 hits **0.947×**, and 60 hits **0.964×**. Stable result/metadata equality was true for every pair.
- Broad/high-hit workloads can be near-neutral or mildly slower; the 44-hit and 60-hit cases were slower than baseline in this sample. These generic diagnostics do not represent historic user queries.
- The OS file cache was not flushed. Fresh CLI subprocesses are not cold physical-storage measurements.
