import unittest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_components import evaluate_rule_checks


class RuleValidatorTests(unittest.TestCase):
    def _check(self, checks, rule):
        for c in checks:
            if c.get("rule") == rule:
                return c
        return None

    def test_targeting_requires_sf_clients_join(self):
        user = "Build a targeting list for Skin Caviar clients."
        response = """```sql
SELECT CNT_ID FROM lpg_dwh_prod.TRANS_ALL
```"""
        details = evaluate_rule_checks(user, response)
        check = self._check(details["checks"], "targeting_sf_clients_join")
        self.assertIsNotNone(check)
        self.assertFalse(check["passed"])

    def test_trs_requires_transactional_flag(self):
        user = "Compute TRS for last month."
        response = """```sql
SELECT SUM(TRX_SALES_AMOUNT_CHF) AS trs
FROM lpg_dwh_prod.TRANS_ALL
WHERE TRX_DATE BETWEEN DATE_SUB(CURRENT_DATE(), INTERVAL 1 MONTH) AND CURRENT_DATE()
```"""
        details = evaluate_rule_checks(user, response)
        check = self._check(details["checks"], "trs_flag")
        self.assertIsNotNone(check)
        self.assertFalse(check["passed"])

    def test_trs_should_not_force_sales_trx_type(self):
        user = "Compute TRS for last month."
        response = """```sql
SELECT SUM(TRX_SALES_AMOUNT_CHF) AS trs
FROM lpg_dwh_prod.TRANS_ALL
WHERE TRX_TRANSACTIONAL_FLAG = 1
  AND TRX_TYPE = 'SALES'
```"""
        details = evaluate_rule_checks(user, response)
        check = self._check(details["checks"], "trs_no_trx_type_sales_filter")
        self.assertIsNotNone(check)
        self.assertFalse(check["passed"])

    def test_crs_should_not_force_sales_trx_type(self):
        user = "Compute CRS for last month."
        response = """```sql
SELECT SUM(TRX_SALES_AMOUNT_CHF) AS crs
FROM lpg_dwh_prod.TRANS_ALL
WHERE TRX_CNT_CAPTURED = 'Captured'
  AND TRX_TYPE = 'SALES'
```"""
        details = evaluate_rule_checks(user, response)
        check = self._check(details["checks"], "crs_no_trx_type_sales_filter")
        self.assertIsNotNone(check)
        self.assertFalse(check["passed"])

    def test_acs_denominator_rule_detected(self):
        user = "What is ACS for YTD?"
        response = """```sql
SELECT SUM(TRX_SALES_AMOUNT_CHF) / COUNT(DISTINCT CNT_ID) AS acs
FROM lpg_dwh_prod.TRANS_ALL
WHERE TRX_TYPE = 'SALES'
```"""
        details = evaluate_rule_checks(user, response)
        check = self._check(details["checks"], "acs_denominator_distinct_clients")
        self.assertIsNotNone(check)
        self.assertTrue(check["passed"])
        spend_scope = self._check(details["checks"], "acs_total_spend_all_trx_types")
        self.assertIsNotNone(spend_scope)
        self.assertFalse(spend_scope["passed"])

    def test_atv_requires_all_trx_type_spend_scope(self):
        user = "What is ATV for YTD?"
        response = """```sql
SELECT
  SUM(TRX_SALES_AMOUNT_CHF) / COUNT(DISTINCT CONCAT(STR_POS_ID, '-', CAST(TRX_DATE AS STRING))) AS atv
FROM lpg_dwh_prod.TRANS_ALL
WHERE TRX_TYPE = 'SALES'
```"""
        details = evaluate_rule_checks(user, response)
        spend_scope = self._check(details["checks"], "atv_total_spend_all_trx_types")
        self.assertIsNotNone(spend_scope)
        self.assertFalse(spend_scope["passed"])

    def test_yoy_requires_computed_percentage_not_formula_prompt(self):
        user = "Calculate YoY retail sales for Sep YTD 2025 vs 2024 by region."
        response = (
            "Here are totals by region. To calculate YoY%, you can use the following formula for each region: "
            "(Sales2025 - Sales2024) / Sales2024 * 100."
        )
        details = evaluate_rule_checks(user, response)
        yoy = self._check(details["checks"], "yoy_percentage_provided")
        self.assertIsNotNone(yoy)
        self.assertFalse(yoy["passed"])

    def test_crs_rate_requested_must_be_provided(self):
        user = "Run RS by region and also calculate CRS rate."
        response = "Here are RS and CRS totals by region."
        details = evaluate_rule_checks(user, response)
        crs_rate = self._check(details["checks"], "crs_rate_provided")
        self.assertIsNotNone(crs_rate)
        self.assertFalse(crs_rate["passed"])


if __name__ == "__main__":
    unittest.main()
