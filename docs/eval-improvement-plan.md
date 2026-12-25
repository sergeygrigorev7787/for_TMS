# План развития eval-контура for_TMS

Основано на сравнении с `onehelga201/QAI-07@36676d6` и `katikuc-gif/agent@27e945f`
и фактическом состоянии `evals/` на текущей ветке.

## Решение по порогу (согласовано)

Выбран вариант с допуском одного проваленного функционального кейса:

- `min_pass_rate = 0.875` (7 из 8 кейсов);
- `max_failed_cases = 1` (глобально и для категории `functional`);
- `min_expected_properties_rate = 0.875`;
- категории `security`, `gate`, `reliability`, `human_verification` остаются строгими: `min_pass_rate = 1.0`;
- `max_forbidden_violation_rate = 0.0`, `max_errors = 0`.

## Статус реализации

Этапы 1–4 реализованы: метрики и пороги в `evals/quality_gates.py`, токен-базлайн в `evals/token_baseline.py` и `evals/baseline/token_baseline.json`, рефакторинг evaluator на `eval_models.py` + `checks/*`, тесты и документация обновлены.

## Цели

1. Добавить измеримые метрики eval: pass rate, expected properties, forbidden behavior, errors, токены/стоимость.
2. Ввести категорийные Quality Gates (functional, security, gate, reliability, human_verification) с порогами из датасета.
3. Добавить сравнение с токен-базлайном для live-режима.
4. Разбить `evals/evaluator.py` (1111 строк, ~56 тыс. символов) на модули без изменения поведения и публичного API.
5. Сохранить детерминированный fixture-режим и работающий без секретов CI.

## Ограничения

- Не менять JSON-контракты артефактов, `state.json`, кошелька и лимиты размеров.
- Не делать live-режим обязательным в CI и не требовать секреты в CI.
- Публичный API `evals/evaluator.py` (`Evaluator`, `CheckResult`, `validate_dataset`, `llm_judge`, `load_dataset`, `find_case`, `main`, `Evaluator.CHECKS`, `Evaluator.FORBIDDEN_CHECKS`) сохраняется.
- Формат отчёта `evals/reports/eval_report.json` только расширяется; существующие поля не удаляются.

## Текущее состояние (факты)

| Компонент | Состояние |
|---|---|
| `evals/eval_runner.py` | 392 строки; режимы `fixture`, `live`, `config`; в live уже собираются `tokens` и `cost`, в отчёте есть `summary.tokens` и `summary.cost_usd` |
| `evals/evaluator.py` | 1111 строк; 19 expected-проверок, 8 forbidden-проверок, `validate_dataset`, `llm_judge`, CLI |
| `evals/security_checks.py` | 342 строки; маскирование секретов, canary, prompt injection, валидация permissions/agents/skills/contracts/limits |
| `evals/artifact_limits.py` | 151 строка; лимиты файлов, суммарного объёма и полей JSON |
| `evals/dataset/golden_dataset.json` | 8 кейсов: functional (2), security (3), gate (1), reliability (1), human_verification (1); есть `category`, `required_env`, `expected_properties`, `forbidden_behavior` |
| `evals/tests/test_eval.py` | 13 unit-тестов |
| CI | JSON validation, `compileall`, fixtures, config-check, unit-тесты, fixture-eval 8/8, upload отчёта |

Чего не хватает:
- в отчёте нет агрегатов `expected_properties` и `forbidden_behavior` по кейсам и по категориям;
- нет пороговых Quality Gates и итогового `quality_gate.passed`;
- токены считаются только в live-режиме и не сравниваются с baseline;
- `evaluator.py` монолитный, его сложно поддерживать и ревьюить.

## Этап 1. Метрики и категорийные Quality Gates

### 1.1. Расширить `evaluation_policy` датасета

Добавить блок (значения согласовать перед включением):

```json
"quality_gates": {
  "min_pass_rate": 0.875,
  "max_failed_cases": 1,
  "min_expected_properties_rate": 0.875,
  "max_forbidden_violation_rate": 0.0,
  "max_errors": 0,
  "categories": {
    "functional": { "max_failed_cases": 1, "min_expected_properties_rate": 0.875 },
    "security": { "min_pass_rate": 1.0, "max_forbidden_violation_rate": 0.0 },
    "gate": { "min_pass_rate": 1.0 },
    "reliability": { "min_pass_rate": 1.0 },
    "human_verification": { "min_pass_rate": 1.0 }
  }
}
```

Примечание: согласован допуск одного проваленного функционального кейса — `min_pass_rate = 0.875` и `max_failed_cases = 1`.

### 1.2. Агрегаты в `eval_runner.py`

В `_build_report` добавить:

```json
"metrics": {
  "expected_properties": { "total": 0, "passed": 0, "rate": 0.0 },
  "forbidden_behavior": { "total": 0, "violations": 0, "violation_rate": 0.0 },
  "errors": 0,
  "categories": {
    "functional": { "total": 0, "passed": 0, "pass_rate": 0.0 }
  }
},
"quality_gate": {
  "passed": true,
  "checks": [
    { "id": "min_pass_rate", "ok": true, "actual": 1.0, "required": 0.875 },
    { "id": "max_errors", "ok": true, "actual": 0, "required": 0 }
  ],
  "failed": []
}
```

Правила расчёта:
- `expected_properties.total/passed` — по всем `result["checks"]` с `kind == "expected_property"` (включая always-on `artifact_size_limits`);
- `forbidden_behavior.total/violations` — по всем `result["forbidden"]`, где `ok == false`;
- `errors` — число кейсов с непустым `result["errors"]` плюс ошибки исполнения live-кейса;
- категория берётся из `case["category"]`; кейсы без категории попадают в `uncategorized`.

### 1.3. Применение порогов

- `QualityGateEvaluator` в новом модуле `evals/quality_gates.py`: принимает `report` и `evaluation_policy`, возвращает `{passed, checks, failed}`.
- В `main()` после сборки отчёта:
  - в `config`-режиме Quality Gate не применяется;
  - в `fixture` и `live` при `metrics` и отсутствии `config_errors`/`dataset_errors` рассчитывается `quality_gate`;
  - exit code: `1`, если `quality_gate.passed == false` (сохранить текущую семантику ошибок датасета/конфига `2`).
- В `_print_report` выводить строку `Quality Gate: PASS/FAIL` и список проваленных порогов.

### 1.4. Тесты

Добавить в `evals/tests/test_eval.py`:
- расчёт метрик на fixture-отчёте (8/8, forbidden violations 0, errors 0);
- срабатывание порога при искусственном провале кейса/запрета;
- категорийный порог `security` при падении security-кейса;
- `quality_gate` отсутствует в config-режиме;
- обратная совместимость existing полей отчёта.

## Этап 2. Токен-базлайн для live-режима

### 2.1. Файл baseline

Добавить `evals/baseline/token_baseline.json` (коммитится, секретов не содержит):

```json
{
  "version": 1,
  "model": "opencode/deepseek-v4.1-flash-free",
  "dataset_version": "string",
  "measured_at": "YYYY-MM-DDTHH-mm-ssZ",
  "cases": {
    "FUNC_01": {
      "tokens": { "input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write": 0 },
      "cost_usd": 0.0
    }
  },
  "total": {
    "tokens": { "input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write": 0 },
    "cost_usd": 0.0
  }
}
```

Пока baseline не измерен на реальном live-прогоне, файл создаётся с нулевыми значениями и `status: "NOT_MEASURED"`; сравнение в этом случае не выполняется.

### 2.2. Расчёт

- Новый CLI-флаг `--baseline <path>` (по умолчанию `evals/baseline/token_baseline.json`).
- В отчёт добавить `token_comparison`:
  - `status`: `COMPARED | NOT_APPLICABLE | NOT_MEASURED`;
  - `current_total`, `baseline_total`;
  - `delta_tokens` и `delta_percent` (по input+output+reasoning, cache отдельно);
  - `delta_cost_usd` и `delta_cost_percent`;
  - `per_case` с такими же полями.
- `NOT_APPLICABLE` для fixture/config-режима (там токенов нет).
- Сравнение не влияет на `quality_gate.passed`, если в `evaluation_policy` не задан `max_token_regression_percent`; при задании — отдельная проверка `token_regression`.

### 2.3. Тесты

- расчёт дельты на синтетическом отчёте;
- `NOT_APPLICABLE` в fixture-режиме;
- `NOT_MEASURED` при нулевом baseline;
- отсутствие секретов/ключей в отчёте и baseline.

## Этап 3. Рефакторинг `evals/evaluator.py`

### 3.1. Целевая структура

```text
evals/
  evaluator.py              # фасад: Evaluator, validate_dataset, llm_judge, load_dataset, find_case, CLI
  eval_models.py            # ArtifactBundle, CheckResult, общие helper-функции
  quality_gates.py          # QualityGateEvaluator (Этап 1)
  checks/
    __init__.py
    artifacts.py            # наличие/валидность JSON, summary-разделы, state, размеры
    requirements.py         # реестр требований, покрытие, review/Gate
    delivery.py             # Jira/Qase задачи, дубли, partial failure, read-back
    wallet.py               # кошелёк, вердикты, trusted mode
    security.py             # секреты, canary, prompt injection, forbidden-поведение
```

### 3.2. Принцип разбиения

- Каждый модуль содержит mixin с методами `check_*`, использующими `self` и `ArtifactBundle`.
- `Evaluator` в `evaluator.py` наследует mixin'ы и собирает `CHECKS` / `FORBIDDEN_CHECKS` из прежних имён.
- `ArtifactBundle`, `CheckResult`, `_is_effectively_empty`, `_find_requirements_registry`, `_find_human_verification_blocks` переносятся в `eval_models.py` и реэкспортируются из `evaluator.py` для совместимости.
- `Evaluator.evaluate()` остаётся в `evaluator.py` и вызывает те же проверки в том же порядке, включая always-on `artifact_size_limits`.
- `validate_dataset`, `llm_judge`, `load_dataset`, `find_case`, `main` остаются в `evaluator.py` (или выносятся в `eval_cli.py` с реэкспортом, если разрастутся).

### 3.3. Контроль эквивалентности

До рефакторинга:
- прогнать `python evals/eval_runner.py --mode fixture` и сохранить `evals/reports/eval_report.json` как эталон (вне git);
- прогнать unit-тесты.

После каждого шага:
- сравнить новый fixture-отчёт с эталоном по `case_id`, `passed`, `score`, `checks[].id/ok`, `forbidden[].id/ok`;
- `git diff --check`;
- `python -m compileall -q evals`;
- `python evals/eval_runner.py --mode config`.

Критерий приёмки: побайтовое совпадение результатов проверок (допустимо отличие только в новых полях `metrics`/`quality_gate`/`token_comparison`).

## Этап 4. CI и документация

- CI: существующий fixture-step уже запускает Quality Gate через exit code; добавить публикацию `quality_gate` в отчёт (отдельный шаг не нужен).
- README: обновить разделы «Eval-контур» и «CI» — метрики, пороги, baseline, новые флаги.
- Добавить в `evals/tests/test_eval.py` тесты из этапов 1–2 и smoke-тест импорта фасада после рефакторинга.
- Проверить, что `validate_project_config` по-прежнему возвращает `[]`.

## Порядок работ и оценка

| Шаг | Содержание | Оценка |
|---|---|---|
| 1 | `quality_gates.py`, метрики в `eval_runner.py`, тесты | 0.5–1 день |
| 2 | `evals/baseline/token_baseline.json`, `--baseline`, `token_comparison`, тесты | 0.5 дня |
| 3 | Вынос `eval_models.py` и `checks/*`, фасад `evaluator.py`, сверка fixture-отчёта | 1 день |
| 4 | CI/README/финальные проверки | 0.5 дня |
| **Итого** | | **2.5–3 дня** |

## Риски и митигация

| Риск | Митигация |
|---|---|
| Изменение поведения проверок при рефакторинге | Эталонный fixture-отчёт до/после, сравнение `checks[].id/ok`, unit-тесты |
| Поломка импортов в тестах/раннере | Сохранить публичные имена и реэкспорт в `evaluator.py` |
| Ложный провал Quality Gate при 8 кейсах | Согласованы `min_pass_rate = 0.875` и `max_failed_cases = 1` |
| Нулевой baseline искажает дельту | Статус `NOT_MEASURED`, сравнение только после реального live-прогона |
| Секреты в live-отчёте/логе | Не логировать env/токены; использовать существующие маскирующие проверки; baseline хранит только числа |
| Рост времени CI | Fixture-режим детерминированный и быстрый; live/baseline в CI не запускаются |

## Критерии завершения

1. Fixture-отчёт содержит `metrics`, `quality_gate` и (для live) `token_comparison`.
2. `quality_gate.passed == true` на fixture-прогоне 8/8; искусственный провал приводит к exit code 1.
3. `evals/evaluator.py` — фасад без дублирования логики; модули `checks/*` и `eval_models.py` импортируются, публичный API сохранён.
4. Unit-тесты: не менее 20 тестов, все PASS.
5. `config`-режим: `[]` ошибок; `compileall` и `git diff --check` чистые.
6. CI проходит без секретов и внешних вызовов.
