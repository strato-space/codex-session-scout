#!/usr/bin/env python3
"""Reproducible sanitized local FTS-vs-scan microbenchmark."""
import importlib.machinery, importlib.util, json, platform, sqlite3, statistics, sys, tempfile, time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-session-scout/scripts/codex-session-scout"
loader = importlib.machinery.SourceFileLoader("scout_bench", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
SCOUT = importlib.util.module_from_spec(spec); loader.exec_module(SCOUT)

with tempfile.TemporaryDirectory(prefix="scout-index-bench-") as temp:
    root = Path(temp); sessions = root / "sessions"; sessions.mkdir()
    files = []
    for i in range(300):
        path = sessions / f"session-{i:04}.jsonl"
        text = f'{{"session":"sanitized-{i:04}","message":"common sanitized filler {"rare-marker" if i % 30 == 0 else "ordinary"}"}}\n'
        path.write_text(text, encoding="utf-8"); files.append(path)
    db = SCOUT._open_index(root / "index.sqlite")
    for i, path in enumerate(files):
        SCOUT._index_source_file(db, "bench", "session", "live", path, session_id=f"sanitized-{i:04}")
    db.commit()
    query = "rare-marker"
    def scan():
        return {p.name for p in files if query in p.read_text(encoding="utf-8")}
    def indexed():
        return {r[0] for r in db.execute("SELECT source_path FROM docs WHERE docs MATCH ? AND profile=?", ('"rare-marker"', "bench"))}
    scan_results, index_results = scan(), indexed()
    assert scan_results == {Path(p).name for p in index_results}
    scan_times=[]; indexed_times=[]
    for _ in range(9):
        start=time.perf_counter(); scan(); scan_times.append(time.perf_counter()-start)
        start=time.perf_counter(); indexed(); indexed_times.append(time.perf_counter()-start)
    sm=statistics.median(scan_times); im=statistics.median(indexed_times)
    print(json.dumps({"python":sys.version.split()[0],"platform":platform.platform(),"sqlite":sqlite3.sqlite_version,
      "corpus_files":len(files),"matches":len(scan_results),"scan_median_ms":round(sm*1000,3),
      "indexed_median_ms":round(im*1000,3),"speedup":round(sm/im,2),"result_sets_equal":True},indent=2))
    db.close()
