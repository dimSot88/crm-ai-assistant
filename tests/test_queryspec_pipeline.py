import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from planner import INTENT_KPI, INTENT_PRODUCT_DISCOVERY, INTENT_TARGETING, build_logical_plan, parse_queryspec


class QuerySpecPipelineTests(unittest.TestCase):
    def test_parse_kpi_queryspec(self):
        qs = parse_queryspec("Show RS and CRS by region for YTD 2025")
        self.assertEqual(qs.intent, INTENT_KPI)
        self.assertIn("RS", qs.measures)
        self.assertIn("CRS", qs.measures)
        self.assertEqual(qs.grain, "region")
        self.assertTrue(qs.timeframe)

    def test_parse_targeting_queryspec(self):
        qs = parse_queryspec("Build a targeting audience for active clients")
        self.assertEqual(qs.intent, INTENT_TARGETING)
        self.assertEqual(qs.audience_type, "active_clients")
        self.assertIn("timeframe", qs.missing_required_slots())

    def test_logical_plan_for_product_discovery(self):
        qs = parse_queryspec("List all face cream products")
        self.assertEqual(qs.intent, INTENT_PRODUCT_DISCOVERY)
        lp = build_logical_plan(qs)
        self.assertEqual(lp.query_family, "product_lookup")
        self.assertIn("lpg_dwh_prod.PRODUCTS_ALL_LP", lp.required_tables)


if __name__ == "__main__":
    unittest.main()

