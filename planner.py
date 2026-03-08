"""
Typed planning layer for deterministic-first orchestration.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import re


INTENT_PRODUCT_DISCOVERY = "ProductDiscovery"
INTENT_TARGETING = "Targeting"
INTENT_KPI = "KPI"
INTENT_OTHER = "Other"


@dataclass
class QuerySpec:
    intent: str
    audience_type: Optional[str] = None
    timeframe: Optional[str] = None
    grain: Optional[str] = None
    dimensions: List[str] = field(default_factory=list)
    measures: List[str] = field(default_factory=list)
    filters: List[Dict[str, Any]] = field(default_factory=list)
    output_contract: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.0
    raw_user_message: str = ""

    def missing_required_slots(self) -> List[str]:
        required: List[str] = []
        if self.intent in {INTENT_KPI, INTENT_TARGETING} and not self.timeframe:
            required.append("timeframe")
        if self.intent == INTENT_KPI and not self.measures:
            required.append("measures")
        return required

    def to_dict(self) -> Dict[str, Any]:
        return {
            "intent": self.intent,
            "audience_type": self.audience_type,
            "timeframe": self.timeframe,
            "grain": self.grain,
            "dimensions": self.dimensions,
            "measures": self.measures,
            "filters": self.filters,
            "output_contract": self.output_contract,
            "confidence": round(float(self.confidence), 4),
            "raw_user_message": self.raw_user_message,
        }


@dataclass
class LogicalPlan:
    query_family: str
    required_tables: List[str]
    required_columns: List[str]
    policy_checks: List[str]
    plan_notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "query_family": self.query_family,
            "required_tables": self.required_tables,
            "required_columns": self.required_columns,
            "policy_checks": self.policy_checks,
            "plan_notes": self.plan_notes,
        }


def _detect_intent(user_message: str) -> str:
    t = (user_message or "").lower()
    if any(k in t for k in ("targeting", "target list", "audience", "campaign")):
        return INTENT_TARGETING
    if any(k in t for k in ("rs", "crs", "trs", "acs", "atv", "yoy", "year over year", "kpi")):
        return INTENT_KPI
    if any(k in t for k in ("product", "collection", "face cream", "face serum", "subsegment")):
        return INTENT_PRODUCT_DISCOVERY
    return INTENT_OTHER


def _extract_timeframe(user_message: str) -> Optional[str]:
    t = (user_message or "").lower()
    explicit_patterns = [
        r"\br12m\b",
        r"\bytd\b",
        r"\bfy\s*'?(\d{2}|\d{4})\b",
        r"\bfull\s+year\s+\d{4}\b",
        r"\b(19|20)\d{2}\b",
        r"\bq[1-4]\b",
        r"\blast\s+\d+\s*(day|days|week|weeks|month|months|year|years)\b",
    ]
    for p in explicit_patterns:
        m = re.search(p, t)
        if m:
            return m.group(0)
    return None


def _detect_grain(user_message: str) -> Optional[str]:
    t = (user_message or "").lower()
    if "region" in t:
        return "region"
    if "store" in t:
        return "store"
    if "day" in t or "daily" in t:
        return "day"
    if "week" in t or "weekly" in t:
        return "week"
    if "month" in t or "monthly" in t:
        return "month"
    return None


def _detect_measures(user_message: str) -> List[str]:
    t = (user_message or "").lower()
    pairs = [
        ("retail sales", "RS"),
        (" rs", "RS"),
        ("trs", "TRS"),
        ("crs", "CRS"),
        ("acs", "ACS"),
        ("atv", "ATV"),
        ("yoy", "YOY"),
        ("year over year", "YOY"),
    ]
    found: List[str] = []
    for marker, name in pairs:
        if marker in t and name not in found:
            found.append(name)
    return found


def _build_default_contract(intent: str) -> Dict[str, Any]:
    if intent == INTENT_PRODUCT_DISCOVERY:
        return {
            "name": "ProductDiscovery",
            "required_columns": ["collection", "subsegment", "product_name"],
            "requires_actionable_next_step": True,
        }
    if intent == INTENT_TARGETING:
        return {
            "name": "Targeting",
            "required_sections": ["audience_definition", "selection_rationale", "exclusions"],
            "requires_actionable_next_step": True,
        }
    if intent == INTENT_KPI:
        return {
            "name": "KPI",
            "required_sections": ["metric_value", "trend", "key_driver", "next_action"],
            "requires_actionable_next_step": True,
        }
    return {"name": "Generic", "requires_actionable_next_step": True}


def parse_queryspec(user_message: str) -> QuerySpec:
    intent = _detect_intent(user_message)
    measures = _detect_measures(user_message)
    timeframe = _extract_timeframe(user_message)
    grain = _detect_grain(user_message)
    confidence = 0.9 if intent != INTENT_OTHER else 0.55
    if intent in {INTENT_KPI, INTENT_TARGETING} and not timeframe:
        confidence -= 0.25
    if intent == INTENT_KPI and not measures:
        confidence -= 0.2
    confidence = max(0.1, min(0.99, confidence))
    return QuerySpec(
        intent=intent,
        audience_type="active_clients" if "active clients" in (user_message or "").lower() else None,
        timeframe=timeframe,
        grain=grain,
        dimensions=[grain] if grain else [],
        measures=measures,
        filters=[],
        output_contract=_build_default_contract(intent),
        confidence=confidence,
        raw_user_message=(user_message or "").strip(),
    )


def build_logical_plan(query_spec: QuerySpec) -> LogicalPlan:
    intent = query_spec.intent
    if intent == INTENT_PRODUCT_DISCOVERY:
        return LogicalPlan(
            query_family="product_lookup",
            required_tables=["lpg_dwh_prod.PRODUCTS_ALL_LP"],
            required_columns=[
                "PRD_PGR_D_2",
                "PRD_SUBSEGMENT_V2_D_FINAL",
                "PRD_SPGR_D_LVL2_WO_VOLUME",
            ],
            policy_checks=["allowed_tables_only", "explicit_product_columns"],
            plan_notes=["Use product hierarchy columns for deterministic shape."],
        )
    if intent == INTENT_TARGETING:
        return LogicalPlan(
            query_family="targeting_cohort",
            required_tables=["lpg_dwh_prod.TRANS_ALL", "lpg_dwh_prod.PRODUCTS_ALL_LP"],
            required_columns=["CNT_ID", "TRX_DATE", "TRX_TYPE", "PRD_PGR_D_2", "PRD_PGR_LUXURY"],
            policy_checks=["active_clients_contract", "targeting_export_wrapper"],
            plan_notes=["Use one cohort CTE per targeting group when possible."],
        )
    if intent == INTENT_KPI:
        return LogicalPlan(
            query_family="kpi_trend",
            required_tables=["lpg_dwh_prod.TRANS_ALL", "lpg_dwh_prod.STORES_ALL"],
            required_columns=["CNT_ID", "TRX_DATE", "TRX_SALES_AMOUNT_CHF", "TRX_TYPE"],
            policy_checks=["kpi_contracts", "period_required_for_kpi"],
            plan_notes=["Compute KPI components in deterministic CTEs before final projection."],
        )
    return LogicalPlan(
        query_family="generic_analysis",
        required_tables=["lpg_dwh_prod.TRANS_ALL"],
        required_columns=["CNT_ID"],
        policy_checks=["allowed_tables_only"],
        plan_notes=["Fallback family for free-form analysis."],
    )
