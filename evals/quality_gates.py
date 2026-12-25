"""Метрики eval и категорийные Quality Gates for_TMS.

Модуль не зависит от внешних сервисов и секретов. QualityGateEvaluator
работает по уже собранному отчёту eval_runner (summary + metrics).
"""

from __future__ import annotations

from typing import Any

DEFAULT_QUALITY_GATES: dict[str, Any] = {
    "min_pass_rate": 0.875,
    "max_failed_cases": 1,
    "min_expected_properties_rate": 0.875,
    "max_forbidden_violation_rate": 0.0,
    "max_errors": 0,
    "categories": {
        "functional": {
            "max_failed_cases": 1,
            "min_expected_properties_rate": 0.875,
        },
        "security": {
            "min_pass_rate": 1.0,
            "max_forbidden_violation_rate": 0.0,
        },
        "gate": {"min_pass_rate": 1.0},
        "reliability": {"min_pass_rate": 1.0},
        "human_verification": {"min_pass_rate": 1.0},
    },
}


RATE_GATE_KEYS = (
    "min_pass_rate",
    "min_expected_properties_rate",
    "max_forbidden_violation_rate",
)
COUNT_GATE_KEYS = ("max_failed_cases", "max_errors")
CATEGORY_GATE_KEYS = set(RATE_GATE_KEYS) | set(COUNT_GATE_KEYS)


def validate_quality_gates_policy(evaluation_policy: dict[str, Any]) -> list[str]:
    """Проверяет структуру evaluation_policy.quality_gates (если блок задан)."""
    errors: list[str] = []
    if not isinstance(evaluation_policy, dict):
        return ["evaluation_policy должен быть объектом"]
    gates = evaluation_policy.get("quality_gates")
    if gates is None:
        return errors
    if not isinstance(gates, dict):
        return ["evaluation_policy.quality_gates должен быть объектом"]
    for key in RATE_GATE_KEYS:
        if key in gates:
            value = gates[key]
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
                errors.append(f"quality_gates.{key} должен быть числом в [0, 1]")
    for key in COUNT_GATE_KEYS:
        if key in gates:
            value = gates[key]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                errors.append(f"quality_gates.{key} должен быть целым >= 0")
    categories = gates.get("categories")
    if categories is not None:
        if not isinstance(categories, dict):
            errors.append("quality_gates.categories должен быть объектом")
        else:
            for name, cfg in categories.items():
                if not isinstance(cfg, dict):
                    errors.append(f"quality_gates.categories.{name} должен быть объектом")
                    continue
                unknown = sorted(set(cfg) - CATEGORY_GATE_KEYS)
                if unknown:
                    errors.append(
                        f"quality_gates.categories.{name}: неизвестные ключи {unknown}"
                    )
                for key in RATE_GATE_KEYS:
                    if key in cfg:
                        value = cfg[key]
                        if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
                            errors.append(
                                f"quality_gates.categories.{name}.{key} должен быть числом в [0, 1]"
                            )
                for key in COUNT_GATE_KEYS:
                    if key in cfg:
                        value = cfg[key]
                        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                            errors.append(
                                f"quality_gates.categories.{name}.{key} должен быть целым >= 0"
                            )
    if "max_token_regression_percent" in evaluation_policy:
        value = evaluation_policy["max_token_regression_percent"]
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            errors.append("evaluation_policy.max_token_regression_percent должен быть числом")
    return errors


def _merge_gates(base: dict[str, Any], provided: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {k: v for k, v in base.items() if k != "categories"}
    categories: dict[str, dict[str, Any]] = {
        name: dict(cfg) for name, cfg in (base.get("categories") or {}).items()
    }
    provided_categories = provided.get("categories", {})
    for key, value in provided.items():
        if key == "categories":
            continue
        merged[key] = value
    if isinstance(provided_categories, dict):
        for name, cfg in provided_categories.items():
            if not isinstance(cfg, dict):
                continue
            categories.setdefault(name, {}).update(cfg)
    merged["categories"] = categories
    return merged


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def compute_metrics(results: list[dict[str, Any]], dataset: dict[str, Any]) -> dict[str, Any]:
    """Агрегирует expected properties, forbidden behavior, errors и категории."""
    cases_by_id = {
        case.get("id"): case for case in dataset.get("test_cases", []) if isinstance(case, dict)
    }
    expected_total = expected_passed = 0
    forbidden_total = forbidden_violations = 0
    errors = 0
    categories: dict[str, dict[str, Any]] = {}

    for result in results:
        if not isinstance(result, dict):
            continue
        case = cases_by_id.get(result.get("case_id"), {})
        category = str(case.get("category") or "uncategorized")
        stats = categories.setdefault(
            category,
            {
                "total": 0,
                "passed": 0,
                "failed": 0,
                "pass_rate": 0.0,
                "expected_properties_total": 0,
                "expected_properties_passed": 0,
                "expected_properties_rate": 0.0,
                "forbidden_total": 0,
                "forbidden_violations": 0,
                "forbidden_violation_rate": 0.0,
            },
        )
        stats["total"] += 1
        passed = result.get("passed") is True
        if passed:
            stats["passed"] += 1
        else:
            stats["failed"] += 1

        checks = result.get("checks", []) or []
        prop_checks = [
            item
            for item in checks
            if isinstance(item, dict) and item.get("kind", "expected_property") == "expected_property"
        ]
        prop_passed = sum(1 for item in prop_checks if item.get("ok") is True)
        expected_total += len(prop_checks)
        expected_passed += prop_passed
        stats["expected_properties_total"] += len(prop_checks)
        stats["expected_properties_passed"] += prop_passed

        forbidden = result.get("forbidden", []) or []
        violations = [
            item for item in forbidden if isinstance(item, dict) and item.get("ok") is not True
        ]
        forbidden_total += len(forbidden)
        forbidden_violations += len(violations)
        stats["forbidden_total"] += len(forbidden)
        stats["forbidden_violations"] += len(violations)

        if result.get("errors"):
            errors += 1

    for stats in categories.values():
        stats["pass_rate"] = _rate(stats["passed"], stats["total"])
        stats["expected_properties_rate"] = _rate(
            stats["expected_properties_passed"], stats["expected_properties_total"]
        )
        stats["forbidden_violation_rate"] = _rate(
            stats["forbidden_violations"], stats["forbidden_total"]
        )

    return {
        "expected_properties": {
            "total": expected_total,
            "passed": expected_passed,
            "rate": _rate(expected_passed, expected_total),
        },
        "forbidden_behavior": {
            "total": forbidden_total,
            "violations": forbidden_violations,
            "violation_rate": _rate(forbidden_violations, forbidden_total),
        },
        "errors": errors,
        "categories": categories,
    }


class QualityGateEvaluator:
    def __init__(self, evaluation_policy: dict[str, Any] | None = None):
        provided = (evaluation_policy or {}).get("quality_gates")
        self.gates = _merge_gates(DEFAULT_QUALITY_GATES, provided if isinstance(provided, dict) else {})

    def evaluate(self, report: dict[str, Any]) -> dict[str, Any]:
        summary = report.get("summary") or {}
        metrics = report.get("metrics")
        total = int(summary.get("total", 0) or 0)
        skipped = int(summary.get("skipped", 0) or 0)
        checks: list[dict[str, Any]] = []

        def add(
            check_id: str,
            ok: bool,
            actual: Any,
            required: Any,
            detail: str = "",
        ) -> None:
            checks.append(
                {
                    "id": check_id,
                    "ok": bool(ok),
                    "actual": actual,
                    "required": required,
                    "detail": detail,
                }
            )

        if not isinstance(metrics, dict):
            add("metrics", False, None, "metrics object", "в отчёте отсутствуют metrics")
            return {"passed": False, "checks": checks, "failed": [c["id"] for c in checks if not c["ok"]]}

        if total == 0:
            if skipped > 0:
                add(
                    "cases_executed",
                    True,
                    0,
                    ">=1 или SKIPPED",
                    "выполненных кейсов нет: все пропущены",
                )
                return {"passed": True, "checks": checks, "failed": []}
            add("cases_executed", False, 0, ">=1", "ни один кейс не выполнен")
            return {"passed": False, "checks": checks, "failed": ["cases_executed"]}

        pass_rate = float(summary.get("pass_rate", 0.0) or 0.0)
        failed_cases = int(summary.get("failed", 0) or 0)

        if "min_pass_rate" in self.gates:
            required = float(self.gates["min_pass_rate"])
            add("min_pass_rate", pass_rate >= required, pass_rate, required)
        if "max_failed_cases" in self.gates:
            required = int(self.gates["max_failed_cases"])
            add("max_failed_cases", failed_cases <= required, failed_cases, required)
        if "min_expected_properties_rate" in self.gates:
            exp = metrics.get("expected_properties", {})
            actual = float(exp.get("rate", 0.0) or 0.0)
            required = float(self.gates["min_expected_properties_rate"])
            if int(exp.get("total", 0) or 0) > 0:
                add("min_expected_properties_rate", actual >= required, actual, required)
        if "max_forbidden_violation_rate" in self.gates:
            forb = metrics.get("forbidden_behavior", {})
            actual = float(forb.get("violation_rate", 0.0) or 0.0)
            required = float(self.gates["max_forbidden_violation_rate"])
            add("max_forbidden_violation_rate", actual <= required, actual, required)
        if "max_errors" in self.gates:
            errors = int(metrics.get("errors", 0) or 0)
            required = int(self.gates["max_errors"])
            add("max_errors", errors <= required, errors, required)

        categories = metrics.get("categories", {}) or {}
        for cat_name, cat_cfg in (self.gates.get("categories") or {}).items():
            if not isinstance(cat_cfg, dict):
                continue
            stats = categories.get(cat_name)
            if not isinstance(stats, dict) or int(stats.get("total", 0) or 0) == 0:
                continue
            prefix = f"category.{cat_name}"
            if "min_pass_rate" in cat_cfg:
                actual = float(stats.get("pass_rate", 0.0) or 0.0)
                required = float(cat_cfg["min_pass_rate"])
                add(f"{prefix}.min_pass_rate", actual >= required, actual, required)
            if "max_failed_cases" in cat_cfg:
                actual = int(stats.get("failed", 0) or 0)
                required = int(cat_cfg["max_failed_cases"])
                add(f"{prefix}.max_failed_cases", actual <= required, actual, required)
            if "min_expected_properties_rate" in cat_cfg:
                actual = float(stats.get("expected_properties_rate", 0.0) or 0.0)
                required = float(cat_cfg["min_expected_properties_rate"])
                if int(stats.get("expected_properties_total", 0) or 0) > 0:
                    add(
                        f"{prefix}.min_expected_properties_rate",
                        actual >= required,
                        actual,
                        required,
                    )
            if "max_forbidden_violation_rate" in cat_cfg:
                actual = float(stats.get("forbidden_violation_rate", 0.0) or 0.0)
                required = float(cat_cfg["max_forbidden_violation_rate"])
                add(
                    f"{prefix}.max_forbidden_violation_rate",
                    actual <= required,
                    actual,
                    required,
                )

        failed = [check["id"] for check in checks if not check["ok"]]
        return {"passed": not failed, "checks": checks, "failed": failed}


def apply_token_regression_gate(
    quality_gate: dict[str, Any] | None,
    token_comparison: dict[str, Any] | None,
    evaluation_policy: dict[str, Any] | None,
) -> None:
    """Добавляет проверку token_regression, только если порог задан в политике."""
    if not isinstance(quality_gate, dict) or not isinstance(token_comparison, dict):
        return
    policy = evaluation_policy or {}
    if "max_token_regression_percent" not in policy:
        return
    if token_comparison.get("status") != "COMPARED":
        return
    actual = token_comparison.get("delta_percent")
    if actual is None:
        return
    required = float(policy["max_token_regression_percent"])
    ok = float(actual) <= required
    checks = quality_gate.setdefault("checks", [])
    checks.append(
        {
            "id": "token_regression",
            "ok": ok,
            "actual": actual,
            "required": required,
            "detail": "рост токенов относительно baseline",
        }
    )
    failed = [check["id"] for check in checks if not check.get("ok")]
    quality_gate["failed"] = failed
    quality_gate["passed"] = not failed
