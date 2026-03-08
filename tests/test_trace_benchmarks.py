import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarking import evaluate_regression, summarize_traces


class TraceBenchmarkTests(unittest.TestCase):
    def _write_trace(self, rows):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        p = Path(path)
        p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        return str(p)

    def test_summarize_traces_computes_p95(self):
        path = self._write_trace(
            [
                {"tool_name": "execute_read_only_query", "status": "success", "latency_ms": 100},
                {"tool_name": "execute_read_only_query", "status": "success", "latency_ms": 300},
                {"tool_name": "get_schema", "status": "error", "latency_ms": 200},
            ]
        )
        summary = summarize_traces(path)
        self.assertEqual(summary["total_entries"], 3)
        self.assertGreater(summary["p95_latency_ms"], 0)
        self.assertIn("execute_read_only_query", summary["tool_counts"])

    def test_regression_threshold(self):
        path = self._write_trace(
            [
                {"tool_name": "a", "status": "success"},
                {"tool_name": "b", "status": "error"},
                {"tool_name": "c", "status": "success"},
            ]
        )
        result = evaluate_regression(path, error_rate_threshold=0.5)
        self.assertTrue(result["pass"])


if __name__ == "__main__":
    unittest.main()

