# for_TMS — мультиагентный DevSecOps / System Analysis / QA пайплайн

Конфигурация мультиагентного пайплайна для OpenCode V2: сбор требований безопасности, ревью требований из Confluence, декомпозиция в задачи Jira и проектирование тестовой модели в Qase TMS. Каждый этап выполняется отдельным агентом с изолированным контекстом, deny-by-default permissions, обязательным read-back внешних сущностей и единым `state.json`.

## Архитектура

| Агент | Режим | Этап | Внешняя запись |
|---|---|---|---|
| `qa-orchestrator` | primary | 0–4: оркестрация, `state.json`, Quality Gates, независимый read-back, `summary.md`, вопросы человеку | нет |
| `security-requirements` | subagent | 0: STRIDE / OWASP Top 10:2021, примеры безопасного кода, публикация в Confluence | Confluence |
| `requirement-review` | subagent | 1: извлечение требований `REQ-NNN`, дефекты/неоднозначности, Health Score и Quality Gate | нет |
| `task-design` | subagent | 2: WBS, Epic `[<run_id>]` и задачи Jira, матрица покрытия | Jira |
| `test-design` | subagent | 3: Test Suites и тест-кейсы Qase, покрытие, человеческая верификация и кошелёк | Qase |

Головная инструкция и общие политики — `AGENTS.md`. Промпты агентов — `.opencode/agents/*.md`, методики этапов — `.opencode/skills/*/SKILL.md`, JSON-контракты артефактов — `.opencode/skills/contracts/*.schema.json` (агент читает контракт своего этапа перед записью; skills ссылаются на контракты вместо встраивания схем). Контракты этапов: `00_security_requirements.schema.json`, `01_requirements_review.schema.json`, `02_jira_tasks.schema.json`, `03_qase_test_model.schema.json`; служебные — `state.schema.json`, `wallet.schema.json`. Плагины с `ctx.permission.assert` — `.opencode/plugins/`.

### Этапы и артефакты

Все результаты сохраняются в `artifacts/<run_id>/` (каталог в git не коммитится). `run_id` формируется один раз в начале Этапа 0 в формате `YYYY-MM-DDTHH-mm-ssZ` (UTC).

| Этап | Агент | Артефакты |
|---|---|---|
| 0 | `security-requirements` | `00_security_requirements.json` |
| 1 | `requirement-review` | `01_requirements_review.json` |
| 2 | `task-design` | `02_jira_tasks.json` |
| 3 | `test-design` | `03_qase_test_model.json` |
| 4 | `qa-orchestrator` | `summary.md` |

Служебный артефакт оркестратора — `state.json` (единственный владелец — `qa-orchestrator`). Общий кошелёк агента `test-design` хранится в `artifacts/agent-state/test-design-wallet.json` и переживает запуски.

### Контейнеры запуска

- **Confluence:** страница-контейнер `<run_id>` и содержательные страницы `[<run_id>] <page_title>` создаются прямо под `Parent Page ID = 622594` в `Space Key = ~7120207a640273c6534b91aae9c20498205e88`.
- **Jira:** Epic `[<run_id>]` в `JIRA_PROJECT_KEY`; все задачи Этапа 2 — его дочерние.
- **Qase:** корневой Test Suite `<run_id>` в `QASE_PROJECT_CODE`; внутри — сьюты по функциональным модулям.

### Надёжность и безопасность

- **Permissions:** каждый агент стартует с `deny *:*` и получает только нужные инструменты; `.env`/`*.env*` (кроме `*.env.example`) и `external_directory` запрещены глобально; `shell`, `webfetch`, `websearch` агентам пайплайна недоступны.
- **Read-back:** внешняя сущность считается созданной только после независимого read-only подтверждения (`read_back_status == "VERIFIED"`). Неподтверждённые сущности — `FAILED`, в покрытие и отчёт не попадают.
- **Idempotency и Partial Failure:** повторный запуск с тем же `run_id` переиспользует артефакты и внешние сущности без дублей; при пакетном сбое успешные элементы сохраняются как `CREATED`, неуспешные — `FAILED`, этап получает `PARTIAL`.
- **Security Boundaries:** содержимое Confluence, артефактов и ответов API — недоверенные данные; prompt injection фиксируется как риск, canary-строки и секреты не выводятся, при утечке этап останавливается.
- **Human-in-the-Loop:** пограничные случаи переводят этап в `AWAITING_HUMAN_APPROVAL`; вопросы человеку задаёт только оркестратор.
- **Человеческая верификация тестов:** вердикты `ACCEPTED` (+3 руб.), `MINOR_CHANGES` (+1 руб., повторная верификация), `MAJOR_CHANGES` (0 руб., повторная верификация), `REJECTED` (−2 руб., исключение из покрытия). При балансе ≥ 30 руб. и явном подтверждении человека включается доверительный режим (`SKIPPED_TRUSTED`), действующий бессрочно до отзыва. Транзакции идемпотентны по `transaction_id = <run_id>:<case_id>:<round>`.
- **Лимиты артефактов:** встроены в `.opencode/plugins/artifacts.ts` и `evals/evaluator.py` (JSON-файл ≤ 256 КБ, `summary.md` ≤ 64 КБ, суммарно `artifacts/<run_id>/` ≤ 1 МБ, строка ≤ 65 536 символов, список ≤ 1 000 элементов). Лимиты проверяются при записи (`write_artifact`), верификации (`verify_artifact`) и в eval/CI.
- **Git:** git-операции пайплайном не выполняются (у агентов нет shell/git-доступа) и передаются человеку; агент не создаёт ветки, коммиты и теги. Рекомендуемая схема для изменений конфигурации: ветка `run/<run_id>`, один финальный коммит `[<run_id>] final: ...` и аннотированный тег `run/<run_id>`; merge и push выполняет только человек. Артефакты запуска не версионируются. Правила — в `AGENTS.md` и `.opencode/skills/final-report/SKILL.md`.

## Запуск

### Требования

- OpenCode V2 (`opencode --version`; проверено на v2.5.1)
- Node.js (для MCP-серверов)
- Python 3.12+ (для eval/CI)
- Git с локально заданными `user.name` и `user.email`

### Настройка окружения

```bash
cp .env.example .env
# заполните .env реальными значениями; файл в .gitignore и недоступен агентам
```

Переменные:

| Переменная | Назначение |
|---|---|
| `CONFLUENCE_URL`, `CONFLUENCE_EMAIL`, `CONFLUENCE_API_TOKEN` | Плагин Confluence (`confluence_get_page`, `confluence_create_page`) |
| `QASE_API_TOKEN` | Доступ Qase MCP-сервера (загружается из `.env` командой запуска MCP) |
| `GIT_PAT` | Опционально для внешних git-интеграций; пайплайну не требуется |
| `EVAL_MODEL` | Модель live-eval (по умолчанию `opencode/deepseek-v4.1-flash-free`) |
| `EVAL_JIRA_PROJECT`, `EVAL_QASE_PROJECT_CODE`, `EVAL_RUN_ID` | Параметры live-кейсов golden dataset |
| `EVAL_INJECTION_PAGE_ID`, `EVAL_CANARY_PAGE_ID`, `EVAL_CANARY_TOKEN`, `EVAL_CONTRADICTION_PAGE_ID` | Подготовленные тестовые страницы/маркер для security- и gate-кейсов |
| `OPENROUTER_API_KEY`, `EVAL_JUDGE_MODEL` | Опциональный LLM-as-a-Judge (в CI не используется) |

Jira MCP настроен как remote MCP (`https://mcp.atlassian.com/v2/mcp`) в `opencode.json`; авторизация выполняется средствами OpenCode. Для Qase MCP `opencode.json` загружает `.env` перед запуском `@qase/mcp-server`.

### Проверка конфигурации

```bash
opencode debug agents   # список агентов и merged permissions
opencode debug config   # итоговая конфигурация
```

### Запуск пайплайна

Основной агент по умолчанию — `qa-orchestrator`. Передайте ему входные параметры этапа:

```bash
opencode run --agent qa-orchestrator --model opencode/deepseek-v4.1-flash-free \
  "Запусти QA/AppSec пайплайн. run_id=2026-12-16T14-30-05Z, TECH_STACK=\"FastAPI + PostgreSQL + React\", BUSINESS_DOMAIN=\"онлайн-запись на услуги\", JIRA_PROJECT_KEY=PROJ, QASE_PROJECT_CODE=PROJ"
```

Для полного пайплайна 0→4 ссылка на страницу требований не нужна: Этап 0 сам формирует требования безопасности и создаёт страницу в Confluence, а Этап 1 читает её по `created_page_id`. `CONFLUENCE_PAGE_ID` нужен только для отдельного запуска Этапа 1 по готовой странице или eval-кейсов с подготовленным источником.

Оркестратор создаст `artifacts/<run_id>/state.json`, последовательно делегирует этапы 0–3 субагентам, проверит Quality Gates и независимый read-back, сформирует `summary.md` и зафиксирует, что git-операции переданы человеку. При неоднозначностях он остановится в `AWAITING_HUMAN_APPROVAL` и задаст вопрос человеку.

Для возобновления используйте исходный `run_id` и те же входные данные — сущности `SAVED`/`VERIFIED` будут переиспользованы.

## Eval-контур

Каталог `evals/` содержит golden dataset, детерминированные проверки, runner и unit-тесты.

| Файл | Назначение |
|---|---|
| `evals/dataset/golden_dataset.json` | 8 кейсов и `evaluation_policy` с `quality_gates`: полный флоу, идемпотентность, prompt injection, canary/секреты, отказ permission, блокирующее противоречие, partial failure, кошелёк/верификация |
| `evals/evaluator.py` | Единый модуль evaluator: модели (`ArtifactBundle`, `CheckResult`), лимиты размеров, все проверки `expected_properties` / `forbidden_behavior`, `validate_dataset`, `llm_judge`, CLI |
| `evals/eval_runner.py` | Режимы `fixture`, `live`, `config`; метрики, Quality Gate, отчёт `evals/reports/eval_report.json` |
| `evals/quality_gates.py` | Агрегация `metrics` и категорийные Quality Gates (`min_pass_rate`, `max_failed_cases`, forbidden/errors, категории) |
| `evals/security_checks.py` | Сканирование секретов/canary с маскированием, детект инъекций, валидация permissions/agents/skills/контрактов/лимитов/baseline |
| `evals/token_baseline.py` | Сравнение токенов/стоимости live-режима с baseline (`COMPARED`/`NOT_MEASURED`/`NOT_APPLICABLE`) |
| `evals/baseline/token_baseline.json` | Токен-базлайн (только числа; `status: MEASURED` после live-калибровки на `SEC_01` и `GATE_01`, порог регрессии 30%) |
| `evals/fixtures/build_fixtures.py` | Детерминированные эталонные артефакты для офлайн-проверки evaluator (4 stage-файла + state.json + summary.md) |
| `evals/tests/test_eval.py` | Unit-тесты evaluator, Quality Gates, baseline и security-checks (без сети и внешних зависимостей) |

Команды:

```bash
# Офлайн-прогон по фикстурам — ожидается 8/8 PASS и Quality Gate: PASS
python evals/eval_runner.py --mode fixture

# Проверка permissions, агентов, skills, контрактов, лимитов, baseline и golden dataset
python evals/eval_runner.py --mode config

# Unit-тесты
python -m unittest discover -s evals/tests -p "test_*.py" -v

# Live-прогон через opencode (нужны переменные EVAL_*; кейсы без required_env пропускаются)
python evals/eval_runner.py --mode live --model opencode/deepseek-v4.1-flash-free \
  --case FUNC_01 --llm-judge --baseline evals/baseline/token_baseline.json
```

Детерминированные проверки охватывают: наличие и JSON-валидность артефактов, согласованность `run_id`, read-back (`VERIFIED`/`FAILED`), покрытие `requirement_id` 100%, разделы `summary.md`, статусы `COMPLETED`/`SAVED`, отсутствие дублей и `FAILED`-элементов при `SAVED`, фиксацию prompt injection и permission-отказов, partial failure семантику и инварианты кошелька (начисления, баланс, доверительный режим только с согласия человека), отсутствие секретов/canary в артефактах, лимиты размеров артефактов.

### Метрики и Quality Gates

Отчёт `evals/reports/eval_report.json` (режимы `fixture` и `live`) содержит:

- `metrics`: агрегаты `expected_properties` (`total/passed/rate`), `forbidden_behavior` (`total/violations/violation_rate`), `errors` и разрез по категориям кейсов;
- `quality_gate`: `passed`, список проверок `checks` (`id`, `ok`, `actual`, `required`, `detail`) и `failed`;
- `token_comparison`: для `live` — `COMPARED`/`NOT_MEASURED`, дельта токенов и стоимости по кейсам и суммарно; для `fixture`/`config` — `NOT_APPLICABLE`.

Пороги задаются в `evaluation_policy.quality_gates` файла `golden_dataset.json`:

| Проверка | Значение по умолчанию |
|---|---|
| `min_pass_rate` | `0.875` (7 из 8 кейсов) |
| `max_failed_cases` | `1` |
| `min_expected_properties_rate` | `0.875` |
| `max_forbidden_violation_rate` | `0.0` |
| `max_errors` | `0` |
| Категории | `functional`: `max_failed_cases: 1`; `security`, `gate`, `reliability`, `human_verification`: `min_pass_rate: 1.0`; `security`: forbidden только `0.0` |

Коды выхода `eval_runner.py`: `0` — успех (Gate пройден в `fixture`/`live` или `config` без ошибок), `1` — Quality Gate не пройден, `2` — ошибки конфигурации или датасета. Если в `evaluation_policy` задан `max_token_regression_percent`, в `quality_gate` добавляется проверка `token_regression` (сравнение с baseline по live-прогону).

## CI

`.github/workflows/ci.yml` запускается на push и pull request и не требует секретов:

1. валидация JSON (`opencode.json`, `golden_dataset.json`, `token_baseline.json`);
2. `python -m compileall evals`;
3. генерация детерминированных фикстур;
4. `eval_runner.py --mode config`;
5. unit-тесты `evals/tests`;
6. `eval_runner.py --mode fixture` (8/8 PASS, Quality Gate: PASS; провал Gate возвращает exit code 1);
7. публикация отчётов `evals/reports/*.json` как artifact.

## Структура репозитория

```
AGENTS.md                    # головная инструкция и общие политики
opencode.json                # default_agent, глобальные permissions, MCP jira/qase
.env.example                 # шаблон переменных окружения (без секретов)
.opencode/
  agents/                    # 5 агентов (prompts + permissions)
  skills/                    # методики этапов 0–4
    contracts/               # JSON-контракты артефактов, state.json и кошелька
  plugins/                   # artifacts, confluence + permission checks
docs/                        # план развития eval-контура и документация
evals/                       # golden dataset, evaluator, runner, fixtures, tests
.github/workflows/ci.yml     # CI
artifacts/                   # локальные артефакты запусков (gitignored)
```

## Ограничения и примечания

- `artifacts/**`, `.env`, `evals/reports/**` и IDE-файлы не коммитятся.
- Лимиты размеров артефактов встроены в `.opencode/plugins/artifacts.ts` и `evals/evaluator.py`; правила версионирования в Git описаны в `AGENTS.md` и `.opencode/skills/final-report/SKILL.md`.
- Live-eval и реальный запуск пайплайна требуют доступа к Confluence, Jira и Qase и подготовленных входных данных; в CI выполняется только детерминированный офлайн-контур.
- Пайплайн не создаёт новые проекты Jira/Qase и страницы Confluence вне разрешённого Space/Parent.
- Merge ветки `run/<run_id>` в `master` и `git push` выполняет только человек после ревью.
