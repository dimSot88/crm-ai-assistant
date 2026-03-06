# CRM AI Analyst – Agent Specification

Recipe of what we have built. Use this as the reference for building and extending the agent.

---

## 0. Canonical Reference Set

For current and future development, use these documents together:

- `ASSISTANT_OPERATING_RULEBOOK.md`
- `KPI_DEFINITIONS_AND_SQL_CONTRACT.md`
- `SCHEMA_REFERENCE_AND_GET_SCHEMA_POLICY.md`
- `PRODUCT_HIERARCHY_AND_COLUMN_SELECTION.md`
- `TARGETING_README.md`
- `PRODUCT_COLUMN_REFERENCE.md`
- `tables_schema.sql`

If there is a conflict between files, resolve it and update all impacted docs. Do not keep contradictory business rules.

---

## 1. Design Principles

| Principle | Application in CRM Analyst |
|-----------|----------------------------|
| **Tool Governance** | Tools are deny-by-default (whitelist tables/columns); allowed tools defined in system prompt; tool call budget (max 20 per turn); log tool calls in steps; on tool failure return error + suggested SQL. |
| **Grounding Policy** | Claims about data, KPIs, or targeting must be supported by `get_distinct_values`, `get_schema`, or `execute_read_only_query` results. If no evidence, ask clarification or suggest running a query. |
| **Safety & Privacy** | Read-only queries only; no PII in prompts; credentials in .env/files only; redact in response if needed. |
| **Minimality** | Stop once answer is complete; avoid unnecessary tool calls; schema already in context, call `get_schema` only when needed. |

---

## 2. Pipeline Stages

| Stage | Current Implementation |
|-------|------------------------|
| **Router** | System prompt defines role + protocol; tools listed in `ANALYST_TOOLS`; optional intent router narrows allowed tools. |
| **Planner** | Implicit in ReAct loop; LLM decides next tool or final answer. |
| **Executor** | `run_tool()` in tools.py; `run_analyst_agent()` in engine.py; steps + benchmarks logged. |
| **Context Builder** | Conversation history + tool results appended to messages; structured validator context from `build_context()`. |
| **Validator** | Two layers: deterministic rule checks + LLM validation (coverage/grounding/safety) with replan/clarification path. |
| **Response Writer** | LLM generates final response; no pipeline jargon exposed. |
| **Memory Manager** | Implemented in session: response format preferences and provider/model selection. |

---

## 3. Implementation Checklist

### Implemented

- [x] Agent loop (ReAct) with tools
- [x] Tools: `get_schema`, `get_distinct_values`, `execute_read_only_query`
- [x] Tool governance: whitelisted tables/columns, read-only, row limits
- [x] System prompt: role, protocol, safety, La Prairie rules (RS/TRS/CRS, ACS, ATV, SF_CLIENTS, GROUPING SETS)
- [x] BigQuery execution when credentials configured
- [x] CSV/XLSX download when query runs
- [x] Max tool calls per turn (20), timeout (120s)
- [x] Schema context from tables_schema.sql + TARGETING_README + PRODUCT_COLUMN_REFERENCE

### Implemented (To Add items)

- [x] **Validator (hard gate)**: Before final response, check coverage, grounding, safety. On fail: replan or ask clarification. See `agent_components.validate_response`.
- [x] **Tool trace logging**: Persist `{tool_name, input, output, timestamp, status}` to `tool_traces.jsonl`. See `agent_components.log_tool_call`.
- [x] **Context builder**: Build `{evidence_items, tool_errors, assumptions}` from steps for validator. See `agent_components.build_context`.
- [x] **Router** (enable in sidebar): Optional first call to classify intent and narrow allowed tools (e.g. “targeting list” → restrict to targeting tools).
- [x] **Human handoff**: Trigger when 3+ validation failures or tool errors. See `agent_components.should_handoff`.
- [x] **Memory**: Format preferences (e.g. “always include SQL”) stored in session; avoid PII/financial data.

---

## 4. Tool Set

| Tool | Purpose | Governance |
|------|---------|------------|
| `get_schema` | Tables, columns, targeting guide, product reference | No DB call; file-based. |
| `get_distinct_values` | Valid values for filters | Whitelisted table/column; max 500 rows. |
| `execute_read_only_query` | Run SELECT | Single SELECT only; max 1000 rows; DDL/DML blocked. |

---

## 5. Business Rules (La Prairie)

- Targeting list: LEFT JOIN SF_CLIENTS, output CNT_SFCC_ACCOUNT_ID
- RS: Do not filter TRX_TYPE
- TRS: SUM(TRX_SALES_AMOUNT_CHF) WHERE TRX_TRANSACTIONAL_FLAG = 1
- CRS: TRX_CNT_CAPTURED = 'Captured'
- ACS: CRS of active clients / COUNT(DISTINCT active clients); first build active clients as DISTINCT CNT_ID with TRX_TYPE='SALES', then compute CRS on that active set using TRX_CNT_CAPTURED='Captured' (keep all TRX_TYPE so returns reduce total)
- ATV: total amount / COUNT(DISTINCT CONCAT(STR_POS_ID, '-', TRX_DATE))
- Cross-collection/multi-channel: Use GROUPING SETS when counting distinct clients by store hierarchy
- Product/Segment: Use get_distinct_values; never guess
- Segment duration: Type II tables; CURRENT_DATE BETWEEN START_DT AND END_DT when joining

---

## 6. Mandatory Pre-Response Checks

Before treating the response as final:

1. Do I need tools? (If yes and none called → ask or suggest.)
2. Is info potentially outdated? (For DB: tool results are fresh.)
3. Is request ambiguous? (If yes → ask 1 targeted clarification.)
4. Do I have enough evidence? (Claims backed by schema or query results?)
5. Is sensitive data exposed? (PII, credentials → redact.)
6. Does answer meet success criteria? (Addresses all parts of request?)

These can be encoded in the system prompt and/or a validator step.

Strict clarification policy (accuracy-first):

- If request needs a period and none is provided (active clients/KPI), ask clarification before analysis.
- If product analysis request lacks clear product value, ask clarification and/or run distinct-value precheck first.
- Do not finalize SQL/report when required business-rule checks fail; replan or ask clarification.

---

## 7. Strict Prohibitions

- Do not fabricate tool results
- Do not skip validation (once implemented)
- Do not expose internal reasoning or pipeline stages to user
- Do not call unauthorized tools
- Do not store credentials, financial data, health info, secrets

---

## 8. Success Definition

A successful response:

- Fully answers the user
- Is grounded in evidence (schema, distinct values, query results)
- Uses tools only when needed
- Is safe and compliant
- Is structured and clear (direct answer, then details/SQL)
- Contains no hallucinations
- Passes validation checks

---

## 9. LLM Provider Options and Benchmarking

The app supports two LLM providers:

- `openai` (online): uses `OPENAI_API_KEY`, optional `OPENAI_MODEL` and `OPENAI_BASE_URL`
- `ollama` (local): OpenAI-compatible endpoint (default `http://127.0.0.1:11434/v1`)

Recommended `.env` keys:

- `LLM_PROVIDER=openai` or `LLM_PROVIDER=ollama`
- `OPENAI_API_KEY=...`
- `OPENAI_MODEL=gpt-4o-mini`
- `OLLAMA_BASE_URL=http://127.0.0.1:11434/v1`
- `OLLAMA_MODEL=qwen2.5-coder:7b`
- `OLLAMA_API_KEY=ollama` (placeholder for OpenAI-compatible clients)

Benchmark fields (UI/API):

- `runtime_seconds`
- `first_response_seconds`
- `tool_call_count`
- `tool_error_count`
- `validator_replans`
- `sql_extracted`
- `status` (`success`, `handoff`, `timeout`)
- `validation_passed`
- `validation_action`
- `validation_reason`
- `rule_checks` (deterministic business-rule check outcomes)

---

## 10. Next Steps (Priority Order)

1. **Evaluation harness**: maintain benchmark suite (`benchmark_llm.ps1`) with expected-rule assertions and provider comparison outputs.
2. **Observability hardening**: persist per-run benchmark + validation metadata for trend analysis.
3. **Reliability safeguards**: improve timeout/error messaging and local-provider fallback guidance.
4. **Test coverage**: expand unit/integration tests for provider config, rule validator, and agent loop control flow.
5. **Business-rule evolution**: keep deterministic checks updated as new KPI/targeting rules are added.


