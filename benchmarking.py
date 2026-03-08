"""
Trace-driven regression and latency benchmark utilities.
"""
from __future__ import annotations

import json
import math
import os
from typing import Any, Dict, Iterable, List

APP_DIR = os.path.dirname(os.path.abspath(__file__))
TRACE_PATH = os.path.join(APP_DIR, "tool_traces.jsonl")


def _load_trace_entries(path: str = TRACE_PATH) -> List[Dict[str, Any]]:
    if not os.path.exists(path):
        return []
    out: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    return out


def _percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    sorted_vals = sorted(values)
    k = (len(sorted_vals) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    d0 = sorted_vals[f] * (c - k)
    d1 = sorted_vals[c] * (k - f)
    return d0 + d1


def summarize_traces(path: str = TRACE_PATH) -> Dict[str, Any]:
    entries = _load_trace_entries(path)
    if not entries:
        return {
            "total_entries": 0,
            "error_rate": 0.0,
            "p95_latency_ms": 0.0,
            "tool_counts": {},
        }
    tool_counts: Dict[str, int] = {}
    error_count = 0
    latencies_ms: List[float] = []
    for e in entries:
        tool = str(e.get("tool_name", "unknown"))
        tool_counts[tool] = tool_counts.get(tool, 0) + 1
        status = str(e.get("status", "")).lower()
        if status == "error":
            error_count += 1
        ms = e.get("latency_ms")
        if isinstance(ms, (int, float)):
            latencies_ms.append(float(ms))
    return {
        "total_entries": len(entries),
        "error_rate": round(error_count / max(1, len(entries)), 4),
        "p95_latency_ms": round(_percentile(latencies_ms, 0.95), 2) if latencies_ms else 0.0,
        "tool_counts": tool_counts,
    }


def evaluate_regression(path: str = TRACE_PATH, error_rate_threshold: float = 0.2) -> Dict[str, Any]:
    summary = summarize_traces(path)
    return {
        "pass": summary["error_rate"] <= error_rate_threshold,
        "threshold": error_rate_threshold,
        "summary": summary,
    }

