import { Plugin } from "@opencode/plugin"
import { execFile } from "node:child_process"
import { promisify } from "node:util"

const execFileAsync = promisify(execFile)

/**
 * Правила версионирования пайплайна в git.
 * Источник истины для агентов при работе с git.
 */
export const GIT_VERSIONING_RULES = {
    scope: {
        versioned_paths: ["AGENTS.md", ".opencode/**", "opencode.json", ".gitignore"],
        never_committed: [".env", "artifacts/**", "*.log", ".idea/**", "*.iml"],
        note: "Версионируется только конфигурация пайплайна. Артефакты запусков (artifacts/<run_id>/) и секреты (.env) в git не попадают."
    },
    branch: {
        pattern: "run/<run_id>",
        example: "run/2026-12-16T14-30-05Z",
        created_on: "первый коммит этапа запуска",
        base: "текущая ветка на момент создания (обычно master)",
        merge_policy: "merge в master выполняет только человек после ревью; агент не мержит и не пушит"
    },
    commit: {
        granularity: "один коммит на этап пайплайна (0-4) после успешного прохождения Quality Gate этапа",
        message_format: "[<run_id>] stage <N>: <краткое описание>",
        message_example: "[2026-12-16T14-30-05Z] stage 0: STRIDE threat model and Confluence requirements publication",
        summary_rules: "одна строка, без переводов строк, до 100 символов",
        identity: "user.name и user.email должны быть заданы локально (git config --local); плагин их не подменяет"
    },
    tag: {
        pattern: "run/<run_id>",
        example: "run/2026-12-16T14-30-05Z",
        type: "annotated",
        message_format: "[<run_id>] pipeline run completed",
        created_on: "финальный коммит этапа 4 (summary.md)",
        requirement: "HEAD должен быть коммитом с сообщением [<run_id>] stage 4: ..."
    },
    idempotency: {
        commit: "повторный вызов git_commit_stage для уже закоммиченного этапа возвращает существующий коммит без создания дубля",
        tag: "повторный вызов git_tag_run при существующем теге возвращает существующий тег без создания дубля"
    },
    partial_failure: {
        rule: "ошибка git (нет identity, конфликт ветки, посторонние staged-файлы) не откатывает уже созданные артефакты этапа; этап фиксируется как PARTIAL и требует участия человека"
    },
    forbidden: [
        "git push без явного разрешения человека",
        "git commit в master напрямую в рамках запуска",
        "коммит .env, artifacts/**, логов и IDE-файлов",
        "amend/force-push/rebase переписывающие историю существующих коммитов запуска",
        "создание тега run/<run_id> до коммита этапа 4"
    ]
} as const

const ALLOWED_PATHSPECS = ["AGENTS.md", ".opencode", "opencode.json", ".gitignore"]
const ALLOWED_PREFIXES = ["AGENTS.md", ".opencode/", "opencode.json", ".gitignore"]
const RUN_ID_REGEX = /^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}Z$/
const MAX_STAGE = 4

async function assertGitPermission(ctx: any, context: any, action: string): Promise<void> {
    await ctx.permission.assert({
        sessionID: context.sessionID,
        agent: context.agent,
        source: { type: "tool", messageID: context.messageID, id: context.id },
        action,
        resources: ["*"],
        save: ["*"]
    })
}

function validateRunId(runId: string): void {
    if (!RUN_ID_REGEX.test(runId)) {
        throw new Error(
            `Некорректный run_id: "${runId}". Ожидается формат YYYY-MM-DDTHH-mm-ssZ (UTC), например 2026-12-16T14-30-05Z.`
        )
    }
    const iso = runId.replace(
        /^(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})-(\d{2})Z$/,
        "$1T$2:$3:$4Z"
    )
    const date = new Date(iso)
    if (Number.isNaN(date.getTime()) || date.toISOString().replace(/\.\d{3}Z$/, "Z") !== iso) {
        throw new Error(`Некорректная дата/время в run_id: "${runId}".`)
    }
}

function validateStage(stage: number): void {
    if (!Number.isInteger(stage) || stage < 0 || stage > MAX_STAGE) {
        throw new Error(`Некорректный номер этапа: ${stage}. Допустимо целое число от 0 до ${MAX_STAGE}.`)
    }
}

function validateSummary(summary: string): string {
    const clean = summary.trim()
    if (clean.length === 0) {
        throw new Error("Описание коммита (summary) не может быть пустым.")
    }
    if (clean.length > 100) {
        throw new Error("Описание коммита (summary) длиннее 100 символов.")
    }
    if (/[\r\n]/.test(clean)) {
        throw new Error("Описание коммита (summary) должно быть одной строкой.")
    }
    return clean
}

function stageMessage(runId: string, stage: number): string {
    return `[${runId}] stage ${stage}:`
}

async function git(args: string[], cwd: string): Promise<{ stdout: string; stderr: string }> {
    try {
        return await execFileAsync("git", args, {
            cwd,
            encoding: "utf-8",
            maxBuffer: 10 * 1024 * 1024
        })
    } catch (err: any) {
        const stderr = String(err.stderr || "").trim()
        const stdout = String(err.stdout || "").trim()
        throw new Error(`git ${args[0]} failed: ${stderr || stdout || err.message}`)
    }
}

async function assertGitRepo(cwd: string): Promise<void> {
    const { stdout } = await git(["rev-parse", "--is-inside-work-tree"], cwd)
    if (stdout.trim() !== "true") {
        throw new Error("Текущая директория не является git-репозиторием.")
    }
}

async function assertIdentity(cwd: string): Promise<void> {
    const name = await git(["config", "--get", "user.name"], cwd).catch(() => ({ stdout: "" }))
    const email = await git(["config", "--get", "user.email"], cwd).catch(() => ({ stdout: "" }))
    if (!name.stdout.trim() || !email.stdout.trim()) {
        throw new Error(
            "Не задана git identity. Выполните человеком: git config --local user.name \"...\" и git config --local user.email \"...\"."
        )
    }
}

async function currentBranch(cwd: string): Promise<string> {
    const { stdout } = await git(["rev-parse", "--abbrev-ref", "HEAD"], cwd)
    return stdout.trim()
}

async function branchExists(branch: string, cwd: string): Promise<boolean> {
    try {
        await git(["rev-parse", "--verify", "--quiet", `refs/heads/${branch}`], cwd)
        return true
    } catch {
        return false
    }
}

async function ensureRunBranch(runId: string, cwd: string): Promise<string> {
    const branch = `run/${runId}`
    const current = await currentBranch(cwd)
    if (current === branch) {
        return branch
    }
    if (await branchExists(branch, cwd)) {
        await git(["checkout", branch], cwd)
    } else {
        await git(["checkout", "-b", branch], cwd)
    }
    return branch
}

function isAllowedPath(filePath: string): boolean {
    return ALLOWED_PREFIXES.some(
        (prefix) => filePath === prefix || filePath.startsWith(prefix)
    )
}

async function assertNoForeignStagedFiles(cwd: string): Promise<void> {
    const { stdout } = await git(["diff", "--cached", "--name-only"], cwd)
    const foreign = stdout
        .split("\n")
        .map((line) => line.trim())
        .filter((line) => line.length > 0 && !isAllowedPath(line))
    if (foreign.length > 0) {
        throw new Error(
            `В индексе есть файлы вне области версионирования пайплайна: ${foreign.join(", ")}. Уберите их из индекса вручную.`
        )
    }
}

async function findExistingStageCommit(runId: string, stage: number, cwd: string): Promise<string | null> {
    const prefix = stageMessage(runId, stage)
    const { stdout } = await git(["log", "--format=%H%x09%s", "-100"], cwd)
    for (const line of stdout.split("\n")) {
        const tab = line.indexOf("\t")
        if (tab === -1) continue
        const hash = line.slice(0, tab).trim()
        const subject = line.slice(tab + 1).trim()
        if (subject.startsWith(prefix)) {
            return hash
        }
    }
    return null
}

export default Plugin.define({
    id: "git",

    async setup(ctx) {
        await ctx.tool.transform((editor) => {
            editor.add({
                name: "git_get_versioning_rules",
                description: "Получить правила версионирования пайплайна в git (источник истины — .opencode/plugins/git.ts)",
                input: {
                    type: "object",
                    properties: {},
                    additionalProperties: false
                },
                options: { codemode: true },
                execute: async (_input, context) => {
                    await assertGitPermission(ctx, context, "git_get_versioning_rules")
                    return { content: JSON.stringify(GIT_VERSIONING_RULES) }
                }
            })

            editor.add({
                name: "git_commit_stage",
                description:
                    "Закоммитить изменения конфигурации пайплайна за этап: создаёт/переключает ветку run/<run_id>, делает один коммит с сообщением [<run_id>] stage <N>: <summary>, идемпотентно",
                input: {
                    type: "object",
                    properties: {
                        runId: {
                            type: "string",
                            minLength: 1,
                            description: "run_id в формате YYYY-MM-DDTHH-mm-ssZ (UTC), например 2026-12-16T14-30-05Z"
                        },
                        stage: {
                            type: "number",
                            description: "Номер этапа пайплайна (целое 0..4)"
                        },
                        summary: {
                            type: "string",
                            minLength: 1,
                            description: "Краткое описание изменений этапа (одна строка, до 100 символов)"
                        }
                    },
                    required: ["runId", "stage", "summary"],
                    additionalProperties: false
                },
                options: { codemode: true },
                execute: async (input, context) => {
                    const { runId, stage, summary } = input as {
                        runId: string
                        stage: number
                        summary: string
                    }
                    await assertGitPermission(ctx, context, "git_commit_stage")
                    validateRunId(runId)
                    validateStage(stage)
                    const cleanSummary = validateSummary(summary)
                    const cwd = process.cwd()

                    await assertGitRepo(cwd)
                    await assertIdentity(cwd)

                    const branch = await ensureRunBranch(runId, cwd)
                    if (branch === "master" || branch === "main") {
                        throw new Error("Запрещено коммитить напрямую в master/main в рамках запуска.")
                    }

                    const existing = await findExistingStageCommit(runId, stage, cwd)
                    if (existing) {
                        return {
                            content: JSON.stringify({
                                success: true,
                                idempotentHit: true,
                                committed: false,
                                branch,
                                commit: existing,
                                message: stageMessage(runId, stage),
                                reason: "Коммит для этого этапа и run_id уже существует"
                            })
                        }
                    }

                    await assertNoForeignStagedFiles(cwd)
                    await git(["add", "-A", "--", ...ALLOWED_PATHSPECS], cwd)
                    await assertNoForeignStagedFiles(cwd)

                    let hasStagedChanges = false
                    try {
                        await git(["diff", "--cached", "--quiet"], cwd)
                    } catch {
                        hasStagedChanges = true
                    }
                    if (!hasStagedChanges) {
                        throw new Error("Нет изменений конфигурации пайплайна для коммита этапа.")
                    }

                    const message = `${stageMessage(runId, stage)} ${cleanSummary}`
                    await git(["commit", "-m", message], cwd)
                    const { stdout } = await git(["rev-parse", "HEAD"], cwd)
                    const { stdout: filesOut } = await git(["show", "--pretty=", "--name-only", "HEAD"], cwd)
                    const files = filesOut
                        .split("\n")
                        .map((line) => line.trim())
                        .filter((line) => line.length > 0)

                    return {
                        content: JSON.stringify({
                            success: true,
                            idempotentHit: false,
                            committed: true,
                            branch,
                            commit: stdout.trim(),
                            message,
                            files
                        })
                    }
                }
            })

            editor.add({
                name: "git_tag_run",
                description:
                    "Создать аннотированный тег run/<run_id> на финальном коммите этапа 4; запрещено до коммита этапа 4, идемпотентно",
                input: {
                    type: "object",
                    properties: {
                        runId: {
                            type: "string",
                            minLength: 1,
                            description: "run_id в формате YYYY-MM-DDTHH-mm-ssZ (UTC)"
                        }
                    },
                    required: ["runId"],
                    additionalProperties: false
                },
                options: { codemode: true },
                execute: async (input, context) => {
                    const { runId } = input as { runId: string }
                    await assertGitPermission(ctx, context, "git_tag_run")
                    validateRunId(runId)
                    const cwd = process.cwd()
                    const branch = `run/${runId}`
                    const tag = `run/${runId}`

                    await assertGitRepo(cwd)

                    const current = await currentBranch(cwd)
                    if (current !== branch) {
                        throw new Error(
                            `Тег запуска создаётся только из ветки ${branch}, текущая ветка: ${current}.`
                        )
                    }

                    const { stdout: subjectOut } = await git(["log", "-1", "--format=%s"], cwd)
                    const subject = subjectOut.trim()
                    if (!subject.startsWith(stageMessage(runId, MAX_STAGE))) {
                        throw new Error(
                            `Тег ${tag} создаётся только на коммите этапа ${MAX_STAGE}. Текущий HEAD: "${subject}".`
                        )
                    }

                    try {
                        const { stdout: existingTarget } = await git(["rev-list", "-n", "1", tag], cwd)
                        return {
                            content: JSON.stringify({
                                success: true,
                                idempotentHit: true,
                                created: false,
                                tag,
                                target: existingTarget.trim()
                            })
                        }
                    } catch {
                        // тег ещё не существует
                    }

                    const message = `[${runId}] pipeline run completed`
                    await git(["tag", "-a", tag, "-m", message], cwd)
                    const { stdout: targetOut } = await git(["rev-parse", "HEAD"], cwd)

                    return {
                        content: JSON.stringify({
                            success: true,
                            idempotentHit: false,
                            created: true,
                            tag,
                            message,
                            target: targetOut.trim()
                        })
                    }
                }
            })
        })
    }
})
