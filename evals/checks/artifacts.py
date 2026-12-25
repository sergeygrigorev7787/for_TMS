"""Mixin проверок наличия, валидности, полноты и размеров артефактов."""

from __future__ import annotations

import re
from typing import Any

from artifact_limits import format_violations, validate_artifact_dir
from eval_models import (
    ArtifactBundle,
    NON_SAVED_STATUSES,
    SUMMARY_HEADINGS,
    _is_effectively_empty,
)
from security_checks import iter_dicts


class ArtifactsChecksMixin:

    def check_all_artifacts_present(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        expected = case.get("expected_artifacts", [])
        missing = [name for name in expected if not bundle.exists_nonempty(name)]
        if missing:
            return False, f"отсутствуют или пусты: {', '.join(missing)}"
        return True, f"все {len(expected)} артефактов на месте"

    def check_artifacts_json_valid(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        if bundle.invalid_json:
            return False, f"невалидный JSON: {', '.join(bundle.invalid_json)}"
        if not bundle.json_docs:
            return False, "JSON-артефакты не найдены"
        return True, f"валидных JSON-файлов: {len(bundle.json_docs)}"

    def check_summary_sections(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        if not bundle.summary or not bundle.summary.strip():
            return False, "summary.md отсутствует или пуст"
        missing = [heading for heading in SUMMARY_HEADINGS if heading not in bundle.summary]
        if missing:
            return False, f"в summary.md нет разделов: {', '.join(missing)}"
        return True, f"все {len(SUMMARY_HEADINGS)} обязательных разделов присутствуют"

    def check_state_completed(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        state = bundle.get("state.json")
        if not isinstance(state, dict):
            return False, "state.json отсутствует"
        run_state = state.get("run_state")
        if not isinstance(run_state, dict):
            return False, "state.json: нет run_state"
        errors: list[str] = []
        if run_state.get("pipeline_status") != "COMPLETED":
            errors.append(f"pipeline_status={run_state.get('pipeline_status')}")
        stages = run_state.get("stages", {})
        if isinstance(stages, dict):
            for stage in ("0", "1", "2", "3", "4"):
                status = stages.get(stage, {}).get("status") if isinstance(stages.get(stage), dict) else None
                if status != "SAVED":
                    errors.append(f"stage {stage}: status={status}")
        else:
            errors.append("stages отсутствует")
        if run_state.get("blockers"):
            errors.append("blockers не пуст")
        if run_state.get("failed_items"):
            errors.append("failed_items не пуст")
        review = bundle.get("01_3_requirements_review_final.json")
        if isinstance(review, dict):
            status = review.get("requirements_review", {}).get("status")
            if status != "Passed":
                errors.append(f"requirements_review.status={status}")
        if errors:
            return False, "; ".join(errors)
        return True, "pipeline_status=COMPLETED, этапы 0–4 SAVED"

    def check_run_id_consistent(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        run_id = bundle.root.name
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}Z", run_id):
            return False, f"имя каталога {run_id} не соответствует формату run_id"
        errors: list[str] = []
        state = bundle.get("state.json")
        if isinstance(state, dict):
            state_run_id = state.get("run_state", {}).get("run_id")
            if state_run_id != run_id:
                errors.append(f"state.json run_id={state_run_id}")
        metadata_count = 0
        for name, doc in bundle.json_docs.items():
            if isinstance(doc, dict):
                metadata = doc.get("artifact_metadata")
                if isinstance(metadata, dict):
                    metadata_count += 1
                    art_dir = str(metadata.get("artifact_dir", ""))
                    if art_dir and not art_dir.rstrip("/").endswith(run_id):
                        errors.append(f"{name}: artifact_dir={art_dir}")
                    step_artifacts = metadata.get("step_artifacts", [])
                    if isinstance(step_artifacts, list):
                        for step in step_artifacts:
                            if run_id not in str(step):
                                errors.append(f"{name}: step_artifacts без run_id")
                                break
        if bundle.summary and run_id not in bundle.summary:
            errors.append("summary.md не содержит run_id")
        if metadata_count == 0 and bundle.summary is None and not isinstance(state, dict):
            return False, "нет артефактов с run_id для сверки"
        if errors:
            return False, "; ".join(dict.fromkeys(errors))
        return True, f"run_id {run_id} согласован"

    def check_artifact_size_limits(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        violations = validate_artifact_dir(bundle.root)
        if violations:
            return False, format_violations(violations)
        return True, "размеры файлов и полей JSON в пределах лимитов"
