"""
Tools for the AI Analyst agent: schema context, distinct values, and optional query execution.
"""
import csv
import io
import json
import os
import re
import time
from typing import Any, Dict, List, Optional

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DOCS_DIR = os.path.join(APP_DIR, "docs")
# Schema file may live in workspace root (parent of crm_chat_app) or inside crm_chat_app
TABLES_SCHEMA_PATH = os.path.join(APP_DIR, "..", "tables_schema.sql")
TABLES_SCHEMA_PATH_ALT = os.path.join(APP_DIR, "tables_schema.sql")
SCHEMA_REFERENCE_MD_PATH = os.path.join(DOCS_DIR, "SCHEMA_REFERENCE.md")
SCHEMA_REFERENCE_JSON_PATH = os.path.join(DOCS_DIR, "TABLES_SCHEMA_REFERENCE.json")
README_PATH = os.path.join(DOCS_DIR, "TARGETING_README.md")
README_PATH_LEGACY = os.path.join(APP_DIR, "TARGETING_README.md")
MAPPING_PATH = os.path.join(DOCS_DIR, "PRODUCT_COLUMN_REFERENCE.md")
MAPPING_PATH_LEGACY = os.path.join(APP_DIR, "PRODUCT_COLUMN_REFERENCE.md")

# Full table names allowed for get_distinct_values (BigQuery). Column whitelist is built from schema.
ALLOWED_TABLES = frozenset({
    "lpg_dwh_prod.TRANS_ALL",
    "lpg_dwh_prod.PRODUCTS_ALL_LP",
    "lpg_dwh_prod.CONTACTS_ALL",
    "lpg_dwh_prod.STORES_ALL",
    "lpg_dwh_prod.DIM_BA_BAS",
    "lpg-lakehouse-test.lpg_lkh.DIM_CNT_CONTACTS",
    "analytics-cloud-358904.user_dimsot.CLIENTS_MARKET_ALLOCATION_DURATION",
    "user_dimsot.CLIENTS_SEGMENT_DURATION",
    "user_dimsot.CLIENTS_RFM_SEGMENT_DURATION",
    "lpg-lakehouse-prod.lpg_lkh_sf_in.SF_CLIENTS",
})

# Tables in schema file use short names; map to full name for validation when LLM passes short name.
SHORT_TO_FULL_TABLE = {
    "TRANS_ALL": "lpg_dwh_prod.TRANS_ALL",
    "PRODUCTS_ALL_LP": "lpg_dwh_prod.PRODUCTS_ALL_LP",
    "CONTACTS_ALL": "lpg_dwh_prod.CONTACTS_ALL",
    "STORES_ALL": "lpg_dwh_prod.STORES_ALL",
    "DIM_BA_BAS": "lpg_dwh_prod.DIM_BA_BAS",
}

# Segment tables (not in tables_schema.sql) - allow common columns for distinct/value inspection.
SEGMENT_TABLE_COLUMNS = frozenset({"CNT_ID", "ACTIVE_TYPO", "SEGMENT", "START_DT", "END_DT", "RFM_SEGMENT"})

# Safety limits: read-only, scoped to allowed tables/columns, row caps
MAX_ROWS_DISTINCT = 500   # get_distinct_values
MAX_ROWS_QUERY = 1000     # execute_read_only_query (max rows per SELECT)
MAX_ROWS_FINAL_QUERY = 2000  # execute_final_query read cap when SELECT
MAX_ROWS_TARGETING_QUERY = 5000  # targeting/export queries can return more rows
DISTINCT_CACHE_TTL_SECONDS = 300
SCHEMA_CACHE_TTL_SECONDS = 300

_SCHEMA_CACHE: Dict[str, Any] = {}
_DISTINCT_CACHE: Dict[str, Any] = {}


def _canonicalize_table_ref(table: str) -> str:
    """Normalize table reference text for whitelist checks."""
    return (table or "").strip().strip("`").strip()


def _resolve_allowed_table_case_insensitive(table: str) -> Optional[str]:
    """Return exact allowed table string when casing differs."""
    t = _canonicalize_table_ref(table)
    if not t:
        return None
    lower_map = {a.lower(): a for a in ALLOWED_TABLES}
    return lower_map.get(t.lower())


def _ensure_bigquery_credentials_env() -> Optional[str]:
    """
    Ensure GOOGLE_APPLICATION_CREDENTIALS points to a valid absolute file path.
    This prevents runtime failures when .env stores a relative credential path.
    Returns an error string when an explicit env path is configured but missing.
    """
    env_key = "GOOGLE_APPLICATION_CREDENTIALS"
    configured = (os.getenv(env_key) or "").strip()

    if configured and os.path.isabs(configured) and os.path.exists(configured):
        return None

    checked: List[str] = []
    candidates: List[str] = []
    if configured:
        candidates.extend(
            [
                configured,
                os.path.join(os.getcwd(), configured),
                os.path.join(APP_DIR, configured),
                os.path.join(os.path.dirname(APP_DIR), configured),
            ]
        )

    # Safe fallbacks for local runs when env path is absent or relative.
    candidates.extend(
        [
            os.path.join(APP_DIR, "analytics-cloud-358904-f22c41169d5b.json"),
            os.path.join(os.path.dirname(APP_DIR), "analytics-cloud-358904-f22c41169d5b.json"),
            os.path.join(APP_DIR, "bq-credentials.json"),
            os.path.join(os.path.dirname(APP_DIR), "bq-credentials.json"),
        ]
    )

    seen: set[str] = set()
    for candidate in candidates:
        if not candidate:
            continue
        abs_candidate = os.path.abspath(candidate)
        if abs_candidate in seen:
            continue
        seen.add(abs_candidate)
        checked.append(abs_candidate)
        if os.path.exists(abs_candidate):
            os.environ[env_key] = abs_candidate
            return None

    if configured:
        preview = ", ".join(checked[:4]) if checked else "(none)"
        return (
            f"configured credential file was not found: {configured}. "
            f"Checked: {preview}"
        )
    return None


def load_tables_schema_text() -> str:
    """Load tables_schema.sql content for context. Return empty string if not found."""
    for path in (TABLES_SCHEMA_PATH, TABLES_SCHEMA_PATH_ALT):
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    out = f.read()
                if out.strip():
                    return out
            except Exception:
                pass
    return ""


def load_schema_reference_markdown() -> str:
    """Load optional schema reference markdown for richer LLM context."""
    if not os.path.exists(SCHEMA_REFERENCE_MD_PATH):
        return ""
    try:
        with open(SCHEMA_REFERENCE_MD_PATH, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return ""


def load_schema_reference_json_text() -> str:
    """Load optional schema reference JSON for richer LLM context."""
    if not os.path.exists(SCHEMA_REFERENCE_JSON_PATH):
        return ""
    try:
        with open(SCHEMA_REFERENCE_JSON_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception:
        return ""


def _parse_tables_schema() -> dict[str, set[str]]:
    """Parse tables_schema.sql (TSV) into table_short_name -> set(column_name)."""
    out: dict[str, set[str]] = {}
    content = load_tables_schema_text()
    if not content:
        return out
    lines = content.splitlines()
    for i, line in enumerate(lines):
        if i == 0 and "table_name" in line.strip().lower():
            continue
        parts = line.strip().split("\t")
        if len(parts) >= 2:
            tbl, col = parts[0].strip(), parts[1].strip()
            if tbl and col:
                out.setdefault(tbl, set()).add(col)
    return out


def _build_table_columns_whitelist() -> dict[str, frozenset[str]]:
    """Full table name -> allowed columns for get_distinct_values."""
    parsed = _parse_tables_schema()
    result: dict[str, frozenset[str]] = {}
    for short, cols in parsed.items():
        full = SHORT_TO_FULL_TABLE.get(short)
        if full:
            result[full] = frozenset(cols)
    result["user_dimsot.CLIENTS_SEGMENT_DURATION"] = SEGMENT_TABLE_COLUMNS
    result["user_dimsot.CLIENTS_RFM_SEGMENT_DURATION"] = SEGMENT_TABLE_COLUMNS
    result["lpg-lakehouse-prod.lpg_lkh_sf_in.SF_CLIENTS"] = frozenset({"Id", "IPPOSID__C"})
    return result


TABLE_COLUMNS_WHITELIST = _build_table_columns_whitelist()


def normalize_table(table: str) -> Optional[str]:
    """Return full table name if allowed, else None."""
    t = _canonicalize_table_ref(table)
    direct = _resolve_allowed_table_case_insensitive(t)
    if direct:
        return direct

    # Accept short table names (case-insensitive).
    short_map = {k.lower(): v for k, v in SHORT_TO_FULL_TABLE.items()}
    short_hit = short_map.get(t.lower())
    if short_hit:
        return short_hit if short_hit in ALLOWED_TABLES else None

    # Accept fully-qualified refs (project.dataset.table) when dataset.table
    # is whitelisted, e.g. analytics-cloud-358904.lpg_dwh_prod.TRANS_ALL.
    parts = t.split(".")
    if len(parts) >= 3:
        dataset_table = ".".join(parts[-2:])
        direct2 = _resolve_allowed_table_case_insensitive(dataset_table)
        if direct2:
            return direct2
        short2 = short_map.get(dataset_table.lower())
        if short2:
            return short2 if short2 in ALLOWED_TABLES else None
        last = short_map.get(parts[-1].lower())
        if last:
            return last if last in ALLOWED_TABLES else None

    if t in SHORT_TO_FULL_TABLE:
        full = SHORT_TO_FULL_TABLE[t]
        return full if full in ALLOWED_TABLES else None
    return None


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


def _cache_get(store: Dict[str, Any], key: str, ttl_seconds: int) -> Optional[Any]:
    item = store.get(key)
    if not item:
        return None
    if (time.time() - float(item.get("ts", 0))) > ttl_seconds:
        store.pop(key, None)
        return None
    return item.get("value")


def _cache_set(store: Dict[str, Any], key: str, value: Any) -> None:
    store[key] = {"ts": time.time(), "value": value}


def _summarize_rows(columns: List[str], rows: List[tuple], sample_limit: int = 15) -> str:
    preview_rows = rows[:sample_limit]
    preview_csv = _rows_to_csv(columns, preview_rows)
    return (
        f"Columns: {', '.join(columns)}\n"
        f"Rows returned: {len(rows)}\n"
        f"Sample rows ({len(preview_rows)}):\n{preview_csv}"
    )


def get_schema(topic: Optional[str] = None) -> str:
    """
    Return schema and reference content for the agent.
    topic: optional filter e.g. "tables" or "product columns". None = full.
    """
    cache_key = f"schema::{(topic or '').strip().lower()}"
    cached = _cache_get(_SCHEMA_CACHE, cache_key, SCHEMA_CACHE_TTL_SECONDS)
    if cached:
        return cached
    schema_text = load_tables_schema_text()
    schema_md = load_schema_reference_markdown()
    schema_json = load_schema_reference_json_text()
    targeting = load_targeting_guide()
    product = load_product_mapping()
    active_clients_policy = (
        "=== ACTIVE CLIENTS & SEGMENT TIME POLICY ===\n"
        "- If user asks for active clients without a period, ask: R12M as of today, or another reference date (e.g. previous month close)?\n"
        "- For YTD or any explicit timeframe, active clients = clients with at least one SALES transaction (TRX_TYPE = 'SALES') in that period.\n"
        "- CLIENTS_SEGMENT_DURATION is R12M-based. If segment is required, evaluate segment at period_end_date (LMAX of requested period).\n"
        "- For segment joins, apply: reference_date BETWEEN START_DT AND END_DT, where reference_date = period_end_date when period is specified, else CURRENT_DATE()."
    )
    if topic and topic.strip().lower() == "product columns":
        out = (
            (product or "(Product column reference not found.)")
            + "\n\n---\nTables schema (excerpt):\n"
            + (schema_text[:8000] if schema_text else "")
            + "\n\n---\n"
            + active_clients_policy
        )
        _cache_set(_SCHEMA_CACHE, cache_key, out)
        return out
    if topic and topic.strip().lower() == "tables":
        out = (
            "TARGETING GUIDE (tables section):\n"
            + (targeting or "")
            + "\n\n---\nTables schema (column definitions):\n"
            + (schema_text or "(Not found.)")
            + ("\n\n---\nSchema reference markdown:\n" + schema_md if schema_md else "")
            + ("\n\n---\nSchema reference JSON:\n" + schema_json[:12000] if schema_json else "")
            + "\n\n---\n"
            + active_clients_policy
        )
        _cache_set(_SCHEMA_CACHE, cache_key, out)
        return out
    full = "=== TABLES SCHEMA (column definitions) ===\n" + (schema_text or "(Not found.)")
    if schema_md:
        full += "\n\n=== SCHEMA REFERENCE (markdown) ===\n" + schema_md
    if schema_json:
        full += "\n\n=== SCHEMA REFERENCE (json) ===\n" + schema_json[:12000]
    full += "\n\n=== TARGETING GUIDE ===\n" + (targeting or "(Not found.)")
    full += "\n\n=== PRODUCT COLUMN REFERENCE ===\n" + (product or "(Not found.)")
    full += "\n\n" + active_clients_policy
    _cache_set(_SCHEMA_CACHE, cache_key, full)
    return full


def get_distinct_values(table: str, column: str, where: Optional[str] = None) -> str:
    """
    Get distinct values for a column (for building filters). Returns result text or suggested SQL.
    table: full table name e.g. lpg_dwh_prod.PRODUCTS_ALL_LP or short PRODUCTS_ALL_LP.
    column: column name.
    where: optional safe WHERE fragment (e.g. PRD_CATEGORY IN ('24','25')). No semicolons or subqueries.
    """
    full_table = normalize_table(table)
    if not full_table:
        return f"Error: table '{table}' is not allowed. Allowed tables: {', '.join(sorted(ALLOWED_TABLES))}."
    allowed_cols = TABLE_COLUMNS_WHITELIST.get(full_table)
    if not allowed_cols:
        return f"Error: table '{full_table}' has no column whitelist."
    col = column.strip()
    if col not in allowed_cols:
        return f"Error: column '{col}' is not allowed for table {full_table}. Allowed columns: {', '.join(sorted(allowed_cols))}."
    # Sanitize where: only allow safe chars (no semicolon, no quote abuse for injection)
    where_clause = ""
    if where and where.strip():
        w = where.strip()
        if ";" in w or "/*" in w or "*/" in w:
            return "Error: invalid WHERE clause (semicolon or comments not allowed)."
        where_clause = " WHERE " + w
    cache_key = f"distinct::{full_table}::{col}::{(where or '').strip()}"
    cached = _cache_get(_DISTINCT_CACHE, cache_key, DISTINCT_CACHE_TTL_SECONDS)
    if cached:
        return cached
    # Backtick table name if it contains a dash (e.g. lpg-lakehouse-prod...)
    tbl_ref = f"`{full_table}`" if "-" in full_table else full_table
    sql = f"SELECT DISTINCT {col} FROM {tbl_ref}{where_clause} ORDER BY 1 LIMIT {MAX_ROWS_DISTINCT}"
    try:
        from google.cloud import bigquery
        creds_error = _ensure_bigquery_credentials_env()
        if creds_error:
            return f"BigQuery credentials error: {creds_error}"
        client = bigquery.Client()
        job = client.query(sql)
        rows = list(job.result(max_results=MAX_ROWS_DISTINCT))
        if not rows:
            return f"Query returned 0 rows.\nSQL used: {sql}"
        values = [str(r[0]) if r[0] is not None else "NULL" for r in rows]
        out = f"Distinct values ({len(values)}): " + ", ".join(values) + f"\n\nSQL used: {sql}"
        _cache_set(_DISTINCT_CACHE, cache_key, out)
        return out
    except ImportError:
        out = f"BigQuery client not installed. Run this SQL to get distinct values:\n\n{sql}"
        _cache_set(_DISTINCT_CACHE, cache_key, out)
        return out
    except Exception as e:
        return f"BigQuery error: {e}\n\nSQL you can run manually:\n{sql}"


def _rows_to_csv(columns: List[str], rows: List[tuple]) -> str:
    """Build CSV string from column names and row tuples. Safe for special chars."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    for row in rows:
        w.writerow(_cell_to_str(c) for c in row)
    return buf.getvalue()


def _cell_to_str(cell: Any) -> str:
    """Convert a BigQuery cell to string for CSV."""
    if cell is None:
        return ""
    if hasattr(cell, "isoformat"):  # date, datetime
        return cell.isoformat()
    return str(cell)


def _extract_sql_tables(sql: str) -> List[str]:
    """Extract table refs used in FROM/JOIN clauses."""
    refs = re.findall(r"(?:from|join)\s+`?([a-zA-Z0-9_.\-]+)`?", sql, flags=re.IGNORECASE)
    return [_canonicalize_table_ref(r) for r in refs if r and r.strip()]


def _extract_cte_names(sql: str) -> set[str]:
    """
    Best-effort extraction of CTE aliases from a WITH clause.
    Example: WITH a AS (...), b AS (...) SELECT ... -> {"a", "b"}.
    """
    matches = re.findall(r"(?:with|,)\s*([a-zA-Z_][\w]*)\s+as\s*\(", sql, flags=re.IGNORECASE)
    return {m.lower() for m in matches if m}


def _has_multiple_sql_statements(sql: str) -> bool:
    """
    Detect multi-statement SQL by semicolons outside quoted literals.
    Allows one trailing semicolon in single-statement queries.
    """
    s = (sql or "").strip()
    if not s:
        return False

    in_single = False
    in_double = False
    semicolons_outside_quotes = 0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "'" and not in_double:
            # Handle escaped single quote in SQL string literal ('')
            if in_single and i + 1 < n and s[i + 1] == "'":
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == ";" and not in_single and not in_double:
            semicolons_outside_quotes += 1
        i += 1

    if semicolons_outside_quotes == 0:
        return False
    if semicolons_outside_quotes > 1:
        return True
    # Exactly one semicolon: valid only if trailing.
    return not bool(re.search(r";\s*$", s))


def _is_targeting_export_sql(sql: str) -> bool:
    """Heuristic for targeting/export SQL that expects wider row output."""
    s = (sql or "").lower()
    return "sf_clients" in s and "cnt_sfcc_account_id" in s


def _sql_hygiene_errors(sql: str) -> List[str]:
    """
    Return blocking SQL hygiene errors to improve accuracy and safety.
    """
    errors: List[str] = []
    # Allow SELECT * only for targeting-export style SQL where wide profile output is expected.
    is_targeting_export_sql = _is_targeting_export_sql(sql)
    if re.search(r"select\s+\*", sql, flags=re.IGNORECASE) and not is_targeting_export_sql:
        errors.append("Avoid SELECT *; list explicit columns for stable analyst output.")
    if re.search(r"\bfrom\b", sql, flags=re.IGNORECASE) is None:
        errors.append("SELECT query must include a FROM clause.")
    refs = _extract_sql_tables(sql)
    if refs:
        cte_names = _extract_cte_names(sql)
        not_allowed = [
            r
            for r in refs
            if r.lower() not in cte_names and normalize_table(r) is None and r not in ALLOWED_TABLES
        ]
        if not_allowed:
            errors.append(
                "Query references non-allowed tables: "
                + ", ".join(sorted(set(not_allowed)))
                + ". Use only whitelisted tables."
            )
    return errors


def execute_read_only_query(
    sql: str,
    row_limit: Optional[int] = None,
    result_store: Optional[Dict[str, Any]] = None,
    max_rows_cap: Optional[int] = None,
) -> str:
    """
    Execute a read-only SELECT. Returns result summary with CSV data for the agent.
    When result_store is provided and query succeeds, sets result_store["query_result"]
    with {columns, rows, sql, csv} for download.
    """
    sql = sql.strip().rstrip(";").strip()
    is_targeting_export = _is_targeting_export_sql(sql)
    effective_cap = int(max_rows_cap) if max_rows_cap is not None else (
        MAX_ROWS_TARGETING_QUERY if is_targeting_export else MAX_ROWS_QUERY
    )
    if row_limit is None or row_limit > effective_cap:
        row_limit = effective_cap
    starts = sql.lstrip().upper()
    if not (starts.startswith("SELECT") or starts.startswith("WITH")):
        return "Error: only SELECT/CTE statements are allowed (read-only)."
    if any(x in sql.upper() for x in ("INSERT", "UPDATE", "DELETE", "DROP", "CREATE", "ALTER", "TRUNCATE")):
        return "Error: DDL/DML not allowed."
    if _has_multiple_sql_statements(sql):
        return "Error: only one statement allowed (no semicolon)."
    sql = re.sub(r";+\s*$", "", sql).strip()
    hygiene_errors = _sql_hygiene_errors(sql)
    if hygiene_errors:
        return (
            "Error: SQL failed analyst quality checks.\n- "
            + "\n- ".join(hygiene_errors)
            + "\n\nTip: call get_schema/get_distinct_values first, then rebuild SQL with explicit columns and allowed tables."
        )
    if "LIMIT" not in sql.upper():
        sql = sql + f" LIMIT {row_limit}"
    try:
        from google.cloud import bigquery
        creds_error = _ensure_bigquery_credentials_env()
        if creds_error:
            return f"Error: BigQuery credentials error: {creds_error}\n\nSQL: {sql}"
        client = bigquery.Client()
        job = client.query(sql)
        result = job.result(max_results=row_limit + 1)
        columns = [f.name for f in result.schema]
        rows = list(result)
        if len(rows) > row_limit:
            rows = rows[:row_limit]
        rows_tuples = [tuple(r.values()) for r in rows]
        csv_str = _rows_to_csv(columns, rows_tuples)
        if result_store is not None:
            result_store["query_result"] = {
                "columns": columns,
                "rows": rows_tuples,
                "sql": sql,
                "csv": csv_str,
            }
        summary = (
            f"Rows returned: {len(rows)} (max {effective_cap}).\n"
            + _summarize_rows(columns, rows_tuples, sample_limit=15)
        )
        summary += f"\nCSV bytes: {len(csv_str.encode('utf-8'))}"
        if is_targeting_export:
            summary += (
                "\n\nDisclaimer: Targeting export preview is capped at 5000 rows per run. "
                "Use additional filters or chunking for larger audiences."
            )
        return summary
    except ImportError:
        return f"BigQuery not configured. SQL to run:\n{sql}"
    except Exception as e:
        return f"Error: {e}\n\nSQL: {sql}"


def execute_final_query(
    sql: str,
    row_limit: Optional[int] = None,
    result_store: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Execute the final query with strict read-only guardrails.
    This is a straightforward alias for final SELECT execution only.
    """
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        return "Error: SQL is required."
    upper = sql.upper()
    has_write_keywords = any(
        k in upper for k in ("INSERT ", "UPDATE ", "DELETE ", "MERGE ", "DROP ", "CREATE ", "ALTER ", "TRUNCATE ")
    )
    if not (upper.startswith("SELECT") or upper.startswith("WITH")) or has_write_keywords:
        return (
            "Error: execute_final_query supports SELECT/CTE only. "
            "This app does not run CREATE/INSERT/UPDATE/DELETE statements."
        )
    is_targeting_export = _is_targeting_export_sql(sql)
    max_rows_allowed = MAX_ROWS_TARGETING_QUERY if is_targeting_export else MAX_ROWS_FINAL_QUERY
    safe_limit = row_limit if row_limit is not None else max_rows_allowed
    safe_limit = min(int(safe_limit), max_rows_allowed)
    return execute_read_only_query(
        sql=sql,
        row_limit=safe_limit,
        result_store=result_store,
        max_rows_cap=max_rows_allowed,
    )


# OpenAI tool definitions for chat.completions.create(tools=...)
ANALYST_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_schema",
            "description": "Get the data warehouse schema and targeting guide: table and column definitions, targeting rules, product column reference. Use before running a complex query to see tables and columns. Use when you need to confirm table or column names, or when the user asks about schema. Optional topic can be 'tables' or 'product columns' to get a subset.",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "description": "Optional: 'tables' for tables/schema only, 'product columns' for product reference only; omit for full schema and guides.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_distinct_values",
            "description": "Get distinct values for a column in a table. Use this before building filters (e.g. for PRD_PGR_D_2, PRD_SUBSEGMENT_V2_D_FINAL, PRD_SEGMENT, TRX_TYPE) so you use exact values from the data. Required for product/segment filters.",
            "parameters": {
                "type": "object",
                "properties": {
                    "table": {
                        "type": "string",
                        "description": "Full table name (e.g. lpg_dwh_prod.PRODUCTS_ALL_LP) or short name (e.g. PRODUCTS_ALL_LP).",
                    },
                    "column": {
                        "type": "string",
                        "description": "Column name (e.g. PRD_PGR_D_2, PRD_SUBSEGMENT_V2_D_FINAL).",
                    },
                    "where": {
                        "type": "string",
                        "description": "Optional WHERE clause fragment to restrict the distinct query (e.g. PRD_CATEGORY IN ('24','25') for skincare). No semicolons.",
                    },
                },
                "required": ["table", "column"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "execute_read_only_query",
            "description": "Execute a read-only SELECT only when you have enough information. Use for validation, row count, or small samples. Prefer get_distinct_values for single-column lookups. Max rows per query is enforced (1000 by default; targeting/export queries may return up to 5000).",
            "parameters": {
                "type": "object",
                "properties": {
                    "sql": {"type": "string", "description": "Single SELECT statement. LIMIT will be enforced if missing (max 1000 rows by default; up to 5000 for targeting/export SQL)."},
                    "row_limit": {"type": "integer", "description": "Max rows to return (default 1000; targeting/export SQL can go up to 5000)."},
                },
                "required": ["sql"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "execute_final_query",
            "description": (
                "Execute the final SQL query in a straightforward way with strict read-only safeguards. "
                "SELECT only; write statements are not allowed."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sql": {"type": "string", "description": "Single SQL statement to execute."},
                    "row_limit": {
                        "type": "integer",
                        "description": "For SELECT only: max rows to return (default 2000 for analytics, up to 5000 for targeting/export SQL).",
                    },
                },
                "required": ["sql"],
            },
        },
    },
]


def run_tool(name: str, arguments: dict[str, Any], result_store: Optional[Dict[str, Any]] = None) -> str:
    """Execute a tool by name with given arguments. Returns result string.
    When result_store is provided, execute_read_only_query may set result_store["query_result"] for download."""
    if name == "get_schema":
        return get_schema(topic=arguments.get("topic"))
    if name == "get_distinct_values":
        return get_distinct_values(
            table=arguments.get("table", ""),
            column=arguments.get("column", ""),
            where=arguments.get("where"),
        )
    if name == "execute_read_only_query":
        return execute_read_only_query(
            sql=arguments.get("sql", ""),
            row_limit=int(arguments.get("row_limit") or MAX_ROWS_QUERY),
            result_store=result_store,
        )
    if name == "execute_final_query":
        return execute_final_query(
            sql=arguments.get("sql", ""),
            row_limit=arguments.get("row_limit"),
            result_store=result_store,
        )
    return f"Unknown tool: {name}"
