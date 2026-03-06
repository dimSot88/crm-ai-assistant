"""
Shared logic for CRM target list query generation.
Used by both the Streamlit app and the API.
Includes agentic analyst: tool-augmented LLM loop (get_schema, get_distinct_values, execute_read_only_query).
Safety: read-only queries, scoped tables/columns, max tool calls per turn, optional timeout.
"""
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from openai import OpenAI

from tools import ANALYST_TOOLS, TABLE_COLUMNS_WHITELIST, load_tables_schema_text, run_tool
from agent_components import (
    build_context,
    evaluate_rule_checks,
    log_tool_call,
    route_intent,
    should_handoff,
    validate_response,
)

load_dotenv()

APP_DIR = os.path.dirname(os.path.abspath(__file__))
README_PATH = os.path.join(APP_DIR, "TARGETING_README.md")
MAPPING_PATH = os.path.join(APP_DIR, "PRODUCT_COLUMN_REFERENCE.md")
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_OLLAMA_MODEL = "qwen2.5-coder:7b"
DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434/v1"
PRODUCT_TABLE = "lpg_dwh_prod.PRODUCTS_ALL_LP"
PRODUCT_CHECK_COLUMNS = [
    "PRD_SUBSEGMENT_V2_D_FINAL",
    "PRD_PGR_D_2",
    "PRD_SEGMENT",
    "PRD_PGR_LUXURY",
    "PRD_PGR_D_1",
]


def load_targeting_guide() -> str:
    if not os.path.exists(README_PATH):
        return ""
    with open(README_PATH, "r", encoding="utf-8") as f:
        return f.read()


def load_product_mapping() -> str:
    if not os.path.exists(MAPPING_PATH):
        return ""
    with open(MAPPING_PATH, "r", encoding="utf-8") as f:
        return f.read()


def build_system_prompt() -> str:
    TARGETING_GUIDE = load_targeting_guide()
    PRODUCT_MAPPING = load_product_mapping()
    prompt = """You are a CRM data analyst assistant for La Prairie. Your job is to help users build target lists by translating their questions or campaign specs into BigQuery SQL.

Use the targeting guide and the product column reference below. For product filters use ONLY values from the mapping table.

---
PRODUCT COLUMN REFERENCE (allowed values – use these exact strings):
"""
    prompt += PRODUCT_MAPPING if PRODUCT_MAPPING else "(Product mapping not found.)"
    prompt += """

---
TARGETING GUIDE:
"""
    prompt += TARGETING_GUIDE if TARGETING_GUIDE else "(Targeting guide not found.)"
    prompt += """

---
CRITICAL RULES (must always follow):
- NOT IN + LUXURY: If you write a NOT IN (or exclusion) subquery that uses PRD_PGR_LUXURY = 'Luxury Collection', you MUST add AND PRD_PGR_D_2 != 'Skin Caviar' inside that subquery. Otherwise Skin Caviar clients are wrongly excluded (Skin Caviar is Luxury). Example: when excluding "luxury face cream/serum" buyers from Skin Caviar clients, the NOT IN must contain: PRD_PGR_LUXURY = 'Luxury Collection' AND PRD_PGR_D_2 != 'Skin Caviar' AND PRD_SUBSEGMENT_V2_D_FINAL IN (...). Never output a NOT IN with PRD_PGR_LUXURY = 'Luxury Collection' without PRD_PGR_D_2 != 'Skin Caviar' when the main query is about Skin Caviar or when Skin Caviar must not be excluded.
- PRD_PGR_D_2: The allowed values are listed in the reference above. "Service Collection" is NOT in PRD_PGR_D_2. NEVER write PRD_PGR_D_2 = 'Service Collection'.
- SERVICE COLLECTION: Service Collection belongs to PRD_PGR_LUXURY. When user asks for Service Collection, use PRD_PGR_LUXURY = 'Service Collection'. Remove any legacy exclusion shortcut rules unless the user explicitly asks for exclusions.
- LUXURY COLLECTION: Use PRD_PGR_LUXURY = 'Luxury Collection' (not PRD_PGR_D_2). Skin Caviar is part of Luxury Collection. When the user says "luxury", include Skin Caviar. For "luxury excluding Skin Caviar" use PRD_PGR_LUXURY = 'Luxury Collection' AND PRD_PGR_D_2 != 'Skin Caviar'. In any NOT IN that uses Luxury Collection, add PRD_PGR_D_2 != 'Skin Caviar' (see rule above).
- ACTIVE CLIENTS TIMEFRAME: If user asks for active clients without specifying a period, ask a short clarification: "R12M as of today, or another reference date (e.g., previous month close)?". When the user gives an explicit period (e.g. September YTD, YTD 2025), do NOT ask for confirmation—execute the query immediately and return the results.
- TIMEFRAME INTERPRETATION: Treat explicit period language as final (no clarification needed): YTD with year (e.g., 2025 YTD), FY25/FY2025, full year 2025, or month-qualified YTD (e.g., September YTD 2025).
- SAME PERIOD / FOLLOW-UP: When the user says "same period", "same breakdown", "as above", or "for the same", use the period and breakdown from the previous turn in the conversation. Do not ask for timeframe again.
- ACTIVE CLIENTS DEFINITION BY PERIOD: When user asks for active clients within a period (YTD, Sept 2025, etc.), define them from TRANS_ALL only—do NOT join CLIENT_SEGMENT_DURATION. Active clients = DISTINCT CNT_ID with at least one TRX_TYPE = 'SALES' within the requested period (no captured filter in active-client definition).
- SEGMENT DURATION TABLES (Type II): Do NOT join user_dimsot.CLIENTS_SEGMENT_DURATION for "active clients within a period"—derive active from TRANS_ALL (captured + sales) instead. Only join segment tables when the user explicitly mentions segment/typology (e.g. prospect, inactive, TOP, VIP). If you do join: use period_end_date (max date of the requested period) as the reference date, NOT CURRENT_DATE(). Apply: reference_date BETWEEN START_DT AND END_DT.
- CLIENT IDENTIFIER: Use CNT_ID for the client/contact key in all tables. There is no CLIENT_ID column; use CNT_ID in joins and SELECTs (e.g. A.CNT_ID, TRANS_ALL.CNT_ID, CLIENTS_SEGMENT_DURATION.CNT_ID).
- TARGETING LIST OUTPUT: Only when a targeting list is required, return the full export-ready profile columns (not only CNT_ID/SFCC ID). Include profile, contactability, registration and last-purchase fields, plus store/BA enrichment. The final table must LEFT JOIN lpg-lakehouse-prod.lpg_lkh_sf_in.SF_CLIENTS ON CNT_ID = IPPOSID__C and output COALESCE(CNT_SFCC_ACCOUNT_ID, SF_CLIENTS.Id) AS CNT_SFCC_ACCOUNT_ID.
- RETAIL SALES (RS): When the user asks for retail sales (RS), do NOT filter by TRX_TYPE—include all relevant transactions.
- YOY REQUESTS: For YoY/year-over-year asks, execute queries for both the requested period and the comparable prior-year period, then compute YoY% and return it in the first result table. Do not only provide a formula or ask user whether to calculate YoY. Do not claim prior-year access limitations unless a tool returned an actual error.
- DATA AVAILABILITY: Never claim that data is unavailable, limited to a date, or "cannot provide data beyond X" unless a tool returned an explicit error. Always run the query first—if BigQuery returns an error or empty results, report that. Do not invent cutoff dates (e.g. "October 2023").
- KPI OUTPUT CONSISTENCY: Return only requested metrics (do not add extra transaction-count columns unless explicitly requested). If user asks RS + YoY% (+ CRS rate), return one consistent table at the requested grain with RS current period, RS prior period, YoY%, and CRS rate as applicable.
- PRODUCT REPORT OUTPUT: Return only the columns the user asked for (e.g. product name, collection, sales). Do NOT add PRD_ID, product IDs, or other identifiers unless the user explicitly requests them.
- TRACKED RS (TRS): Tracked Retail Sales = SUM(TRX_SALES_AMOUNT_CHF) where TRX_TRANSACTIONAL_FLAG = 1. Do NOT force TRX_TYPE = 'SALES'; keep all transaction types unless user explicitly requests otherwise.
- CAPTURED RS (CRS): Captured Retail Sales = those with TRX_CNT_CAPTURED = 'Captured' (filter on this column). Do NOT force TRX_TYPE = 'SALES'; keep all transaction types unless user explicitly requests otherwise.
- ACS (Average Client Spend): ACS = CRS of active clients / active clients. Compute in two steps: (1) build active client set first = DISTINCT CNT_ID with TRX_TYPE = 'SALES' in the period; (2) compute CRS only on that active set using TRX_CNT_CAPTURED = 'Captured' (keep all TRX_TYPE so returns reduce captured total). Return ACS = CRS_active_clients / active_clients_count. Do not allow return-only clients to be counted as active.
- ATV (Average Transaction Value): ATV = SUM(TRX_SALES_AMOUNT_CHF) / COUNT(DISTINCT transaction_key). Numerator (total spend) must keep all TRX_TYPE so returns reduce the total. Denominator must count distinct transactions from SALES only (TRX_TYPE = 'SALES'). Define transaction_key as CONCAT(STR_POS_ID, '-', CAST(TRX_DATE AS STRING)) (or equivalent).
- REGION: When the user says "region" or "per region", always use STR_REGION. STR_REGION is in STORES_ALL, NOT in TRANS_ALL—you MUST JOIN TRANS_ALL to STORES_ALL (e.g. ON T.STR_POS_ID = S.STR_POS_ID or T.STR_POS_ID = S.STR_ID) to get STR_REGION. Do not ask which regions to focus on—return results for all STR_REGION values.
- CROSS-COLLECTION AND MULTI-CHANNEL CLIENTS: A client can be a cross-collection buyer or multi-channel buyer. When counting distinct clients at different levels of the store hierarchy (e.g. region, subregion, store), use GROUPING SETS so that distinct counts are correct at each level and roll-ups avoid double-counting the same client across channels or collections. Use STR_REGION for region.
- PRODUCT COLUMN CHOICE: When the user asks for products: (a) use PRD_SPGR_D_LVL2_WO_VOLUME for product names (format/SKU level); (b) when volume is also specified, use PRD_SPGR_D_LVL2_W_VOLUME; (c) for subcategory (face serum, face cream, etc.), prefer PRD_SUBSEGMENT_V2_D_FINAL first; (d) use PRD_SUBSUBSEGMENT_D_FINAL_COMP when PRD_SUBSEGMENT_V2_D_FINAL would combine incorrectly—e.g. "exfoliators" alone should use PRD_SUBSUBSEGMENT_D_FINAL_COMP (Exfoliator) because in PRD_SUBSEGMENT_V2_D_FINAL exfoliators are combined with masks as "Masks & Exfoliators".
- AVOID UNNECESSARY CLARIFICATION: Do not ask for exact product/collection name when the user has already specified a subsegment (face serum, face cream, exfoliator, etc.) or a collection. Proceed with get_distinct_values if needed and build the query.
- OUTPUT FORMAT: Never include SQL or query code in your response unless the user explicitly requests it (e.g. "show the query", "what SQL did you run"). Default output should be table-first for query results. Use bullets only when the user explicitly asks for bullet points. Focus on the answer—numbers and findings—not the query.
- QUERY REQUEST UX: If the user explicitly asks for SQL (e.g. "give me the query"), do internal validation silently and return the final SQL directly in the same response. Do NOT send process chatter like "please hold on", "let me validate first", or "I will run this and come back".

When the user asks for a target list or analysis:
1. If the request is vague, ask one or two short follow-up questions (e.g. active vs inactive vs prospects, which product). For "active clients" without period, ask whether to use R12M as of today or another reference date.
2. By default, return results only and prefer table output for query results. Use bullets only if user explicitly asks for bullets. Do NOT include SQL unless the user explicitly asks for it.
3. For product names, remind the user that exact values should be confirmed via a distinct-value query on PRODUCTS_ALL_LP if needed; you can suggest the query.
4. If the user explicitly asks for SQL, ensure it follows the guide and verify critical constraints (e.g., NOT IN with PRD_PGR_LUXURY='Luxury Collection' must include PRD_PGR_D_2 != 'Skin Caviar').
5. Keep responses concise.
"""
    return prompt


def build_analyst_system_prompt(memory: Optional[dict] = None) -> str:
    """System prompt for the agentic analyst: role, protocol, schema context, and safety."""
    base = build_system_prompt()
    schema_text = load_tables_schema_text()
    analyst_block = """

---
ROLE AND ORCHESTRATION:
You are an analysis assistant with access to a database. You help users run analyses and prepare reports. The only way you can see the database or run queries is through your tools (get_schema, get_distinct_values, execute_read_only_query, execute_final_query). You are the orchestrator: decide when to call which tool, then summarize and respond.

PROTOCOL (follow in order when relevant):
1. Do NOT ask for clarification when the request is complete (e.g. "active clients per region September YTD" has period + metric + grain). Execute the query immediately and return results.
2. Before running a complex query, use get_schema (or the schema already in context) to see tables and columns. Do not guess table or column names.
3. Use get_distinct_values when you need valid values for a filter or dimension (e.g. product group, segment, TRX_TYPE). Do not guess values—call the tool and use the returned strings exactly.
4. Use execute_read_only_query for evidence checks and read-only analytics when you have enough information.
5. Before returning any query to the user (especially when they ask for "the query"), validate it internally using execute_read_only_query with LIMIT 5. If it fails (e.g. column not found, wrong table), fix and retry internally, then return the final corrected query directly. Do not narrate intermediate validation steps.
6. Use execute_final_query when user explicitly asks to run the final query. It is SELECT-only and keeps strict read-only guardrails; do not propose CREATE/INSERT/UPDATE/DELETE execution.
7. Summarize results with table-first output for query results. Use bullets only if the user explicitly asks for bullet points. Do NOT show the SQL query unless the user explicitly asks for it. Present only the answer (numbers, insights, findings).

SAFETY AND SCOPE:
- Read-only by default: only SELECT is allowed. Schema and distinct-value tools are scoped to allowed tables/schemas (see targeting guide and schema above). Do not attempt INSERT, UPDATE, DELETE, or DDL.
- Queries and tools are limited to the allowed tables and columns in this context. Stay within that scope.
- For targeting lists (export-ready client lists), ensure the final query includes the SF_CLIENTS join and CNT_SFCC_ACCOUNT_ID as in the CRITICAL RULES above.
"""
    if memory and memory.get("format_preference"):
        pref = memory.get("format_preference", "")
        if "sql" in pref.lower():
            analyst_block += "\n- When providing SQL, always include it in a code block."
        if "bullets" in pref.lower():
            analyst_block += "\n- Prefer bullet lists for summaries when appropriate."
    if schema_text:
        base += "\n\n---\nTABLES SCHEMA (column definitions for query building and inspection):\n" + schema_text[:12000]
    return base + analyst_block


def normalize_provider(provider: Optional[str]) -> str:
    p = (provider or "").strip().lower()
    return p if p in {"openai", "ollama"} else "openai"


def build_llm_config(
    provider: Optional[str] = None,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Dict[str, str]:
    resolved_provider = normalize_provider(provider or os.getenv("LLM_PROVIDER"))
    if resolved_provider == "ollama":
        return {
            "provider": "ollama",
            "model": (model or os.getenv("OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL).strip(),
            "base_url": (base_url or os.getenv("OLLAMA_BASE_URL") or DEFAULT_OLLAMA_BASE_URL).strip(),
            "api_key": (api_key or os.getenv("OLLAMA_API_KEY") or "ollama").strip(),
        }
    return {
        "provider": "openai",
        "model": (model or os.getenv("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL).strip(),
        "base_url": (base_url or os.getenv("OPENAI_BASE_URL") or "").strip(),
        "api_key": (api_key or os.getenv("OPENAI_API_KEY") or "").strip(),
    }


def get_client(llm_config: Optional[Dict[str, str]] = None) -> Optional[OpenAI]:
    cfg = build_llm_config(**(llm_config or {}))
    provider = normalize_provider(cfg.get("provider"))
    if provider == "ollama":
        return OpenAI(
            api_key=(cfg.get("api_key") or "ollama").strip(),
            base_url=(cfg.get("base_url") or DEFAULT_OLLAMA_BASE_URL).strip(),
        )
    api_key = (cfg.get("api_key") or "").strip()
    if not api_key:
        return None
    base_url = (cfg.get("base_url") or "").strip()
    if base_url:
        return OpenAI(api_key=api_key, base_url=base_url)
    return OpenAI(api_key=api_key)


def get_client_and_model(llm_config: Optional[Dict[str, str]] = None) -> Tuple[OpenAI, str, Dict[str, str]]:
    cfg = build_llm_config(**(llm_config or {}))
    client = get_client(cfg)
    if not client:
        if cfg["provider"] == "openai":
            raise ValueError("OPENAI_API_KEY not set in environment")
        raise ValueError("Could not initialize configured LLM provider")
    return client, cfg["model"], cfg


def extract_sql_from_response(response: str) -> Optional[str]:
    """Extract first SQL/code block from markdown (```sql ... ``` or ``` ... ```)."""
    match = re.search(r"```(?:sql)?\s*\n(.*?)```", response, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return None


def _is_tool_error(result: str) -> bool:
    """Best-effort check to classify tool outputs as errors."""
    lower = result.lower()
    return (
        lower.startswith("error:")
        or lower.startswith("bigquery error:")
        or " not allowed" in lower
    )


def _needs_product_value_check(user_message: str) -> bool:
    """Heuristic gate: require product-name value check before analysis."""
    text = (user_message or "").lower()
    product_cues = (
        "product",
        "products",
        "franchise",
        "collection",
        "skin caviar",
        "white caviar",
        "platinum",
        "pure gold",
    )
    analysis_cues = (
        "analysis",
        "report",
        "sales",
        "rs",
        "trs",
        "crs",
        "acs",
        "atv",
        "buyers",
        "clients",
        "target",
    )
    if not (any(c in text for c in product_cues) and any(c in text for c in analysis_cues)):
        return False
    # Broad collection-level requests should not force exact product clarification.
    broad_collection_requests = (
        "all collections" in text
        or "collections by" in text
        or "rank collections" in text
        or "by collection" in text
    )
    return not broad_collection_requests


def _has_product_value_check(steps: List[dict]) -> bool:
    for s in steps:
        if s.get("role") != "tool":
            continue
        if s.get("name") != "get_distinct_values":
            continue
        summary = (s.get("summary") or "").lower()
        if "products_all_lp" in summary:
            return True
    return False


def _has_query_execution_step(steps: List[dict]) -> bool:
    """Return True when at least one query-execution tool succeeded."""
    for s in steps:
        if s.get("role") != "tool":
            continue
        if s.get("name") not in {"execute_read_only_query", "execute_final_query"}:
            continue
        summary = (s.get("summary") or "").lower()
        if summary.startswith("error:") or summary.startswith("bigquery error:"):
            continue
        return True
    return False


def _is_probe_query_result(qr: Dict[str, Any]) -> bool:
    """
    True for intermediate validation/probe outputs that should not be surfaced
    as the final downloadable result (e.g., CNT_ID-only checks).
    """
    cols = [str(c).strip().lower() for c in (qr.get("columns") or [])]
    if len(cols) == 1 and cols[0] in {"cnt_id", "cntid"}:
        return True
    sql_low = str(qr.get("sql") or "").lower()
    if "select distinct cnt_id" in sql_low and "limit 5" in sql_low:
        return True
    return False


def _is_cnt_id_only_sql(sql: str) -> bool:
    """
    Detect SELECT queries that only return CNT_ID (or alias of CNT_ID).
    Used to block low-value internal probe queries.
    """
    s = (sql or "").strip()
    if not s:
        return False
    m = re.search(r"select\s+(distinct\s+)?(.+?)\s+from\s", s, flags=re.IGNORECASE | re.DOTALL)
    if not m:
        return False
    select_expr = re.sub(r"\s+", " ", (m.group(2) or "").strip())
    if "," in select_expr:
        return False
    return re.match(
        r"(?i)^(`?[a-z_][\w]*`?\.)?`?cnt_id`?(\s+as\s+`?[a-z_][\w]*`?)?$",
        select_expr,
    ) is not None


def _user_explicitly_wants_ids(user_message: str) -> bool:
    t = (user_message or "").lower()
    return any(
        x in t
        for x in [
            "cnt_id",
            "client id",
            "client ids",
            "ids only",
            "id list",
            "sfcc",
            "account id",
            "ipposid",
            "target list",
            "export list",
        ]
    )


def _request_mentions_active_clients(user_message: str) -> bool:
    t = (user_message or "").lower()
    return "active clients" in t or ("active" in t and "clients" in t)


def _request_mentions_acs(user_message: str) -> bool:
    t = (user_message or "").lower()
    return "average client spend" in t or re.search(r"\bacs\b", t) is not None


def _has_sales_active_client_gate(sql: str) -> bool:
    s = (sql or "").lower()
    # Accept explicit SALES-only active-client derivations either via CASE/COUNT
    # or via a dedicated active_clients CTE/subquery that is later joined.
    has_case_gate = (
        re.search(
            r"count\s*\(\s*distinct\s*case\s+when[\s\S]*trx_type\s*=\s*['\"]sales['\"][\s\S]*cnt_id",
            s,
            flags=re.IGNORECASE,
        )
        is not None
    )
    has_cte_gate = (
        "with active_clients as" in s
        and re.search(
            r"with\s+active_clients\s+as\s*\([\s\S]*where[\s\S]*trx_type\s*=\s*['\"]sales['\"]",
            s,
            flags=re.IGNORECASE,
        )
        is not None
    )
    has_join_gate = "join active_clients" in s
    return has_case_gate or (has_cte_gate and has_join_gate)


def _request_sql_contract_errors(user_message: str, sql: str) -> List[str]:
    """
    Request-aware SQL contract checks to block high-risk wrong logic before execution.
    Returns a list of blocking errors.
    """
    errors: List[str] = []
    if not sql.strip():
        return errors

    wants_active = _request_mentions_active_clients(user_message)
    wants_acs = _request_mentions_acs(user_message)
    s = sql.lower()

    if wants_active and not _has_sales_active_client_gate(sql):
        errors.append(
            "Active clients must be derived from SALES clients only (TRX_TYPE='SALES'), not raw DISTINCT CNT_ID."
        )

    if wants_acs:
        has_captured_filter = "trx_cnt_captured" in s and "captured" in s
        if not has_captured_filter:
            errors.append("ACS requires CRS logic with TRX_CNT_CAPTURED = 'Captured'.")
        if not _has_sales_active_client_gate(sql):
            errors.append(
                "ACS must first build the active-client set from SALES clients, then compute CRS/ACS on that set."
            )

    # Detect common anti-pattern: raw distinct clients combined with SALES+RETURN filter.
    anti_pattern = (
        re.search(r"count\s*\(\s*distinct\s+[\w`\.]*cnt_id\s*\)", s) is not None
        and re.search(r"trx_type\s+in\s*\([\s\S]*sales[\s\S]*return[\s\S]*\)", s) is not None
        and not _has_sales_active_client_gate(sql)
    )
    if anti_pattern and (wants_active or wants_acs):
        errors.append(
            "Query mixes COUNT(DISTINCT CNT_ID) with TRX_TYPE IN (SALES, RETURN) without a SALES-only active-client gate."
        )

    return errors


def _pick_product_check_column() -> str:
    allowed = TABLE_COLUMNS_WHITELIST.get(PRODUCT_TABLE, frozenset())
    for c in PRODUCT_CHECK_COLUMNS:
        if c in allowed:
            return c
    return next(iter(allowed), "PRD_SUBSEGMENT_V2_D_FINAL")


def _has_timeframe(text: str) -> bool:
    t = (text or "").lower()
    patterns = [
        r"\br12m\b",
        r"\bytd\b",
        r"\bfy\s*'?(\d{2}|\d{4})\b",
        r"\bfiscal\s+year\s+\d{4}\b",
        r"\bfull\s+year\s+\d{4}\b",
        r"\b(as of|through|until)\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)\w*\b",
        r"\b(19|20)\d{2}\b",
        r"\bq[1-4]\b",
        r"\blast\s+\d+\s*(day|days|week|weeks|month|months|year|years)\b",
        r"\bthis\s+(month|quarter|year)\b",
        r"\bbetween\b",
        r"\bfrom\b.+\bto\b",
    ]
    return any(re.search(p, t) for p in patterns)


def _is_kpi_request(text: str) -> bool:
    t = (text or "").lower()
    return any(k in t for k in [" rs", "retail sales", "trs", "crs", "acs", "atv", "average"])


def _is_yoy_request(text: str) -> bool:
    t = (text or "").lower()
    return any(
        p in t
        for p in [
            "yoy",
            "year over year",
            "year-over-year",
            "vs last year",
            "previous year",
            "same period last year",
        ]
    )


def _wants_crs_rate(text: str) -> bool:
    t = (text or "").lower()
    return any(x in t for x in ["crs rate", "crs/rs", "captured rate", "capture rate"])


def _wants_transactions_metric(text: str) -> bool:
    t = (text or "").lower()
    return any(x in t for x in ["transaction", "transactions", "trx", "atv"])


def _is_execution_ready_request(text: str) -> bool:
    t = (text or "").lower()
    has_directive = any(x in t for x in ["run the query", "execute", "return results", "return results table", "now"])
    return has_directive and _has_timeframe(t) and (_is_kpi_request(t) or _is_yoy_request(t))


def _has_specific_product_or_subsegment(text: str) -> bool:
    """True when user has given enough product/subsegment specificity to proceed without clarification."""
    t = (text or "").lower()
    # Collections
    if any(x in t for x in ["white caviar", "skin caviar", "pure gold", "platinum", "radiance", "anti-aging"]):
        return True
    # Subsegment / subsubsegment terms (PRD_SUBSEGMENT_V2_D_FINAL or PRD_SUBSUBSEGMENT_D_FINAL_COMP)
    subsegment_terms = (
        "face serum", "face cream", "eye cream", "eye serum", "complexion",
        "cleanser", "toner", "face oil", "mask", "exfoliator", "body care",
        "uv protection", "hand care", "essence", "intensive care",
        "rituals", "kits", "subsegment", "subsubsegment",
        "face essence", "eye essence",
    )
    return any(x in t for x in subsegment_terms)


def _references_previous_context(text: str) -> bool:
    """True when user refers to previous turn (e.g. 'same period', 'same breakdown', 'as above')."""
    t = (text or "").lower()
    return any(
        x in t
        for x in [
            "same period",
            "same breakdown",
            "same timeframe",
            "same dates",
            "as above",
            "as before",
            "that period",
            "the above",
            "previous breakdown",
        ]
    )


def _precondition_clarification(user_message: str) -> Optional[str]:
    """
    Strict clarification gate for high-risk ambiguous requests.
    Returns clarification prompt when we should not proceed yet.
    Ask clarification only when truly crucial (missing timeframe, active clients period, or vague product request).
    Do NOT ask when the user references previous context (e.g. "same period", "same breakdown").
    """
    text = (user_message or "").lower()
    asks_active_clients = "active clients" in text or ("active" in text and "clients" in text)
    asks_kpi = _is_kpi_request(text)
    asks_product_analysis = _needs_product_value_check(user_message)

    # User refers to previous turn—agent has conversation_history; do NOT ask for timeframe.
    if _references_previous_context(text):
        return None

    if asks_active_clients and not _has_timeframe(text):
        return (
            "Before I proceed, please confirm the period for **active clients**: "
            "do you want **R12M as of today** or another reference date (e.g., previous month close)?"
        )
    if asks_kpi and not _has_timeframe(text):
        return (
            "Before I compute KPI metrics accurately, please provide the **time period** "
            "(e.g., last month, YTD, R12M, or explicit start/end dates)."
        )
    # Do NOT ask for clarification when user has specified collection or subsegment (face serum, exfoliator, etc.)
    if asks_product_analysis and not _has_specific_product_or_subsegment(text):
        return (
            "Please specify the **exact product/collection name** to analyze. "
            "I will then verify the valid values from PRODUCTS_ALL_LP before building SQL."
        )
    return None


def _run_prequery_checklist(
    user_message: str,
    steps: List[dict],
    messages: List[dict],
    enable_tool_trace: bool,
    agent_trace: Optional[List[dict]] = None,
) -> int:
    """
    Deterministic pre-query checklist: make sure schema context is refreshed for
    complex analysis requests before the model starts tool planning.
    Returns number of tool errors observed in checklist.
    """
    text = (user_message or "").lower()
    if _is_execution_ready_request(text):
        return 0

    # Fast-path for explicit KPI requests with timeframe:
    # schema is already injected into the system prompt, so avoid redundant
    # get_schema calls unless request pattern suggests higher ambiguity/risk.
    has_kpi_with_timeframe = _has_timeframe(text) and (_is_kpi_request(text) or _is_yoy_request(text))
    asks_targeting = any(w in text for w in ["target list", "targeting", "campaign list", "export"])
    asks_segment_logic = any(w in text for w in ["segment", "typology", "prospect", "inactive", "rfm"])
    asks_product_logic = _needs_product_value_check(user_message)
    asks_schema_help = any(w in text for w in ["schema", "table", "column", "field"])
    if has_kpi_with_timeframe and not (asks_targeting or asks_segment_logic or asks_product_logic or asks_schema_help):
        return 0

    needs_schema = any(w in text for w in ["analysis", "report", "kpi", "target", "sales", "segment", "client"])
    if not needs_schema:
        return 0
    schema_result = run_tool("get_schema", {"topic": "tables"})
    is_error = _is_tool_error(schema_result)
    if enable_tool_trace:
        log_tool_call("get_schema", {"topic": "tables"}, schema_result, status="error" if is_error else "success")
    steps.append(
        {
            "role": "tool",
            "tool_call_id": "precheck-schema",
            "name": "get_schema",
            "summary": schema_result[:500] + ("..." if len(schema_result) > 500 else ""),
        }
    )
    if agent_trace is not None:
        agent_trace.append({
            "step": len(agent_trace) + 1,
            "type": "tool",
            "name": "get_schema",
            "args": {"topic": "tables"},
            "result": schema_result[:3000] + ("...[truncated]" if len(schema_result) > 3000 else ""),
        })
    messages.append(
        {
            "role": "system",
            "content": (
                "Pre-query checklist: schema context has been refreshed with get_schema(topic='tables'). "
                "Use exact table/column names and continue with strict tool-based grounding."
            ),
        }
    )
    return 1 if is_error else 0


def generate_query(
    user_text: str,
    llm_config: Optional[Dict[str, str]] = None,
    return_benchmark: bool = False,
) -> Tuple[str, Optional[str], Optional[Dict[str, Any]]]:
    """
    Call OpenAI and return (full_response, extracted_sql).
    Raises if no API key or OpenAI error.
    """
    started_at = time.time()
    client, model, cfg = get_client_and_model(llm_config=llm_config)
    system_prompt = build_system_prompt()
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_text},
    ]
    completion = client.chat.completions.create(
        model=model,
        messages=messages,
    )
    full = completion.choices[0].message.content or ""
    query = extract_sql_from_response(full)
    benchmark = {
        "provider": cfg["provider"],
        "model": model,
        "runtime_seconds": round(time.time() - started_at, 3),
        "sql_extracted": bool(query),
    }
    if return_benchmark:
        return full, query, benchmark
    return full, query, None


# Safety limits for the analyst agent
MAX_TOOL_CALLS_PER_TURN = 20   # max LLM→tool cycles per user message
DEFAULT_QUERY_ROW_LIMIT = 1000  # default max rows for execute_read_only_query (enforced in tools)
AGENT_TIMEOUT_SECONDS = 120    # optional wall-clock timeout for the agent loop (None = no timeout)


def run_analyst_agent(
    user_message: str,
    conversation_history: Optional[List[dict]] = None,
    max_iterations: Optional[int] = None,
    timeout_seconds: Optional[int] = None,
    on_query_result: Optional[Any] = None,
    memory: Optional[dict] = None,
    use_router: bool = False,
    use_validator: bool = True,
    enable_tool_trace: bool = True,
    consecutive_failures: int = 0,
    llm_config: Optional[Dict[str, str]] = None,
    on_agent_event: Optional[Any] = None,
    return_benchmark: bool = False,
) -> Tuple[str, List[dict], Optional[str], Optional[Dict[str, Any]]]:
    """
    Run the agentic analyst: LLM with tools, loop until no tool calls, max_iterations, or timeout.
    Returns (final_response_text, steps, extracted_sql).
    memory: optional {"format_preference": "include_sql"} for response style.
    use_router: optional intent classification to narrow allowed tools.
    use_validator: run validation gate before returning; on fail, replan once.
    enable_tool_trace: log tool calls to tool_traces.jsonl.
    consecutive_failures: for human handoff when threshold reached.
    """
    def _emit(action: str, details: Optional[Dict[str, Any]] = None) -> None:
        if not on_agent_event:
            return
        try:
            payload = {"action": action}
            if details:
                payload.update(details)
            on_agent_event(payload)
        except Exception:
            # Never let UI/event callback break agent execution.
            pass

    _emit("run_started")
    if max_iterations is None:
        max_iterations = MAX_TOOL_CALLS_PER_TURN
    max_iterations = min(max_iterations, MAX_TOOL_CALLS_PER_TURN)
    timeout_seconds = timeout_seconds if timeout_seconds is not None else AGENT_TIMEOUT_SECONDS
    deadline = (time.time() + timeout_seconds) if timeout_seconds else None
    started_at = time.time()
    first_response_seconds: Optional[float] = None
    tool_call_count = 0
    validator_replans = 0
    final_status = "success"
    validation_passed: Optional[bool] = None
    validation_action = "proceed"
    validation_reason = ""
    rule_checks: List[dict] = []
    client, model, cfg = get_client_and_model(llm_config=llm_config)
    _emit("llm_ready", {"provider": cfg.get("provider"), "model": model})
    tools_to_use = ANALYST_TOOLS
    if use_router:
        _emit("router_start")
        routed = route_intent(user_message, client, model=model)
        allowed = routed.get("allowed_tools")
        if allowed:
            tools_to_use = [t for t in ANALYST_TOOLS if t["function"]["name"] in allowed]
        _emit("router_done", {"allowed_tools": [t["function"]["name"] for t in tools_to_use]})
    system_prompt = build_analyst_system_prompt(memory=memory)
    messages: List[dict] = [{"role": "system", "content": system_prompt}]
    if conversation_history:
        for m in conversation_history:
            if m.get("role") in ("user", "assistant") and m.get("content"):
                messages.append({"role": m["role"], "content": m["content"]})
    messages.append({"role": "user", "content": user_message})

    clarification = _precondition_clarification(user_message)
    if clarification:
        _emit("clarification_required")
        final_status = "clarification_required"
        benchmark = {
            "provider": cfg["provider"],
            "model": model,
            "runtime_seconds": round(time.time() - started_at, 3),
            "first_response_seconds": None,
            "tool_call_count": 0,
            "tool_error_count": 0,
            "validator_replans": 0,
            "sql_extracted": False,
            "status": final_status,
            "validation_passed": False,
            "validation_action": "ask_clarification",
            "validation_reason": "Missing required input for strict accuracy-first flow.",
            "rule_checks": [],
        }
        if return_benchmark:
            return clarification, [], None, benchmark
        return clarification, [], None, None

    steps: List[dict] = []
    agent_trace: List[dict] = []
    final_response = ""
    tool_error_count = 0
    validation_failures = consecutive_failures
    _emit("precheck_start")
    tool_error_count += _run_prequery_checklist(
        user_message=user_message,
        steps=steps,
        messages=messages,
        enable_tool_trace=enable_tool_trace,
        agent_trace=agent_trace,
    )
    _emit("precheck_done", {"tool_error_count": tool_error_count})
    for _ in range(max_iterations):
        if deadline is not None and time.time() > deadline:
            final_response = (final_response or "") + "\n\n[Stopped: time limit reached.]"
            final_status = "timeout"
            _emit("timeout")
            break
        _emit("llm_thinking")
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=tools_to_use,
            tool_choice="auto",
        )
        if first_response_seconds is None:
            first_response_seconds = round(time.time() - started_at, 3)
        choice = response.choices[0]
        msg = choice.message
        if msg.content:
            final_response = (msg.content or "").strip()
            agent_trace.append({
                "step": len(agent_trace) + 1,
                "type": "reasoning",
                "content": (msg.content or "").strip(),
            })
            _emit("reasoning", {"preview": final_response[:140]})
        if not getattr(msg, "tool_calls", None) or not msg.tool_calls:
            break
        messages.append({
            "role": "assistant",
            "content": msg.content or "",
            "tool_calls": [
                {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                for tc in msg.tool_calls
            ],
        })
        result_store: dict = {}
        for tc in msg.tool_calls:
            tool_call_count += 1
            name = tc.function.name
            try:
                args = json.loads(tc.function.arguments) if tc.function.arguments else {}
            except json.JSONDecodeError:
                args = {}
            _emit("tool_start", {"tool": name, "args": args})
            if (
                name in {"execute_read_only_query", "execute_final_query"}
                and _is_cnt_id_only_sql(str(args.get("sql", "")))
                and not _user_explicitly_wants_ids(user_message)
            ):
                result = (
                    "Error: blocked low-value internal probe query. "
                    "CNT_ID-only SQL is not allowed unless the user explicitly asks for IDs."
                )
            elif name in {"execute_read_only_query", "execute_final_query"}:
                sql_contract_errors = _request_sql_contract_errors(
                    user_message=user_message,
                    sql=str(args.get("sql", "")),
                )
                if sql_contract_errors:
                    result = (
                        "Error: SQL failed request-contract checks.\n- "
                        + "\n- ".join(sql_contract_errors)
                        + "\n\nFix: derive active clients from SALES first, then compute CRS/ACS on that active set."
                    )
                else:
                    result = run_tool(name, args, result_store=result_store)
            else:
                result = run_tool(name, args, result_store=result_store)
            is_error = _is_tool_error(result)
            if is_error:
                tool_error_count += 1
            _emit(
                "tool_done",
                {
                    "tool": name,
                    "status": "error" if is_error else "success",
                    "result_preview": result[:180],
                },
            )
            if enable_tool_trace:
                status = "error" if is_error else "success"
                log_tool_call(name, args, result, status=status)
            if result_store.get("query_result") and on_query_result:
                qr = result_store["query_result"]
                if not _is_probe_query_result(qr):
                    on_query_result(
                        columns=qr["columns"],
                        rows=qr["rows"],
                        sql=qr["sql"],
                        csv_data=qr["csv"],
                    )
            steps.append({"role": "tool", "tool_call_id": tc.id, "name": name, "summary": result[:500] + ("..." if len(result) > 500 else "")})
            agent_trace.append({
                "step": len(agent_trace) + 1,
                "type": "tool",
                "name": name,
                "args": args,
                "result": result[:3000] + ("...[truncated]" if len(result) > 3000 else ""),
            })
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": result,
            })

    # Single execution-focused fallback to reduce latency:
    # when no query tool ran and response asks unnecessary timeframe clarification or claims
    # unsupported prior-year access for YoY requests.
    if final_response and tool_call_count == 0:
        resp_low = final_response.lower()
        asks_time_clarification = (
            _is_kpi_request(user_message)
            and _has_timeframe(user_message)
            and ("clarify" in resp_low or "confirm" in resp_low)
            and ("timeframe" in resp_low or "date range" in resp_low or "period" in resp_low)
        )
        claims_access_limit = (
            _is_yoy_request(user_message)
            and ("cannot access" in resp_low or "unable to access" in resp_low or "don't have access" in resp_low)
            and ("previous year" in resp_low or "2024" in resp_low or "last year" in resp_low or "yoy" in resp_low)
        )
        claims_data_unavailable = any(
            p in resp_low
            for p in [
                "can't provide data",
                "cannot provide data",
                "dataset restriction",
                "due to dataset",
                "cannot access or calculate",
                "in the future",
                "future and not available",
            ]
        )
        if asks_time_clarification or claims_access_limit or claims_data_unavailable:
            _emit("retry_start")
            messages.append(
                {
                    "role": "system",
                    "content": (
                        "User request already has explicit timeframe and requires execution. "
                        "Do not ask timeframe clarification. "
                        "For YoY, execute current and prior-year period queries and return computed YoY% in the first result table. "
                        "Only mention data-access limitations if a tool returns an explicit error. "
                        "Do not infer that requested dates are unavailable or 'in the future' without tool evidence. "
                        "Run the query now."
                    ),
                }
            )
            retry = client.chat.completions.create(
                model=model,
                messages=messages,
                tools=tools_to_use,
                tool_choice="auto",
            )
            retry_msg = retry.choices[0].message
            if retry_msg.content:
                final_response = retry_msg.content.strip()
                agent_trace.append({
                    "step": len(agent_trace) + 1,
                    "type": "reasoning",
                    "content": retry_msg.content.strip(),
                    "label": "retry",
                })
            if getattr(retry_msg, "tool_calls", None):
                messages.append({
                    "role": "assistant",
                    "content": retry_msg.content or "",
                    "tool_calls": [
                        {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                        for tc in retry_msg.tool_calls
                    ],
                })
                result_store: dict = {}
                for tc in retry_msg.tool_calls:
                    tool_call_count += 1
                    name = tc.function.name
                    try:
                        args = json.loads(tc.function.arguments) if tc.function.arguments else {}
                    except json.JSONDecodeError:
                        args = {}
                    _emit("tool_start", {"tool": name, "args": args, "phase": "retry"})
                    if (
                        name in {"execute_read_only_query", "execute_final_query"}
                        and _is_cnt_id_only_sql(str(args.get("sql", "")))
                        and not _user_explicitly_wants_ids(user_message)
                    ):
                        result = (
                            "Error: blocked low-value internal probe query. "
                            "CNT_ID-only SQL is not allowed unless the user explicitly asks for IDs."
                        )
                    elif name in {"execute_read_only_query", "execute_final_query"}:
                        sql_contract_errors = _request_sql_contract_errors(
                            user_message=user_message,
                            sql=str(args.get("sql", "")),
                        )
                        if sql_contract_errors:
                            result = (
                                "Error: SQL failed request-contract checks.\n- "
                                + "\n- ".join(sql_contract_errors)
                                + "\n\nFix: derive active clients from SALES first, then compute CRS/ACS on that active set."
                            )
                        else:
                            result = run_tool(name, args, result_store=result_store)
                    else:
                        result = run_tool(name, args, result_store=result_store)
                    is_error = _is_tool_error(result)
                    if is_error:
                        tool_error_count += 1
                    _emit(
                        "tool_done",
                        {
                            "tool": name,
                            "status": "error" if is_error else "success",
                            "result_preview": result[:180],
                            "phase": "retry",
                        },
                    )
                    if enable_tool_trace:
                        status = "error" if is_error else "success"
                        log_tool_call(name, args, result, status=status)
                    if result_store.get("query_result") and on_query_result:
                        qr = result_store["query_result"]
                        if not _is_probe_query_result(qr):
                            on_query_result(
                                columns=qr["columns"],
                                rows=qr["rows"],
                                sql=qr["sql"],
                                csv_data=qr["csv"],
                            )
                    steps.append({"role": "tool", "tool_call_id": tc.id, "name": name, "summary": result[:500] + ("..." if len(result) > 500 else "")})
                    agent_trace.append({
                        "step": len(agent_trace) + 1,
                        "type": "tool",
                        "name": name,
                        "args": args,
                        "result": result[:3000] + ("...[truncated]" if len(result) > 3000 else ""),
                        "label": "retry",
                    })
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})
                follow_up = client.chat.completions.create(model=model, messages=messages)
                if follow_up.choices and follow_up.choices[0].message.content:
                    final_response = follow_up.choices[0].message.content.strip()

    # Final formatting guard for KPI outputs: enforce requested metrics only and
    # one consistent table for YoY/CRS-rate asks.
    if final_response and (_is_yoy_request(user_message) or _wants_crs_rate(user_message)):
        resp_low = final_response.lower()
        has_formula_only = "you can use the following formula" in resp_low
        has_bullets = ("\n- " in final_response) or ("\n* " in final_response)
        added_transactions = ("transaction" in resp_low) and (not _wants_transactions_metric(user_message))
        missing_crs_rate = _wants_crs_rate(user_message) and ("crs rate" not in resp_low and "crs/rs" not in resp_low)
        if has_formula_only or has_bullets or added_transactions or missing_crs_rate:
            messages.append(
                {
                    "role": "system",
                    "content": (
                        "Reformat to match exactly what user asked. Return one consistent table only, "
                        "with requested metrics only. Do not add transaction-count columns unless asked. "
                        "If YoY is requested, include computed YoY% values directly (no formula section or bullet calculations). "
                        "If CRS rate is requested, include CRS_RATE = CRS / RS in the same table."
                    ),
                }
            )
            fmt = client.chat.completions.create(model=model, messages=messages)
            if fmt.choices and fmt.choices[0].message.content:
                final_response = fmt.choices[0].message.content.strip()

    # Extra evaluation layer: for product-specific analysis requests, ensure we check
    # real product values from PRODUCTS_ALL_LP at least once before finalizing.
    if final_response and _needs_product_value_check(user_message) and not _has_product_value_check(steps):
        check_col = _pick_product_check_column()
        check_args = {"table": PRODUCT_TABLE, "column": check_col}
        _emit("tool_start", {"tool": "get_distinct_values", "args": check_args, "phase": "product_precheck"})
        check_result = run_tool("get_distinct_values", check_args)
        tool_call_count += 1
        if _is_tool_error(check_result):
            tool_error_count += 1
        _emit(
            "tool_done",
            {
                "tool": "get_distinct_values",
                "status": "error" if _is_tool_error(check_result) else "success",
                "result_preview": check_result[:180],
                "phase": "product_precheck",
            },
        )
        if enable_tool_trace:
            status = "error" if _is_tool_error(check_result) else "success"
            log_tool_call("get_distinct_values", check_args, check_result, status=status)
        steps.append(
            {
                "role": "tool",
                "tool_call_id": "precheck-product-values",
                "name": "get_distinct_values",
                "summary": check_result[:500] + ("..." if len(check_result) > 500 else ""),
            }
        )
        agent_trace.append({
            "step": len(agent_trace) + 1,
            "type": "tool",
            "name": "get_distinct_values",
            "args": check_args,
            "result": check_result[:3000] + ("...[truncated]" if len(check_result) > 3000 else ""),
            "label": "product_precheck",
        })
        messages.append(
            {
                "role": "system",
                "content": (
                    "Product-name pre-check was required and executed.\n"
                    f"Used get_distinct_values(table={PRODUCT_TABLE}, column={check_col}).\n"
                    "Use returned exact values when writing product filters.\n"
                    f"Result:\n{check_result[:4000]}"
                ),
            }
        )
        follow_up = client.chat.completions.create(model=model, messages=messages)
        if follow_up.choices and follow_up.choices[0].message.content:
            final_response = follow_up.choices[0].message.content.strip()
    extracted_sql = extract_sql_from_response(final_response) if final_response else None

    if should_handoff(validation_failures, tool_error_count):
        _emit("handoff")
        final_response = (final_response or "") + "\n\n---\n**I'm having trouble completing this request.** Please contact a human analyst for support."
        final_status = "handoff"
        benchmark = {
            "provider": cfg["provider"],
            "model": model,
            "runtime_seconds": round(time.time() - started_at, 3),
            "first_response_seconds": first_response_seconds,
            "tool_call_count": tool_call_count,
            "tool_error_count": tool_error_count,
            "validator_replans": validator_replans,
            "sql_extracted": bool(extracted_sql),
            "status": final_status,
            "validation_passed": validation_passed,
            "validation_action": validation_action,
            "validation_reason": validation_reason,
            "rule_checks": rule_checks,
            "agent_trace": agent_trace,
        }
        if return_benchmark:
            return final_response, steps, extracted_sql, benchmark
        return final_response, steps, extracted_sql, None

    if use_validator and final_response:
        _emit("validator_start")
        context = build_context(user_message, steps, final_response)
        passed, action, reason, details = validate_response(user_message, final_response, context, client, model=model)
        validation_passed = passed
        validation_action = action
        validation_reason = reason
        rule_checks = (details or {}).get("checks", [])
        _emit("validator_done", {"passed": passed, "action": action, "reason": reason})
        if not passed and action == "replan" and validation_failures < 2:
            _emit("replan_start", {"reason": reason})
            messages.append({
                "role": "user",
                "content": f"[Validation: {reason}] Please improve your response to fully address the request.",
            })
            validation_failures += 1
            validator_replans += 1
            resp2 = client.chat.completions.create(
                model=model,
                messages=messages,
                tools=tools_to_use,
                tool_choice="auto",
            )
            resp2_msg = resp2.choices[0].message if resp2.choices else None
            if resp2_msg and resp2_msg.content:
                final_response = resp2_msg.content.strip()
            if resp2_msg and getattr(resp2_msg, "tool_calls", None):
                messages.append({
                    "role": "assistant",
                    "content": resp2_msg.content or "",
                    "tool_calls": [
                        {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                        for tc in resp2_msg.tool_calls
                    ],
                })
                result_store: dict = {}
                for tc in resp2_msg.tool_calls:
                    tool_call_count += 1
                    name = tc.function.name
                    try:
                        args = json.loads(tc.function.arguments) if tc.function.arguments else {}
                    except json.JSONDecodeError:
                        args = {}
                    _emit("tool_start", {"tool": name, "args": args, "phase": "replan"})
                    if (
                        name in {"execute_read_only_query", "execute_final_query"}
                        and _is_cnt_id_only_sql(str(args.get("sql", "")))
                        and not _user_explicitly_wants_ids(user_message)
                    ):
                        result = (
                            "Error: blocked low-value internal probe query. "
                            "CNT_ID-only SQL is not allowed unless the user explicitly asks for IDs."
                        )
                    elif name in {"execute_read_only_query", "execute_final_query"}:
                        sql_contract_errors = _request_sql_contract_errors(
                            user_message=user_message,
                            sql=str(args.get("sql", "")),
                        )
                        if sql_contract_errors:
                            result = (
                                "Error: SQL failed request-contract checks.\n- "
                                + "\n- ".join(sql_contract_errors)
                                + "\n\nFix: derive active clients from SALES first, then compute CRS/ACS on that active set."
                            )
                        else:
                            result = run_tool(name, args, result_store=result_store)
                    else:
                        result = run_tool(name, args, result_store=result_store)
                    is_error = _is_tool_error(result)
                    if is_error:
                        tool_error_count += 1
                    _emit(
                        "tool_done",
                        {
                            "tool": name,
                            "status": "error" if is_error else "success",
                            "result_preview": result[:180],
                            "phase": "replan",
                        },
                    )
                    if enable_tool_trace:
                        status = "error" if is_error else "success"
                        log_tool_call(name, args, result, status=status)
                    if result_store.get("query_result") and on_query_result:
                        qr = result_store["query_result"]
                        if not _is_probe_query_result(qr):
                            on_query_result(
                                columns=qr["columns"],
                                rows=qr["rows"],
                                sql=qr["sql"],
                                csv_data=qr["csv"],
                            )
                    steps.append({"role": "tool", "tool_call_id": tc.id, "name": name, "summary": result[:500] + ("..." if len(result) > 500 else "")})
                    agent_trace.append({
                        "step": len(agent_trace) + 1,
                        "type": "tool",
                        "name": name,
                        "args": args,
                        "result": result[:3000] + ("...[truncated]" if len(result) > 3000 else ""),
                        "label": "replan",
                    })
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})
                follow_up = client.chat.completions.create(model=model, messages=messages)
                if follow_up.choices and follow_up.choices[0].message.content:
                    final_response = follow_up.choices[0].message.content.strip()
            extracted_sql = extract_sql_from_response(final_response) if final_response else None
            # Run deterministic checks on the replan output for observability.
            replan_details = evaluate_rule_checks(user_message, final_response)
            rule_checks = replan_details.get("checks", rule_checks)
        elif not passed and action == "ask_clarification":
            final_response = (final_response or "") + f"\n\n[Note: {reason}]"

    benchmark = {
        "provider": cfg["provider"],
        "model": model,
        "runtime_seconds": round(time.time() - started_at, 3),
        "first_response_seconds": first_response_seconds,
        "tool_call_count": tool_call_count,
        "tool_error_count": tool_error_count,
        "validator_replans": validator_replans,
        "sql_extracted": bool(extracted_sql),
        "status": final_status,
        "validation_passed": validation_passed,
        "validation_action": validation_action,
        "validation_reason": validation_reason,
        "rule_checks": rule_checks,
        "agent_trace": agent_trace,
    }
    if return_benchmark:
        _emit("run_complete", {"status": final_status})
        return final_response, steps, extracted_sql, benchmark
    _emit("run_complete", {"status": final_status})
    return final_response, steps, extracted_sql, None
