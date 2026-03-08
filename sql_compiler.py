"""
Template-driven SQL compiler by query family.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

from planner import LogicalPlan, QuerySpec
from tools import normalize_table


def _safe_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _compile_product_lookup(query_spec: QuerySpec) -> str:
    limit = 200
    return (
        "SELECT\n"
        "  PRD_PGR_D_2 AS collection,\n"
        "  PRD_SUBSEGMENT_V2_D_FINAL AS subsegment,\n"
        "  PRD_SPGR_D_LVL2_WO_VOLUME AS product_name\n"
        "FROM lpg_dwh_prod.PRODUCTS_ALL_LP\n"
        "WHERE 1=1\n"
        "GROUP BY 1,2,3\n"
        f"LIMIT {limit}"
    )


def _compile_kpi_trend(query_spec: QuerySpec) -> str:
    timeframe = query_spec.timeframe or "r12m"
    grain = (query_spec.grain or "region").lower()
    region_select = "S.STR_REGION AS grain_value" if grain == "region" else "T.STR_POS_ID AS grain_value"
    join_store = "LEFT JOIN lpg_dwh_prod.STORES_ALL AS S ON T.STR_POS_ID = S.STR_POS_ID"
    return (
        "WITH base AS (\n"
        "  SELECT\n"
        f"    {region_select},\n"
        "    SUM(T.TRX_SALES_AMOUNT_CHF) AS rs,\n"
        "    SUM(CASE WHEN T.TRX_CNT_CAPTURED = 'Captured' THEN T.TRX_SALES_AMOUNT_CHF ELSE 0 END) AS crs\n"
        "  FROM lpg_dwh_prod.TRANS_ALL AS T\n"
        f"  {join_store}\n"
        "  WHERE 1=1\n"
        f"    -- timeframe: {timeframe}\n"
        "  GROUP BY 1\n"
        ")\n"
        "SELECT grain_value, rs, crs,\n"
        "  CASE WHEN rs = 0 THEN NULL ELSE crs / rs END AS crs_rate\n"
        "FROM base\n"
        "ORDER BY rs DESC\n"
        "LIMIT 200"
    )


def _compile_targeting_cohort(query_spec: QuerySpec) -> str:
    timeframe = query_spec.timeframe or "r12m"
    return (
        "WITH clients AS (\n"
        "  SELECT DISTINCT T.CNT_ID,\n"
        "    'Default Campaign' AS CAMPAIGN,\n"
        "    'Target Group A' AS TARGET_GROUP\n"
        "  FROM lpg_dwh_prod.TRANS_ALL AS T\n"
        "  WHERE T.TRX_TYPE = 'SALES'\n"
        f"    -- timeframe: {timeframe}\n"
        ")\n"
        "SELECT CAMPAIGN, TARGET_GROUP, COUNT(DISTINCT CNT_ID) AS CLIENT_COUNT\n"
        "FROM clients\n"
        "GROUP BY 1,2\n"
        "ORDER BY CLIENT_COUNT DESC"
    )


def compile_sql_from_template(query_spec: QuerySpec, logical_plan: LogicalPlan) -> str:
    family = logical_plan.query_family
    if family == "product_lookup":
        return _compile_product_lookup(query_spec)
    if family == "kpi_trend":
        return _compile_kpi_trend(query_spec)
    if family == "targeting_cohort":
        return _compile_targeting_cohort(query_spec)
    return (
        "SELECT CNT_ID\n"
        "FROM lpg_dwh_prod.TRANS_ALL\n"
        "LIMIT 100"
    )


def deterministic_preflight_validate(sql: str, logical_plan: LogicalPlan) -> List[str]:
    errors: List[str] = []
    s = (sql or "").strip()
    if not s:
        return ["SQL is empty."]
    if not s.lower().startswith(("select", "with")):
        errors.append("Only SELECT/CTE SQL is allowed.")
    if re.search(r"\b(insert|update|delete|drop|create|alter|merge|truncate)\b", s, flags=re.IGNORECASE):
        errors.append("Detected write/DDL statement keyword.")
    refs = re.findall(r"(?:from|join)\s+`?([a-zA-Z0-9_.\-]+)`?", s, flags=re.IGNORECASE)
    for ref in refs:
        if normalize_table(ref) is None and ref not in logical_plan.required_tables:
            errors.append(f"Table is not in whitelist or logical plan: {ref}")
    for required_column in logical_plan.required_columns:
        if required_column.lower() not in s.lower():
            # Warning-level checks are surfaced as errors here to stay deterministic.
            errors.append(f"Missing expected plan column in SQL: {required_column}")
    return errors


def compile_sql_payload(query_spec: QuerySpec, logical_plan: LogicalPlan) -> Dict[str, Any]:
    sql = compile_sql_from_template(query_spec, logical_plan)
    errors = deterministic_preflight_validate(sql, logical_plan)
    return {
        "query_family": logical_plan.query_family,
        "sql": sql,
        "preflight_errors": errors,
        "ready": len(errors) == 0,
    }

