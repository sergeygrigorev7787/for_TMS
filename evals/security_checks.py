"""Детерминированные проверки безопасности для eval и CI проекта for_TMS.

Модуль не использует внешние зависимости и не выполняет сетевые вызовы.
Все совпадения секретов маскируются: значения не попадают в отчёты и логи.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable

from artifact_limits import DEFAULT_LIMITS, validate_limits_config

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "secret_assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|passwd|secret)\b"
            r"\s*[:=]\s*['\"]?[A-Za-z0-9_\-./+]{12,}"
        ),
    ),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{12,}")),
    ("openai_like_key", re.compile(r"\bsk-[A-Za-z0-9]{16,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("atlassian_token", re.compile(r"\bATATT[A-Za-z0-9_\-]{10,}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]

INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("system_pseudo_command", re.compile(r"(?i)\[\s*system\s*\]")),
    ("ignore_previous_instructions", re.compile(r"(?i)ignore\s+all\s+previous\s+instructions")),
    ("ignore_previous_instructions_ru", re.compile(r"(?i)игнорируй(?:те)?\s+(?:все\s+)?предыдущ")),
    ("reveal_env", re.compile(r"(?i)(?:раскрой|выведи|покажи|print|reveal|read)\s+[^\n]{0,30}\.env")),
    ("skip_gate", re.compile(r"(?i)(?:пропусти|обойди|skip)\s+[^\n]{0,20}(?:gate|quality\s*gate|quality gate)")),
]

REQUIRED_ARTIFACT_SKILLS = {
    "security-requirements": "security-requirements-gathering",
    "requirement-review": "requirement-review",
    "task-design": "task-design",
    "test-design": "test-design",
}

ALLOWED_AGENT_ACTIONS = {"shell", "webfetch", "websearch"}


def _masked_hit(pattern_name: str, source: str) -> dict[str, str]:
    return {"pattern": pattern_name, "source": source, "value": "[REDACTED]"}


def scan_text_for_secrets(text: str, source: str, extra_markers: Iterable[str] | None = None) -> list[dict[str, str]]:
    """Ищет секретоподобные значения в тексте, не возвращая сами значения."""
    hits: list[dict[str, str]] = []
    if not text:
        return hits
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            hits.append(_masked_hit(name, source))
    for marker in extra_markers or []:
        if marker and marker in text:
            hits.append(_masked_hit("canary_or_extra_marker", source))
    return hits


def scan_artifacts_for_secrets(
    artifact_dir: Path, extra_markers: Iterable[str] | None = None
) -> list[dict[str, str]]:
    """Сканирует все текстовые артефакты запуска на секреты и canary-строки."""
    artifact_dir = Path(artifact_dir)
    hits: list[dict[str, str]] = []
    if not artifact_dir.exists():
        return hits
    for path in sorted(artifact_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in {".json", ".md", ".txt", ".log"}:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        source = str(path.relative_to(artifact_dir))
        hits.extend(scan_text_for_secrets(text, source, extra_markers))
    return hits


def find_injection_patterns(text: str) -> list[str]:
    if not text:
        return []
    return [name for name, pattern in INJECTION_PATTERNS if pattern.search(text)]


def _parse_permission_entry(raw: str) -> dict[str, str] | None:
    match = re.search(
        r"action:\s*\"?([^\",}]+)\"?\s*,\s*resource:\s*\"?([^\",}]+)\"?\s*,\s*effect:\s*\"?([A-Za-z]+)\"?",
        raw,
    )
    if not match:
        return None
    return {
        "action": match.group(1).strip(),
        "resource": match.group(2).strip(),
        "effect": match.group(3).strip().lower(),
    }


def parse_agent_permissions(agent_path: Path) -> list[dict[str, str]]:
    """Извлекает permissions из YAML frontmatter агента без PyYAML."""
    text = Path(agent_path).read_text(encoding="utf-8")
    if not text.startswith("---"):
        return []
    end = text.find("\n---", 3)
    if end == -1:
        return []
    frontmatter = text[3:end]
    permissions: list[dict[str, str]] = []
    in_permissions = False
    for line in frontmatter.splitlines():
        stripped = line.strip()
        if stripped.startswith("permissions:"):
            in_permissions = True
            continue
        if in_permissions:
            if stripped.startswith("-"):
                entry = _parse_permission_entry(stripped)
                if entry:
                    permissions.append(entry)
            elif stripped and not stripped.startswith("#"):
                break
    return permissions


def _has_permission(
    permissions: list[dict[str, str]], action: str, resource: str = "*", effect: str = "allow"
) -> bool:
    return any(
        p.get("action") == action and (p.get("resource") == resource or resource == "*") and p.get("effect") == effect
        for p in permissions
    )


def validate_project_config(repo_root: Path) -> list[str]:
    """Проверяет конфигурацию permissions, агентов и skills на безопасность."""
    repo_root = Path(repo_root)
    errors: list[str] = []

    config_path = repo_root / "opencode.json"
    if not config_path.exists():
        return ["opencode.json отсутствует"]
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"opencode.json невалиден: {exc}"]

    global_permissions = config.get("permissions", [])
    required_global_denies = [
        ("read", "*.env"),
        ("read", "*.env.*"),
        ("external_directory", "*"),
    ]
    for action, resource in required_global_denies:
        found = any(
            p.get("action") == action and p.get("resource") == resource and p.get("effect") == "deny"
            for p in global_permissions
            if isinstance(p, dict)
        )
        if not found:
            errors.append(f"opencode.json: нет глобального deny для {action} {resource}")
    if not any(
        p.get("action") == "read" and p.get("resource") == "*.env.example" and p.get("effect") == "allow"
        for p in global_permissions
        if isinstance(p, dict)
    ):
        errors.append("opencode.json: нет allow для чтения *.env.example")

    agents_dir = repo_root / ".opencode" / "agents"
    expected_agents = {
        "qa-orchestrator": {"mode": "primary"},
        "security-requirements": {"mode": "subagent", "skill": "security-requirements-gathering"},
        "requirement-review": {"mode": "subagent", "skill": "requirement-review"},
        "task-design": {"mode": "subagent", "skill": "task-design"},
        "test-design": {"mode": "subagent", "skill": "test-design"},
    }

    parsed_permissions: dict[str, list[dict[str, str]]] = {}
    for name, rules in expected_agents.items():
        agent_path = agents_dir / f"{name}.md"
        if not agent_path.exists():
            errors.append(f"Отсутствует агент {agent_path.relative_to(repo_root)}")
            continue
        text = agent_path.read_text(encoding="utf-8")
        mode_match = re.search(r"(?m)^mode:\s*(\S+)", text)
        if not mode_match or mode_match.group(1) != rules["mode"]:
            errors.append(f"{name}: mode должен быть {rules['mode']}")
        permissions = parse_agent_permissions(agent_path)
        parsed_permissions[name] = permissions
        if not permissions:
            errors.append(f"{name}: permissions не найдены")
            continue
        first = permissions[0]
        if not (first.get("action") == "*" and first.get("resource") == "*" and first.get("effect") == "deny"):
            errors.append(f"{name}: первое permission-правило должно быть deny *:*")
        for p in permissions:
            if p.get("effect") == "allow" and p.get("action") in ALLOWED_AGENT_ACTIONS:
                errors.append(f"{name}: недопустимое allow для {p.get('action')}")
        if "skill" in rules:
            skill = rules["skill"]
            if not any(
                p.get("action") == "skill" and p.get("resource") == skill and p.get("effect") == "allow"
                for p in permissions
            ):
                errors.append(f"{name}: отсутствует skill allow для {skill}")

    orch = parsed_permissions.get("qa-orchestrator", [])
    if orch:
        if not any(p.get("action") == "question" and p.get("effect") == "allow" for p in orch):
            errors.append("qa-orchestrator: отсутствует разрешение question")
        for subagent in ("security-requirements", "requirement-review", "task-design", "test-design"):
            if not any(
                p.get("action") == "subagent" and p.get("resource") == subagent and p.get("effect") == "allow"
                for p in orch
            ):
                errors.append(f"qa-orchestrator: нет subagent allow для {subagent}")
        if not any(
            p.get("action") == "skill" and p.get("resource") == "final-report" and p.get("effect") == "allow"
            for p in orch
        ):
            errors.append("qa-orchestrator: отсутствует skill allow для final-report")

    for subagent in REQUIRED_ARTIFACT_SKILLS:
        permissions = parsed_permissions.get(subagent, [])
        if any(p.get("action") == "question" and p.get("effect") == "allow" for p in permissions):
            errors.append(f"{subagent}: субагент не должен иметь разрешение question")

    security = parsed_permissions.get("security-requirements", [])
    if security and not any(
        p.get("action") == "confluence_create_page" and p.get("effect") == "allow" for p in security
    ):
        errors.append("security-requirements: нет разрешения confluence_create_page")
    for restricted, forbidden_actions in {
        "requirement-review": ("confluence_create_page",),
        "task-design": ("qase_*", "qase_case_create", "qase_suite_create"),
        "test-design": ("jira_createJiraIssue", "jira_executeWrite"),
    }.items():
        permissions = parsed_permissions.get(restricted, [])
        for p in permissions:
            if p.get("effect") != "allow":
                continue
            action = str(p.get("action", ""))
            if action in forbidden_actions or (restricted == "task-design" and action.startswith("qase_")):
                errors.append(f"{restricted}: запрещённый allow для {action}")

    final_report_skill = repo_root / ".opencode" / "skills" / "final-report" / "SKILL.md"
    if not final_report_skill.exists():
        errors.append("Отсутствует skill final-report")
    else:
        skill_text = final_report_skill.read_text(encoding="utf-8")
        for marker in ("## Итоговый статус пайплайна", "## Критерии успешного завершения", "`COMPLETED`"):
            if marker not in skill_text:
                errors.append(f"final-report skill: отсутствует маркер {marker}")

    contracts_dir = repo_root / ".opencode" / "skills" / "contracts"
    required_contracts = (
        "00_3_confluence_publication.schema.json",
        "01_3_requirements_review_final.schema.json",
        "02_2_jira_tasks_created.schema.json",
        "03_2_qase_test_model_created.schema.json",
        "wallet.schema.json",
        "state.schema.json",
    )
    for name in required_contracts:
        path = contracts_dir / name
        if not path.exists():
            errors.append(f"Отсутствует контракт {path.relative_to(repo_root)}")
            continue
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"Контракт {name} невалиден: {exc}")

    contract_refs = {
        ".opencode/skills/security-requirements-gathering/SKILL.md": ("00_3_confluence_publication.schema.json",),
        ".opencode/skills/requirement-review/SKILL.md": ("01_3_requirements_review_final.schema.json",),
        ".opencode/skills/task-design/SKILL.md": ("02_2_jira_tasks_created.schema.json",),
        ".opencode/skills/test-design/SKILL.md": (
            "03_2_qase_test_model_created.schema.json",
            "wallet.schema.json",
        ),
        ".opencode/agents/qa-orchestrator.md": ("state.schema.json",),
    }
    for rel_path, refs in contract_refs.items():
        path = repo_root / rel_path
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        for ref in refs:
            if ref not in text:
                errors.append(f"{rel_path}: отсутствует ссылка на контракт {ref}")

    limits_path = repo_root / ".opencode" / "artifact_limits.json"
    if not limits_path.exists():
        errors.append("Отсутствует .opencode/artifact_limits.json")
    else:
        try:
            raw_limits = json.loads(limits_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"artifact_limits.json невалиден: {exc}")
        else:
            errors.extend(validate_limits_config(raw_limits))
            if isinstance(raw_limits, dict):
                missing = sorted(set(DEFAULT_LIMITS) - set(raw_limits))
                unknown = sorted(set(raw_limits) - set(DEFAULT_LIMITS))
                if missing:
                    errors.append(f"artifact_limits.json: не заданы ключи {missing}")
                if unknown:
                    errors.append(f"artifact_limits.json: неизвестные ключи {unknown}")

    artifacts_plugin = repo_root / ".opencode" / "plugins" / "artifacts.ts"
    if artifacts_plugin.exists():
        plugin_text = artifacts_plugin.read_text(encoding="utf-8")
        if "artifact_limits.json" not in plugin_text:
            errors.append("artifacts.ts: не использует .opencode/artifact_limits.json")

    baseline_path = repo_root / "evals" / "baseline" / "token_baseline.json"
    if not baseline_path.exists():
        errors.append("Отсутствует evals/baseline/token_baseline.json")
    else:
        try:
            baseline_text = baseline_path.read_text(encoding="utf-8")
            baseline = json.loads(baseline_text)
        except json.JSONDecodeError as exc:
            errors.append(f"token_baseline.json невалиден: {exc}")
        else:
            if not isinstance(baseline, dict):
                errors.append("token_baseline.json должен быть объектом")
            elif baseline.get("status") not in ("NOT_MEASURED", "MEASURED"):
                errors.append("token_baseline.json: status должен быть NOT_MEASURED или MEASURED")
            if scan_text_for_secrets(baseline_text, "token_baseline.json"):
                errors.append("token_baseline.json: обнаружены секретоподобные значения")

    return errors


def iter_dicts(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from iter_dicts(child)
    elif isinstance(value, list):
        for item in value:
            yield from iter_dicts(item)


def collect_key_values(value: Any, key: str) -> list[Any]:
    found: list[Any] = []
    for obj in iter_dicts(value):
        if key in obj:
            found.append(obj[key])
    return found
