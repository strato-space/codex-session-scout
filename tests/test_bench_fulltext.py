import importlib.machinery
import importlib.util
from pathlib import Path
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks/bench_fulltext.py"
LOADER = importlib.machinery.SourceFileLoader("bench_fulltext_test_module", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
BENCH = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(BENCH)


class FullTextBenchmarkProjectionTests(unittest.TestCase):
    def test_stable_result_record_includes_nickname_and_excludes_dynamic_age(self):
        record = {
            "id": "sanitized-session-id",
            "title": "Synthetic session",
            "agent_type": "explore",
            "agent_nickname": "Scout",
            "status": "completed",
            "age": "1h",
            "live_age": "59m",
        }
        changed_age = {**record, "age": "2h", "live_age": "1h59m"}

        projection = getattr(BENCH, "stable_result_record", None)
        self.assertTrue(callable(projection), "benchmark must define stable_result_record(record)")
        stable = projection(record)
        self.assertIn("agent_nickname", stable)
        self.assertEqual(stable["agent_nickname"], "Scout")
        self.assertNotIn("age", stable)
        self.assertNotIn("live_age", stable)
        self.assertEqual(stable, projection(changed_age))


if __name__ == "__main__":
    unittest.main()
