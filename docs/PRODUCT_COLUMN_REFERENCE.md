# Product column reference – allowed values (BigQuery distinct)

Use these **exact** values when building filters. Do not invent or guess values.

---

## CRITICAL: NOT IN / exclusion with Luxury Collection

**Whenever you write a NOT IN (or exclusion) subquery that uses `PRD_PGR_LUXURY = 'Luxury Collection'`, you MUST add `AND PRD_PGR_D_2 != 'Skin Caviar'`** in that subquery. Otherwise you wrongly exclude Skin Caviar clients (Skin Caviar = Luxury Collection).

**WRONG** (excludes Skin Caviar face cream/serum buyers):
```sql
AND CNT_ID NOT IN (
    SELECT CNT_ID FROM ... WHERE ...
    AND PRD_PGR_LUXURY = 'Luxury Collection'
    AND PRD_SUBSEGMENT_V2_D_FINAL IN ('Face Cream', 'Face Serum')
)
```

**CORRECT** (excludes only other luxury, keeps Skin Caviar):
```sql
AND CNT_ID NOT IN (
    SELECT CNT_ID FROM ... WHERE ...
    AND PRD_PGR_LUXURY = 'Luxury Collection'
    AND PRD_PGR_D_2 != 'Skin Caviar'
    AND PRD_SUBSEGMENT_V2_D_FINAL IN ('Face Cream', 'Face Serum')
)
```

Check every NOT IN that mentions Luxury Collection: if the main query is about Skin Caviar (or you must not exclude Skin Caviar), the NOT IN must include `PRD_PGR_D_2 != 'Skin Caviar'`.

---

## CRITICAL: "Service Collection" and column mapping

- **"Service Collection" exists ONLY in `PRD_PGR_LUXURY`**, not in `PRD_PGR_D_2`.
- **Never use** `PRD_PGR_D_2 = 'Service Collection'` — that value does not exist in `PRD_PGR_D_2`.
- For Service Collection requests, filter directly with:  
  `PRD_PGR_LUXURY = 'Service Collection'`
- Legacy exclusion shortcut rules for Service Collection should not be used unless the user explicitly asks for exclusions.

---

## PRD_PGR_D_2 (collections)

Use for: White Caviar, Skin Caviar, Pure Gold, Complexion, etc.

| Value |
|--------|
| Other Collection |
| Anti-Aging |
| Complexion |
| Cellular Cleansers & Toners |
| Cellular Moisture |
| Cellular Body Care |
| Swiss Ice Crystal |
| Cellular Exfoliators & Masks |
| Platinum |
| Cellular Power |
| Pure Gold |
| Cellular UV Protection |
| Radiance |
| Cellular White |
| Skin Caviar |
| Life Matrix |
| White Caviar |

**Note:** "Service Collection" is **not** in this list. Do not use `PRD_PGR_D_2 = 'Service Collection'`.

---

## PRD_SUBSEGMENT_V2_D_FINAL (product subcategories)

Use for: Face Cream, Eye Cream, Complexion, etc. (one level below category).

| Value |
|--------|
| Others |
| Eye Cream |
| Face Cream |
| Complexion |
| Face Serum |
| Cleansers & Toners |
| Face Oil |
| Masks & Exfoliators |
| Eye Serum |
| UV Protection |
| Body care |
| Rituals / Kits |
| Hand care |
| Makeup Brushes |
| Essences & Lotions |
| Intensive Care |

---

## PRD_SUBSUBSEGMENT_D_FINAL_COMP (product subsubcategories)

Use for: more granular product type (e.g. Face Cream - Night, Face Essence, Toner, Mask). One level below subcategory.

| Value |
|--------|
| Others |
| Eye Cream |
| Face Cream |
| Complexion |
| Face Serum |
| Toner |
| Face Oil |
| Mask |
| Eye Serum |
| Exfoliator |
| UV Protection |
| Body care |
| Cleanser |
| Rituals / Kits |
| Hand care |
| Face Cream - Night |
| Brushes |
| Eye Essence |
| Face Essence |
| Face Serum - Night |
| Intensive Care |
| Face Serum - Harmony |
| Face Serum - Light |

---

## PRD_SEGMENT_V2_D_FINAL (product categories)

Use for: Face, Eye, Body, etc.

| Value |
|--------|
| Others |
| Eye |
| Face |
| Complexion |
| Cleansers & Toners |
| Body |
| Rituals / Kits |

---

## PRD_PGR_LUXURY (collections category / luxury tier)

Use for: Luxury Collection, Service Collection, Entry, etc.

| Value |
|--------|
| Other Collection |
| Entry Collection |
| Skin Caviar Complexion |
| Service Collection |
| Luxury Collection |

**Note:** "Service Collection" as a **value** exists here and is the canonical filter for Service Collection requests: `PRD_PGR_LUXURY = 'Service Collection'`. If the request is "Service Collection and/or Complexion", use `PRD_PGR_LUXURY = 'Service Collection' OR PRD_PGR_D_2 = 'Complexion'`. Keep legacy exclusion shortcuts only for explicit exclusion-style parity requests.

---

## PRD_PGR_D_2 → PRD_PGR_LUXURY mapping (collection tier)

**Important:** **Skin Caviar is part of Luxury Collection.** Many analysts wrongly think Skin Caviar is not luxury—it is. When the request refers to “luxury” or “Luxury Collection”, include Skin Caviar unless they explicitly ask for “luxury excluding Skin Caviar” or “Skin Caviar only”. Use `PRD_PGR_LUXURY` for luxury vs non-luxury; use `PRD_PGR_D_2` when the spec names a specific collection (e.g. Skin Caviar only, White Caviar only).

| PRD_PGR_D_2 | PRD_PGR_LUXURY |
|-------------|----------------|
| Anti-Aging | Entry Collection |
| Cellular Moisture | Entry Collection |
| Swiss Ice Crystal | Entry Collection |
| Platinum | Luxury Collection |
| Pure Gold | Luxury Collection |
| Radiance | Luxury Collection |
| **Skin Caviar** | **Luxury Collection** |
| Life Matrix | Luxury Collection |
| White Caviar | Luxury Collection |
| Other Collection | Other Collection |
| Cellular Power | Other Collection |
| Cellular White | Other Collection |
| Cellular Cleansers & Toners | Service Collection |
| Cellular Body Care | Service Collection |
| Cellular Exfoliators & Masks | Service Collection |
| Cellular UV Protection | Service Collection |
| Complexion | Skin Caviar Complexion |

- **“Luxury” / “Luxury Collection”** → `PRD_PGR_LUXURY = 'Luxury Collection'` (includes Skin Caviar, White Caviar, Pure Gold, Platinum, Radiance, Life Matrix).
- **“Skin Caviar only”** (vs other luxury) → `PRD_PGR_D_2 = 'Skin Caviar'`.
- **“Luxury excluding Skin Caviar”** → `PRD_PGR_LUXURY = 'Luxury Collection' AND PRD_PGR_D_2 != 'Skin Caviar'`.

**Pitfall in exclusions / NOT IN:** If you exclude clients who bought “Luxury Collection” products (e.g. in a `NOT IN` or exclusion subquery), you are **also excluding Skin Caviar** buyers, because Skin Caviar has `PRD_PGR_LUXURY = 'Luxury Collection'`. So “Skin Caviar clients who did not buy luxury face cream” would wrongly exclude Skin Caviar face cream buyers. When the intent is to exclude **other** luxury (White Caviar, Pure Gold, etc.) but **not** Skin Caviar, always add **`AND PRD_PGR_D_2 != 'Skin Caviar'`** in the exclusion condition. Example: to get “Skin Caviar buyers who did NOT buy (other) luxury face cream/serum”, the NOT IN subquery must use `... AND PRD_PGR_LUXURY = 'Luxury Collection' AND PRD_PGR_D_2 != 'Skin Caviar' AND PRD_SUBSEGMENT_V2_D_FINAL IN ('Face Cream', 'Face Serum')` — without `PRD_PGR_D_2 != 'Skin Caviar'` you would exclude Skin Caviar clients who bought Skin Caviar face cream/serum.

---

## Product column choice rules

- **Product names (format / SKU level):** Use `PRD_SPGR_D_LVL2_WO_VOLUME` (without volume). When the user explicitly mentions **volume**, use `PRD_SPGR_D_LVL2_W_VOLUME`.
- **Subcategory (face serum, face cream, etc.):** Prefer `PRD_SUBSEGMENT_V2_D_FINAL` first.
- **Subsubcategory:** Use `PRD_SUBSUBSEGMENT_D_FINAL_COMP` when `PRD_SUBSEGMENT_V2_D_FINAL` would combine incorrectly. Example: "exfoliators" alone → use `PRD_SUBSUBSEGMENT_D_FINAL_COMP = 'Exfoliator'`, because in `PRD_SUBSEGMENT_V2_D_FINAL` exfoliators are combined with masks as "Masks & Exfoliators".
- **Do not ask for clarification** when the user has specified a subsegment (face serum, face cream, exfoliator) or collection—proceed with `get_distinct_values` if needed and build the query.
- **Product reports:** Return only requested columns (product name, collection, sales). Do **not** include PRD_ID or product IDs unless the user explicitly asks for them.
- **Response format:** Never show SQL or query code unless the user explicitly asks for it. Present results as prose (sentences), bullets, or tables.
- **Active clients within a period:** Define from TRANS_ALL only—do NOT join CLIENT_SEGMENT_DURATION. Use TRX_CNT_CAPTURED = 'Captured' AND TRX_TYPE = 'SALES' (captured clients, sales only). If CLIENT_SEGMENT_DURATION is used, use period_end_date (max of the period) instead of CURRENT_DATE() for the reference date.
- **Region:** When "region" or "per region" is mentioned, always use STR_REGION. STR_REGION is in STORES_ALL, NOT in TRANS_ALL—you must JOIN TRANS_ALL to STORES_ALL (on STR_POS_ID) to get STR_REGION. Do not ask which regions—return all STR_REGION values.
- **Query validation:** Before returning a query to the user, always run it first with execute_read_only_query (LIMIT 5) to validate it returns results. If it fails (e.g. column not found in TRANS_ALL), fix the query before presenting it.
- **ACS (Average Client Spend):** Numerator = SUM(TRX_SALES_AMOUNT_CHF) for ALL TRX_TYPE (SALES, RETURN, etc.)—returns reduce total spend. Denominator = COUNT(DISTINCT CNT_ID) of clients with at least one TRX_TYPE = 'SALES' in the period. Never filter the numerator by TRX_TYPE—always include returns.

---

## Quick reference: which column for what

| User says | Column | Example filter |
|-----------|--------|-----------------|
| White Caviar, Pure Gold, Skin Caviar, etc. | PRD_PGR_D_2 | `PRD_PGR_D_2 = 'White Caviar'` |
| Product names (format / SKU) | PRD_SPGR_D_LVL2_WO_VOLUME | `PRD_SPGR_D_LVL2_WO_VOLUME = 'SC LUXE CREAM'` |
| Product names with volume | PRD_SPGR_D_LVL2_W_VOLUME | `PRD_SPGR_D_LVL2_W_VOLUME = '...'` |
| Subcategory: Face Cream, Face Serum, Eye Cream, etc. | PRD_SUBSEGMENT_V2_D_FINAL | `PRD_SUBSEGMENT_V2_D_FINAL = 'Face Serum'` |
| Subsubcategory (Exfoliator alone, Face Essence, etc.) | PRD_SUBSUBSEGMENT_D_FINAL_COMP | `PRD_SUBSUBSEGMENT_D_FINAL_COMP = 'Exfoliator'` — use when PRD_SUBSEGMENT_V2_D_FINAL would combine (e.g. "Masks & Exfoliators") |
| Face, Eye, Body | PRD_SEGMENT_V2_D_FINAL | `PRD_SEGMENT_V2_D_FINAL = 'Face'` |
| Luxury Collection | PRD_PGR_LUXURY | `PRD_PGR_LUXURY = 'Luxury Collection'` |
| Service collection (targeting) | PRD_PGR_LUXURY (+ optional Complexion) | `PRD_PGR_LUXURY = 'Service Collection'` (or `PRD_PGR_LUXURY = 'Service Collection' OR PRD_PGR_D_2 = 'Complexion'` for combined asks) — **never** `PRD_PGR_D_2 = 'Service Collection'` |
| Luxury / Luxury Collection | PRD_PGR_LUXURY | `PRD_PGR_LUXURY = 'Luxury Collection'` — **includes Skin Caviar** (Skin Caviar is luxury). |
| Skin Caviar only (vs other luxury) | PRD_PGR_D_2 | `PRD_PGR_D_2 = 'Skin Caviar'` |
| Luxury excluding Skin Caviar | both | `PRD_PGR_LUXURY = 'Luxury Collection' AND PRD_PGR_D_2 != 'Skin Caviar'` |
