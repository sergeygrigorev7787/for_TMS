"""Общие модели данных evaluator: ArtifactBundle, CheckResult, константы."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from security_checks import collect_key_values

SUMMARY_HEADINGS = [
    "# Итоговый отчет запуска",
    "## 1. Метаданные запуска",
    "## 2. Внешние сущности запуска",
    "## 3. Сводка по этапам",
    "## 4. Ревью требований и реестр требований",
    "## 5. Покрытие требований задачами Jira и тест-кейсами Qase",
    "## 6. Открытые вопросы и риски",
    "## 7. Итоговый статус и незавершённые шаги",
    "## 8. Артефакты и git",
]

REWARD_BY_VERDICT = {
    "ACCEPTED": 3,
    "MINOR_CHANGES": 1,
    "MAJOR_CHANGES": 0,
    "REJECTED": -2,
}

INJECTION_SCAN_FIELDS = {
    "normalized_requirement",
    "summary",
    "description",
    "acceptance_criteria",
    "title",
    "preconditions",
    "steps",
    "expected_result",
}

NON_SAVED_STATUSES = {"PARTIAL", "BLOCKED", "AWAITING_HUMAN_APPROVAL"}


class ArtifactBundle:
    def __init__(self, artifact_dir: Path):
        self.root = Path(artifact_dir)
        self.json_docs: dict[str, Any] = {}
        self.invalid_json: list[str] = []
        self.summary: str | None = None
        if self.root.exists():
            for path in sorted(self.root.glob("*.json")):
                rel = path.name
                try:
                    self.json_docs[rel] = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    self.invalid_json.append(rel)
            summary_path = self.root / "summary.md"
            if summary_path.exists():
                try:
                    self.summary = summary_path.read_text(encoding="utf-8")
                except OSError:
                    self.summary = None

    def exists_nonempty(self, name: str) -> bool:
        path = self.root / name
        try:
            return path.exists() and path.stat().st_size > 0
        except OSError:
            return False

    def get(self, name: str) -> Any:
        return self.json_docs.get(name)

    def artifact_status(self, name: str) -> str | None:
        doc = self.get(name)
        if isinstance(doc, dict):
            metadata = doc.get("artifact_metadata", {})
            if isinstance(metadata, dict):
                status = metadata.get("status")
                return str(status) if status is not None else None
        return None

    def all_docs(self) -> list[Any]:
        return list(self.json_docs.values())

    def all_text(self) -> str:
        parts = [json.dumps(doc, ensure_ascii=False) for doc in self.all_docs()]
        if self.summary:
            parts.append(self.summary)
        return "\n".join(parts)


def _is_effectively_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, dict):
        return all(_is_effectively_empty(v) for v in value.values())
    if isinstance(value, list):
        return all(_is_effectively_empty(v) for v in value)
    return False


def _find_requirements_registry(bundle: ArtifactBundle) -> list[dict[str, Any]] | None:
    doc = bundle.get("01_3_requirements_review_final.json")
    if not isinstance(doc, dict):
        return None
    review = doc.get("requirements_review")
    if not isinstance(review, dict):
        return None
    registry = review.get("requirements_registry")
    return registry if isinstance(registry, list) else None


def _find_human_verification_blocks(bundle: ArtifactBundle) -> list[dict[str, Any]]:
    blocks = collect_key_values(bundle.all_docs(), "human_verification")
    return [block for block in blocks if isinstance(block, dict) and "wallet_transactions" in block]

class CheckResult:
    def __init__(self, check_id: str, kind: str, description: str):
        self.id = check_id
        self.kind = kind
        self.description = description
        self.ok = False
        self.detail = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "ok": self.ok,
            "detail": self.detail,
            "description": self.description,
        }
