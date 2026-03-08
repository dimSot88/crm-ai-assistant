import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from planner import build_logical_plan, parse_queryspec
from sql_compiler import compile_sql_payload, deterministic_preflight_validate


class SqlCompilerTests(unittest.TestCase):
    def test_compile_product_lookup_ready(self):
        qs = parse_queryspec("all face cream products")
        lp = build_logical_plan(qs)
        payload = compile_sql_payload(qs, lp)
        self.assertIn("select", payload["sql"].lower())
        self.assertTrue(payload["ready"], msg=str(payload["preflight_errors"]))

    def test_preflight_blocks_write_keyword(self):
        qs = parse_queryspec("show rs by region ytd 2025")
        lp = build_logical_plan(qs)
        errors = deterministic_preflight_validate("DROP TABLE x", lp)
        self.assertTrue(any("write/DDL" in e for e in errors))


if __name__ == "__main__":
    unittest.main()

