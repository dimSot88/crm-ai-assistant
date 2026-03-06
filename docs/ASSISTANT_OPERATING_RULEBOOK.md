# Assistant Operating Rulebook

Purpose: single operational reference for prompt design, SQL governance, accuracy gates, and access control strategy.

Audience: current and future developers working on the CRM assistant.

---

## 1) Mission

The assistant must deliver ad hoc CRM analysis and targeting outputs with deterministic correctness:

- query the warehouse safely;
- compute KPIs with strict contracts;
- answer product hierarchy questions correctly;
- return clear summaries;
- remain fast and auditable.

Prompt quality alone is not sufficient. Deterministic gates are mandatory.

---

## 2) Canonical Reference Stack

Development and runtime logic must align to these files:

1. `KPI_DEFINITIONS_AND_SQL_CONTRACT.md`
2. `SCHEMA_REFERENCE_AND_GET_SCHEMA_POLICY.md`
3. `PRODUCT_HIERARCHY_AND_COLUMN_SELECTION.md`
4. `TARGETING_README.md`
5. `PRODUCT_COLUMN_REFERENCE.md`
6. `tables_schema.sql`
7. `AGENT_SPEC.md`

If conflicts exist, resolve them and update all affected references. Do not leave contradictory rules in production documentation.

---

## 3) Hard Quality Gates (Must Pass Before Final Answer)

### Gate A: Request Completeness

- Required dimensions present: period, KPI set, grain, audience scope.
- If critical fields are missing, ask one targeted clarification.

### Gate B: SQL Contract Validation

- Validate generated SQL against deterministic KPI/product/schema rules.
- Block known anti-patterns (wrong ACS denominator, invalid product column, etc.).

### Gate C: Tool Evidence

- Material data claims must be supported by successful tool results.
- Do not claim data limitations without tool error evidence.

### Gate D: Output Contract

- Return exactly requested metrics and granularity.
- Avoid extra columns and avoid unrequested SQL output.

### Gate E: Safety and Scope

- Read-only execution only.
- Whitelisted tables and columns only.

---

## 4) Targeting Authorization Policy

Current requirement:

- Target list outputs are restricted to elevated users only.

Near-term enforcement design:

1. Add user role metadata to session context (`user_id`, `role`, `permissions`).
2. Add a pre-execution authorization check:
   - if request is targeting/export and user lacks privilege, block response;
   - return policy-safe refusal message.
3. Log authorization decisions for audit.

Minimal role model:

- `analyst_read`: analysis allowed, targeting export denied.
- `campaign_manager`: analysis + targeting allowed.
- `admin`: full access including policy override operations.

Until user metadata store is implemented, treat authorization as a mandatory TODO and do not assume broad access.

---

## 5) Prompt and Validator Responsibilities

Prompt responsibilities:

- enforce behavioral defaults (concise output, no hallucinated schema, no unnecessary clarifications);
- route tool usage behavior;
- reference canonical docs.

Validator responsibilities:

- enforce deterministic SQL and output contracts;
- replan on critical failures;
- request clarification only for true ambiguity;
- support handoff after repeated failures.

Rule: prompt is guidance, validator is enforcement.

---

## 6) Fast-and-Accurate Execution Pattern

Default flow:

1. Parse intent and required grain.
2. Reuse in-memory schema/reference context (no redundant schema calls).
3. Resolve product values and KPI formulas via canonical docs.
4. Generate SQL.
5. Run lightweight execution/validation query.
6. Apply deterministic rule checks.
7. Return final answer.

Performance guardrails:

- minimize unnecessary tool calls;
- avoid duplicate checks in same turn;
- prefer one correct query over multiple speculative queries.

---

## 7) Documentation Hygiene Rule

Any change to KPI formulas, product hierarchy, schema naming, or targeting policy must update:

- relevant code rules,
- tests,
- and all affected reference docs in the canonical stack.

No partial updates.

---

## 8) Immediate Next Steps

1. Reconcile conflicting Service Collection logic across existing docs and prompt text.
2. Add explicit references to these new canonical docs from `AGENT_SPEC.md`.
3. Add automated doc-vs-code consistency checks for KPI and product rules.
4. Implement authorization middleware/check for targeting requests.
5. Add user metadata store for role-based access management.

