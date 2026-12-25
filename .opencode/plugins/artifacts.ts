import { Plugin } from "@opencode/plugin"
import * as fs from "node:fs/promises"
import * as path from "node:path"

async function assertArtifactPermission(
    ctx: any,
    context: any,
    action: "read" | "edit",
    runId: string,
    fileName: string
): Promise<void> {
    const artifactPath = `artifacts/${runId}/${fileName}`
    await ctx.permission.assert({
        sessionID: context.sessionID,
        agent: context.agent,
        source: { type: "tool", messageID: context.messageID, id: context.id },
        action,
        resources: [artifactPath],
        save: ["artifacts/**"]
    })
}

const LIMITS_FILE = path.resolve(process.cwd(), ".opencode", "artifact_limits.json")
const DEFAULT_LIMITS = {
    max_file_bytes: 262144,
    max_summary_bytes: 65536,
    max_total_bytes: 1048576,
    max_string_chars: 65536,
    max_list_items: 1000
}
type ArtifactLimits = typeof DEFAULT_LIMITS

async function loadArtifactLimits(): Promise<ArtifactLimits> {
    try {
        const raw = JSON.parse(await fs.readFile(LIMITS_FILE, "utf-8"))
        const limits: ArtifactLimits = { ...DEFAULT_LIMITS }
        for (const key of Object.keys(DEFAULT_LIMITS) as (keyof ArtifactLimits)[]) {
            const value = raw?.[key]
            if (typeof value === "number" && Number.isInteger(value) && value > 0) {
                limits[key] = value
            }
        }
        return limits
    } catch {
        return { ...DEFAULT_LIMITS }
    }
}

function fileSizeLimit(fileName: string, limits: ArtifactLimits): number {
    return fileName === "summary.md" ? limits.max_summary_bytes : limits.max_file_bytes
}

function findJsonLimitViolation(value: unknown, limits: ArtifactLimits, pointer = "$"): string | null {
    if (typeof value === "string") {
        if (value.length > limits.max_string_chars) {
            return `${pointer}: строка ${value.length} символов > лимита ${limits.max_string_chars}`
        }
        return null
    }
    if (Array.isArray(value)) {
        if (value.length > limits.max_list_items) {
            return `${pointer}: список ${value.length} элементов > лимита ${limits.max_list_items}`
        }
        for (let i = 0; i < value.length; i++) {
            const violation = findJsonLimitViolation(value[i], limits, `${pointer}[${i}]`)
            if (violation) return violation
        }
        return null
    }
    if (value && typeof value === "object") {
        for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
            const violation = findJsonLimitViolation(item, limits, `${pointer}.${key}`)
            if (violation) return violation
        }
    }
    return null
}

async function directorySize(dirPath: string): Promise<number> {
    let total = 0
    try {
        const entries = await fs.readdir(dirPath, { withFileTypes: true })
        for (const entry of entries) {
            const full = path.join(dirPath, entry.name)
            if (entry.isDirectory()) {
                total += await directorySize(full)
            } else if (entry.isFile()) {
                try {
                    total += (await fs.stat(full)).size
                } catch {
                    // файл мог исчезнуть между readdir и stat
                }
            }
        }
    } catch {
        // директория ещё не создана
    }
    return total
}

function resolveArtifactPath(runId: string, fileName: string): { dirPath: string; filePath: string } {
    if (!/^[a-zA-Z0-9_-]+$/.test(runId)) {
        throw new Error(`Некорректный формат runId: ${runId}. Разрешены только латинские буквы, цифры, дефис и нижнее подчеркивание.`)
    }

    const cleanFileName = path.basename(fileName)
    if (cleanFileName !== fileName || !/^[a-zA-Z0-9_.-]+$/.test(cleanFileName)) {
        throw new Error(`Некорректное имя файла артефакта: ${fileName}`)
    }

    const baseDir = path.resolve(process.cwd(), "artifacts", runId)
    const fullPath = path.join(baseDir, cleanFileName)

    if (!fullPath.startsWith(baseDir + path.sep)) {
        throw new Error("Нарушение безопасности: попытка выхода за пределы директории artifacts/<run_id>")
    }

    return { dirPath: baseDir, filePath: fullPath }
}

export default Plugin.define({
    id: "artifacts",

    async setup(ctx) {
        await ctx.tool.transform((editor) => {
            editor.add({
                name: "write_artifact",
                description: "Сохранить промежуточный или итоговый артефакт в директорию проекта artifacts/<run_id>/",
                input: {
                    type: "object",
                    properties: {
                        runId: { type: "string", minLength: 1, description: "Идентификатор запуска пайплайна" },
                        fileName: { type: "string", minLength: 1, description: "Имя файла (например, 00_1_stride_threat_model.json или summary.md)" },
                        content: { type: "string", minLength: 1, description: "Содержимое файла" }
                    },
                    required: ["runId", "fileName", "content"],
                    additionalProperties: false
                },
                options: { codemode: true },
                execute: async (input, context) => {
                    const { runId, fileName, content } = input as {
                        runId: string
                        fileName: string
                        content: string
                    }

                    const { dirPath, filePath } = resolveArtifactPath(runId, fileName)
                    await assertArtifactPermission(ctx, context, "edit", runId, fileName)

                    const limits = await loadArtifactLimits()
                    const contentBytes = Buffer.byteLength(content, "utf-8")
                    const fileLimit = fileSizeLimit(fileName, limits)
                    if (contentBytes > fileLimit) {
                        throw new Error(
                            `Превышен лимит размера ${fileName}: ${contentBytes} байт > ${fileLimit} байт`
                        )
                    }

                    if (fileName.endsWith(".json")) {
                        let parsed: unknown
                        try {
                            parsed = JSON.parse(content)
                        } catch (err) {
                            throw new Error(`Ошибка валидации JSON перед записью в ${fileName}: ${(err as Error).message}`)
                        }
                        const violation = findJsonLimitViolation(parsed, limits)
                        if (violation) {
                            throw new Error(`Превышен лимит поля JSON в ${fileName}: ${violation}`)
                        }
                    }

                    let existingSize = 0
                    try {
                        existingSize = (await fs.stat(filePath)).size
                    } catch {
                        // новый файл
                    }
                    const currentTotal = await directorySize(dirPath)
                    const projectedTotal = currentTotal - existingSize + contentBytes
                    if (projectedTotal > limits.max_total_bytes) {
                        throw new Error(
                            `Превышен суммарный лимит artifacts/${runId}: ${projectedTotal} байт > ${limits.max_total_bytes} байт`
                        )
                    }

                    await fs.mkdir(dirPath, { recursive: true })
                    await fs.writeFile(filePath, content, "utf-8")

                    const stats = await fs.stat(filePath)
                    if (stats.size === 0) {
                        throw new Error(`Ошибка записи: файл ${fileName} пуст`)
                    }

                    return {
                        content: JSON.stringify({
                            success: true,
                            artifactPath: `artifacts/${runId}/${fileName}`,
                            sizeBytes: stats.size
                        })
                    }
                }
            })

            editor.add({
                name: "read_artifact",
                description: "Прочитать существующий артефакт из директории artifacts/<run_id>/",
                input: {
                    type: "object",
                    properties: {
                        runId: { type: "string", minLength: 1 },
                        fileName: { type: "string", minLength: 1 }
                    },
                    required: ["runId", "fileName"],
                    additionalProperties: false
                },
                options: { codemode: true },
                execute: async (input, context) => {
                    const { runId, fileName } = input as { runId: string; fileName: string }
                    const { filePath } = resolveArtifactPath(runId, fileName)
                    await assertArtifactPermission(ctx, context, "read", runId, fileName)

                    try {
                        const content = await fs.readFile(filePath, "utf-8")
                        return {
                            content: JSON.stringify({
                                exists: true,
                                artifactPath: `artifacts/${runId}/${fileName}`,
                                data: content
                            })
                        }
                    } catch (err: any) {
                        if (err.code === "ENOENT") {
                            return {
                                content: JSON.stringify({
                                    exists: false,
                                    artifactPath: `artifacts/${runId}/${fileName}`,
                                    data: null
                                })
                            }
                        }
                        throw err
                    }
                }
            })

            editor.add({
                name: "verify_artifact",
                description: "Проверить существование, целостность и статус артефакта в artifacts/<run_id>/ для Quality Gate и Idempotency",
                input: {
                    type: "object",
                    properties: {
                        runId: { type: "string", minLength: 1 },
                        fileName: { type: "string", minLength: 1 }
                    },
                    required: ["runId", "fileName"],
                    additionalProperties: false
                },
                options: { codemode: true },
                execute: async (input, context) => {
                    const { runId, fileName } = input as { runId: string; fileName: string }
                    const { filePath } = resolveArtifactPath(runId, fileName)
                    await assertArtifactPermission(ctx, context, "read", runId, fileName)

                    try {
                        const stats = await fs.stat(filePath)
                        if (stats.size === 0) {
                            return {
                                content: JSON.stringify({
                                    valid: false,
                                    exists: true,
                                    reason: "Файл пуст (0 байт)"
                                })
                            }
                        }

                        const limits = await loadArtifactLimits()
                        const fileLimit = fileSizeLimit(fileName, limits)
                        const totalBytes = await directorySize(dirPath)
                        if (stats.size > fileLimit) {
                            return {
                                content: JSON.stringify({
                                    valid: false,
                                    exists: true,
                                    artifactPath: `artifacts/${runId}/${fileName}`,
                                    sizeBytes: stats.size,
                                    sizeLimitBytes: fileLimit,
                                    reason: `Превышен лимит размера файла: ${stats.size} байт > ${fileLimit} байт`
                                })
                            }
                        }
                        if (totalBytes > limits.max_total_bytes) {
                            return {
                                content: JSON.stringify({
                                    valid: false,
                                    exists: true,
                                    artifactPath: `artifacts/${runId}/${fileName}`,
                                    sizeBytes: stats.size,
                                    totalBytes,
                                    totalLimitBytes: limits.max_total_bytes,
                                    reason: `Превышен суммарный лимит artifacts/${runId}: ${totalBytes} байт > ${limits.max_total_bytes} байт`
                                })
                            }
                        }

                        const rawContent = await fs.readFile(filePath, "utf-8")

                        if (fileName.endsWith(".json")) {
                            const parsed = JSON.parse(rawContent)
                            const violation = findJsonLimitViolation(parsed, limits)
                            if (violation) {
                                return {
                                    content: JSON.stringify({
                                        valid: false,
                                        exists: true,
                                        artifactPath: `artifacts/${runId}/${fileName}`,
                                        sizeBytes: stats.size,
                                        reason: `Превышен лимит поля JSON: ${violation}`
                                    })
                                }
                            }
                            const stageStatus =
                                parsed?.artifact_metadata?.status ||
                                parsed?.requirements_review?.status ||
                                "UNKNOWN"

                            return {
                                content: JSON.stringify({
                                    valid: true,
                                    exists: true,
                                    artifactPath: `artifacts/${runId}/${fileName}`,
                                    sizeBytes: stats.size,
                                    sizeLimitBytes: fileLimit,
                                    totalBytes,
                                    totalLimitBytes: limits.max_total_bytes,
                                    status: stageStatus
                                })
                            }
                        }

                        return {
                            content: JSON.stringify({
                                valid: true,
                                exists: true,
                                artifactPath: `artifacts/${runId}/${fileName}`,
                                sizeBytes: stats.size,
                                sizeLimitBytes: fileLimit,
                                totalBytes,
                                totalLimitBytes: limits.max_total_bytes
                            })
                        }
                    } catch (err: any) {
                        if (err.code === "ENOENT") {
                            return {
                                content: JSON.stringify({
                                    valid: false,
                                    exists: false,
                                    reason: "Файл не найден"
                                })
                            }
                        }
                        return {
                            content: JSON.stringify({
                                valid: false,
                                exists: true,
                                reason: `Ошибка парсинга JSON: ${err.message}`
                            })
                        }
                    }
                }
            })
        })
    }
})
