# CRM Target List – Targeting Guide

This document is the single source of truth for building target lists in the data warehouse. Use it when translating natural-language requests (or email specs) into BigQuery, and when implementing the CRM chatbot’s targeting logic.

---

## 1. Approach: Split by group, then merge

- **Split each audience group into its own query** (e.g. one CTE/query for prospects, one for inactive, one for active).
- **Merge/append** the result sets (e.g. `UNION ALL`) and add a column indicating the group (e.g. `ACTIVE_TYPO`, `TARGET_GROUP`, `CAMPAIGN`).
- **Apply product and other specs** on top of these base groups (exclusions, product filters, time windows). For complex specs, evaluate each criterion against the merged base before applying final filters.

This keeps logic clear, avoids huge single queries, and matches the pattern used in the existing Jira SQL (e.g. BDAT2-1157, BDAT2-1007, BDAT2-1008).

---

## 2. Audience: Prospects, Inactive, and Active clients

### 2.0 Segment duration tables (Type II historicity)

- **`user_dimsot.CLIENTS_SEGMENT_DURATION`** and **`user_dimsot.CLIENTS_RFM_SEGMENT_DURATION`** are **Type II historicity** tables: they store the **date range** (`START_DT`, `END_DT`) during which a client was in a given segment or active typology. A client can have **multiple rows** over time (e.g. one row when they were ACTIVE, another when they became INACTIVE).
- **If segment (or active typology) is not mentioned** in the request (e.g. “all clients who bought White Caviar”), **do not join** with these segment duration tables. Build the audience from transactions and other tables only. Joining unnecessarily can pull in segment logic and complexity you don’t need.
- **If segment or active typology is mentioned** (e.g. “active clients”, “TOP segment”, “LAPSED”, “prospects”), then join to the relevant segment table and **always** restrict to the **current** snapshot so each client appears at most once:
  - Use **period_end_date** (max date of the requested period) as the reference date, NOT CURRENT_DATE: `period_end_date BETWEEN START_DT AND END_DT`.
  - Without this filter, a client who changed segment over time will have multiple rows (one per period) and you get **duplicated clients** in the result.
- Summary: **No segment/typology in the spec → no join to segment duration.** **Segment/typology in the spec → join and filter by the reference date between START_DT and END_DT.**

### 2.1 Source of “who is prospect / inactive / active”

- **Table (when needed):** `user_dimsot.CLIENTS_SEGMENT_DURATION` (and `user_dimsot.CLIENTS_RFM_SEGMENT_DURATION` for RFM/segment like TOP, VIP, New 1-timer).
- **When to use:** Only when the request refers to **active / inactive / prospect** or to **segment** (e.g. TOP, VIP, LAPSED). If the request does not mention these, do not join this table.
- **Key column:** `ACTIVE_TYPO` with values:
  - `'PROSPECT'`
  - `'INACTIVE'`
  - `'ACTIVE'`
- **Validity (mandatory when you join):** Always filter so the client’s segment is for the **current** snapshot: use **period_end_date** (max date of the requested period), NOT CURRENT_DATE; filter: `period_end_date BETWEEN START_DT AND END_DT`. This avoids duplicate rows when a client has moved between segments over time.

### 2.2 Prospects

- **Definition:** Contacts with no purchase history (or only zero/registration events), used for acquisition or welcome campaigns.
- **Typical logic:**
  - `ACTIVE_TYPO = 'PROSPECT'`
  - Often restricted to “recent” prospects, e.g. `START_DT >= CURRENT_DATE() - INTERVAL 3 MONTH` or `END_DT = CURRENT_DATE()`.
- **Data source:** Usually from `user_dimsot.CLIENTS_SEGMENT_DURATION` only (no need to join transactions for “ever bought” checks). If product/registration filters are needed, join to `TRANS_ALL` (e.g. `TRX_TYPE = 'ZERO-TRANS'`) and product table as in existing tickets (e.g. BDAT2-970).

### 2.3 Inactive clients

- **Definition:** Clients who used to buy but have not purchased within the active window (e.g. last 12–24 months). Often “lapsed”.
- **Typical logic:**
  - `ACTIVE_TYPO = 'INACTIVE'`
  - Often combined with segment, e.g. `SEGMENT = 'LAPSED'`.
  - Transaction window for “past behaviour” is in the **past** (e.g. 1–2 years ago), not recent:  
    `TRX_DATE BETWEEN CURRENT_DATE() - INTERVAL 2 YEAR - INTERVAL 1 DAY AND CURRENT_DATE() - INTERVAL 1 YEAR - INTERVAL 1 DAY`.
- **Tables:** `lpg_dwh_prod.TRANS_ALL` joined to `user_dimsot.CLIENTS_SEGMENT_DURATION` (and `lpg_dwh_prod.PRODUCTS_ALL_LP` for product filters). Use the same table names and date logic as in the Jira SQL files.

### 2.4 Active clients

- **Definition:** Clients with **captured** sales in the requested period. Active = captured transactions, sales only.
- **Typical logic (preferred):** Derive from `lpg_dwh_prod.TRANS_ALL` only—do NOT join `CLIENTS_SEGMENT_DURATION`. Filter: `TRX_CNT_CAPTURED = 'Captured'` AND `TRX_TYPE = 'SALES'` within the period. Count distinct CNT_ID.
- **When to use CLIENT_SEGMENT_DURATION:** Only when the user explicitly asks for segment/typology (e.g. prospect, inactive, TOP, VIP). For "active clients within [period]", use TRANS_ALL directly.
- **If CLIENT_SEGMENT_DURATION is used:** Use **period_end_date** (max date of the requested period) as the reference date for `BETWEEN START_DT AND END_DT`, NOT CURRENT_DATE().

---

## 3. Product-related specs and columns

Product filters must use the **same tables and column names** as in the Jira SQL. Primary product table: **`lpg_dwh_prod.PRODUCTS_ALL_LP`**, joined to **`lpg_dwh_prod.TRANS_ALL`** on `PRD_ID`. Restrict to relevant categories when needed, e.g. `PRD_CATEGORY IN ('24','25')` for skincare.

### 3.1 Use exact values from the product table

- **Do not guess** product or segment names. **Retrieve distinct values from BigQuery** (see section 5) and use them in filters (e.g. `PRD_PGR_D_2`, `PRD_SUBSEGMENT_V2_D_FINAL`, `PRD_SEGMENT`).
- The chatbot/LLM should query the data warehouse for distinct values when the user mentions products or categories, then use those exact strings in the generated SQL.

### 3.2 Product group (collection / pillar)

- **Column:** `PRD_PGR_D_2`
- **Examples (must be validated against BigQuery):** `'White Caviar'`, `'Skin Caviar'`, `'Pure Gold'`, `'Radiance'`, `'Platinum'`, `'Life Matrix'`, `'Complexion'`, etc.
- Use for: “White Caviar clients”, “Pure Gold buyers”, “Complexion only”, etc.

### 3.3 Luxury Collection

- **Column:** `PRD_PGR_LUXURY`
- **Rule:** If the spec mentions **“Luxury Collection”** (or luxury collections), use:
  - **Inclusion:** `PRD_PGR_LUXURY = 'Luxury Collection'`
  - **Exclusion (e.g. “no luxury”):** `PRD_PGR_LUXURY != 'Luxury Collection'`  
  Do **not** use `PRD_PGR_D_2` for “Luxury Collection”; that concept is in `PRD_PGR_LUXURY`.
- **Skin Caviar is part of Luxury Collection.** Many analysts mistakenly think Skin Caviar is not luxury—it is. When the request refers to “luxury” or “Luxury Collection”, include Skin Caviar (use `PRD_PGR_LUXURY = 'Luxury Collection'`). Only when they explicitly want **“Skin Caviar only”** (vs other luxury) use `PRD_PGR_D_2 = 'Skin Caviar'`; for **“luxury excluding Skin Caviar”** use `PRD_PGR_LUXURY = 'Luxury Collection' AND PRD_PGR_D_2 != 'Skin Caviar'`. See the product column reference for the full PRD_PGR_D_2 → PRD_PGR_LUXURY mapping.
- **Exclusions / NOT IN:** If you exclude by `PRD_PGR_LUXURY = 'Luxury Collection'` (e.g. “clients who did not buy luxury face cream”), you also exclude Skin Caviar buyers. To exclude **other** luxury but keep Skin Caviar, add `PRD_PGR_D_2 != 'Skin Caviar'` in the exclusion condition (e.g. in a NOT IN subquery).

### 3.4 Service collection

- **Canonical mapping:** “Service Collection” is a value in `PRD_PGR_LUXURY`.
  Use `PRD_PGR_LUXURY = 'Service Collection'` when the request explicitly asks for Service Collection.
- **Never use** `PRD_PGR_D_2 = 'Service Collection'` (that value does not exist in `PRD_PGR_D_2`).
- **Complexion handling:** if the request says “Service Collection and/or Complexion”, use:
  - `PRD_PGR_LUXURY = 'Service Collection' OR PRD_PGR_D_2 = 'Complexion'`
- **Legacy exclusion shortcut** (`PRD_PGR_LUXURY != 'Luxury Collection' AND PRD_PGR_D_2 != 'Complexion'`) should be used only when the user explicitly requests an exclusion-style audience or when preserving legacy campaign parity.

### 3.5 Product subcategory (e.g. Face Cream, Eye Cream)

- **Column choice:** Prefer `PRD_SUBSEGMENT_V2_D_FINAL` for subcategory (Face Cream, Face Serum, Eye Cream, etc.). Use `PRD_SUBSUBSEGMENT_D_FINAL_COMP` when `PRD_SUBSEGMENT_V2_D_FINAL` would combine incorrectly—e.g. "exfoliators" alone → `PRD_SUBSUBSEGMENT_D_FINAL_COMP = 'Exfoliator'` (in PRD_SUBSEGMENT_V2_D_FINAL exfoliators are combined as "Masks & Exfoliators").
- **Column:** `PRD_SUBSEGMENT_V2_D_FINAL`
- **Use for:** Product **subcategories** such as “Face Cream”, “Eye Cream”, “Face Essence”, “Complexion”, “Rituals / Kits”.
- **Examples:**  
  - “Face cream clients” → filter on `PRD_SUBSEGMENT_V2_D_FINAL = 'Face Cream'` (after confirming exact value in BigQuery).  
  - “Luxury face cream” → combine `PRD_PGR_LUXURY = 'Luxury Collection'` with `PRD_SUBSEGMENT_V2_D_FINAL = 'Face Cream'`.

### 3.5a Product subsubcategory (more granular)

- **Column:** `PRD_SUBSUBSEGMENT_D_FINAL_COMP`
- **Use for:** Finer product type than subcategory, e.g. “Face Cream - Night”, “Face Essence”, “Toner”, “Mask”, “Eye Essence”, “Face Serum - Night”, “Cleanser”.
- **Rule:** If the request refers to a granular type (e.g. night cream, face essence, toner), use this column and the exact values from the product column reference. Otherwise use `PRD_SUBSEGMENT_V2_D_FINAL` for subcategory level.

### 3.6 Product category (e.g. Face, Eye)

- **Column:** `PRD_SEGMENT`
- **Use for:** Broader **category** level (Face, Eye, etc.), not subcategories like “Face Cream” / “Eye Cream”.
- **Rule of thumb:**  
  - **Subcategory (product type):** use `PRD_SUBSEGMENT_V2_D_FINAL` (e.g. Face Cream, Eye Cream).  
  - **Category (body zone):** use `PRD_SEGMENT` (e.g. Face, Eye).

### 3.7 Product name / SKU level

- **Column:** Use `PRD_SPGR_D_LVL2_WO_VOLUME` for product names (without volume). Use `PRD_SPGR_D_LVL2_W_VOLUME` when the user specifies volume.
- **Use for:** Specific product names (e.g. “SC LUXE EYE CREAM”, “SC LUXE CREAM”, “SC LIQUID LIFT”). Always validate exact spelling via BigQuery distinct values.

### 3.8 Other product attributes

- **PRD_CATEGORY** – e.g. `'24','25'` for skincare; `'89'` for services in some logic. Use as in existing SQL.

---

## 4. Tables to use (aligned with Jira SQL)

Keep table names and dataset usage **identical** to the SQL in the `jira tickets` folder so that generated queries are consistent and runnable.

- **Client identifier:** The unique client key in the warehouse is **`CNT_ID`** (contact ID). There is no column named `CLIENT_ID`. Use `CNT_ID` in all joins and selects (e.g. `TRANS_ALL.CNT_ID`, `CLIENTS_SEGMENT_DURATION.CNT_ID`, `CONTACTS_ALL.CNT_ID`).

| Purpose | Table(s) |
|--------|----------|
| Transactions | `lpg_dwh_prod.TRANS_ALL` |
| Product attributes | `lpg_dwh_prod.PRODUCTS_ALL_LP` |
| Client segment / active typology (prospect / inactive / active) | `user_dimsot.CLIENTS_SEGMENT_DURATION` — **join only when segment or ACTIVE_TYPO is needed**; Type II table, see §2.0. Join key: `CNT_ID`. |
| RFM / segment (TOP, VIP, New 1-timer, etc.) | `user_dimsot.CLIENTS_RFM_SEGMENT_DURATION` — **join only when segment is needed**; Type II table, see §2.0. Join key: `CNT_ID`. |
| Contact / client master | `lpg_dwh_prod.CONTACTS_ALL` or `lpg-lakehouse-test.lpg_lkh.DIM_CNT_CONTACTS` (as in tickets). Join key: `CNT_ID`. |
| Market allocation | `user_dimsot.CLIENTS_MARKET_ALLOCATION_DURATION` |
| Store / BA | `lpg_dwh_prod.STORES_ALL`, `lpg_dwh_prod.DIM_BA_BAS` |
| Salesforce (when needed) | `lpg-lakehouse-prod.lpg_lkh_sf_in.SF_CLIENTS` |

- **Segment duration tables** (`CLIENTS_SEGMENT_DURATION`, `CLIENTS_RFM_SEGMENT_DURATION`) are Type II: join only when the request mentions segment or active typology; when you join, always use `CURRENT_DATE() BETWEEN START_DT AND END_DT` (or the chosen reference date) to get one row per client and avoid duplicates (§2.0).
- For any **duration** table, filter so the reference date is between `START_DT` and `END_DT`.
- Filter transactions with `TRX_TYPE = 'SALES'` (and `'RETURN'` only when relevant). Use the same date ranges and `PRD_CATEGORY` filters as in the reference SQL.

---

## 5. Retrieving distinct product values from BigQuery

To use **accurate names** in filters, the system (or LLM) should **query BigQuery** for distinct values instead of guessing.

- **Suggested pattern:** Run a small query on `lpg_dwh_prod.PRODUCTS_ALL_LP` (optionally restricted by `PRD_CATEGORY IN ('24','25')`) and return distinct values for the columns the user’s request touches.
- **Examples:**
  - User says “White Caviar” or “Pure Gold” → get `SELECT DISTINCT PRD_PGR_D_2 FROM ... ORDER BY 1`.
  - User says “Face Cream” or “Eye Cream” → get `SELECT DISTINCT PRD_SUBSEGMENT_V2_D_FINAL FROM ... ORDER BY 1`.
  - User says “Face” or “Eye” (category) → get `SELECT DISTINCT PRD_SEGMENT FROM ... ORDER BY 1`.
  - User says “Luxury Collection” → confirm `PRD_PGR_LUXURY` (e.g. `SELECT DISTINCT PRD_PGR_LUXURY FROM ...`).
  - Specific product names → `SELECT DISTINCT PRD_SPGR_D_LVL2_WO_VOLUME FROM ... WHERE PRD_PGR_D_2 = '...'` (or similar).

The chatbot should use these results to build exact `WHERE` conditions (e.g. `PRD_PGR_D_2 IN ('White Caviar', 'Pure Gold')`) and to suggest corrections if the user’s wording doesn’t match any value.

---

## 6. Complicated specs: evaluate after merge

When the target has many criteria (e.g. several groups, product exclusions, recency, segment):

1. Build **one query per audience group** (prospects, inactive, active) with the minimal filters for that group.
2. **Append** them (e.g. `UNION ALL`) and label each row (e.g. `TARGET_GROUP`, `CAMPAIGN`).
3. **Then** apply product and other rules (e.g. “exclude Luxury Collection”, “only if bought in last 18 months”, “TOP or VIP”) in a subsequent step or in the same query with extra `CASE`/`WHERE` logic.

This mirrors the structure of tickets like BDAT2-1157 (White Caviar) and BDAT2-1007 (Pure Gold), and keeps the logic auditable and reusable.

---

## 7. Reference: Jira tickets and emails

- **SQL and specs:** See the `jira tickets` folder (e.g. `BDAT2-1157.sql`, `BDAT2-1007.sql`, `BDAT2-1008.sql`, `BDAT2-970.sql`) for full query patterns.
- **Email specs:** See `jira tickets email` (e.g. “Pure Gold Target”, “Summer Wardrobe Campaign target”) for natural-language descriptions that were translated into those SQL files. Use them as examples when the chatbot asks follow-up questions or disambiguates “vague” requests.

---

## 8. Quick reference: special cases

| Spec / term | Implementation |
|-------------|----------------|
| **Service collection** | Use `PRD_PGR_LUXURY = 'Service Collection'`. Never use `PRD_PGR_D_2 = 'Service Collection'`. For “Service Collection and/or Complexion”, use `PRD_PGR_LUXURY = 'Service Collection' OR PRD_PGR_D_2 = 'Complexion'`. |
| **Luxury Collection** | `PRD_PGR_LUXURY = 'Luxury Collection'`. **Includes Skin Caviar** (Skin Caviar is luxury). For “Skin Caviar only” use `PRD_PGR_D_2 = 'Skin Caviar'`; for “luxury excluding Skin Caviar” use `PRD_PGR_LUXURY = 'Luxury Collection' AND PRD_PGR_D_2 != 'Skin Caviar'`. |
| **Subcategory (Face Cream, Eye Cream, etc.)** | `PRD_SUBSEGMENT_V2_D_FINAL` with exact value from reference. |
| **Subsubcategory (Face Essence, Toner, Face Cream - Night, etc.)** | `PRD_SUBSUBSEGMENT_D_FINAL_COMP` with exact value from reference. |
| **Category (Face, Eye)** | `PRD_SEGMENT` with exact value from BigQuery. |
| **Product names (e.g. SC LUXE EYE CREAM)** | `PRD_SPGR_D_LVL2_WO_VOLUME`; validate spelling via BigQuery. |
| **Prospects** | `CLIENTS_SEGMENT_DURATION` with `ACTIVE_TYPO = 'PROSPECT'` and optional recency on `START_DT`. |
| **Inactive** | `ACTIVE_TYPO = 'INACTIVE'`, often `SEGMENT = 'LAPSED'`, transaction window in the past. |
| **Active** | `ACTIVE_TYPO = 'ACTIVE'`, transaction window recent (e.g. last 12–18 months). |
| **Client key / join** | Use **`CNT_ID`** in all tables. There is no `CLIENT_ID` column. |

---

## 9. For the chatbot (LLM) implementation

When translating questions into queries or asking follow-ups:

1. **Clarify audience:** If the user says “clients” or “customers”, ask or infer whether they mean **prospects**, **inactive**, or **active** (and time windows). Use section 2 and the tables above. **Segment tables:** Only join `CLIENTS_SEGMENT_DURATION` or `CLIENTS_RFM_SEGMENT_DURATION` when segment or active typology is actually mentioned; when you do join, always filter with `CURRENT_DATE() BETWEEN START_DT AND END_DT` to avoid duplicate rows (Type II historicity, §2.0).
2. **Product names:** Never guess. Before generating filters on `PRD_PGR_D_2`, `PRD_SUBSEGMENT_V2_D_FINAL`, `PRD_SEGMENT`, or `PRD_SPGR_D_LVL2_WO_VOLUME`, **run a distinct-value query** on `lpg_dwh_prod.PRODUCTS_ALL_LP` (section 5) and use the returned strings exactly.
3. **Special terms:** For “Service collection”, use `PRD_PGR_LUXURY = 'Service Collection'` (and never `PRD_PGR_D_2 = 'Service Collection'`). For “Service Collection and/or Complexion”, use `PRD_PGR_LUXURY = 'Service Collection' OR PRD_PGR_D_2 = 'Complexion'`. Use legacy exclusion shortcuts only when explicitly requested. For “Luxury Collection” use `PRD_PGR_LUXURY = 'Luxury Collection'` (section 3.3–3.4 and quick reference section 8).
4. **Structure:** Prefer building one subquery per target group, then merging (section 1 and 6). Use the same table names as in the Jira SQL (section 4). Use **CNT_ID** as the client key everywhere (no CLIENT_ID).
5. **Vague requests:** Ask follow-up questions (e.g. “Do you mean active clients only?”, “Which product group: White Caviar, Skin Caviar, or both?”) and then apply this README to build the SQL.

Use this README when implementing the Streamlit chatbot so that question → SQL and follow-up questions stay consistent with existing targeting logic and tables.

---

## 10. Simple prompt template for multi-group targeting

Use this compact structure for faster and more accurate builds when requests include multiple target groups.

Template:

```text
Campaign type: <1-to-1 / 1-to-many / ...>

Target groups:
1) <group definition with timeframe>
2) <group definition with timeframe and exclusions>
3) <group definition with timeframe and exclusions>

Contactability:
- include clients contactable via <phone/messaging/personal email>

Output:
- return one unified audience list
```

Implementation notes:

- Build one CTE per group, then `UNION ALL` with a `TARGET_GROUP` label.
- Apply product filters only with correct column mapping:
  - collection/pillar -> `PRD_PGR_D_2`
  - luxury/service class -> `PRD_PGR_LUXURY`
  - subcategory -> `PRD_SUBSEGMENT_V2_D_FINAL`
- In any transaction scope that uses `PRD_*` columns, ensure `PRODUCTS_ALL_LP` is joined and product columns are qualified by alias.
- For "Service Collection and/or Complexion", use:
  - `PRD_PGR_LUXURY = 'Service Collection' OR PRD_PGR_D_2 = 'Complexion'`
