# Scout-19 recent-command scan benchmark

This is a synthetic, sanitized benchmark; it contains no local session IDs,
paths, command arguments, or results.

## Method

- Generated 500 synthetic JSONL session files in one temporary CODEX_HOME.
- Each file contained one session metadata event and one recorded command event.
- Set 20 files to recent modification times and the other 480 to an old mtime;
  event timestamps matched the corresponding recent/old group.
- Ran the same CLI revision with `--format json --limit 1000`, once with the
  default 21-day lookback and once with explicit `--all-history`.
- Measured process wall time with Python `time.perf_counter`; removed the
  temporary corpus automatically when the run ended.

## Results

| Mode | Candidate sessions | Events emitted | Wall time |
| --- | ---: | ---: | ---: |
| Default recent (21d) | 20 / 500 | 20 | 0.280 s |
| Explicit all-history | 500 / 500 | 500 | 0.742 s |

The synthetic default path considered 96% fewer session contents and completed
about 2.6x faster in this run. Filesystem traversal still enumerates candidate
paths; filtering reduces expensive per-session metadata/event scans. This
benchmark does not establish a need for a persistent index and does not model
real corpus I/O variability.
