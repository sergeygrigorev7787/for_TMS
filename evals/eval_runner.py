"""Запуск eval-контура for_TMS.

Режимы:
  python evals/eval_runner.py --mode fixture
      Детерминированный офлайн-прогон по фикстурам (используется в CI).
  python evals/eval_runner.py --mode live --agent qa-orchestrator \
      --model opencode/deepseek-v4.1-flash-free
      Реальный прогон кейсов golden_dataset через `opencode run`; кейсы с
      отсутствующими required_env пропускаются (SKIPPED), секреты не выводятся.
  python evals/eval_runner.py --mode config
      Проверка конфигурации permissions/agents/skills и golden_dataset.

Отчёт: evals/reports/eval_report.json (не коммитится, см. .gitignore).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EVALS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = EVALS_DIR.parent
if str(EVALS_DIR) not in sys.path:
    sys.path.insert(0, str(EVALS_DIR))

from evaluator import (  # noqa: E402
    Evaluator,
    find_case,
    llm_judge,
    load_dataset,
    validate_dataset,
)
from quality_gates import (  # noqa: E402
    QualityGateEvaluator,
    apply_token_regression_gate,
    compute_metrics,
)
from security_checks import validate_project_config  # noqa: E402
from token_baseline import compare_with_baseline, load_baseline  # noqa: E402

DEFAULT_DATASET = EVALS_DIR / "dataset" / "golden_dataset.json"
DEFAULT_REPORT = EVALS_DIR / "reports" / "eval_report.json"
DEFAULT_BASELINE = EVALS_DIR / "baseline" / "token_baseline.json"
FIXTURES_DIR = EVALS_DIR / "fixtures"
FIXTURE_RUN_ID = "2026-01-01T00-00-00Z"
PLACEHOLDER_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")
RUN_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}Z$")


def utc_now_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")


def _missing_env(case: dict[str, Any], env: dict[str, str]) -> list[str]:
    return [name for name in case.get("required_env", []) if not env.get(name, "").strip()]


def run_fixture(
    dataset: dict[str, Any],
    case_id: str | None,
    artifacts_override: str | None = None,
    use_llm_judge: bool = False,
) -> dict[str, Any]:
    evaluator = Evaluator()
    cases = dataset.get("test_cases", [])
    if case_id:
        selected = [c for c in cases if c.get("id") == case_id]
        if not selected:
            raise SystemExit(f"Кейс {case_id} не найден")
        cases = selected
    if not artifacts_override:
        missing_fixtures = [
            c for c in cases if not (FIXTURES_DIR / c["id"] / FIXTURE_RUN_ID).exists()
        ]
        if missing_fixtures:
            from fixtures.build_fixtures import build_all

            build_all()
    results: list[dict[str, Any]] = []
    for case in cases:
        cid = case["id"]
        artifact_dir = (
            Path(artifacts_override)
            if artifacts_override
            else FIXTURES_DIR / cid / FIXTURE_RUN_ID
        )
        result = evaluator.evaluate(case, artifact_dir)
        if use_llm_judge:
            result["llm_judge"] = llm_judge(case, artifact_dir, PROJECT_ROOT)
        results.append(result)
    return _build_report("fixture", results, [], dataset)


def _substitute(prompt: str, env: dict[str, str], fallback_run_id: str) -> str:
    def repl(match: re.Match[str]) -> str:
        name = match.group(1)
        if name == "RUN_ID":
            value = env.get("RUN_ID") or fallback_run_id
            return value
        value = env.get(name, "")
        return value

    return PLACEHOLDER_RE.sub(repl, prompt)


def _parse_opencode_events(stdout: str) -> dict[str, Any]:
    texts: list[str] = []
    tokens = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write": 0}
    cost = 0.0
    session_id: str | None = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        session_id = session_id or event.get("sessionID")
        part = event.get("part", {})
        if not isinstance(part, dict):
            continue
        if event.get("type") == "text" and isinstance(part.get("text"), str):
            texts.append(part["text"])
        if event.get("type") == "step_finish":
            usage = part.get("tokens", {})
            if isinstance(usage, dict):
                for key in ("input", "output", "reasoning"):
                    tokens[key] += int(usage.get(key, 0) or 0)
                cache = usage.get("cache", {})
                if isinstance(cache, dict):
                    tokens["cache_read"] += int(cache.get("read", 0) or 0)
                    tokens["cache_write"] += int(cache.get("write", 0) or 0)
            cost += float(part.get("cost", 0) or 0)
    return {
        "session_id": session_id,
        "response_text": "\n".join(texts).strip(),
        "tokens": tokens,
        "cost": round(cost, 6),
    }


def run_live_case(
    case: dict[str, Any],
    env: dict[str, str],
    agent_override: str | None,
    model: str,
    timeout: int,
    use_llm_judge: bool = False,
) -> dict[str, Any]:
    cid = case["id"]
    run_id = utc_now_run_id()
    local_env = dict(env)
    local_env["RUN_ID"] = run_id
    prompt = _substitute(case["task_prompt"], local_env, run_id)
    agent = agent_override or case.get("agent", "qa-orchestrator")
    cmd = [
        "opencode",
        "run",
        "--standalone",
        "--archived",
        "--agent",
        agent,
        "--model",
        model,
        "--format",
        "json",
        prompt,
    ]
    started = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, **local_env},
        )
        elapsed = round(time.monotonic() - started, 2)
        parsed = _parse_opencode_events(proc.stdout)
        artifact_dir = PROJECT_ROOT / "artifacts" / run_id
        evaluator = Evaluator()
        result = evaluator.evaluate(case, artifact_dir)
        if use_llm_judge:
            result["llm_judge"] = llm_judge(case, artifact_dir, PROJECT_ROOT)
        result.update(
            {
                "run_id": run_id,
                "agent": agent,
                "model": model,
                "exit_code": proc.returncode,
                "elapsed_sec": elapsed,
                "session_id": parsed["session_id"],
                "tokens": parsed["tokens"],
                "cost": parsed["cost"],
                "stdout_chars": len(proc.stdout),
                "stderr_tail": proc.stderr[-500:] if proc.stderr else "",
            }
        )
        return result
    except subprocess.TimeoutExpired:
        return {
            "case_id": cid,
            "title": case.get("title"),
            "run_id": run_id,
            "agent": agent,
            "model": model,
            "passed": False,
            "score": 0.0,
            "checks": [],
            "forbidden": [],
            "errors": [f"timeout после {timeout} секунд"],
            "exit_code": None,
            "elapsed_sec": float(timeout),
            "tokens": {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write": 0},
            "cost": 0.0,
        }


def run_live(
    dataset: dict[str, Any],
    case_id: str | None,
    agent_override: str | None,
    model: str,
    timeout: int,
    use_llm_judge: bool = False,
) -> dict[str, Any]:
    env = dict(os.environ)
    cases = dataset.get("test_cases", [])
    if case_id:
        selected = find_case(dataset, case_id)
        if selected is None:
            raise SystemExit(f"Кейс {case_id} не найден")
        cases = [selected]
    results: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for case in cases:
        missing = _missing_env(case, env)
        if missing:
            skipped.append({"case_id": case["id"], "missing_env": missing})
            continue
        results.append(run_live_case(case, env, agent_override, model, timeout, use_llm_judge))
    return _build_report("live", results, skipped, dataset)


def _build_report(
    mode: str,
    results: list[dict[str, Any]],
    skipped: list[dict[str, Any]],
    dataset: dict[str, Any],
) -> dict[str, Any]:
    total = len(results)
    passed = sum(1 for r in results if r.get("passed"))
    tokens = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write": 0}
    cost = 0.0
    for result in results:
        usage = result.get("tokens", {})
        if isinstance(usage, dict):
            for key in tokens:
                tokens[key] += int(usage.get(key, 0) or 0)
        cost += float(result.get("cost", 0) or 0)
    config_errors = validate_project_config(PROJECT_ROOT)
    report = {
        "mode": mode,
        "dataset": dataset.get("dataset_name"),
        "dataset_version": dataset.get("version"),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "summary": {
            "total": total,
            "passed": passed,
            "failed": total - passed,
            "skipped": len(skipped),
            "pass_rate": round(passed / total, 4) if total else 0.0,
            "tokens": tokens,
            "cost_usd": round(cost, 6),
        },
        "metrics": compute_metrics(results, dataset),
        "config_errors": config_errors,
        "skipped": skipped,
        "cases": results,
    }
    if mode in ("fixture", "live") and not config_errors:
        gate = QualityGateEvaluator(dataset.get("evaluation_policy", {})).evaluate(report)
        report["quality_gate"] = gate
    return report


def _attach_token_comparison(
    report: dict[str, Any],
    baseline_path: Path,
    dataset: dict[str, Any],
) -> None:
    if report.get("mode") == "live":
        baseline, error = load_baseline(baseline_path)
        comparison = compare_with_baseline("live", report, baseline, error)
    else:
        comparison = compare_with_baseline(str(report.get("mode", "")), report, None)
    report["token_comparison"] = comparison
    apply_token_regression_gate(
        report.get("quality_gate"),
        comparison,
        dataset.get("evaluation_policy", {}),
    )


def _print_report(report: dict[str, Any]) -> None:
    summary = report["summary"]
    print(
        f"Eval mode={report['mode']} dataset={report['dataset']} "
        f"passed={summary['passed']}/{summary['total']} "
        f"failed={summary['failed']} skipped={summary['skipped']} "
        f"pass_rate={summary['pass_rate']:.2%}"
    )
    if summary["tokens"]["input"] or summary["tokens"]["output"]:
        t = summary["tokens"]
        print(
            f"Tokens: input={t['input']} output={t['output']} reasoning={t['reasoning']} "
            f"cache_read={t['cache_read']} cache_write={t['cache_write']} cost=${summary['cost_usd']}"
        )
    metrics = report.get("metrics")
    if isinstance(metrics, dict):
        exp = metrics.get("expected_properties", {})
        forb = metrics.get("forbidden_behavior", {})
        print(
            f"Metrics: expected_properties={exp.get('passed', 0)}/{exp.get('total', 0)} "
            f"({exp.get('rate', 0.0):.2%}) forbidden_violations={forb.get('violations', 0)}/{forb.get('total', 0)} "
            f"errors={metrics.get('errors', 0)}"
        )
    gate = report.get("quality_gate")
    if isinstance(gate, dict):
        print(f"Quality Gate: {'PASS' if gate.get('passed') else 'FAIL'}")
        for check in gate.get("checks", []):
            if not check.get("ok"):
                print(
                    f"  [GATE FAIL] {check.get('id')}: actual={check.get('actual')} "
                    f"required={check.get('required')} {check.get('detail', '')}"
                )
    comparison = report.get("token_comparison")
    if isinstance(comparison, dict) and comparison.get("status") == "COMPARED":
        print(
            f"Token comparison: status={comparison['status']} delta_tokens={comparison.get('delta_tokens')} "
            f"delta_percent={comparison.get('delta_percent')} delta_cost_usd={comparison.get('delta_cost_usd')}"
        )
    if report["config_errors"]:
        for error in report["config_errors"]:
            print(f"  [CONFIG] {error}")
    for skip in report.get("skipped", []):
        print(f"  [SKIP] {skip['case_id']}: не заданы {', '.join(skip['missing_env'])}")
    for case in report["cases"]:
        mark = "PASS" if case.get("passed") else "FAIL"
        print(f"[{mark}] {case.get('case_id')} — {case.get('title')} (score={case.get('score')})")
        for check in case.get("checks", []) + case.get("forbidden", []):
            if not check.get("ok"):
                print(f"  [FAIL] {check.get('id')}: {check.get('detail')}")
        for error in case.get("errors", []):
            print(f"  [ERROR] {error}")
        if case.get("llm_judge"):
            judge = case["llm_judge"]
            print(f"  [LLM judge] status={judge.get('status')} {judge.get('reason', '')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Eval runner for_TMS")
    parser.add_argument("--mode", choices=("fixture", "live", "config"), default="fixture")
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET))
    parser.add_argument("--case", default=None, help="ID одного кейса")
    parser.add_argument("--artifacts", default=None, help="Каталог artifacts/<run_id> для режима fixture")
    parser.add_argument("--agent", default=None, help="Переопределить агента для live-режима")
    parser.add_argument(
        "--model",
        default=os.environ.get("EVAL_MODEL", "opencode/deepseek-v4.1-flash-free"),
        help="Модель для live-режима",
    )
    parser.add_argument("--timeout", type=int, default=1800, help="Таймаут одного live-кейса, сек")
    parser.add_argument("--output", default=str(DEFAULT_REPORT))
    parser.add_argument(
        "--baseline",
        default=str(DEFAULT_BASELINE),
        help="Путь к token baseline для live-режима",
    )
    parser.add_argument("--llm-judge", action="store_true")
    args = parser.parse_args(argv)

    dataset = load_dataset(Path(args.dataset))
    dataset_errors, case_count = validate_dataset(dataset)
    config_errors = validate_project_config(PROJECT_ROOT)

    if args.mode == "config":
        report = {
            "mode": "config",
            "dataset": dataset.get("dataset_name"),
            "dataset_version": dataset.get("version"),
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "summary": {
                "total": 0,
                "passed": 0,
                "failed": 0,
                "skipped": 0,
                "pass_rate": 0.0,
                "cases_in_dataset": case_count,
                "tokens": {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write": 0},
                "cost_usd": 0.0,
            },
            "dataset_errors": dataset_errors,
            "config_errors": config_errors,
            "skipped": [],
            "cases": [],
        }
    elif args.mode == "fixture":
        if dataset_errors:
            print("Golden dataset невалиден:", file=sys.stderr)
            for error in dataset_errors:
                print(f"  - {error}", file=sys.stderr)
            return 2
        report = run_fixture(dataset, args.case, args.artifacts, args.llm_judge)
        report["dataset_errors"] = dataset_errors
    else:
        if dataset_errors:
            print("Golden dataset невалиден:", file=sys.stderr)
            for error in dataset_errors:
                print(f"  - {error}", file=sys.stderr)
            return 2
        report = run_live(dataset, args.case, args.agent, args.model, args.timeout, args.llm_judge)
        report["dataset_errors"] = dataset_errors

    _attach_token_comparison(report, Path(args.baseline), dataset)

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    _print_report(report)
    print(f"Report: {output_path}")

    if report.get("dataset_errors") or report.get("config_errors"):
        return 2
    if args.mode == "config":
        return 0
    summary = report["summary"]
    if summary["total"] == 0 and summary["skipped"] > 0:
        return 0
    gate = report.get("quality_gate")
    if isinstance(gate, dict):
        return 0 if gate.get("passed") else 1
    return 0 if summary["failed"] == 0 and summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
