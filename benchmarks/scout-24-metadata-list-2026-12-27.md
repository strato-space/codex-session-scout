# Scout-24 metadata-filtered list benchmark (2026-12-27)

Reproduce with:

```sh
python3 benchmarks/bench_metadata_list.py
```

The harness creates 2,000 sanitized JSONL session fixtures in a temporary
directory, explicitly builds a local metadata index with `index metadata-update`,
and runs five raw and five indexed queries for each of `--cwd` and `--repo`. Each mode calls the
current `collect_sessions` implementation used by the CLI. The benchmark checks
exact result-ID parity and records candidates, matching sessions, `session_info`
header parses, filesystem freshness stats, and median elapsed time. It does not
read any user session files or depend on a real repository.

Recorded on Python 3.9.6, macOS 13.7.8, x86_64:

| Filter | Raw candidates | Indexed candidates / matches | Raw header reads | Indexed header reads | File/directory stat checks | Raw median | Indexed median |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `cwd` | 2,000 | 10 | 2,000 | 10 | 4,002 | 781.467 ms | 122.517 ms |
| `repo` | 2,000 | 10 | 2,000 | 10 | 4,002 | 777.210 ms | 118.551 ms |

Both filters returned identical result IDs in raw and indexed modes. Indexed
queries make two full stat passes over every session file and traversed
directory to detect changed nonmatches and additions/deletions, including
changes during candidate selection; the reduced header-read count is the
measured candidate-narrowing effect. This warm synthetic microbenchmark excludes index
build time and does not model real transcript sizes, cold storage, filesystem
timestamp behavior, or concurrent changes. Timings are fixture and machine
specific, not a production latency guarantee.
