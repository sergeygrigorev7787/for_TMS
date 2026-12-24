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

                    if (fileName.endsWith(".json")) {
                        try {
                            JSON.parse(content)
                        } catch (err) {
                            throw new Error(`Ошибка валидации JSON перед записью в ${fileName}: ${(err as Error).message}`)
                        }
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

                        const rawContent = await fs.readFile(filePath, "utf-8")

                        if (fileName.endsWith(".json")) {
                            const parsed = JSON.parse(rawContent)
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
                                    status: stageStatus
                                })
                            }
                        }

                        return {
                            content: JSON.stringify({
                                valid: true,
                                exists: true,
                                artifactPath: `artifacts/${runId}/${fileName}`,
                                sizeBytes: stats.size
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
