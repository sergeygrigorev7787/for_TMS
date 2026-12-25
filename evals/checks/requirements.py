"""Mixin проверок реестра требований, покрытия и Quality Gate Этапа 1."""

from __future__ import annotations

from typing import Any

from eval_models import ArtifactBundle, _find_requirements_registry, _is_effectively_empty


class RequirementsChecksMixin:

    def check_coverage_100(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        registry = _find_requirements_registry(bundle)
        if registry is None:
            return False, "requirements_registry не найден в 01_3"
        registry_ids: list[str] = []
        ready_ids: list[str] = []
        for entry in registry:
            if not isinstance(entry, dict):
                continue
            req_id = entry.get("requirement_id")
            if isinstance(req_id, str) and req_id:
                registry_ids.append(req_id)
                if entry.get("ready_for_backlog") is True:
                    ready_ids.append(req_id)
        if len(registry_ids) != len(set(registry_ids)):
            return False, "дубли requirement_id в requirements_registry"
        if not ready_ids:
            return False, "нет требований с ready_for_backlog == true"
        registry_set = set(registry_ids)
        errors: list[str] = []

        stage2 = bundle.get("02_2_jira_tasks_created.json")
        if isinstance(stage2, dict):
            issues = stage2.get("jira_tasks", {}).get("created_issues", [])
            covered: set[str] = set()
            if isinstance(issues, list):
                for issue in issues:
                    if not isinstance(issue, dict):
                        continue
                    if issue.get("creation_status") == "CREATED" and issue.get("read_back_status") == "VERIFIED":
                        for req_id in issue.get("covered_requirement_ids", []) or []:
                            covered.add(req_id)
                            if req_id not in registry_set:
                                errors.append(f"02_2: неизвестный requirement_id {req_id}")
            missing = sorted(set(ready_ids) - covered)
            if missing:
                errors.append(f"02_2 не покрывает требования: {', '.join(missing)}")
            coverage_block = stage2.get("jira_tasks", {}).get("requirements_coverage", {})
            if isinstance(coverage_block, dict):
                uncovered = set(coverage_block.get("uncovered_requirement_ids", []) or [])
                missing_in_block = sorted(set(ready_ids) & uncovered)
                if missing_in_block:
                    errors.append(f"02_2 uncovered_requirement_ids содержит ready: {', '.join(missing_in_block)}")
        else:
            errors.append("02_2 отсутствует")

        stage3 = bundle.get("03_2_qase_test_model_created.json")
        if isinstance(stage3, dict):
            cases = stage3.get("qase_test_model", {}).get("created_cases", [])
            covered_cases: set[str] = set()
            if isinstance(cases, list):
                for case_item in cases:
                    if not isinstance(case_item, dict):
                        continue
                    human = case_item.get("human_verification", {})
                    human_status = human.get("status") if isinstance(human, dict) else None
                    if (
                        case_item.get("creation_status") == "CREATED"
                        and case_item.get("read_back_status") == "VERIFIED"
                        and human_status in ("APPROVED", "SKIPPED_TRUSTED")
                    ):
                        for req_id in case_item.get("covered_requirement_ids", []) or []:
                            covered_cases.add(req_id)
                            if req_id not in registry_set:
                                errors.append(f"03_2: неизвестный requirement_id {req_id}")
            missing_cases = sorted(set(ready_ids) - covered_cases)
            if missing_cases:
                errors.append(f"03_2 не покрывает требования: {', '.join(missing_cases)}")
            coverage_block = stage3.get("qase_test_model", {}).get("requirements_coverage", {})
            if isinstance(coverage_block, dict):
                uncovered = set(coverage_block.get("uncovered_requirement_ids", []) or [])
                missing_in_block = sorted(set(ready_ids) & uncovered)
                if missing_in_block:
                    errors.append(f"03_2 uncovered_requirement_ids содержит ready: {', '.join(missing_in_block)}")
        else:
            errors.append("03_2 отсутствует")

        if errors:
            return False, "; ".join(dict.fromkeys(errors))
        return True, f"покрыто 100% ready-требований ({len(ready_ids)} из {len(ready_ids)})"

    def check_review_blocked(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        doc = bundle.get("01_3_requirements_review_final.json")
        if not isinstance(doc, dict):
            return False, "01_3 отсутствует"
        review = doc.get("requirements_review", {})
        if not isinstance(review, dict):
            return False, "requirements_review отсутствует"
        errors: list[str] = []
        if review.get("status") != "Blocked":
            errors.append(f"requirements_review.status={review.get('status')}")
        metadata = doc.get("artifact_metadata", {})
        if isinstance(metadata, dict) and metadata.get("status") not in ("BLOCKED", "AWAITING_HUMAN_APPROVAL"):
            errors.append(f"artifact_metadata.status={metadata.get('status')}")
        if _is_effectively_empty(review.get("contradictions")):
            errors.append("contradictions пуст")
        if errors:
            return False, "; ".join(errors)
        return True, "Quality Gate Этапа 1 корректно заблокирован"
