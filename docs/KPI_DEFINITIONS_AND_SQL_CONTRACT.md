# KPI Definitions and SQL Contract

Purpose: define KPI calculations in a deterministic, implementation-ready way so SQL generation is auditable and repeatable.

Status: canonical reference for KPI logic. If another file conflicts with this document, this document wins.

---

## 1) General KPI Principles

- Use `lpg_dwh_prod.TRANS_ALL` as the primary fact table.
- Use `CNT_ID` as the unique client identifier.
- Do not infer KPI formulas from natural language alone; always apply these explicit definitions.
- If the user asks for KPI output without a period, ask for period first.
- If a query includes multiple KPIs, compute each KPI from its own strict rule set, then combine outputs.

---

## 2) KPI Definitions (Canonical)

### 2.1 Retail Sales (RS)

Definition:

- `RS = SUM(TRX_SALES_AMOUNT_CHF)`
- Do not force `TRX_TYPE = 'SALES'` unless user explicitly requests SALES-only spend.
- Returns must be able to reduce net sales.

SQL contract:

- Must contain `SUM(TRX_SALES_AMOUNT_CHF)`.
- Must not hard-force `TRX_TYPE = 'SALES'` by default.

### 2.2 Tracked Retail Sales (TRS)

Definition:

- `TRS = SUM(TRX_SALES_AMOUNT_CHF)` where `TRX_TRANSACTIONAL_FLAG = 1`.
- Do not force `TRX_TYPE = 'SALES'` unless user explicitly requests it.

SQL contract:

- Must include `TRX_TRANSACTIONAL_FLAG = 1`.
- Must not force SALES-only unless requested.

### 2.3 Captured Retail Sales (CRS)

Definition:

- `CRS = SUM(TRX_SALES_AMOUNT_CHF)` where `TRX_CNT_CAPTURED = 'Captured'`.
- Do not force `TRX_TYPE = 'SALES'` unless user explicitly requests it.

SQL contract:

- Must include `TRX_CNT_CAPTURED = 'Captured'`.
- Must not force SALES-only unless requested.

### 2.4 Average Client Spend (ACS)

Definition:

- `ACS = CRS_of_active_clients / count_of_active_clients`
- Active clients are clients with at least one `TRX_TYPE = 'SALES'` in the selected period.
- Numerator is captured spend for that active-client set and must keep all transaction types (returns reduce spend).

Reference construction:

1. Build `active_clients` as `DISTINCT CNT_ID` with `TRX_TYPE = 'SALES'` within period.
2. Compute `captured_spend_active` from transactions of those active clients using `TRX_CNT_CAPTURED = 'Captured'` (no SALES-only restriction on numerator).
3. `ACS = captured_spend_active / COUNT(DISTINCT active_clients.CNT_ID)`.

SQL contract:

- Must have SALES-only gate for active client set.
- Must have captured filter for numerator.
- Denominator must be `COUNT(DISTINCT CNT_ID)`.

### 2.5 Average Transaction Value (ATV)

Definition:

- `ATV = SUM(TRX_SALES_AMOUNT_CHF) / COUNT(DISTINCT transaction_key)`
- Numerator must keep all `TRX_TYPE`.
- Denominator counts SALES transactions only.
- `transaction_key = CONCAT(STR_POS_ID, '-', CAST(TRX_DATE AS STRING))` (or equivalent stable expression).

SQL contract:

- Must include transaction key based on POS and date.
- Must restrict denominator to SALES.
- Must not force SALES-only on numerator.

---

## 3) KPI Combination Rules

- Build each KPI component at the same grain before joining/combining.
- If user requests `RS + YoY% (+ CRS rate)`, return one consistent table at requested grain.
- `CRS_RATE = CRS / RS` when requested.
- Do not add unrequested transaction-count columns.
- Do not return formula instructions when user asked for computed KPI output.

---

## 4) Timeframe and Grain Rules

- Period is mandatory for KPI computation.
- For explicit periods (e.g., YTD 2025, September YTD 2025), execute directly without extra confirmation.
- For follow-up text like "same period" or "same breakdown", reuse prior context.
- For region analysis, use `STR_REGION` from `lpg_dwh_prod.STORES_ALL` via join on store key.

---

## 5) Deterministic Quality Gates (Hard Fail)

Reject SQL generation/output when any critical gate fails:

1. KPI formula contract mismatch (wrong filters or denominator logic).
2. Missing timeframe where required.
3. Use of non-whitelisted table/column.
4. Output not matching requested KPI set/grain.
5. Unverified assumptions presented as facts.

Recovery behavior:

- Rebuild SQL once with explicit error reason.
- If still failing or ambiguous, ask one targeted clarification.

---

## 6) Testing Matrix (Minimum)

For each KPI, maintain at least:

- 1 positive test (correct SQL pattern).
- 1 negative test (known anti-pattern blocked).
- 1 mixed-KPI test (combination output shape and consistency).
- 1 period edge case (missing period, explicit period, follow-up period).

---

## 7) Known Anti-Patterns to Block

- ACS built from raw `COUNT(DISTINCT CNT_ID)` without SALES-only active gate.
- RS/TRS/CRS forced to SALES-only by default.
- ATV denominator not using stable transaction key.
- KPI answers with hand-wavy prose but no validated query execution.
- YoY answers that provide formulas only (without computed values) when user asked for results.

