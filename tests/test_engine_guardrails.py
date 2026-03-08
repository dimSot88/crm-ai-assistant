import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import (
    _build_fixed_targeting_output_sql,
    _build_compact_targeting_hint,
    _coherence_guard_response,
    _enforce_business_friendly_output,
    _enforce_table_only_output,
    _ensure_targeting_security_notice,
    _is_client_list_sql,
    _is_sizing_sql,
    _needs_product_value_check,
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
        self.assertFalse(
            any("captured only" in e.lower() for e in errors),
            msg=f"Unexpected captured-only block for prospect branch: {errors}",
        )

    def test_active_clients_contract_requires_captured_filter(self):
        user = "active clients by region for 2025"
        sql = (
            "SELECT STR_REGION, COUNT(DISTINCT CNT_ID) AS active_clients "
            "FROM lpg_dwh_prod.TRANS_ALL "
            "WHERE TRX_TYPE = 'SALES' "
            "GROUP BY STR_REGION"
        )
        errors = _request_sql_contract_errors(user, sql)
        self.assertTrue(
            any("captured only" in e.lower() for e in errors),
            msg=f"Expected captured-only active client guardrail, got: {errors}",
        )

    def test_acs_rejects_captured_numerator_not_scoped_to_active_clients(self):
        user = "ACS for 2025 by region"
        sql = (
            "WITH base_trans AS ("
            " SELECT CNT_ID, TRX_TYPE, TRX_CNT_CAPTURED, TRX_SALES_AMOUNT_CHF, STR_REGION "
            " FROM some_table ), "
            "active_clients_region AS ("
            " SELECT STR_REGION, CNT_ID FROM base_trans WHERE TRX_TYPE = 'SALES' GROUP BY STR_REGION, CNT_ID), "
            "captured_spend_region AS ("
            " SELECT STR_REGION, CNT_ID, SUM(TRX_SALES_AMOUNT_CHF) AS CRS_CHF "
            " FROM base_trans WHERE TRX_CNT_CAPTURED = 'Captured' GROUP BY STR_REGION, CNT_ID ) "
            "SELECT a.STR_REGION, SAFE_DIVIDE(SUM(c.CRS_CHF), COUNT(DISTINCT a.CNT_ID)) AS ACS_CHF "
            "FROM active_clients_region a LEFT JOIN captured_spend_region c "
            "ON a.STR_REGION = c.STR_REGION AND a.CNT_ID = c.CNT_ID "
            "GROUP BY a.STR_REGION"
        )
        errors = _request_sql_contract_errors(user, sql)
        self.assertTrue(
            any("numerator must be crs of active clients" in e.lower() for e in errors),
            msg=f"Expected active-scoped numerator error, got: {errors}",
        )

    def test_acs_accepts_captured_numerator_scoped_to_active_clients(self):
        user = "ACS for 2025 by region"
        sql = (
            "WITH active_clients AS ("
            " SELECT DISTINCT CNT_ID, STR_REGION FROM some_table "
            " WHERE TRX_TYPE = 'SALES' AND TRX_CNT_CAPTURED = 'Captured'), "
            "captured_active AS ("
            " SELECT b.STR_REGION, b.CNT_ID, SUM(b.TRX_SALES_AMOUNT_CHF) AS CRS_CHF "
            " FROM some_table b "
            " JOIN active_clients a ON b.CNT_ID = a.CNT_ID AND b.STR_REGION = a.STR_REGION "
            " WHERE b.TRX_CNT_CAPTURED = 'Captured' GROUP BY b.STR_REGION, b.CNT_ID ) "
            "SELECT STR_REGION, SAFE_DIVIDE(SUM(CRS_CHF), COUNT(DISTINCT CNT_ID)) AS ACS "
            "FROM captured_active GROUP BY STR_REGION"
        )
        errors = _request_sql_contract_errors(user, sql)
        self.assertFalse(
            any("numerator must be crs of active clients" in e.lower() for e in errors),
            msg=f"Unexpected scoped numerator error: {errors}",
        )

    def test_acs_accepts_active_base_scoping_pattern(self):
        user = "active clients, crs, acs and atv for 2025 per region"
        sql = (
            "WITH tx AS (SELECT STR_REGION, CNT_ID, TRX_TYPE, TRX_CNT_CAPTURED, TRX_SALES_AMOUNT_CHF FROM x), "
            "active_base AS (SELECT DISTINCT STR_REGION, CNT_ID FROM tx WHERE TRX_TYPE='SALES' AND TRX_CNT_CAPTURED='Captured'), "
            "crs_active AS (SELECT t.STR_REGION, SUM(t.TRX_SALES_AMOUNT_CHF) AS CRS "
            "FROM tx t JOIN active_base a ON t.STR_REGION=a.STR_REGION AND t.CNT_ID=a.CNT_ID "
            "WHERE t.TRX_CNT_CAPTURED='Captured' GROUP BY t.STR_REGION) "
            "SELECT STR_REGION, CRS FROM crs_active"
        )
        errors = _request_sql_contract_errors(user, sql)
        self.assertFalse(
            any("scoped to active clients" in e.lower() for e in errors),
            msg=f"Unexpected false-positive active scoping error: {errors}",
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

    def test_enforce_table_output_converts_pipe_bullets(self):
        response = (
            "Here are 2025 ACS, ATV, and CRS per region (CHF):\n\n"
            "Region | CRS | ACS | ATV\n"
            "- APAC | 10 | 2 | 3\n"
            "- EMEA | 11 | 2.2 | 3.1"
        )
        out = _enforce_table_only_output("show kpis by region", response)
        self.assertIn("| Region | CRS | ACS | ATV |", out)
        self.assertIn("| APAC | 10 | 2 | 3 |", out)

    def test_enforce_table_output_keeps_plain_text_when_no_rows(self):
        response = "Before I proceed, please confirm your timeframe."
        out = _enforce_table_only_output("help me", response)
        self.assertEqual(out, response)

    def test_coherence_guard_blocks_abusive_off_topic_input(self):
        out = _coherence_guard_response("go fuck your self")
        self.assertIsNotNone(out)
        self.assertIn("CRM analytics", out)

    def test_coherence_guard_allows_valid_analytics_input(self):
        out = _coherence_guard_response("active clients by region for 2025")
        self.assertIsNone(out)

    def test_business_friendly_output_strips_technical_details(self):
        response = (
            "Table: lpg_dwh_prod.PRODUCTS_ALL_LP\n"
            "Key columns: PRD_ID, PRD_PGR_D_2\n"
            "This table stores product hierarchy for CRM reporting."
        )
        out = _enforce_business_friendly_output("give a short description of product table", response)
        self.assertNotIn("lpg_dwh_prod.PRODUCTS_ALL_LP", out)
        self.assertNotIn("PRD_ID", out)
        self.assertIn("CRM reporting", out)

    def test_product_value_check_does_not_trigger_on_hierarchy_mapping_question(self):
        self.assertFalse(
            _needs_product_value_check("which collections belong to luxury tiers"),
            msg="Hierarchy/mapping questions should not require exact product clarification.",
        )

    def test_product_value_check_uses_token_match_for_rs_not_substring(self):
        self.assertFalse(
            _needs_product_value_check("explain tiers and collections"),
            msg="Substring like 'tiers' must not trigger RS KPI cue.",
        )

    def test_targeting_security_notice_is_added_once(self):
        base = "I prepared the requested audience sizing."
        out = _ensure_targeting_security_notice(base)
        self.assertIn("client-level targeting export is currently disabled in chat", out.lower())
        out2 = _ensure_targeting_security_notice(out)
        self.assertEqual(out, out2)


if __name__ == "__main__":
    unittest.main()
