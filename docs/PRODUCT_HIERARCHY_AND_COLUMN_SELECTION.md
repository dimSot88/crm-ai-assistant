# Product Hierarchy and Column Selection

Purpose: standardize product taxonomy interpretation so query generation uses correct columns at each hierarchy level.

Status: canonical product hierarchy reference.

---

## 1) Hierarchy Levels (Top to Bottom)

Use this conceptual hierarchy:

1. Product segment (broad category)
2. Product subsegment (subcategory)
3. Product sub-subsegment (granular type)
4. Collection / pillar
5. Product format/SKU naming
6. Luxury tier (cross-cutting categorization over collections)

---

## 2) Canonical Column Mapping by Level

Use these columns exactly:

- Segment: `PRD_SEGMENT` (or `PRD_SEGMENT_V2_D_FINAL` where model context is using V2 naming)
- Subsegment: `PRD_SUBSEGMENT_V2_D_FINAL`
- Sub-subsegment: `PRD_SUBSUBSEGMENT_D_FINAL_COMP`
- Collection / pillar: `PRD_PGR_D_2`
- Product format name:
  - default: `PRD_SPGR_D_LVL2_WO_VOLUME`
  - when user specifies volume: `PRD_SPGR_D_LVL2_W_VOLUME`
- Luxury tier: `PRD_PGR_LUXURY`

Implementation note: if multiple segment column names appear in historical docs, align runtime code to one canonical column and keep this document updated.

---

## 3) Luxury and Collection Rules

### 3.1 Luxury Collection

- Use `PRD_PGR_LUXURY = 'Luxury Collection'`.
- Skin Caviar belongs to Luxury Collection.
- "Luxury excluding Skin Caviar" must use:
  - `PRD_PGR_LUXURY = 'Luxury Collection'`
  - `AND PRD_PGR_D_2 != 'Skin Caviar'`

### 3.2 Service Collection

Canonical rule:

- Service Collection is handled via `PRD_PGR_LUXURY = 'Service Collection'` when user explicitly requests that class.
- Do not use `PRD_PGR_D_2 = 'Service Collection'`.

Legacy compatibility note:

- Older campaign specs may describe Service Collection with exclusion shortcuts.
- Use those shortcuts only when a campaign explicitly requires legacy interpretation.

### 3.3 Critical NOT IN Rule for Luxury Exclusions

Whenever exclusion logic includes:

- `PRD_PGR_LUXURY = 'Luxury Collection'`

and intent is to keep Skin Caviar in population, exclusion block must include:

- `AND PRD_PGR_D_2 != 'Skin Caviar'`

This is mandatory to prevent incorrect over-exclusion.

---

## 4) Column Selection Decision Tree

Use this order:

1. User names a specific product/format -> `PRD_SPGR_D_LVL2_WO_VOLUME` (or `_W_VOLUME` if volume mentioned).
2. User names a collection (Skin Caviar, White Caviar, Pure Gold, etc.) -> `PRD_PGR_D_2`.
3. User names luxury/service tier -> `PRD_PGR_LUXURY`.
4. User names subcategory (Face Cream, Face Serum, Eye Cream) -> `PRD_SUBSEGMENT_V2_D_FINAL`.
5. User names granular type (Exfoliator, Face Essence, Toner, Night Cream) -> `PRD_SUBSUBSEGMENT_D_FINAL_COMP`.
6. User names broad category (Face, Eye, Body) -> `PRD_SEGMENT` (or V2 equivalent).

If multiple hierarchy levels are provided by user, combine filters at each level; do not downcast high-granularity intent to a broader level.

---

## 5) Distinct-Value Validation Rule

- Never invent product values.
- Validate value sets with `get_distinct_values` when user phrasing is uncertain or can map to multiple fields.
- If user already provided exact known value and it is documented in references, execution may proceed without additional distinct lookup.

---

## 6) Output Behavior for Product Questions

- Generic product hierarchy questions (for example, "which products belong under each category/collection") should return hierarchy mapping tables and summaries, not raw SQL unless user asks for SQL.
- Product sales analysis outputs should include only requested columns (for example, product name, collection, sales), not IDs unless requested.

---

## 7) Regression Checks (Minimum)

Maintain tests for:

- Luxury exclusion with Skin Caviar protection.
- Service Collection request mapping.
- Correct column selected for subsegment vs sub-subsegment.
- No invalid `PRD_PGR_D_2 = 'Service Collection'` generation.

