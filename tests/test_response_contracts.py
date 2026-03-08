import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from planner import parse_queryspec
from response_contracts import apply_response_contract, contract_for_intent


class ResponseContractsTests(unittest.TestCase):
    def test_supportive_close_is_enforced(self):
        qs = parse_queryspec("show rs by region ytd 2025")
        out = apply_response_contract("RS is down 3.2% vs prior period.", qs)
        self.assertIn("happy to help", out.lower())

    def test_product_contract_columns(self):
        qs = parse_queryspec("all face cream products")
        c = contract_for_intent(qs)
        self.assertIn("required_columns", c)
        self.assertIn("collection", c["required_columns"])


if __name__ == "__main__":
    unittest.main()

