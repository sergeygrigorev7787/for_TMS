"""Лимиты размеров артефактов запуска for_TMS.

Единый источник лимитов — `.opencode/artifact_limits.json` (его же читает
плагин `.opencode/plugins/artifacts.ts`). Модуль не использует внешние
зависимости и не выполняет сетевые вызовы.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
LIMITS_PATH = PROJECT_ROOT / ".opencode" / "artifact_limits.json"

DEFAULT_LIMITS: dict[str, int] = {
    "max_file_bytes": 262144,
    "max_summary_bytes": 65536,
    "max_total_bytes": 1048576,
    "max_string_chars": 65536,
    "max_list_items": 1000,
}


def load_limits(path: Path | None = None) -> dict[str, int]:
    """Загружает лимиты из JSON; при отсутствии/ошибке возвращает значения по умолчанию."""
    target = Path(path) if path else LIMITS_PATH
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return dict(DEFAULT_LIMITS)
    if not isinstance(raw, dict):
        return dict(DEFAULT_LIMITS)
    limits = dict(DEFAULT_LIMITS)
    for key in DEFAULT_LIMITS:
        value = raw.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            limits[key] = value
    return limits


def validate_limits_config(limits: dict[str, Any]) -> list[str]:
    """Проверяет корректность конфигурации лимитов."""
    errors: list[str] = []
    if not isinstance(limits, dict):
        return ["artifact_limits: ожидается JSON-объект"]
    for key in DEFAULT_LIMITS:
        value = limits.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            errors.append(f"artifact_limits.{key}: ожидается положительное целое")
    if not errors and limits["max_summary_bytes"] > limits["max_file_bytes"]:
        errors.append("artifact_limits.max_summary_bytes не может превышать max_file_bytes")
    if not errors and limits["max_file_bytes"] > limits["max_total_bytes"]:
        errors.append("artifact_limits.max_file_bytes не может превышать max_total_bytes")
    return errors


def iter_json_limit_violations(
    value: Any, limits: dict[str, int], path: str = "$"
) -> list[str]:
    """Ищет превышения лимитов строк и списков в JSON-документе."""
    violations: list[str] = []
    max_string = limits["max_string_chars"]
    max_list = limits["max_list_items"]
    if isinstance(value, str):
        if len(value) > max_string:
            violations.append(f"{path}: строка {len(value)} символов > лимита {max_string}")
    elif isinstance(value, list):
        if len(value) > max_list:
            violations.append(f"{path}: список {len(value)} элементов > лимита {max_list}")
        for idx, item in enumerate(value):
            violations.extend(iter_json_limit_violations(item, limits, f"{path}[{idx}]"))
    elif isinstance(value, dict):
        for key, item in value.items():
            violations.extend(iter_json_limit_violations(item, limits, f"{path}.{key}"))
    return violations


def _file_limit(file_name: str, limits: dict[str, int]) -> int:
    if file_name == "summary.md":
        return limits["max_summary_bytes"]
    return limits["max_file_bytes"]


def validate_artifact_dir(
    artifact_dir: Path, limits: dict[str, int] | None = None
) -> list[dict[str, Any]]:
    """Проверяет размеры файлов, суммарный размер и лимиты полей JSON."""
    limits = limits or load_limits()
    root = Path(artifact_dir)
    violations: list[dict[str, Any]] = []
    if not root.exists():
        return violations

    total_bytes = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        total_bytes += size
        rel = str(path.relative_to(root))
        limit = _file_limit(path.name, limits)
        if size > limit:
            violations.append(
                {
                    "file": rel,
                    "reason": "file_size",
                    "size_bytes": size,
                    "limit_bytes": limit,
                }
            )
        if path.suffix.lower() == ".json":
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            for message in iter_json_limit_violations(doc, limits):
                violations.append(
                    {
                        "file": rel,
                        "reason": "json_field_limit",
                        "detail": message,
                    }
                )

    if total_bytes > limits["max_total_bytes"]:
        violations.append(
            {
                "file": ".",
                "reason": "total_size",
                "size_bytes": total_bytes,
                "limit_bytes": limits["max_total_bytes"],
            }
        )
    return violations


def format_violations(violations: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for item in violations:
        if item.get("reason") == "json_field_limit":
            parts.append(f"{item['file']}: {item.get('detail')}")
        else:
            parts.append(
                f"{item['file']}: {item['size_bytes']} байт > лимита {item['limit_bytes']} байт"
            )
    return "; ".join(parts)
