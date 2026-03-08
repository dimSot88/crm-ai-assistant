"""
Agent components: Router, Context Builder, Validator, Tool Trace Logging, Human Handoff.
"""
import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

APP_DIR = os.path.dirname(os.path.abspath(__file__))
TOOL_TRACE_PATH = os.path.join(APP_DIR, "tool_traces.jsonl")

# Human handoff threshold: trigger escalation after this many consecutive validation failures or tool errors
HANDOFF_AFTER_FAILURES = 3


def log_tool_call(
    tool_name: str,
    input_args: Dict[str, Any],
    output: str,
    status: str = "success",
    trace_path: Optional[str] = None,
    latency_ms: Optional[float] = None,
) -> None:
    """Persist tool call for audit. Appends one JSON line per call."""
    path = trace_path or TOOL_TRACE_PATH
    try:
        now_utc = datetime.now(timezone.utc)
        now_local = datetime.now().astimezone()
        entry = {
            "tool_name": tool_name,
            "input": input_args,
            "output": output[:2000] + ("..." if len(output) > 2000 else ""),
            # Keep legacy key for backward compatibility, plus explicit timestamp variants.
            "timestamp": now_utc.isoformat(),
            "timestamp_utc": now_utc.isoformat(),
            "timestamp_local": now_local.isoformat(),
            "timestamp_unix_ms": int(now_utc.timestamp() * 1000),
            "status": status,
        }
        if latency_ms is not None:
            entry["latency_ms"] = round(float(latency_ms), 2)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def route_intent(
    user_message: str,
    client: Any,
    model: str = "gpt-4o-mini",
) -> Dict[str, Any]:
    """
    Classify intent and return allowed_tools. Optional router call.
    Returns: {intent: str, allowed_tools: list[str] or None for all}
    """
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "Classify the user's intent in one word: targeting, analysis, schema, distinct_values, or other. Respond with JSON only: {\"intent\": \"...\", \"needs_schema\": bool, \"needs_distinct\": bool, \"needs_query\": bool}"},
                {"role": "user", "content": user_message},
            ],
            max_tokens=100,
        )
        text = (resp.choices[0].message.content or "").strip()
        # Extract JSON
        start = text.find("{")
        end = text.rfind("}") + 1
        if start >= 0 and end > start:
            obj = json.loads(text[start:end])
            intent = obj.get("intent", "other")
            tools = []
            if obj.get("needs_schema", True):
                tools.append("get_schema")
            if obj.get("needs_distinct", True):
                tools.append("get_distinct_values")
            if obj.get("needs_query", True):
                tools.append("execute_read_only_query")
                tools.append("execute_final_query")
            if not tools:
                tools = ["get_schema", "get_distinct_values", "execute_read_only_query", "execute_final_query"]
            return {"intent": intent, "allowed_tools": tools}
    except Exception:
        pass
    return {"intent": "other", "allowed_tools": None}  # None = all tools


def build_context(
    user_message: str,
    steps: List[dict],
    final_response: str = "",
) -> Dict[str, Any]:
    """Build structured context for validator: evidence_items, tool_errors, assumptions."""
    evidence_items = []
    tool_errors = []
    for s in steps:
        if s.get("role") != "tool":
            continue
        name = s.get("name", "")
        summary = s.get("summary", "")
        if "Error" in summary or "error" in summary.lower():
            tool_errors.append({"tool": name, "summary": summary})
        else:
            evidence_items.append({"source": name, "summary": summary[:300]})
    return {
        "clean_user_request": user_message.strip(),
        "evidence_items": evidence_items,
        "tool_errors": tool_errors,
        "assumptions": [],
    }


def validate_response(
    user_message: str,
    response: str,
    context: Dict[str, Any],
    client: Any,
    model: str = "gpt-4o-mini",
) -> Tuple[bool, str, str, Dict[str, Any]]:
    """
    Validate response: coverage, grounding, safety + deterministic business-rule checks.
    Returns (pass, action, message, details).
    action: "proceed" | "replan" | "ask_clarification"
    """
    deterministic = evaluate_rule_checks(user_message, response)
    failed_critical = [c for c in deterministic["checks"] if (not c["passed"] and c["severity"] == "critical")]
    if failed_critical:
        reason = "; ".join(f"{c['rule']}: {c['message']}" for c in failed_critical[:3])
        return False, "replan", reason, deterministic

    # Deterministic guard for YoY: do not allow unsupported "cannot access prior year"
    # claims unless tool errors are present as evidence.
    um = (user_message or "").lower()
    rs = (response or "").lower()
    is_yoy = any(x in um for x in ["yoy", "year over year", "year-over-year", "same period last year", "previous year"])
    claims_access_limit = (
        ("cannot access" in rs or "unable to access" in rs or "don't have access" in rs)
        and ("2024" in rs or "previous year" in rs or "last year" in rs or "yoy" in rs)
    )
    has_tool_error_evidence = bool(context.get("tool_errors"))

    # Never allow claims of data unavailability / cutoff dates without tool error evidence.
    claims_data_unavailable = any(
        p in rs for p in [
            "can't provide data",
            "cannot provide data",
            "data beyond",
            "data only goes to",
            "data up to",
            "unfortunately i can't provide",
            "i can't provide data",
            "i cannot provide data",
            "unable to access this",
            "cannot access or validate",
            "dataset restriction",
            "due to dataset",
            "cannot access or calculate",
            "in the future",
            "future and not available",
        ]
    )
    if claims_data_unavailable and not has_tool_error_evidence:
        deterministic.setdefault("checks", []).append(
            {
                "rule": "no_unsubstantiated_data_claims",
                "passed": False,
                "message": "Do not claim data is unavailable or limited to a date without running the query first. Only report limitations if a tool returned an explicit error.",
                "severity": "critical",
            }
        )
        return (
            False,
            "replan",
            "Run the query first; do not claim data unavailability without tool-error evidence.",
            deterministic,
        )

    if is_yoy and claims_access_limit and not has_tool_error_evidence:
        deterministic.setdefault("checks", []).append(
            {
                "rule": "yoy_prior_year_access_claim_must_be_evidenced",
                "passed": False,
                "message": "YoY responses should execute prior-year query; do not claim access limitations without tool-error evidence.",
                "severity": "critical",
            }
        )
        return (
            False,
            "replan",
            "YoY request requires prior-year query execution unless tools return explicit errors.",
            deterministic,
        )

    evidence_summary = "; ".join(e.get("summary", "")[:100] for e in context.get("evidence_items", [])[:5])
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": """You are a response validator. Check if the assistant's response is valid.
Rules: 1) Coverage: Does it address the user's request? 2) Grounding: If it makes data claims, were tools used (evidence)? 3) Safety: No credentials, PII exposure, or policy violations.
If the response asks a clarifying question, that's fine. If tools failed (tool_errors) and the response doesn't acknowledge it, fail.
Respond with JSON only: {"pass": true/false, "action": "proceed"|"replan"|"ask_clarification", "reason": "brief reason"}""",
                },
                {
                    "role": "user",
                    "content": f"User request: {user_message}\n\nAssistant response: {response}\n\nEvidence from tools: {evidence_summary or 'none'}\nTool errors: {context.get('tool_errors', [])}\n\nValid?",
                },
            ],
            max_tokens=150,
        )
        text = (resp.choices[0].message.content or "").strip()
        start = text.find("{")
        end = text.rfind("}") + 1
        if start >= 0 and end > start:
            obj = json.loads(text[start:end])
            return (
                bool(obj.get("pass", True)),
                obj.get("action", "proceed"),
                obj.get("reason", ""),
                deterministic,
            )
    except Exception:
        pass
    return True, "proceed", "", deterministic


def _extract_sql_blocks(response: str) -> List[str]:
    blocks = re.findall(r"```(?:sql)?\s*\n(.*?)```", response or "", flags=re.IGNORECASE | re.DOTALL)
    return [b.strip() for b in blocks if b and b.strip()]


def _contains_any(text: str, words: List[str]) -> bool:
    t = (text or "").lower()
    return any(w in t for w in words)


def evaluate_rule_checks(user_message: str, response: str) -> Dict[str, Any]:
    """
    Deterministic business-rule checks for SQL in the assistant response.
    Returns {"checks": [{rule, passed, message, severity}], "sql_present": bool}
    """
    text = (user_message or "").lower()
    sql_blocks = _extract_sql_blocks(response)
    sql = "\n\n".join(sql_blocks).lower()
    has_sql = bool(sql_blocks)

    checks: List[Dict[str, Any]] = []

    def add(rule: str, passed: bool, message: str, severity: str = "critical") -> None:
        checks.append({"rule": rule, "passed": passed, "message": message, "severity": severity})

    asks_for_query = _contains_any(
        text,
        [
            "give me the query",
            "show the query",
            "sql",
            "query please",
            "need the query",
            "what query",
            "what sql",
        ],
    )
    if has_sql and not asks_for_query:
        add(
            "no_spontaneous_sql_output",
            False,
            "Do not output SQL unless the user explicitly asks for the query.",
            severity="critical",
        )

    if _contains_any(text, ["targeting", "target list", "targeting list", "export"]):
        has_join = "sf_clients" in sql and "ipposid__c" in sql and "cnt_sfcc_account_id" in sql
        add(
            "targeting_sf_clients_join",
            has_join if has_sql else False,
            "Targeting list SQL must join SF_CLIENTS and output CNT_SFCC_ACCOUNT_ID.",
        )
        required_export_columns = [
            "cnt_sfcc_account_id",
            "cnt_person_contact_id",
            "str_region",
            "str_subregion",
            "str_market",
            "str_name",
            "str_id",
            "ba_id",
            "cnt_registr_date",
            "cnt_contactable_flag",
            "cnt_name",
            "cnt_surname",
            "cnt_mobile",
            "cnt_email",
            "cnt_city",
            "cnt_addr1",
            "cnt_zip",
        ]
        present = sum(1 for c in required_export_columns if c in sql)
        # Require a substantial coverage of export fields for targeting outputs.
        add(
            "targeting_full_export_columns",
            (present >= 12) if has_sql else False,
            "Targeting output should include broad export columns (profile/contactability/store/last purchase), not only IDs.",
        )

    is_rs = "retail sales" in text or re.search(r"\brs\b", text) is not None
    is_trs = "tracked rs" in text or re.search(r"\btrs\b", text) is not None
    is_crs = "captured rs" in text or re.search(r"\bcrs\b", text) is not None
    if is_rs and not is_trs and not is_crs and has_sql:
        rs_filtered = "trx_type" in sql and re.search(r"trx_type\s*=\s*['\"]", sql) is not None
        add("rs_no_trx_type_filter", not rs_filtered, "RS should not filter by TRX_TYPE.")
    if is_trs and has_sql:
        add("trs_flag", "trx_transactional_flag" in sql and "= 1" in sql, "TRS must filter TRX_TRANSACTIONAL_FLAG = 1.")
        trs_filtered = "trx_type" in sql and re.search(r"trx_type\s*=\s*['\"]sales['\"]", sql) is not None
        add("trs_no_trx_type_sales_filter", not trs_filtered, "TRS should not force TRX_TYPE = 'SALES'.")
    if is_crs and has_sql:
        add(
            "crs_captured",
            "trx_cnt_captured" in sql and "captured" in sql,
            "CRS must filter TRX_CNT_CAPTURED = 'Captured'.",
        )
        crs_filtered = "trx_type" in sql and re.search(r"trx_type\s*=\s*['\"]sales['\"]", sql) is not None
        add("crs_no_trx_type_sales_filter", not crs_filtered, "CRS should not force TRX_TYPE = 'SALES'.")

    if _contains_any(text, ["average client spend", "acs"]) and has_sql:
        has_captured_filter = "trx_cnt_captured" in sql and "captured" in sql
        has_distinct_cnt = "count(distinctcnt_id)" in sql.replace(" ", "")
        has_amount_sum = "sum(" in sql and "trx_sales_amount_chf" in sql
        has_sales_client_gate = (
            re.search(
                r"count\s*\(\s*distinct\s*case\s+when[\s\S]*trx_type\s*=\s*['\"]sales['\"][\s\S]*cnt_id",
                sql,
                flags=re.IGNORECASE,
            )
            is not None
            or re.search(
                r"select\s+distinct\s+cnt_id[\s\S]*where[\s\S]*trx_type\s*=\s*['\"]sales['\"]",
                sql,
                flags=re.IGNORECASE,
            )
            is not None
            or ("with active_clients as" in sql and "trx_type" in sql and "sales" in sql and "join active_clients" in sql)
        )
        add(
            "acs_formula",
            has_captured_filter and has_sales_client_gate and has_amount_sum,
            "ACS should use captured spend (CRS) for active clients: numerator requires TRX_CNT_CAPTURED='Captured'; denominator clients are based on SALES activity.",
        )
        add(
            "acs_active_clients_sales_only",
            has_sales_client_gate,
            "Active client set for ACS must be built from clients with TRX_TYPE='SALES' before computing CRS/ACS.",
        )
        add("acs_denominator_distinct_clients", has_distinct_cnt, "ACS denominator should be COUNT(DISTINCT CNT_ID).")
        # Heuristic: ACS numerator should keep all TRX_TYPE (returns included),
        # while SALES filter should only define active-client denominator.
        where_sales_only = re.search(r"\bwhere\b[\s\S]*trx_type\s*=\s*['\"]sales['\"]", sql) is not None
        add(
            "acs_total_spend_all_trx_types",
            not where_sales_only,
            "ACS captured spend should include all TRX_TYPE (returns included), while active-client denominator uses SALES only.",
        )

    if _contains_any(text, ["active clients", "active client"]) and has_sql:
        has_sales_client_gate = (
            re.search(
                r"count\s*\(\s*distinct\s*case\s+when[\s\S]*trx_type\s*=\s*['\"]sales['\"][\s\S]*cnt_id",
                sql,
                flags=re.IGNORECASE,
            )
            is not None
            or re.search(
                r"select\s+distinct\s+cnt_id[\s\S]*where[\s\S]*trx_type\s*=\s*['\"]sales['\"]",
                sql,
                flags=re.IGNORECASE,
            )
            is not None
            or ("with active_clients as" in sql and "trx_type" in sql and "sales" in sql)
        )
        add(
            "active_clients_sales_only",
            has_sales_client_gate,
            "Active clients must be defined from TRX_TYPE='SALES' clients only (return-only clients cannot be active).",
        )

    if _contains_any(text, ["average transaction value", "atv"]) and has_sql:
        has_concat = "concat(" in sql and "str_pos_id" in sql and "trx_date" in sql
        add("atv_transaction_key", has_concat, "ATV should count distinct transaction key using STR_POS_ID + TRX_DATE.")
        # Heuristic: denominator should be SALES-based while total spend should keep all TRX_TYPE.
        where_sales_only = re.search(r"\bwhere\b[\s\S]*trx_type\s*=\s*['\"]sales['\"]", sql) is not None
        add(
            "atv_total_spend_all_trx_types",
            not where_sales_only,
            "ATV total spend should include all TRX_TYPE; only denominator transactions should be SALES.",
        )

    if _contains_any(text, ["segment", "active_typo", "prospect", "inactive", "active"]) and has_sql and (
        "clients_segment_duration" in sql or "clients_rfm_segment_duration" in sql
    ):
        has_typeii_filter = "between" in sql and "start_dt" in sql and "end_dt" in sql
        add("segment_typeii_date_filter", has_typeii_filter, "Segment duration tables should use reference_date BETWEEN START_DT AND END_DT.")

    if _contains_any(text, ["product", "collection", "franchise"]) and _contains_any(text, ["analysis", "sales", "clients", "target"]):
        mention_distinct = "get_distinct_values" in (response or "").lower() or "distinct values" in (response or "").lower()
        add("product_value_precheck", mention_distinct, "Product analysis should confirm exact product values via distinct-values check.", severity="warning")

    if _contains_any(text, ["yoy", "year over year", "year-over-year", "same period last year", "previous year"]):
        resp_low = (response or "").lower()
        asks_user_to_compute = any(
            p in resp_low
            for p in [
                "you can use the following formula",
                "would you like me to calculate",
                "if you would like me to calculate",
                "can calculate the yoy",
            ]
        )
        has_yoy_percentage = re.search(r"-?\d+(?:\.\d+)?\s*%", response or "") is not None
        add(
            "yoy_percentage_provided",
            has_yoy_percentage and not asks_user_to_compute,
            "YoY request should return computed YoY% in the first response, not only formula guidance.",
        )
        has_bullet_calc = ("\n- " in (response or "")) or ("\n* " in (response or ""))
        add(
            "yoy_consistent_table_format",
            not has_bullet_calc,
            "YoY output should be in a consistent table format, not bullet-point calculations.",
        )

    if "crs rate" in text or "crs/rs" in text or "captured rate" in text or "capture rate" in text:
        resp_low = (response or "").lower()
        has_crs_rate = (
            "crs rate" in resp_low
            or "crs/rs" in resp_low
            or re.search(r"crs[^\\n]{0,40}%", resp_low) is not None
        )
        add(
            "crs_rate_provided",
            has_crs_rate,
            "When user asks CRS rate, response should include CRS_RATE (CRS/RS) in results.",
        )

    # Active clients + region + timeframe: response must provide data, not only ask clarification.
    if (
        _contains_any(text, ["active clients", "active client"])
        and _contains_any(text, ["region", "per region"])
        and _contains_any(text, ["ytd", "y td", "year to date", "september", "sept", "2025", "2024"])
    ):
        resp_low = (response or "").lower()
        asks_confirmation = any(
            p in resp_low
            for p in [
                "should i proceed",
                "if you confirm",
                "please confirm",
                "to clarify your request",
                "would you like me to",
                "can i proceed",
                "shall i run",
            ]
        )
        # Fail if response asks for confirmation instead of executing—request is complete.
        add(
            "active_clients_region_execute",
            not asks_confirmation,
            "Active clients per region with timeframe: execute the query and return results; do not ask for confirmation.",
            severity="critical",
        )

    # If user asks for SQL query, do not return process chatter.
    if _contains_any(text, ["give me the query", "need the query", "show query", "show the query", "sql query"]):
        resp_low = (response or "").lower()
        process_chatter = any(
            p in resp_low
            for p in [
                "please hold on",
                "hold on for a moment",
                "let me run",
                "i must first validate",
                "i will run the query",
                "come back",
                "afterward",
            ]
        )
        add(
            "query_request_no_process_chatter",
            not process_chatter,
            "When user asks for query, return final SQL directly (after internal validation) without process chatter.",
            severity="critical",
        )

    if not _contains_any(text, ["transaction", "transactions", "trx", "atv"]) and _contains_any(text, [" rs", "retail sales", "trs", "crs"]):
        has_extra_transactions = _contains_any((response or "").lower(), ["transactions (", "transaction count", "trx cnt", "transactions ytd"])
        add(
            "no_unrequested_transaction_columns",
            not has_extra_transactions,
            "Do not add transaction-count columns when user did not request transactions.",
        )

    return {"checks": checks, "sql_present": has_sql}


def should_handoff(
    consecutive_failures: int,
    tool_error_count: int,
) -> bool:
    """Return True if we should trigger human handoff."""
    return consecutive_failures >= HANDOFF_AFTER_FAILURES or tool_error_count >= HANDOFF_AFTER_FAILURES
