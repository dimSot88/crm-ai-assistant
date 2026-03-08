"""
Executable semantic registry for product taxonomy and KPI contracts.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DOCS_DIR = os.path.join(APP_DIR, "docs")
REGISTRY_PATH = os.path.join(DOCS_DIR, "semantic_registry.json")
PRODUCT_REFERENCE_PATH = os.path.join(DOCS_DIR, "PRODUCT_COLUMN_REFERENCE.md")
PRODUCT_HIERARCHY_PATH = os.path.join(DOCS_DIR, "PRODUCT_HIERARCHY_AND_COLUMN_SELECTION.md")
KPI_CONTRACTS_PATH = os.path.join(DOCS_DIR, "KPI_DEFINITIONS_AND_SQL_CONTRACT.md")

_REGISTRY_CACHE: Optional[Dict[str, Any]] = None


def _read_text(path: str) -> str:
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return ""


def _extract_markdown_table_values(md: str, title_hint: str) -> List[str]:
    lines = md.splitlines()
    out: List[str] = []
    active = False
    for line in lines:
        if title_hint.lower() in line.lower():
            active = True
            continue
        if active and line.startswith("## "):
            break
        if active and "|" in line:
            cols = [c.strip() for c in line.split("|")]
            if len(cols) >= 3:
                val = cols[1].strip()
                if val and val.lower() not in {"value", "------------", "-------------", "--------"}:
                    out.append(val)
    deduped: List[str] = []
    seen = set()
    for v in out:
        key = v.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(v)
    return deduped


def _default_registry() -> Dict[str, Any]:
    return {
        "active_client_contract": {
            "definition": "active clients must be captured clients with SALES transactions in the requested period",
            "required_filters": ["TRX_TYPE = 'SALES'", "TRX_CNT_CAPTURED = 'Captured'"],
            "applies_to": ["active_clients", "ACS", "ATV"],
            "explanation_note": (
                "ACS/ATV are computed on CRS of active clients only. "
                "Clients with returns-only behavior in the period are excluded from active base; "
                "therefore total CRS can differ from CRS_active_clients."
            ),
        },
        "product_columns": {
            "segment": "PRD_SEGMENT_V2_D_FINAL",
            "subsegment": "PRD_SUBSEGMENT_V2_D_FINAL",
            "subsubsegment": "PRD_SUBSUBSEGMENT_D_FINAL_COMP",
            "collection": "PRD_PGR_D_2",
            "product_name_default": "PRD_SPGR_D_LVL2_WO_VOLUME",
            "product_name_with_volume": "PRD_SPGR_D_LVL2_W_VOLUME",
            "luxury_tier": "PRD_PGR_LUXURY",
        },
        "synonyms": {
            "face cream": {"column": "PRD_SUBSEGMENT_V2_D_FINAL", "value": "Face Cream"},
            "face serum": {"column": "PRD_SUBSEGMENT_V2_D_FINAL", "value": "Face Serum"},
            "exfoliator": {"column": "PRD_SUBSUBSEGMENT_D_FINAL_COMP", "value": "Exfoliator"},
            "luxury collection": {"column": "PRD_PGR_LUXURY", "value": "Luxury Collection"},
            "service collection": {"column": "PRD_PGR_LUXURY", "value": "Service Collection"},
            "skin caviar": {"column": "PRD_PGR_D_2", "value": "Skin Caviar"},
            "samples": {"column": "PRD_CATEGORY", "values": ["29", "30"], "operator": "IN"},
            "sample": {"column": "PRD_CATEGORY", "values": ["29", "30"], "operator": "IN"},
            "replicas": {"column": "PRD_CATEGORY", "values": ["29", "30"], "operator": "IN"},
            "replica": {"column": "PRD_CATEGORY", "values": ["29", "30"], "operator": "IN"},
        },
        "product_category_contracts": {
            "samples_replicas": {
                "column": "PRD_CATEGORY",
                "allowed_values": ["29", "30"],
                "description": "Samples/replicas are tracked under PRD_CATEGORY values 29 and 30.",
            }
        },
        "kpi_contracts": {
            "RS": {
                "formula": "SUM(TRX_SALES_AMOUNT_CHF)",
                "must_not_force_sales_only": True,
            },
            "TRS": {
                "formula": "SUM(TRX_SALES_AMOUNT_CHF)",
                "required_filters": ["TRX_TRANSACTIONAL_FLAG = 1"],
                "must_not_force_sales_only": True,
            },
            "CRS": {
                "formula": "SUM(TRX_SALES_AMOUNT_CHF)",
                "required_filters": ["TRX_CNT_CAPTURED = 'Captured'"],
                "must_not_force_sales_only": True,
            },
            "ACS": {
                "formula": "captured_spend_active / active_clients_count",
                "required_steps": [
                    "build_active_clients_from_sales",
                    "apply_captured_filter_for_numerator",
                    "scope_captured_numerator_to_active_clients",
                ],
                "required_active_client_filters": ["TRX_TYPE = 'SALES'", "TRX_CNT_CAPTURED = 'Captured'"],
            },
            "ATV": {
                "formula": "CRS_active_clients/COUNT(DISTINCT sales_transaction_key_active_clients)",
                "transaction_key": "CONCAT(STR_POS_ID, '-', CAST(TRX_DATE AS STRING))",
                "required_denominator_filter": "TRX_TYPE = 'SALES'",
                "required_active_client_filters": ["TRX_TYPE = 'SALES'", "TRX_CNT_CAPTURED = 'Captured'"],
                "required_steps": [
                    "build_active_clients_from_sales",
                    "scope_captured_numerator_to_active_clients",
                ],
            },
        },
        "allowed_dimensions_by_intent": {
            "ProductDiscovery": ["collection", "subsegment", "product_name", "luxury_tier"],
            "Targeting": ["campaign", "target_group", "region"],
            "KPI": ["region", "store", "month", "week", "day"],
        },
    }


def _build_registry_from_docs() -> Dict[str, Any]:
    reg = _default_registry()
    product_ref = _read_text(PRODUCT_REFERENCE_PATH)
    product_hierarchy = _read_text(PRODUCT_HIERARCHY_PATH)
    kpi_contracts = _read_text(KPI_CONTRACTS_PATH)

    pgr_d2_values = _extract_markdown_table_values(product_ref, "PRD_PGR_D_2")
    if pgr_d2_values:
        reg.setdefault("value_catalog", {})["PRD_PGR_D_2"] = pgr_d2_values
    subsegment_values = _extract_markdown_table_values(product_ref, "PRD_SUBSEGMENT_V2_D_FINAL")
    if subsegment_values:
        reg.setdefault("value_catalog", {})["PRD_SUBSEGMENT_V2_D_FINAL"] = subsegment_values
    luxury_values = _extract_markdown_table_values(product_ref, "PRD_PGR_LUXURY")
    if luxury_values:
        reg.setdefault("value_catalog", {})["PRD_PGR_LUXURY"] = luxury_values

    if "PRD_SPGR_D_LVL2_W_VOLUME" in product_hierarchy:
        reg["product_columns"]["product_name_with_volume"] = "PRD_SPGR_D_LVL2_W_VOLUME"
    if "PRD_SPGR_D_LVL2_WO_VOLUME" in product_hierarchy:
        reg["product_columns"]["product_name_default"] = "PRD_SPGR_D_LVL2_WO_VOLUME"

    # Pull direct KPI formulas as lightweight text snippets to aid explainability.
    for metric in ("RS", "TRS", "CRS", "ACS", "ATV"):
        m = re.search(rf"###\s+2\.\d+\s+.*{metric}[\s\S]*?(?=\n###\s+2\.|\n---|\Z)", kpi_contracts, re.IGNORECASE)
        if m:
            reg["kpi_contracts"].setdefault(metric, {})["source_excerpt"] = m.group(0)[:1000]
    return reg


def load_semantic_registry(force_reload: bool = False) -> Dict[str, Any]:
    global _REGISTRY_CACHE
    if _REGISTRY_CACHE is not None and not force_reload:
        return _REGISTRY_CACHE

    if os.path.exists(REGISTRY_PATH):
        try:
            with open(REGISTRY_PATH, "r", encoding="utf-8") as f:
                _REGISTRY_CACHE = json.load(f)
                return _REGISTRY_CACHE
        except Exception:
            pass

    registry = _build_registry_from_docs()
    try:
        with open(REGISTRY_PATH, "w", encoding="utf-8") as f:
            json.dump(registry, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    _REGISTRY_CACHE = registry
    return registry


def resolve_term(term: str) -> Dict[str, Any]:
    t = (term or "").strip().lower()
    registry = load_semantic_registry()
    hit = registry.get("synonyms", {}).get(t)
    if hit:
        return {"term": term, "resolved": True, "mapping": hit, "confidence": 0.98}
    # Best-effort contains match.
    for key, mapping in registry.get("synonyms", {}).items():
        if key in t or t in key:
            return {"term": term, "resolved": True, "mapping": mapping, "matched_on": key, "confidence": 0.85}
    return {"term": term, "resolved": False, "mapping": None, "confidence": 0.0}


def get_kpi_contract(metric: str) -> Dict[str, Any]:
    m = (metric or "").strip().upper()
    registry = load_semantic_registry()
    return registry.get("kpi_contracts", {}).get(m, {})

