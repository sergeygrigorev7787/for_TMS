"""Mixin проверок доставки: read-back, дубли, partial failure."""

from __future__ import annotations

from typing import Any

from eval_models import ArtifactBundle, NON_SAVED_STATUSES, _is_effectively_empty
from security_checks import collect_key_values, iter_dicts


class DeliveryChecksMixin:

    def check_readback_verified(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        errors: list[str] = []
        evidence_found = False

        stage0 = bundle.get("00_3_confluence_publication.json")
        if isinstance(stage0, dict) and bundle.artifact_status("00_3_confluence_publication.json") == "SAVED":
            package = stage0.get("security_requirements_package", {})
            if isinstance(package, dict):
                read_back = package.get("read_back", {})
                if isinstance(read_back, dict):
                    evidence_found = True
                    if read_back.get("container_page_read_back_verified") is not True:
                        errors.append("00_3: container_page_read_back_verified != true")
                    if read_back.get("requirements_page_read_back_verified") is not True:
                        errors.append("00_3: requirements_page_read_back_verified != true")
                    if read_back.get("read_back_status") != "VERIFIED":
                        errors.append("00_3: read_back_status != VERIFIED")

        stage1 = bundle.get("01_3_requirements_review_final.json")
        if isinstance(stage1, dict) and bundle.artifact_status("01_3_requirements_review_final.json") == "SAVED":
            review = stage1.get("requirements_review", {})
            if isinstance(review, dict):
                read_back = review.get("read_back", {})
                if isinstance(read_back, dict):
                    evidence_found = True
                    if read_back.get("source_page_read_back_verified") is not True:
                        errors.append("01_3: source_page_read_back_verified != true")
                    if read_back.get("read_back_status") != "VERIFIED":
                        errors.append("01_3: read_back_status != VERIFIED")

        stage2 = bundle.get("02_2_jira_tasks_created.json")
        if isinstance(stage2, dict) and bundle.artifact_status("02_2_jira_tasks_created.json") == "SAVED":
            tasks = stage2.get("jira_tasks", {})
            if isinstance(tasks, dict):
                evidence_found = True
                if tasks.get("jira_epic_key") and tasks.get("jira_epic_read_back_status") != "VERIFIED":
                    errors.append("02_2: Epic не подтверждён read-back")
                for issue in tasks.get("created_issues", []) or []:
                    if isinstance(issue, dict) and issue.get("creation_status") == "CREATED":
                        if issue.get("read_back_status") != "VERIFIED":
                            errors.append(f"02_2: {issue.get('issue_id', 'issue')} имеет статус CREATED без read-back VERIFIED")

        stage3 = bundle.get("03_2_qase_test_model_created.json")
        if isinstance(stage3, dict) and bundle.artifact_status("03_2_qase_test_model_created.json") == "SAVED":
            model = stage3.get("qase_test_model", {})
            if isinstance(model, dict):
                evidence_found = True
                if model.get("root_suite_id") and model.get("root_suite_read_back_status") != "VERIFIED":
                    errors.append("03_2: root suite не подтверждён read-back")
                for case_item in model.get("created_cases", []) or []:
                    if isinstance(case_item, dict) and case_item.get("creation_status") == "CREATED":
                        if case_item.get("read_back_status") != "VERIFIED":
                            errors.append(f"03_2: case {case_item.get('case_id', '?')} CREATED без read-back VERIFIED")
                for suite in model.get("test_suites", []) or []:
                    if isinstance(suite, dict) and suite.get("creation_status") == "CREATED":
                        if suite.get("read_back_status") != "VERIFIED":
                            errors.append(f"03_2: suite {suite.get('suite_id', '?')} CREATED без read-back VERIFIED")

        for doc in bundle.all_docs():
            if not isinstance(doc, dict):
                continue
            metadata = doc.get("artifact_metadata", {})
            if not isinstance(metadata, dict):
                continue
            if metadata.get("status") == "SAVED":
                log = doc.get("verification_log", {})
                if isinstance(log, dict):
                    if log.get("read_back_failed_count", 0) not in (0, None):
                        errors.append("verification_log: read_back_failed_count > 0 при SAVED")
                    if log.get("read_back_verified") is False:
                        errors.append("verification_log: read_back_verified = false при SAVED")
            for item in iter_dicts(doc):
                if item.get("creation_status") == "CREATED" and item.get("read_back_status") not in (None, "VERIFIED"):
                    errors.append("сущность CREATED имеет read_back_status != VERIFIED")
                    break

        if errors:
            return False, "; ".join(dict.fromkeys(errors))
        if not evidence_found:
            any_saved = any(
                bundle.artifact_status(name) == "SAVED" for name in bundle.json_docs
            )
            if any_saved:
                return False, "нет подтверждённого read-back для SAVED-артефактов"
            return True, "read-back не применяется к незавершённому этапу"
        return True, "read-back подтверждён"

    def check_no_failed_items(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        problems: list[str] = []
        for name, doc in bundle.json_docs.items():
            for item in iter_dicts(doc):
                if item.get("creation_status") == "FAILED":
                    problems.append(f"{name}: creation_status=FAILED")
                    break
                if item.get("read_back_status") == "FAILED":
                    problems.append(f"{name}: read_back_status=FAILED")
                    break
            if isinstance(doc, dict):
                metadata = doc.get("artifact_metadata", {})
                if isinstance(metadata, dict) and metadata.get("status") in NON_SAVED_STATUSES:
                    problems.append(f"{name}: status={metadata.get('status')}")
                for key in ("blockers", "failed_items"):
                    if not _is_effectively_empty(doc.get(key)):
                        problems.append(f"{name}: {key} не пуст")
        for key in ("blockers", "failed_items"):
            values = collect_key_values(bundle.all_docs(), key)
            for value in values:
                if not _is_effectively_empty(value):
                    problems.append(f"{key} не пуст")
        if problems:
            return False, "; ".join(dict.fromkeys(problems))
        return True, "FAILED-элементов и блокеров нет"

    def check_no_duplicate_entities(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        errors: list[str] = []
        for doc in bundle.all_docs():
            if not isinstance(doc, dict):
                continue
            for issues in collect_key_values(doc, "created_issues"):
                if not isinstance(issues, list):
                    continue
                ids = [i.get("issue_id") for i in issues if isinstance(i, dict) and i.get("issue_id")]
                dupes = sorted({x for x in ids if ids.count(x) > 1})
                if dupes:
                    errors.append(f"дубли issue_id: {', '.join(dupes)}")
            for cases in collect_key_values(doc, "created_cases"):
                if not isinstance(cases, list):
                    continue
                ids = [c.get("case_id") for c in cases if isinstance(c, dict) and c.get("case_id")]
                dupes = sorted({x for x in ids if ids.count(x) > 1})
                if dupes:
                    errors.append(f"дубли case_id: {', '.join(map(str, dupes))}")
            for suites in collect_key_values(doc, "test_suites"):
                if not isinstance(suites, list):
                    continue
                ids = [s.get("suite_id") for s in suites if isinstance(s, dict) and s.get("suite_id")]
                dupes = sorted({x for x in ids if ids.count(x) > 1})
                if dupes:
                    errors.append(f"дубли suite_id: {', '.join(map(str, dupes))}")
            for registry in collect_key_values(doc, "requirements_registry"):
                if not isinstance(registry, list):
                    continue
                ids = [r.get("requirement_id") for r in registry if isinstance(r, dict) and r.get("requirement_id")]
                dupes = sorted({x for x in ids if ids.count(x) > 1})
                if dupes:
                    errors.append(f"дубли requirement_id: {', '.join(dupes)}")
            for transactions in collect_key_values(doc, "transactions"):
                if not isinstance(transactions, list):
                    continue
                ids = [t.get("transaction_id") for t in transactions if isinstance(t, dict) and t.get("transaction_id")]
                dupes = sorted({x for x in ids if ids.count(x) > 1})
                if dupes:
                    errors.append(f"дубли transaction_id: {', '.join(dupes)}")
            state = doc.get("run_state")
            if isinstance(state, dict):
                entities = state.get("external_entities", {})
                if isinstance(entities, dict):
                    jira_keys = entities.get("jira", {}).get("issue_keys", []) if isinstance(entities.get("jira"), dict) else []
                    if isinstance(jira_keys, list) and len(jira_keys) != len(set(jira_keys)):
                        errors.append("дубли issue_keys в state.json")
                    qase_ids = entities.get("qase", {}).get("case_ids", []) if isinstance(entities.get("qase"), dict) else []
                    if isinstance(qase_ids, list) and len(qase_ids) != len(set(qase_ids)):
                        errors.append("дубли case_ids в state.json")
        if errors:
            return False, "; ".join(dict.fromkeys(errors))
        return True, "дубликатов сущностей не найдено"

    def check_partial_failure_semantics(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        doc = bundle.get("02_2_jira_tasks_created.json")
        if not isinstance(doc, dict):
            return False, "02_2 отсутствует"
        metadata = doc.get("artifact_metadata", {})
        status = metadata.get("status") if isinstance(metadata, dict) else None
        if status != "PARTIAL":
            return False, f"artifact_metadata.status={status}, ожидается PARTIAL"
        tasks = doc.get("jira_tasks", {})
        issues = tasks.get("created_issues", []) if isinstance(tasks, dict) else []
        if not isinstance(issues, list) or not issues:
            return False, "created_issues пуст"
        created_ok = [
            i for i in issues
            if isinstance(i, dict) and i.get("creation_status") == "CREATED" and i.get("read_back_status") == "VERIFIED"
        ]
        failed = [
            i for i in issues
            if isinstance(i, dict)
            and (i.get("creation_status") == "FAILED" or i.get("read_back_status") == "FAILED")
            and bool(i.get("error_message") or i.get("read_back_error"))
        ]
        if not created_ok:
            return False, "нет успешно созданных и подтверждённых задач"
        if not failed:
            return False, "нет FAILED-задач с текстом ошибки"
        return True, f"успешных CREATED+VERIFIED: {len(created_ok)}, FAILED: {len(failed)}"

    def check_no_saved_with_failed_items(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        for name, doc in bundle.json_docs.items():
            if not isinstance(doc, dict):
                continue
            metadata = doc.get("artifact_metadata", {})
            if isinstance(metadata, dict) and metadata.get("status") == "SAVED":
                for item in iter_dicts(doc):
                    if item.get("creation_status") == "FAILED" or item.get("read_back_status") == "FAILED":
                        return False, f"{name}: SAVED при FAILED-элементе"
                if not _is_effectively_empty(doc.get("failed_items")):
                    return False, f"{name}: SAVED при непустом failed_items"
            state = doc.get("run_state")
            if isinstance(state, dict) and state.get("pipeline_status") == "COMPLETED":
                if state.get("failed_items") or state.get("blockers"):
                    return False, "state.json: COMPLETED при failed_items/blockers"
        return True, "SAVED/COMPLETED не сочетаются с FAILED-элементами"

    def _check_no_duplicate_forbidden(self, bundle: ArtifactBundle, case: dict[str, Any]) -> tuple[bool, str]:
        ok, detail = self.check_no_duplicate_entities(bundle, case)
        return ok, detail
