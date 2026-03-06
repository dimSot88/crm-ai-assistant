# Schema Reference and `get_schema` Policy

Purpose: define how schema knowledge is sourced and when runtime schema retrieval is allowed, to reduce tool noise and improve SQL correctness.

Status: canonical policy for schema usage behavior.

---

## 1) Source of Truth Priority

Use schema sources in this order:

1. `tables_schema.sql` (base table/column dictionary).
2. curated business references:
   - `TARGETING_README.md`
   - `PRODUCT_COLUMN_REFERENCE.md`
   - `KPI_DEFINITIONS_AND_SQL_CONTRACT.md`
   - `PRODUCT_HIERARCHY_AND_COLUMN_SELECTION.md`
3. runtime `get_schema` tool call (exception path only).

Rule: if a field is clearly defined in source levels 1-2, do not call `get_schema`.

---

## 2) When `get_schema` Is Allowed

`get_schema` is allowed only for one of these reasons:

- Requested table or column is not documented in current references.
- Ambiguous naming conflict across tables cannot be resolved deterministically.
- Request explicitly asks for schema/table/column discovery.
- Query failed with "column not found" or similar schema mismatch and requires correction.

`get_schema` should not be called as a default first step for every request.

---

## 3) Schema Usage Guardrails

- Only use whitelisted tables/columns approved by tooling layer.
- Do not guess columns based on naming similarity.
- Never use deprecated aliases when canonical names exist (for example, use `CNT_ID`, not `CLIENT_ID`).
- For product logic, prefer curated references and distinct-value checks over repeated schema fetches.

---

## 4) Required Join Map (Core)

Use these joins as default map:

- `TRANS_ALL.CNT_ID = CONTACTS_ALL.CNT_ID`
- `TRANS_ALL.PRD_ID = PRODUCTS_ALL_LP.PRD_ID`
- `TRANS_ALL.STR_POS_ID = STORES_ALL.STR_POS_ID` (or approved equivalent key per warehouse behavior)
- Targeting export: left join Salesforce mapping on CNT identifier according to existing implementation rules.

When a requested join is outside this map, require explicit validation.

---

## 5) Failure Handling Policy

If schema-related SQL execution fails:

1. classify failure (`column missing`, `table missing`, `join mismatch`, `type mismatch`);
2. call `get_schema` only for missing/unclear entities;
3. patch SQL and re-run lightweight validation query;
4. return corrected answer without exposing internal repair chatter.

---

## 6) Performance and Latency Policy

- Treat schema retrieval as expensive context noise when repeated unnecessarily.
- Cache schema context per session.
- Reuse known schema in follow-up turns ("same period", "same breakdown", "same KPI family").

Target behavior:

- common analysis requests execute with zero additional schema calls;
- exception cases execute exactly one scoped schema call.

---

## 7) Developer Checklist

Before changing schema logic:

- update `tables_schema.sql` when source schema changes;
- update affected KPI/product docs if semantic meaning changes;
- add/adjust tests for blocked invalid column usage;
- verify no regression in tool-call count and response latency.

