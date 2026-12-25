"""Сравнение токенов live-eval с зафиксированным baseline.

Baseline хранит только числовые метрики: токены по видам и стоимость.
Секреты и ключи в отчёт и baseline не попадают.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

TOKEN_KEYS = ("input", "output", "reasoning", "cache_read", "cache_write")
MAIN_TOKEN_KEYS = ("input", "output", "reasoning")


def zero_tokens() -> dict[str, int]:
    return {key: 0 for key in TOKEN_KEYS}


def main_tokens(tokens: Any) -> int:
    if not isinstance(tokens, dict):
        return 0
    return sum(int(tokens.get(key, 0) or 0) for key in MAIN_TOKEN_KEYS)


def normalize_tokens(tokens: Any) -> dict[str, int]:
    source = tokens if isinstance(tokens, dict) else {}
    return {key: int(source.get(key, 0) or 0) for key in TOKEN_KEYS}


def load_baseline(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None, "baseline не найден"
    try:
        doc = json.loads(raw)
    except ValueError:
        return None, "baseline невалиден как JSON"
    if not isinstance(doc, dict):
        return None, "baseline должен быть JSON-объектом"
    return doc, None


def _case_entry(tokens: Any, cost: Any) -> dict[str, Any]:
    normalized = normalize_tokens(tokens)
    return {
        "tokens": normalized,
        "total_tokens": main_tokens(normalized),
        "cost_usd": round(float(cost or 0.0), 6),
    }


def compare_with_baseline(
    mode: str,
    report: dict[str, Any],
    baseline: dict[str, Any] | None,
    baseline_error: str | None = None,
) -> dict[str, Any]:
    empty = {
        "status": "NOT_APPLICABLE",
        "current_total": None,
        "baseline_total": None,
        "delta_tokens": None,
        "delta_percent": None,
        "delta_cost_usd": None,
        "delta_cost_percent": None,
        "per_case": {},
    }
    if mode != "live":
        empty["reason"] = "токены учитываются только в live-режиме"
        return empty

    summary = report.get("summary") or {}
    current_tokens = normalize_tokens(summary.get("tokens"))
    current_cost = round(float(summary.get("cost_usd", 0.0) or 0.0), 6)
    current_total = {
        "tokens": current_tokens,
        "total_tokens": main_tokens(current_tokens),
        "cost_usd": current_cost,
    }

    if baseline is None or baseline.get("status") != "MEASURED":
        return {
            **empty,
            "status": "NOT_MEASURED",
            "current_total": current_total,
            "reason": baseline_error or "baseline не измерен (status != MEASURED)",
        }

    base_total_doc = baseline.get("total") if isinstance(baseline.get("total"), dict) else {}
    base_tokens = normalize_tokens(base_total_doc.get("tokens"))
    base_total_tokens = main_tokens(base_tokens)
    if base_total_tokens == 0:
        return {
            **empty,
            "status": "NOT_MEASURED",
            "current_total": current_total,
            "baseline_total": {
                "tokens": base_tokens,
                "total_tokens": 0,
                "cost_usd": round(float(base_total_doc.get("cost_usd", 0.0) or 0.0), 6),
            },
            "reason": "baseline содержит нулевые токены",
        }

    base_cost = round(float(base_total_doc.get("cost_usd", 0.0) or 0.0), 6)
    delta_tokens = current_total["total_tokens"] - base_total_tokens
    delta_cost = round(current_cost - base_cost, 6)
    base_cases = baseline.get("cases") if isinstance(baseline.get("cases"), dict) else {}

    per_case: dict[str, Any] = {}
    for result in report.get("cases", []) or []:
        if not isinstance(result, dict):
            continue
        case_id = str(result.get("case_id"))
        cur = _case_entry(result.get("tokens"), result.get("cost"))
        base_case = base_cases.get(case_id)
        base_tokens_case = normalize_tokens(base_case.get("tokens") if isinstance(base_case, dict) else {})
        base_case_tokens = main_tokens(base_tokens_case)
        base_case_cost = round(
            float(base_case.get("cost_usd", 0.0) or 0.0) if isinstance(base_case, dict) else 0.0,
            6,
        )
        case_delta_tokens = cur["total_tokens"] - base_case_tokens
        case_delta_cost = round(cur["cost_usd"] - base_case_cost, 6)
        per_case[case_id] = {
            "current": cur,
            "baseline": {
                "tokens": base_tokens_case,
                "total_tokens": base_case_tokens,
                "cost_usd": base_case_cost,
            },
            "delta_tokens": case_delta_tokens,
            "delta_percent": (
                round(case_delta_tokens / base_case_tokens * 100, 2) if base_case_tokens > 0 else None
            ),
            "delta_cost_usd": case_delta_cost,
            "delta_cost_percent": (
                round(case_delta_cost / base_case_cost * 100, 2) if base_case_cost > 0 else None
            ),
        }

    return {
        "status": "COMPARED",
        "current_total": current_total,
        "baseline_total": {
            "tokens": base_tokens,
            "total_tokens": base_total_tokens,
            "cost_usd": base_cost,
        },
        "delta_tokens": delta_tokens,
        "delta_percent": round(delta_tokens / base_total_tokens * 100, 2),
        "delta_cost_usd": delta_cost,
        "delta_cost_percent": round(delta_cost / base_cost * 100, 2) if base_cost > 0 else None,
        "per_case": per_case,
    }
