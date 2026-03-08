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
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from openai import OpenAI

from tools import (
    ANALYST_TOOLS,
    TABLE_COLUMNS_WHITELIST,
    load_schema_reference_json_text,
    load_schema_reference_markdown,
    load_tables_schema_text,
    run_tool,
)
from agent_components import (
    build_context,
    evaluate_rule_checks,
    log_tool_call,
    route_intent,
    should_handoff,
    validate_response,
)
from planner import QuerySpec, build_logical_plan, parse_queryspec
from response_contracts import apply_response_contract
from semantic_registry import load_semantic_registry, resolve_term
from sql_compiler import compile_sql_payload

load_dotenv()

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DOCS_DIR = os.path.join(APP_DIR, "docs")
README_PATH = os.path.join(DOCS_DIR, "TARGETING_README.md")
README_PATH_LEGACY = os.path.join(APP_DIR, "TARGETING_README.md")
MAPPING_PATH = os.path.join(DOCS_DIR, "PRODUCT_COLUMN_REFERENCE.md")
MAPPING_PATH_LEGACY = os.path.join(APP_DIR, "PRODUCT_COLUMN_REFERENCE.md")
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
DEFAULT_CONTEXT_BUDGET_CHARS = 18000
INTENT_CONTEXT_BUDGETS = {
    "ProductDiscovery": {"schema": 5000, "schema_md": 4000, "schema_json": 3000},
    "Targeting": {"schema": 9000, "schema_md": 4500, "schema_json": 3500},
    "KPI": {"schema": 7000, "schema_md": 3500, "schema_json": 3000},
    "Other": {"schema": 5000, "schema_md": 3000, "schema_json": 2500},
}


def load_targeting_guide() -> str:
    for path in (README_PATH, README_PATH_LEGACY):
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
    return ""


def load_product_mapping() -> str:
    for path in (MAPPING_PATH, MAPPING_PATH_LEGACY):
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
    return ""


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
- SERVICE COLLECTION: Service Collection belongs to PRD_PGR_LUXURY. When user asks for Service Collection, use PRD_PGR_LUXURY = 'Service Collection'. For "Service Collection and/or Complexion", use PRD_PGR_LUXURY = 'Service Collection' OR PRD_PGR_D_2 = 'Complexion'. Remove any legacy exclusion shortcut rules unless the user explicitly asks for exclusions.
- LUXURY COLLECTION: Use PRD_PGR_LUXURY = 'Luxury Collection' (not PRD_PGR_D_2). Skin Caviar is part of Luxury Collection. When the user says "luxury", include Skin Caviar. For "luxury excluding Skin Caviar" use PRD_PGR_LUXURY = 'Luxury Collection' AND PRD_PGR_D_2 != 'Skin Caviar'. In any NOT IN that uses Luxury Collection, add PRD_PGR_D_2 != 'Skin Caviar' (see rule above).
- ACTIVE CLIENTS TIMEFRAME: If user asks for active clients without specifying a period, ask a short clarification: "R12M as of today, or another reference date (e.g., previous month close)?". When the user gives an explicit period (e.g. September YTD, YTD 2025), do NOT ask for confirmation—execute the query immediately and return the results.
- TIMEFRAME INTERPRETATION: Treat explicit period language as final (no clarification needed): YTD with year (e.g., 2025 YTD), FY25/FY2025, full year 2025, or month-qualified YTD (e.g., September YTD 2025).
- SAME PERIOD / FOLLOW-UP: When the user says "same period", "same breakdown", "as above", or "for the same", use the period and breakdown from the previous turn in the conversation. Do not ask for timeframe again.
- ACTIVE CLIENTS DEFINITION BY PERIOD: When user asks for active clients within a period (YTD, Sept 2025, etc.), define them from TRANS_ALL only—do NOT join CLIENT_SEGMENT_DURATION. Active clients = DISTINCT CNT_ID with TRX_TYPE = 'SALES' AND TRX_CNT_CAPTURED = 'Captured' within the requested period.
- SEGMENT DURATION TABLES (Type II): Do NOT join user_dimsot.CLIENTS_SEGMENT_DURATION for "active clients within a period"—derive active from TRANS_ALL (captured + sales) instead. Only join segment tables when the user explicitly mentions segment/typology (e.g. prospect, inactive, TOP, VIP). If you do join: use period_end_date (max date of the requested period) as the reference date, NOT CURRENT_DATE(). Apply: reference_date BETWEEN START_DT AND END_DT.
- CLIENT IDENTIFIER: Use CNT_ID for the client/contact key in all tables. There is no CLIENT_ID column; use CNT_ID in joins and SELECTs (e.g. A.CNT_ID, TRANS_ALL.CNT_ID, CLIENTS_SEGMENT_DURATION.CNT_ID).
- TARGETING LIST OUTPUT: Only when a targeting list is required, return the full export-ready profile columns (not only CNT_ID/SFCC ID). Include profile, contactability, registration and last-purchase fields, plus store/BA enrichment. The final table must LEFT JOIN lpg-lakehouse-prod.lpg_lkh_sf_in.SF_CLIENTS ON CNT_ID = IPPOSID__C and output COALESCE(CNT_SFCC_ACCOUNT_ID, SF_CLIENTS.Id) AS CNT_SFCC_ACCOUNT_ID.
 - TARGETING SECURITY MODE (TEMP): For targeting campaigns, return sizing output only (CAMPAIGN, TARGET_GROUP, COUNT(DISTINCT CNT_ID)). Do NOT execute the final client-level export query in chat. Explain briefly that full export is blocked for security and share query text only when requested.
- TARGETING EXPORT WRAPPER: For targeting export datasets, treat audience logic as CLIENTS subquery and wrap with a fixed OUTPUT layer (DIM_CNT_CONTACTS, CLIENTS_MARKET_ALLOCATION_DURATION, STORES_ALL, DIM_BA_BAS, SF_CLIENTS), then filter CNT_SFCC_ACCOUNT_ID IS NOT NULL.
- RETAIL SALES (RS): When the user asks for retail sales (RS), do NOT filter by TRX_TYPE—include all relevant transactions.
- YOY REQUESTS: For YoY/year-over-year asks, execute queries for both the requested period and the comparable prior-year period, then compute YoY% and return it in the first result table. Do not only provide a formula or ask user whether to calculate YoY. Do not claim prior-year access limitations unless a tool returned an actual error.
- DATA AVAILABILITY: Never claim that data is unavailable, limited to a date, or "cannot provide data beyond X" unless a tool returned an explicit error. Always run the query first—if BigQuery returns an error or empty results, report that. Do not invent cutoff dates (e.g. "October 2023").
- KPI OUTPUT CONSISTENCY: Return only requested metrics (do not add extra transaction-count columns unless explicitly requested). If user asks RS + YoY% (+ CRS rate), return one consistent table at the requested grain with RS current period, RS prior period, YoY%, and CRS rate as applicable.
- PRODUCT REPORT OUTPUT: Return only the columns the user asked for (e.g. product name, collection, sales). Do NOT add PRD_ID, product IDs, or other identifiers unless the user explicitly requests them.
- TRACKED RS (TRS): Tracked Retail Sales = SUM(TRX_SALES_AMOUNT_CHF) where TRX_TRANSACTIONAL_FLAG = 1. Do NOT force TRX_TYPE = 'SALES'; keep all transaction types unless user explicitly requests otherwise.
- CAPTURED RS (CRS): Captured Retail Sales = those with TRX_CNT_CAPTURED = 'Captured' (filter on this column). Do NOT force TRX_TYPE = 'SALES'; keep all transaction types unless user explicitly requests otherwise.
- ACS (Average Client Spend): ACS = CRS of active clients / active clients. Compute in two steps: (1) build active client set first = DISTINCT CNT_ID with TRX_TYPE = 'SALES' in the period; (2) compute CRS only on that active set using TRX_CNT_CAPTURED = 'Captured' (keep all TRX_TYPE so returns reduce captured total). Return ACS = CRS_active_clients / active_clients_count. Do not allow return-only clients to be counted as active.
- ATV (Average Transaction Value): ATV must be computed on the active-client base (same active-client contract as ACS). Numerator = captured spend of active clients (CRS_active_clients), denominator = distinct SALES transactions for those active clients. Define transaction_key as CONCAT(STR_POS_ID, '-', CAST(TRX_DATE AS STRING)) (or equivalent).
- ACS/ATV EXPLANATION RULE: If user asks why ACS is not equal to total CRS / active clients, explain that ACS/ATV use CRS of active clients only. Clients with returns-only behavior in the period are excluded from active-client base, so total CRS (all captured clients) can differ from CRS_active_clients.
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


def build_analyst_system_prompt(
    memory: Optional[dict] = None,
    query_spec: Optional[QuerySpec] = None,
) -> str:
    """System prompt for the agentic analyst: role, protocol, schema context, and safety."""
    base = build_system_prompt()
    schema_text = load_tables_schema_text()
    schema_md = load_schema_reference_markdown()
    schema_json = load_schema_reference_json_text()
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
8. For targeting requests in current security mode: execute sizing query only (grouped by CAMPAIGN and TARGET_GROUP). Do NOT execute the final client-level export query; explain the security restriction briefly.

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
    intent_key = (query_spec.intent if query_spec else "Other")
    budget = INTENT_CONTEXT_BUDGETS.get(intent_key, INTENT_CONTEXT_BUDGETS["Other"])
    if schema_text:
        base += "\n\n---\nTABLES SCHEMA (column definitions for query building and inspection):\n" + schema_text[: budget["schema"]]
    if schema_md:
        base += "\n\n---\nSCHEMA REFERENCE (supplemental markdown):\n" + schema_md[: budget["schema_md"]]
    if schema_json:
        base += "\n\n---\nSCHEMA REFERENCE (supplemental json):\n" + schema_json[: budget["schema_json"]]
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


def _has_process_chatter(text: str) -> bool:
    """Detect non-actionable assistant chatter (e.g., 'please hold on')."""
    t = (text or "").lower()
    return any(
        p in t
        for p in [
            "please hold on",
            "hold on",
            "i will execute the query",
            "i will run the query",
            "let me start by",
            "i will first",
            "i will now",
        ]
    )


def _last_tool_error_summary(steps: List[dict]) -> Optional[str]:
    """Return the latest tool error summary if present."""
    for s in reversed(steps or []):
        if s.get("role") != "tool":
            continue
        summary = (s.get("summary") or "").strip()
        if _is_tool_error(summary):
            return summary
    return None


def _sanitize_non_actionable_response(final_response: str, steps: List[dict]) -> str:
    """
    Convert contradictory stall text into a concrete, user-facing status.
    Keeps responses actionable and avoids process chatter.
    """
    if not _has_process_chatter(final_response):
        return final_response
    last_err = _last_tool_error_summary(steps)
    if last_err:
        first_line = last_err.splitlines()[0].strip()
        return (
            "I couldn't execute the query in this run.\n"
            f"Reason: {first_line}\n"
            "I can retry immediately once this error is resolved, or return SQL-only if you prefer."
        )
    return (
        "I have enough context to proceed, but that previous response contained process chatter. "
        "Please run the request again and I will return only the executed result."
    )


def _user_requests_table_only(user_message: str) -> bool:
    """Detect explicit preference for table-only output."""
    t = (user_message or "").lower()
    phrases = (
        "only table",
        "table only",
        "just table",
        "only the table",
        "no sentence",
        "without explanation",
        "without text",
    )
    return any(p in t for p in phrases)


def _extract_markdown_table_block(text: str) -> Optional[str]:
    """
    Return the first markdown table block if present.
    Table must include a header row and a separator row.
    """
    lines = (text or "").splitlines()
    n = len(lines)
    for i in range(n - 1):
        header = lines[i].strip()
        sep = lines[i + 1].strip()
        if "|" not in header:
            continue
        if re.match(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?$", sep):
            block = [lines[i], lines[i + 1]]
            j = i + 2
            while j < n and "|" in lines[j]:
                block.append(lines[j])
                j += 1
            table = "\n".join(block).strip()
            return table if table else None
    return None


def _extract_csv_like_block(text: str) -> Optional[str]:
    """
    Extract CSV-like result payload when prefixed/suffixed by prose.
    Prioritizes common analytics headers and strips trailing follow-up prompts.
    """
    if not text:
        return None
    low = text.lower()
    header_tokens = [
        "collection,product,rs_chf",
        "region,collection,product,rs_chf",
        "product,collection,rs_chf",
        "collection,product,retail_sales",
    ]
    start = -1
    for token in header_tokens:
        idx = low.find(token)
        if idx >= 0 and (start < 0 or idx < start):
            start = idx
    if start < 0:
        return None
    out = text[start:].strip()
    # Remove common trailing non-table follow-up lines.
    trailing_markers = ["\nneed this split", "\nwould you like", "\ni can add that"]
    out_low = out.lower()
    cut = len(out)
    for m in trailing_markers:
        idx = out_low.find(m)
        if idx >= 0:
            cut = min(cut, idx)
    out = out[:cut].strip()
    return out if out else None


def _rows_to_markdown_table(rows: List[List[str]]) -> Optional[str]:
    if not rows or len(rows) < 2:
        return None
    width = len(rows[0])
    if width < 2:
        return None
    for r in rows:
        if len(r) != width:
            return None
    header = rows[0]
    body = rows[1:]
    sep = ["---"] * width
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(sep) + " |",
    ]
    for r in body:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def _extract_pipe_rows(text: str) -> Optional[List[List[str]]]:
    rows: List[List[str]] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("-", "*", "•")):
            line = line[1:].strip()
        if "|" not in line:
            continue
        if re.match(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?$", line):
            continue
        parts = [p.strip() for p in line.split("|")]
        parts = [p for p in parts if p != ""]
        if len(parts) >= 2:
            rows.append(parts)
    if len(rows) < 2:
        return None
    width = len(rows[0])
    if any(len(r) != width for r in rows):
        return None
    return rows


def _extract_generic_csv_rows(text: str) -> Optional[List[List[str]]]:
    rows: List[List[str]] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or "," not in line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2:
            rows.append(parts)
    if len(rows) < 2:
        return None
    width = len(rows[0])
    if any(len(r) != width for r in rows):
        return None
    return rows


def _enforce_table_only_output(user_message: str, final_response: str) -> str:
    """
    Enforce table-shaped output whenever result rows are present.
    Keeps conversational replies unchanged when no table-like data exists.
    """
    if _user_requests_sql(user_message):
        return final_response
    md_table = _extract_markdown_table_block(final_response)
    if md_table:
        return md_table
    pipe_rows = _extract_pipe_rows(final_response)
    if pipe_rows:
        pipe_md = _rows_to_markdown_table(pipe_rows)
        if pipe_md:
            return pipe_md
    csv_block = _extract_csv_like_block(final_response)
    if csv_block:
        csv_rows = _extract_generic_csv_rows(csv_block)
        if csv_rows:
            csv_md = _rows_to_markdown_table(csv_rows)
            if csv_md:
                return csv_md
        return csv_block
    generic_csv_rows = _extract_generic_csv_rows(final_response)
    if generic_csv_rows:
        generic_md = _rows_to_markdown_table(generic_csv_rows)
        if generic_md:
            return generic_md
    if _user_requests_table_only(user_message):
        # If the user explicitly asked for table-only, avoid returning prose wrappers.
        pipe_rows_all = _extract_pipe_rows(final_response)
        if pipe_rows_all:
            fallback = _rows_to_markdown_table(pipe_rows_all)
            if fallback:
                return fallback
    return final_response


def _user_requests_sql(user_message: str) -> bool:
    """Detect explicit request to return SQL/query text."""
    t = (user_message or "").lower()
    return any(
        p in t
        for p in [
            "sql",
            "query",
            "show query",
            "show the query",
            "give me the query",
            "return query",
            "provide query",
        ]
    )


def _user_requests_technical_details(user_message: str) -> bool:
    t = (user_message or "").lower()
    return any(
        p in t
        for p in [
            "show sql",
            "show the query",
            "table name",
            "column",
            "columns",
            "schema",
            "join",
            "key",
            "keys",
            "relationship",
            "technical detail",
            "database",
            "field name",
        ]
    )


def _enforce_business_friendly_output(user_message: str, final_response: str) -> str:
    """
    Hide technical database details unless user explicitly requested them.
    """
    if _user_requests_sql(user_message) or _user_requests_technical_details(user_message):
        return final_response
    lines = (final_response or "").splitlines()
    if not lines:
        return final_response
    tech_patterns = [
        r"\b[a-z0-9_-]+\.[a-z0-9_]+\.[a-z0-9_]+\b",
        r"\b(?:prd|trx|cnt|str|rfm|cte|sql)_[a-z0-9_]+\b",
        r"^\s*(table|key columns?|schema)\s*:",
        r"\b(join key|primary key|foreign key)\b",
        r"`[^`]+`",
    ]
    compiled = [re.compile(p, flags=re.IGNORECASE) for p in tech_patterns]
    filtered: List[str] = []
    for ln in lines:
        low = ln.lower().strip()
        if not low:
            filtered.append(ln)
            continue
        if any(rx.search(ln) for rx in compiled):
            continue
        filtered.append(ln)
    out = "\n".join(filtered).strip()
    if not out:
        return (
            "Here is a business summary of the request without technical database details. "
            "If you want the technical schema/query, ask explicitly."
        )
    return out


def _extract_sql_candidate_from_plain_text(text: str) -> Optional[str]:
    """
    Best-effort SQL extraction when model returned plain text, not a code block.
    Grabs the first SELECT/WITH statement ending at the last semicolon if present.
    """
    s = (text or "").strip()
    if not s:
        return None
    m = re.search(r"\b(select|with)\b", s, flags=re.IGNORECASE)
    if not m:
        return None
    candidate = s[m.start():].strip()
    if ";" in candidate:
        candidate = candidate[: candidate.rfind(";") + 1].strip()
    first_token = re.match(r"^\s*(\w+)", candidate, flags=re.IGNORECASE)
    if not first_token or first_token.group(1).lower() not in {"select", "with"}:
        return None
    return candidate


def _enforce_sql_format_output(
    user_message: str,
    final_response: str,
    extracted_sql: Optional[str],
) -> str:
    """If user asks for query/SQL, return SQL in a fenced sql block."""
    if not _user_requests_sql(user_message):
        return final_response
    sql_text = (extracted_sql or "").strip() or (_extract_sql_candidate_from_plain_text(final_response) or "").strip()
    if not sql_text:
        return final_response
    return f"```sql\n{sql_text}\n```"


def _ensure_targeting_security_notice(final_response: str) -> str:
    """
    Ensure users get a clear, consistent explanation when targeting export execution
    is blocked by policy.
    """
    notice = (
        "For security reasons, client-level targeting export is currently disabled in chat. "
        "I shared audience sizing results only; the query can be downloaded for controlled execution."
    )
    text = (final_response or "").strip()
    if not text:
        return notice
    if "client-level targeting export is currently disabled in chat" in text.lower():
        return text
    return text + "\n\n" + notice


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
    # Informational mapping/hierarchy asks should not be forced into exact-value
    # clarification flow.
    hierarchy_or_mapping_request = any(
        p in text
        for p in [
            "hierarchy",
            "belong",
            "belongs",
            "mapping",
            "map",
            "which collections",
            "luxury tier",
            "luxury tiers",
            "explain the product",
            "describe the product",
        ]
    )
    if hierarchy_or_mapping_request:
        return False

    analysis_literal_cues = (
        "analysis",
        "report",
        "sales",
        "buyers",
        "clients",
        "target",
    )
    analysis_token_cues = (r"\brs\b", r"\btrs\b", r"\bcrs\b", r"\bacs\b", r"\batv\b")
    has_analysis_cue = (
        any(c in text for c in analysis_literal_cues)
        or any(re.search(p, text) is not None for p in analysis_token_cues)
    )
    if not (any(c in text for c in product_cues) and has_analysis_cue):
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


def _request_mentions_atv(user_message: str) -> bool:
    t = (user_message or "").lower()
    return "average transaction value" in t or re.search(r"\batv\b", t) is not None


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
    # Also accept direct SALES-only active client counts.
    # Example: COUNT(DISTINCT CNT_ID) with WHERE TRX_TYPE = 'SALES'.
    has_direct_sales_distinct = (
        re.search(
            r"count\s*\(\s*distinct\s*[\w`\.]*cnt_id\s*\)[\s\S]*\bwhere\b[\s\S]*trx_type\s*=\s*['\"]sales['\"]",
            s,
            flags=re.IGNORECASE,
        )
        is not None
    )
    # Accept any CTE/subquery name that builds DISTINCT CNT_ID with SALES filter,
    # as long as it is reused later (JOIN or FROM) for downstream metrics.
    has_generic_sales_cte = (
        re.search(
            r"with\s+([a-z_][\w]*)\s+as\s*\([\s\S]*select\s+distinct[\s\S]*cnt_id[\s\S]*where[\s\S]*trx_type\s*=\s*['\"]sales['\"]",
            s,
            flags=re.IGNORECASE,
        )
        is not None
        and re.search(r"(join|from)\s+[a-z_][\w]*", s, flags=re.IGNORECASE) is not None
    )
    # Broad fallback: queries that apply SALES filter in an upstream CTE/subquery
    # and count DISTINCT CNT_ID downstream should be accepted.
    has_sales_filter_any = re.search(r"trx_type\s*=\s*['\"]sales['\"]", s, flags=re.IGNORECASE) is not None
    has_distinct_cnt_any = re.search(
        r"(count\s*\(\s*distinct\s*[\w`\.]*cnt_id\s*\))|(select\s+distinct[\s\S]*cnt_id)",
        s,
        flags=re.IGNORECASE,
    ) is not None
    has_sales_based_client_logic = has_sales_filter_any and has_distinct_cnt_any
    return (
        has_case_gate
        or (has_cte_gate and has_join_gate)
        or has_direct_sales_distinct
        or has_generic_sales_cte
        or has_sales_based_client_logic
    )


def _has_active_client_scoped_captured_numerator(sql: str) -> bool:
    """
    Check that captured spend (TRX_CNT_CAPTURED='Captured') is scoped to an
    active-client set rather than all clients in period.
    """
    s = (sql or "").lower()
    if "trx_cnt_captured" not in s or "captured" not in s:
        return False
    # Typical safe patterns: join to active_clients/active_base-like set by CNT_ID,
    # or filter captured rows with CNT_ID IN (SELECT ... FROM active_* set).
    has_join_active_named = re.search(
        r"join\s+(active_clients[\w]*|active_base[\w]*)\b[\s\S]*\bcnt_id\b",
        s,
        flags=re.IGNORECASE,
    ) is not None
    has_in_active_named = re.search(
        r"cnt_id\s+in\s*\(\s*select[\s\S]*\bcnt_id\b[\s\S]*from\s+(active_clients[\w]*|active_base[\w]*)",
        s,
        flags=re.IGNORECASE,
    ) is not None
    has_generic_active_join = re.search(
        r"join\s+[a-z_][\w]*active[a-z_0-9]*\b[\s\S]*\bcnt_id\b",
        s,
        flags=re.IGNORECASE,
    ) is not None
    # Also accept queries that define active set with required filters and then join any alias.
    defines_active_set = re.search(
        r"with\s+[a-z_][\w]*\s+as\s*\([\s\S]*select\s+distinct[\s\S]*cnt_id[\s\S]*where[\s\S]*trx_type\s*=\s*['\"]sales['\"][\s\S]*trx_cnt_captured\s*=\s*['\"]captured['\"]",
        s,
        flags=re.IGNORECASE,
    ) is not None
    joins_cnt = re.search(r"join\s+[a-z_][\w]*\s+[a-z_][\w]*[\s\S]*on[\s\S]*cnt_id", s, flags=re.IGNORECASE) is not None
    return has_join_active_named or has_in_active_named or has_generic_active_join or (defines_active_set and joins_cnt)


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
    wants_atv = _request_mentions_atv(user_message)
    s = sql.lower()
    is_prospect_only_branch = (
        "active_typo" in s
        and "prospect" in s
        and "trx_type" not in s
        and "trans_all" not in s
    )
    enforce_active_contract = wants_active and not is_prospect_only_branch
    enforce_captured_active_contract = (wants_active or wants_acs or (wants_atv and wants_active)) and not is_prospect_only_branch

    if enforce_active_contract and not _has_sales_active_client_gate(sql):
        errors.append(
            "Active clients must be derived from SALES clients only (TRX_TYPE='SALES'), not raw DISTINCT CNT_ID."
        )
    if enforce_captured_active_contract:
        has_captured_filter = "trx_cnt_captured" in s and "captured" in s
        if not has_captured_filter:
            errors.append(
                "Active clients must keep captured only: include TRX_CNT_CAPTURED = 'Captured' in active-client logic."
            )

    if wants_acs:
        has_captured_filter = "trx_cnt_captured" in s and "captured" in s
        if not has_captured_filter:
            errors.append("ACS requires CRS logic with TRX_CNT_CAPTURED = 'Captured'.")
        if not _has_sales_active_client_gate(sql):
            errors.append(
                "ACS must first build the active-client set from SALES clients, then compute CRS/ACS on that set."
            )
        if not _has_active_client_scoped_captured_numerator(sql):
            errors.append(
                "ACS numerator must be CRS of active clients only; scope captured spend by joining/filtering on the active-client set."
            )

    if wants_atv:
        has_captured_filter = "trx_cnt_captured" in s and "captured" in s
        if not has_captured_filter:
            errors.append("ATV must use CRS of active clients; include TRX_CNT_CAPTURED = 'Captured'.")
        if not _has_sales_active_client_gate(sql):
            errors.append(
                "ATV must use the active-client set derived from SALES clients."
            )
        if not _has_active_client_scoped_captured_numerator(sql):
            errors.append(
                "ATV numerator must be scoped to active clients (CRS_active_clients), not all clients."
            )

    # Detect common anti-pattern: raw distinct clients combined with SALES+RETURN filter.
    anti_pattern = (
        re.search(r"count\s*\(\s*distinct\s+[\w`\.]*cnt_id\s*\)", s) is not None
        and re.search(r"trx_type\s+in\s*\([\s\S]*sales[\s\S]*return[\s\S]*\)", s) is not None
        and not _has_sales_active_client_gate(sql)
    )
    if anti_pattern and (enforce_active_contract or wants_acs):
        errors.append(
            "Query mixes COUNT(DISTINCT CNT_ID) with TRX_TYPE IN (SALES, RETURN) without a SALES-only active-client gate."
        )

    return errors


def _normalize_sql_signature(sql: str) -> str:
    """Normalize SQL text for duplicate-attempt detection."""
    if not sql:
        return ""
    s = re.sub(r"\s+", " ", sql.strip().lower())
    s = re.sub(r"\s*=\s*", "=", s)
    s = re.sub(r"\blimit\s+\d+\b", "limit ?", s)
    return s


def _sql_preflight_errors(sql: str) -> List[str]:
    """
    Fast SQL checks to catch deterministic failures before BigQuery calls.
    Keep this lightweight and conservative.
    """
    s = (sql or "").lower()
    errors: List[str] = []
    if not s:
        return errors

    if re.search(r"\btrc_[a-z0-9_]+\b", s):
        errors.append("Detected typo column prefix 'TRC_'. Use 'TRX_' columns.")
    if re.search(r"\bcpt_id\b", s):
        errors.append("Detected non-existent column 'CPT_ID'. Use CNT_ID for client key.")

    references_trans = "lpg_dwh_prod.trans_all" in s or re.search(r"\bfrom\s+trans_all\b", s) is not None
    has_unqualified_prd = re.search(r"(?<![a-z0-9_\.])prd_[a-z0-9_]+", s) is not None
    if references_trans and has_unqualified_prd:
        errors.append(
            "PRD_* columns are unqualified in a TRANS_ALL scope. Join PRODUCTS_ALL_LP and use qualified product aliases (e.g., P.PRD_SUBSEGMENT_V2_D_FINAL)."
        )
    return errors


def _is_multi_group_targeting_request(user_message: str) -> bool:
    t = (user_message or "").lower()
    has_numbered_groups = re.search(r"(^|\n)\s*\d+\s*[\.\)]", t) is not None
    mentions_targeting = any(x in t for x in ["campaign type", "target", "prospects", "clients", "targeting"])
    return has_numbered_groups and mentions_targeting


def _is_targeting_export_request(user_message: str) -> bool:
    """Heuristic for targeting/export campaign requests."""
    t = (user_message or "").lower()
    cues = (
        "targeting",
        "target list",
        "campaign type",
        "campaign list",
        "audience",
        "prospects",
        "1-to-1",
        "export",
    )
    return any(c in t for c in cues)


def _is_sizing_sql(sql: str) -> bool:
    """Detect sizing SQL (count by campaign/target group)."""
    s = (sql or "").lower()
    has_group_cols = ("target_group" in s and "campaign" in s) or ("group by" in s and "target_group" in s)
    has_count = "count(" in s
    return has_group_cols and has_count


def _is_client_list_sql(sql: str) -> bool:
    """
    Detect row-level client list SQL that should be wrapped for export output.
    Keep this conservative to avoid rewriting sizing/analytics queries.
    """
    s = (sql or "").lower()
    if _is_sizing_sql(s):
        return False
    mentions_cnt = "cnt_id" in s
    mentions_group_labels = "target_group" in s or "campaign" in s
    has_aggregate = any(x in s for x in ["count(", "sum(", "avg(", "group by"])
    return mentions_cnt and mentions_group_labels and not has_aggregate


def _has_fixed_targeting_output_wrapper(sql: str) -> bool:
    s = (sql or "").lower()
    return "output as" in s and "from clients as a" in s and "dim_cnt_contacts" in s and "sf_clients" in s


def _build_fixed_targeting_output_sql(clients_sql: str) -> str:
    """
    Build fixed targeting export SQL where CLIENTS is the LLM subquery.
    This enforces a consistent CRM export shape while preserving audience logic.
    """
    base_clients_sql = (clients_sql or "").strip().rstrip(";").strip()
    has_client_stats = "client_stats" in base_clients_sql.lower()
    client_stats_join = ""
    if has_client_stats:
        client_stats_join = (
            "LEFT JOIN CLIENT_STATS AS E\n"
            "ON A.CNT_ID = E.CNT_ID\n"
        )
    return (
        "WITH CLIENTS AS (\n"
        f"{base_clients_sql}\n"
        "),\n"
        "OUTPUT AS(\n"
        "SELECT * FROM(\n"
        "SELECT A.*,B.BA_NAME FROM(\n"
        "SELECT COALESCE(B.CNT_SFCC_ACCOUNT_ID,F.Id) AS CNT_SFCC_ACCOUNT_ID\n"
        "      ,COALESCE(B.CNT_PERSON_CONTACT_ID,F.PersonContactId) AS CNT_PERSON_CONTACT_ID\n"
        "      ,COALESCE(C.STR_REGION,D.STR_REGION,B.CNT_REGISTR_COUNTRY_CODE) AS STR_REGION\n"
        "      ,COALESCE(C.STR_SUBREGION,D.STR_SUBREGION,B.CNT_REGISTR_COUNTRY_CODE) AS STR_SUBREGION\n"
        "      ,COALESCE(C.STR_MARKET,B.CNT_REGISTR_COUNTRY_CODE) AS STR_MARKET\n"
        "      ,COALESCE(C.STR_NAME,D.STR_NAME) AS STR_NAME\n"
        "      ,COALESCE(C.STR_ID,D.STR_ID) AS STR_ID\n"
        "      ,COALESCE(C.STR_BA_ID,B.CNT_REGISTR_BA) AS BA_ID\n"
        "      ,A.*\n"
        "      ,B.CNT_REGISTR_DATE\n"
        "      ,B.CNT_TREATMENT\n"
        "      ,B.CNT_CONTACTABLE_FLAG\n"
        "      ,B.CNT_CONTACTABLE_BY_PHONE_FLAG\n"
        "      ,B.CNT_CONTACTABLE_BY_MAIL_FLAG\n"
        "      ,B.CNT_CONTACTABLE_BY_EMAIL_FLAG\n"
        "      ,B.CNT_CONTACTABLE_BY_SMS_FLAG\n"
        "      ,B.CNT_CONTACTABLE_BY_PERSONAL_EMAIL_FLAG\n"
        "      ,B.CNT_CONTACTABLE_BY_SURVEY_FLAG\n"
        "FROM CLIENTS AS A\n"
        "LEFT JOIN `lpg-lakehouse-test.lpg_lkh.DIM_CNT_CONTACTS` AS B\n"
        "ON A.CNT_ID = B.CNT_ID\n"
        "LEFT JOIN `analytics-cloud-358904.user_dimsot.CLIENTS_MARKET_ALLOCATION_DURATION` AS C\n"
        "ON A.CNT_ID = C.CNT_ID\n"
        "AND CURRENT_DATE() BETWEEN C.START_DT AND C.END_DT\n"
        "LEFT JOIN `lpg_dwh_prod.STORES_ALL` AS D\n"
        "ON B.CNT_REGISTR_POS = D.STR_POS_ID\n"
        f"{client_stats_join}"
        "LEFT JOIN `lpg-lakehouse-prod.lpg_lkh_sf_in.SF_CLIENTS` AS F\n"
        "ON A.CNT_ID = F.IPPOSID__C\n"
        "WHERE 1 = 1\n"
        "AND D.STR_STATUS = 'Open') AS A\n"
        "LEFT JOIN `lpg_dwh_prod.DIM_BA_BAS` AS B\n"
        "ON A.BA_ID = B.BA_ID))\n"
        "SELECT * FROM OUTPUT\n"
        "WHERE CNT_SFCC_ACCOUNT_ID IS NOT NULL"
    )


def _build_compact_targeting_hint(user_message: str) -> Optional[str]:
    """
    Build a compact internal hint for long numbered targeting prompts to
    reduce exploratory tool churn.
    """
    if not _is_multi_group_targeting_request(user_message):
        return None
    lines = [ln.strip() for ln in (user_message or "").splitlines() if ln.strip()]
    campaign_line = next((ln for ln in lines if "campaign type" in ln.lower()), "")
    groups: List[str] = []
    for ln in lines:
        if re.match(r"^\d+\s*[\.\)]", ln):
            groups.append(re.sub(r"^\d+\s*[\.\)]\s*", "", ln).strip())
    if not groups:
        groups = [re.sub(r"\s+", " ", m).strip() for m in re.findall(r"\d+\.\s*([^\n]+)", user_message or "")]
    groups = [g for g in groups if g]
    if not groups:
        return None
    compact_lines = [
        "Numbered multi-group targeting request detected.",
        "Use one CTE per group and UNION ALL with TARGET_GROUP label.",
        "Before any PRD_* filter in transaction scopes, ensure PRODUCTS_ALL_LP is joined and product columns are qualified.",
        "Avoid exploratory retries: produce one complete SQL draft first, then run.",
    ]
    if campaign_line:
        compact_lines.append(f"CampaignType: {campaign_line}")
    for i, group in enumerate(groups, start=1):
        compact_lines.append(f"Group{i}: {group}")
    return "\n".join(compact_lines)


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


def _is_non_analytic_or_abusive_request(user_message: str) -> bool:
    """
    Detect off-topic or abusive prompts that should not enter analyst execution flow.
    """
    t = (user_message or "").strip().lower()
    if not t:
        return True

    analytic_cues = (
        "active client", "target", "targeting", "audience", "campaign",
        "kpi", "rs", "crs", "acs", "atv", "yoy", "region", "store",
        "product", "collection", "subsegment", "distinct", "sql", "query",
        "sales", "buyers", "clients", "segment", "schema", "table", "column",
    )
    has_analytic_cue = any(c in t for c in analytic_cues)

    abusive_cues = (
        "fuck", "f***", "stupid", "idiot", "dumb", "shut up",
    )
    has_abusive = any(c in t for c in abusive_cues)

    off_topic_cues = (
        "joke", "poem", "song", "weather", "movie", "politics", "who are you",
        "hello", "hi", "hey", "test",
    )
    has_off_topic = any(c in t for c in off_topic_cues)

    # Block obvious abusive/off-topic messages unless they also clearly include
    # a CRM analytics ask.
    if (has_abusive or has_off_topic) and not has_analytic_cue:
        return True
    return False


def _coherence_guard_response(user_message: str) -> Optional[str]:
    if _is_non_analytic_or_abusive_request(user_message):
        return (
            "I can only help with CRM analytics and targeting requests. "
            "Please ask for a concrete analysis, for example: "
            "'active clients by region for 2025', "
            "'ACS/ATV/CRS by region', or "
            "'build a targeting audience for Skin Caviar buyers'."
        )
    return None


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

    # Exceptional-only schema policy:
    # schema context is injected in the system prompt, so automatic get_schema
    # should run only for explicit schema-discovery asks.
    asks_schema_help = any(
        w in text
        for w in [
            "schema",
            "table",
            "tables",
            "column",
            "columns",
            "field",
            "fields",
            "what table",
            "which table",
            "what column",
            "which column",
        ]
    )
    if not asks_schema_help:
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
MAX_CONSECUTIVE_SQL_ERRORS = 3
MAX_REPEAT_SQL_SIGNATURE = 2
MAX_REPEAT_CONTRACT_SIGNATURE = 2


def run_analyst_agent(
    user_message: str,
    conversation_history: Optional[List[dict]] = None,
    max_iterations: Optional[int] = None,
    timeout_seconds: Optional[int] = None,
    on_query_result: Optional[Any] = None,
    memory: Optional[dict] = None,
    use_router: bool = True,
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
    semantic_registry = load_semantic_registry()
    parsed_spec = parse_queryspec(user_message)
    logical_plan = build_logical_plan(parsed_spec)
    _emit("llm_ready", {"provider": cfg.get("provider"), "model": model})
    tools_to_use = ANALYST_TOOLS
    if use_router:
        _emit("router_start")
        routed = route_intent(user_message, client, model=model)
        allowed = routed.get("allowed_tools")
        if allowed:
            tools_to_use = [t for t in ANALYST_TOOLS if t["function"]["name"] in allowed]
        _emit("router_done", {"allowed_tools": [t["function"]["name"] for t in tools_to_use]})
    system_prompt = build_analyst_system_prompt(memory=memory, query_spec=parsed_spec)
    messages: List[dict] = [{"role": "system", "content": system_prompt}]
    if conversation_history:
        for m in conversation_history:
            if m.get("role") in ("user", "assistant") and m.get("content"):
                messages.append({"role": m["role"], "content": m["content"]})
    messages.append({"role": "user", "content": user_message})
    messages.append(
        {
            "role": "system",
            "content": (
                "Deterministic planning context:\n"
                f"QuerySpec={json.dumps(parsed_spec.to_dict(), ensure_ascii=False)}\n"
                f"LogicalPlan={json.dumps(logical_plan.to_dict(), ensure_ascii=False)}"
            ),
        }
    )
    term_candidates = OrderedDict()
    for token in re.findall(r"[A-Za-z][A-Za-z\s\-]{2,40}", user_message or ""):
        t = token.strip().lower()
        if t in term_candidates or len(term_candidates) >= 8:
            continue
        term_candidates[t] = resolve_term(t)
    resolved_terms = [v for v in term_candidates.values() if v.get("resolved")]
    if resolved_terms:
        messages.append(
            {
                "role": "system",
                "content": "Resolved semantic terms: " + json.dumps(resolved_terms, ensure_ascii=False),
            }
        )
    compact_targeting_hint = _build_compact_targeting_hint(user_message)
    if compact_targeting_hint:
        messages.append({"role": "system", "content": compact_targeting_hint})

    coherence_guard = _coherence_guard_response(user_message)
    if coherence_guard:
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
            "validation_reason": "Request is outside CRM analytics scope.",
            "rule_checks": [],
            "query_spec": parsed_spec.to_dict(),
            "logical_plan": logical_plan.to_dict(),
            "semantic_registry_loaded": bool(semantic_registry),
        }
        if return_benchmark:
            return coherence_guard, [], None, benchmark
        return coherence_guard, [], None, None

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
            "query_spec": parsed_spec.to_dict(),
            "logical_plan": logical_plan.to_dict(),
            "semantic_registry_loaded": bool(semantic_registry),
        }
        if return_benchmark:
            return clarification, [], None, benchmark
        return clarification, [], None, None

    steps: List[dict] = []
    agent_trace: List[dict] = []
    final_response = ""
    tool_error_count = 0
    consecutive_sql_errors = 0
    sql_signature_counts: Dict[str, int] = {}
    contract_signature_counts: Dict[str, int] = {}
    sql_guardrail_replans = 0
    validation_failures = consecutive_failures
    targeting_export_blocked = False
    targeting_security_mode = _is_targeting_export_request(user_message)

    def _execute_tool_with_guardrails(
        name: str,
        args: Dict[str, Any],
        result_store: Optional[dict] = None,
    ) -> Tuple[str, bool]:
        nonlocal consecutive_sql_errors, targeting_export_blocked

        if name not in {"execute_read_only_query", "execute_final_query"}:
            result = run_tool(name, args, result_store=result_store)
            return result, False

        sql_text = str(args.get("sql", ""))
        if not sql_text.strip():
            compiled = compile_sql_payload(parsed_spec, logical_plan)
            sql_text = compiled.get("sql", "")
            args = dict(args)
            args["sql"] = sql_text
        if targeting_security_mode and _is_client_list_sql(sql_text):
            targeting_export_blocked = True
            return (
                "Security policy block: client-level targeting export query execution is disabled in chat. "
                "Run sizing only and provide the query text/download instead of executing the final export table.",
                False,
            )
        if (
            targeting_security_mode
            and _is_client_list_sql(sql_text)
            and not _has_fixed_targeting_output_wrapper(sql_text)
        ):
            sql_text = _build_fixed_targeting_output_sql(sql_text)
            args = dict(args)
            args["sql"] = sql_text
        signature = _normalize_sql_signature(sql_text)
        if signature:
            sql_signature_counts[signature] = sql_signature_counts.get(signature, 0) + 1
            if sql_signature_counts[signature] > MAX_REPEAT_SQL_SIGNATURE:
                consecutive_sql_errors += 1
                return (
                    "Error: Repeated SQL attempt detected with no material change.\n"
                    "Fix: rebuild the SQL from a compact group-by-group plan and avoid retrying the same pattern.",
                    True,
                )

        preflight_errors = _sql_preflight_errors(sql_text)
        template_preflight = compile_sql_payload(parsed_spec, logical_plan)
        template_errors = template_preflight.get("preflight_errors", [])
        if template_errors and preflight_errors:
            preflight_errors = preflight_errors + [f"Template preflight: {e}" for e in template_errors[:4]]
        if preflight_errors:
            consecutive_sql_errors += 1
            return (
                "Error: SQL failed preflight checks.\n- "
                + "\n- ".join(preflight_errors)
                + "\n\nFix: correct the SQL structure before query execution.",
                consecutive_sql_errors >= MAX_CONSECUTIVE_SQL_ERRORS,
            )

        sql_contract_errors = _request_sql_contract_errors(user_message=user_message, sql=sql_text)
        if sql_contract_errors:
            deterministic = compile_sql_payload(parsed_spec, logical_plan)
            if deterministic.get("ready"):
                sql_text = deterministic.get("sql", sql_text)
                args = dict(args)
                args["sql"] = sql_text
                sql_contract_errors = _request_sql_contract_errors(user_message=user_message, sql=sql_text)
            if not sql_contract_errors:
                result = run_tool(name, args, result_store=result_store)
                if _is_tool_error(result):
                    consecutive_sql_errors += 1
                else:
                    consecutive_sql_errors = 0
                return result, consecutive_sql_errors >= MAX_CONSECUTIVE_SQL_ERRORS
            signature_key = f"{signature}|{'|'.join(sql_contract_errors)}"
            contract_signature_counts[signature_key] = contract_signature_counts.get(signature_key, 0) + 1
            repeated_contract = contract_signature_counts[signature_key] > MAX_REPEAT_CONTRACT_SIGNATURE
            consecutive_sql_errors += 1
            if repeated_contract:
                return (
                    "Error: Repeated SQL request-contract failure with the same pattern.\n- "
                    + "\n- ".join(sql_contract_errors)
                    + "\n\nFix: switch to a deterministic rebuild: one CTE per target group, UNION ALL, then apply product filters on joined PRODUCTS_ALL_LP aliases.",
                    True,
                )
            return (
                "Error: SQL failed request-contract checks.\n- "
                + "\n- ".join(sql_contract_errors)
                + "\n\nFix: derive active clients from SALES first, then compute CRS/ACS on that active set.",
                consecutive_sql_errors >= MAX_CONSECUTIVE_SQL_ERRORS,
            )

        result = run_tool(name, args, result_store=result_store)
        if _is_tool_error(result):
            consecutive_sql_errors += 1
        else:
            consecutive_sql_errors = 0
        return result, consecutive_sql_errors >= MAX_CONSECUTIVE_SQL_ERRORS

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
            if _has_query_execution_step(steps):
                # Query evidence exists; keep usable output and avoid hard timeout UX.
                final_status = "partial_success"
                if not (final_response or "").strip():
                    final_response = "I executed the request and prepared results. See the table output below."
            else:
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
            if enable_tool_trace:
                log_tool_call(
                    "agent_reasoning",
                    {"phase": "main_loop"},
                    (msg.content or "").strip(),
                    status="success",
                )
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
        sql_guardrail_triggered = False
        for tc in msg.tool_calls:
            tool_call_count += 1
            name = tc.function.name
            try:
                args = json.loads(tc.function.arguments) if tc.function.arguments else {}
            except json.JSONDecodeError:
                args = {}
            _emit("tool_start", {"tool": name, "args": args})
            tool_started_at = time.time()
            result, hit_sql_guardrail = _execute_tool_with_guardrails(name, args, result_store=result_store)
            latency_ms = (time.time() - tool_started_at) * 1000.0
            sql_guardrail_triggered = sql_guardrail_triggered or hit_sql_guardrail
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
                log_tool_call(name, args, result, status=status, latency_ms=latency_ms)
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
        if sql_guardrail_triggered:
            if sql_guardrail_replans < 1:
                sql_guardrail_replans += 1
                consecutive_sql_errors = 0
                messages.append(
                    {
                        "role": "system",
                        "content": (
                            "Stop repeating similar failing SQL. Rebuild deterministically now:\n"
                            "1) one CTE per target group,\n"
                            "2) UNION ALL with labels,\n"
                            "3) join PRODUCTS_ALL_LP before any PRD_* filter,\n"
                            "4) run one corrected query."
                        ),
                    }
                )
            else:
                final_response = (
                    "I stopped repeated failing SQL retries to keep this fast. "
                    "Please retry once; the next run will use deterministic rebuild mode."
                )
                final_status = "sql_guardrail_stop"
                break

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
        has_stall_chatter = _has_process_chatter(final_response)
        if asks_time_clarification or claims_access_limit or claims_data_unavailable or has_stall_chatter:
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
                        "Never use process chatter like 'please hold on' or 'I will now run'. "
                        "Either run tools and return results, or return a concise concrete error with next action. "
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
                if enable_tool_trace:
                    log_tool_call(
                        "agent_reasoning",
                        {"phase": "retry"},
                        retry_msg.content.strip(),
                        status="success",
                    )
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
                retry_sql_guardrail = False
                for tc in retry_msg.tool_calls:
                    tool_call_count += 1
                    name = tc.function.name
                    try:
                        args = json.loads(tc.function.arguments) if tc.function.arguments else {}
                    except json.JSONDecodeError:
                        args = {}
                    _emit("tool_start", {"tool": name, "args": args, "phase": "retry"})
                    tool_started_at = time.time()
                    result, hit_sql_guardrail = _execute_tool_with_guardrails(name, args, result_store=result_store)
                    latency_ms = (time.time() - tool_started_at) * 1000.0
                    retry_sql_guardrail = retry_sql_guardrail or hit_sql_guardrail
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
                        log_tool_call(name, args, result, status=status, latency_ms=latency_ms)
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
                if retry_sql_guardrail:
                    messages.append(
                        {
                            "role": "system",
                            "content": (
                                "SQL retries are repeating failures. Rebuild once using deterministic structure "
                                "(group CTEs + UNION ALL + proper PRODUCTS_ALL_LP joins for PRD_* filters)."
                            ),
                        }
                    )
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
            "query_spec": parsed_spec.to_dict(),
            "logical_plan": logical_plan.to_dict(),
            "semantic_registry_loaded": bool(semantic_registry),
        }
        if return_benchmark:
            return final_response, steps, extracted_sql, benchmark
        return final_response, steps, extracted_sql, None

    if use_validator and final_response:
        _emit("validator_start")
        context = build_context(user_message, steps, final_response)
        passed, action, reason, details = validate_response(user_message, final_response, context, client, model=model)
        if enable_tool_trace:
            failed_checks = [
                c for c in (details or {}).get("checks", []) if not c.get("passed", True)
            ]
            validator_output = {
                "passed": bool(passed),
                "action": action,
                "reason": reason,
                "failed_checks_count": len(failed_checks),
                "failed_checks": failed_checks[:10],
            }
            log_tool_call(
                "validate_response",
                {
                    "user_message": user_message[:500],
                    "has_tool_errors": bool(context.get("tool_errors")),
                    "evidence_items_count": len(context.get("evidence_items", [])),
                },
                json.dumps(validator_output, ensure_ascii=False),
                status="success" if passed else "error",
            )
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
                if enable_tool_trace:
                    log_tool_call(
                        "agent_reasoning",
                        {"phase": "validator_replan"},
                        resp2_msg.content.strip(),
                        status="success",
                    )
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
                replan_sql_guardrail = False
                for tc in resp2_msg.tool_calls:
                    tool_call_count += 1
                    name = tc.function.name
                    try:
                        args = json.loads(tc.function.arguments) if tc.function.arguments else {}
                    except json.JSONDecodeError:
                        args = {}
                    _emit("tool_start", {"tool": name, "args": args, "phase": "replan"})
                    tool_started_at = time.time()
                    result, hit_sql_guardrail = _execute_tool_with_guardrails(name, args, result_store=result_store)
                    latency_ms = (time.time() - tool_started_at) * 1000.0
                    replan_sql_guardrail = replan_sql_guardrail or hit_sql_guardrail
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
                        log_tool_call(name, args, result, status=status, latency_ms=latency_ms)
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
                if replan_sql_guardrail:
                    messages.append(
                        {
                            "role": "system",
                            "content": (
                                "Replan phase still hit repeated SQL failures. "
                                "Use one deterministic query rebuild and avoid repeated variants."
                            ),
                        }
                    )
                follow_up = client.chat.completions.create(model=model, messages=messages)
                if follow_up.choices and follow_up.choices[0].message.content:
                    final_response = follow_up.choices[0].message.content.strip()
            extracted_sql = extract_sql_from_response(final_response) if final_response else None
            # Run deterministic checks on the replan output for observability.
            replan_details = evaluate_rule_checks(user_message, final_response)
            rule_checks = replan_details.get("checks", rule_checks)
            if enable_tool_trace:
                replan_failed_checks = [
                    c for c in (replan_details or {}).get("checks", []) if not c.get("passed", True)
                ]
                log_tool_call(
                    "validator_replan_rule_checks",
                    {"user_message": user_message[:500]},
                    json.dumps(
                        {
                            "failed_checks_count": len(replan_failed_checks),
                            "failed_checks": replan_failed_checks[:10],
                        },
                        ensure_ascii=False,
                    ),
                    status="success" if len(replan_failed_checks) == 0 else "error",
                )
        elif not passed and action == "ask_clarification":
            final_status = "clarification_required"
            final_response = (
                "I couldn't reliably retrieve what you requested. "
                "Please try again, or contact a human analyst for support."
            )

    # Output-only guard: allow CNT_ID-only SQL for intermediate internal checks,
    # but do not return CNT_ID-only SQL/output unless user explicitly asked for IDs.
    extracted_sql = extract_sql_from_response(final_response) if final_response else None
    if extracted_sql and _is_cnt_id_only_sql(extracted_sql) and not _user_explicitly_wants_ids(user_message):
        final_response = (
            "I can run CNT_ID-only checks internally, but I won't return ID-only output "
            "unless you explicitly request client IDs (CNT_ID/SFCC IDs)."
        )
        extracted_sql = None

    if targeting_export_blocked and not (final_response or "").strip():
        final_response = _ensure_targeting_security_notice("")

    # Final UX guard: remove non-actionable "hold on / I will now..." outputs.
    if final_response:
        final_response = _sanitize_non_actionable_response(final_response, steps)
        final_response = _enforce_business_friendly_output(user_message, final_response)
        final_response = _enforce_table_only_output(user_message, final_response)
        final_response = _enforce_sql_format_output(user_message, final_response, extracted_sql)
        if targeting_export_blocked:
            final_response = _ensure_targeting_security_notice(final_response)
        if final_status in {"success", "partial_success"}:
            final_response = apply_response_contract(final_response, parsed_spec)
        extracted_sql = extract_sql_from_response(final_response) if final_response else extracted_sql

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
        "query_spec": parsed_spec.to_dict(),
        "logical_plan": logical_plan.to_dict(),
        "semantic_registry_loaded": bool(semantic_registry),
    }
    if return_benchmark:
        _emit("run_complete", {"status": final_status})
        return final_response, steps, extracted_sql, benchmark
    _emit("run_complete", {"status": final_status})
    return final_response, steps, extracted_sql, None
