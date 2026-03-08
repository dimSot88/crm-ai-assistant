import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from semantic_registry import get_kpi_contract, load_semantic_registry, resolve_term


class SemanticRegistryTests(unittest.TestCase):
    def test_load_registry_has_core_keys(self):
        reg = load_semantic_registry(force_reload=True)
        self.assertIn("product_columns", reg)
        self.assertIn("kpi_contracts", reg)
        self.assertIn("synonyms", reg)
        self.assertIn("active_client_contract", reg)

    def test_resolve_term_face_cream(self):
        r = resolve_term("face cream")
        self.assertTrue(r["resolved"])
        self.assertEqual(r["mapping"]["column"], "PRD_SUBSEGMENT_V2_D_FINAL")

    def test_get_kpi_contract_crs(self):
        contract = get_kpi_contract("crs")
        self.assertIn("required_filters", contract)
        self.assertTrue(any("TRX_CNT_CAPTURED" in x for x in contract["required_filters"]))

    def test_resolve_term_samples_maps_to_prd_category_29_30(self):
        r = resolve_term("samples")
        self.assertTrue(r["resolved"])
        self.assertEqual(r["mapping"]["column"], "PRD_CATEGORY")
        self.assertEqual(r["mapping"]["operator"], "IN")
        self.assertEqual(r["mapping"]["values"], ["29", "30"])

    def test_acs_contract_requires_captured_active_clients(self):
        acs = get_kpi_contract("acs")
        self.assertIn("required_active_client_filters", acs)
        self.assertTrue(any("TRX_CNT_CAPTURED" in x for x in acs["required_active_client_filters"]))
        self.assertIn("required_steps", acs)
        self.assertTrue(any("scope_captured_numerator_to_active_clients" in x for x in acs["required_steps"]))


if __name__ == "__main__":
    unittest.main()

