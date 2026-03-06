import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import (
    _build_fixed_targeting_output_sql,
    _build_compact_targeting_hint,
    _is_client_list_sql,
    _is_sizing_sql,
    _normalize_sql_signature,
    _request_sql_contract_errors,
    _sql_preflight_errors,
)


class EngineGuardrailsTests(unittest.TestCase):
    def test_contract_allows_prospect_branch_when_active_mentioned_elsewhere(self):
        user = (
            "Campaign type: 1-to-1\n"
            "Target: 1. Prospects registered in the last 3 months "
            "2. Skin Caviar clients excluding White Caviar, Pure Gold, Platinum, Life Matrix active clients"
        )
        sql = (
            "SELECT DISTINCT CNT_ID "
            "FROM user_dimsot.CLIENTS_SEGMENT_DURATION "
            "WHERE ACTIVE_TYPO = 'PROSPECT' "
            "AND START_DT >= CURRENT_DATE() - INTERVAL 3 MONTH"
        )
        errors = _request_sql_contract_errors(user, sql)
        self.assertFalse(
            any("Active clients must be derived" in e for e in errors),
            msg=f"Unexpected active-client contract block: {errors}",
        )

    def test_sql_preflight_flags_unqualified_prd_columns_in_trans_scope(self):
        sql = (
            "SELECT DISTINCT CNT_ID "
            "FROM lpg_dwh_prod.TRANS_ALL "
            "WHERE PRD_SUBSEGMENT_V2_D_FINAL IN ('Face Cream')"
        )
        errors = _sql_preflight_errors(sql)
        self.assertTrue(
            any("PRD_* columns are unqualified" in e for e in errors),
            msg=f"Expected product scope error, got: {errors}",
        )

    def test_sql_preflight_flags_typo_columns(self):
        sql = (
            "SELECT DISTINCT CPT_ID "
            "FROM lpg_dwh_prod.TRANS_ALL "
            "WHERE TRC_TYPE = 'SALES'"
        )
        errors = _sql_preflight_errors(sql)
        self.assertTrue(any("TRC_" in e for e in errors), msg=f"Missing TRC typo error: {errors}")
        self.assertTrue(any("CPT_ID" in e for e in errors), msg=f"Missing CPT_ID error: {errors}")

    def test_sql_signature_normalization_collapses_limit_and_whitespace(self):
        q1 = "SELECT CNT_ID FROM lpg_dwh_prod.TRANS_ALL WHERE TRX_TYPE = 'SALES' LIMIT 1000"
        q2 = "  select   cnt_id  from lpg_dwh_prod.TRANS_ALL where trx_type='SALES'   limit 5 "
        self.assertEqual(_normalize_sql_signature(q1), _normalize_sql_signature(q2))

    def test_compact_targeting_hint_builds_group_summary(self):
        user = (
            "Campaign type: 1-to-1\n\n"
            "Target:\n"
            "1. Prospects registered in last 3 months\n"
            "2. Service Collection and/or Complexion in last 12 months without luxury\n"
            "3. Skin Caviar in last 12 months without luxury face cream/serum"
        )
        hint = _build_compact_targeting_hint(user)
        self.assertIsNotNone(hint)
        self.assertIn("Group1:", hint)
        self.assertIn("Group2:", hint)
        self.assertIn("Group3:", hint)

    def test_sizing_sql_detection(self):
        sizing_sql = (
            "SELECT CAMPAIGN, TARGET_GROUP, COUNT(DISTINCT CNT_ID) AS CLIENT_COUNT "
            "FROM clients GROUP BY CAMPAIGN, TARGET_GROUP"
        )
        self.assertTrue(_is_sizing_sql(sizing_sql))
        self.assertFalse(_is_client_list_sql(sizing_sql))

    def test_fixed_targeting_wrapper_contains_output_shape(self):
        clients_sql = (
            "SELECT CNT_ID, TARGET_GROUP, CAMPAIGN "
            "FROM some_clients_cte"
        )
        wrapped = _build_fixed_targeting_output_sql(clients_sql)
        low = wrapped.lower()
        self.assertIn("with clients as", low)
        self.assertIn("output as", low)
        self.assertIn("dim_cnt_contacts", low)
        self.assertIn("sf_clients", low)
        self.assertIn("where cnt_sfcc_account_id is not null", low)


if __name__ == "__main__":
    unittest.main()
