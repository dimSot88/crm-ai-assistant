"""
Business-first response contracts and concise formatting.
"""
from __future__ import annotations

from typing import Dict, List

from planner import QuerySpec, INTENT_KPI, INTENT_PRODUCT_DISCOVERY, INTENT_TARGETING


def _has_supportive_close(text: str) -> bool:
    t = (text or "").lower()
    return "happy to help" in t or "any other support" in t


def _ensure_supportive_close(text: str) -> str:
    if _has_supportive_close(text):
        return text
    closing = "If you need any other support, I would be happy to help."
    return (text or "").rstrip() + "\n\n" + closing


def _compact_text(text: str) -> str:
    lines = [ln.rstrip() for ln in (text or "").splitlines()]
    compact: List[str] = []
    blank_run = 0
    for ln in lines:
        if not ln.strip():
            blank_run += 1
            if blank_run > 1:
                continue
            compact.append("")
        else:
            blank_run = 0
            compact.append(ln)
    return "\n".join(compact).strip()


def apply_response_contract(final_response: str, query_spec: QuerySpec) -> str:
    out = _compact_text(final_response)
    out = _ensure_supportive_close(out)
    return out


def contract_for_intent(query_spec: QuerySpec) -> Dict[str, List[str]]:
    if query_spec.intent == INTENT_PRODUCT_DISCOVERY:
        return {"required_columns": ["collection", "subsegment", "product_name"]}
    if query_spec.intent == INTENT_TARGETING:
        return {"required_sections": ["audience definition", "why selected", "exclusions"]}
    if query_spec.intent == INTENT_KPI:
        return {"required_sections": ["metric value", "trend", "key driver"]}
    return {"required_sections": ["answer"]}

