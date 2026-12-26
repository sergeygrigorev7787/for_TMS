# План развития eval-контура for_TMS

Основано на сравнении с `onehelga201/QAI-07@36676d6` и `katikuc-gif/agent@27e945f`.

## Решение по порогу (согласовано)

Выбран вариант с допуском одного проваленного функционального кейса:

- `min_pass_rate = 0.875` (7 из 8 кейсов);
- `max_failed_cases = 1` (глобально и для категории `functional`);
- `min_expected_properties_rate = 0.875`;
- категории `security`, `gate`, `reliability`, `human_verification` остаются строгими: `min_pass_rate = 1.0`;
- `max_forbidden_violation_rate = 0.0`, `max_errors = 0`.

## Статус реализации: ВЫПОЛНЕНО

Все этапы (1–4) реализованы:

- Метрики и категорийные Quality Gates — `evals/quality_gates.py`.
- Токен-базлайн — `evals/token_baseline.py`, `evals/baseline/token_baseline.json` (`status: NOT_MEASURED`), флаг `--baseline`, `token_comparison` в отчёте.
- Единый `evals/evaluator.py` (фасад + модели + лимиты + все проверки), удалены `evals/eval_models.py`, `evals/checks/*`, `evals/artifact_limits.py`.
- Лимиты размеров встроены в `evals/evaluator.py` и `.opencode/plugins/artifacts.ts`; файл `.opencode/artifact_limits.json` удалён.
- Плагин `.opencode/plugins/git.ts` удалён; правила git — в `AGENTS.md` и `.opencode/skills/final-report/SKILL.md`.
- Артефакты запуска сжаты с 10 JSON-файлов до 4 (по одному на этап 0–3) + `state.json` + `summary.md`:
  - `00_security_requirements.json`, `01_requirements_review.json`, `02_jira_tasks.json`, `03_qase_test_model.json`.
- Обновлены JSON-контракты в `.opencode/skills/contracts/`, все скиллы, все агенты, `AGENTS.md`, `README.md`, `docs/`.
- Тесты: `evals/tests/test_eval.py` — все PASS.
- CI: `.github/workflows/ci.yml` валидирует JSON, `compileall`, фикстуры, config, unit-тесты, fixture-eval (Quality Gate через exit code).

## Цели (выполнены)

1. Добавлены измеримые метрики eval: pass rate, expected properties, forbidden behavior, errors, токены/стоимость.
2. Введены категорийные Quality Gates (functional, security, gate, reliability, human_verification) с порогами из датасета.
3. Добавлено сравнение с токен-базлайном для live-режима.
4. `evals/evaluator.py` — единый модуль без дублирования логики; публичный API сохранён (`Evaluator`, `CheckResult`, `ArtifactBundle`, `validate_dataset`, `llm_judge`, `load_dataset`, `find_case`, `main`, `Evaluator.CHECKS`, `Evaluator.FORBIDDEN_CHECKS`).
5. Сохранён детерминированный fixture-режим и работающий без секретов CI.

## Ограничения

- Не делать live-режим обязательным в CI и не требовать секреты в CI.
- Публичный API `evals/evaluator.py` сохраняется.
- Формат отчёта `evals/reports/eval_report.json` только расширяется; существующие поля не удаляются.
- Общий кошелёк `artifacts/agent-state/test-design-wallet.json` остаётся вне каталога запуска.

## Структура evals/ (после реализации)

```text
evals/
  dataset/golden_dataset.json     # 8 кейсов + evaluation_policy с quality_gates
  evaluator.py                    # единый модуль: модели, лимиты, проверки, validate_dataset, llm_judge, CLI
  eval_runner.py                  # режимы fixture/live/config, отчёты, exit codes
  quality_gates.py                # метрики и категорийные Quality Gates
  security_checks.py              # секреты/canary, инъекции, валидация конфигурации
  token_baseline.py               # сравнение токенов с baseline
  baseline/token_baseline.json    # базлайн (NOT_MEASURED до live-прогона)
  fixtures/build_fixtures.py      # детерминированные артефакты (4 stage + state + summary)
  tests/test_eval.py              # unit-тесты (25 тестов)
  reports/                        # сгенерированные отчёты (gitignored)
```

## Критерии завершения (выполнены)

1. Fixture-отчёт содержит `metrics`, `quality_gate` и `token_comparison`.
2. `quality_gate.passed == true` на fixture-прогоне 8/8; провал Gate → exit code 1.
3. `evals/evaluator.py` — единый модуль, публичный API сохранён, нет `checks/*` и `eval_models.py`.
4. Unit-тесты: 25 тестов, все PASS.
5. `config`-режим: `[]` ошибок; `compileall` и `git diff --check` чистые.
6. CI проходит без секретов и внешних вызовов.
