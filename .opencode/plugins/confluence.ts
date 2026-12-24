import { Plugin } from "@opencode/plugin"

const ALLOWED_SPACE_KEY = "~7120207a640273c6534b91aae9c20498205e88"
const ALLOWED_PARENT_PAGE_ID = "622594"

async function assertConfluencePermission(ctx: any, context: any, action: string): Promise<void> {
    await ctx.permission.assert({
        sessionID: context.sessionID,
        agent: context.agent,
        source: { type: "tool", messageID: context.messageID, id: context.id },
        action,
        resources: ["*"],
        save: ["*"]
    })
}

function confluenceEnv() {
    const baseUrl = process.env.CONFLUENCE_URL?.replace(/\/+$/, "")
    const email = process.env.CONFLUENCE_EMAIL
    const token = process.env.CONFLUENCE_API_TOKEN

    if (!baseUrl || !email || !token) {
        throw new Error(
            "Не заданы переменные окружения Confluence: CONFLUENCE_URL, CONFLUENCE_EMAIL, CONFLUENCE_API_TOKEN"
        )
    }

    return {
        baseUrl,
        auth: Buffer.from(`${email}:${token}`).toString("base64")
    }
}

async function resolveSpaceId(baseUrl: string, auth: string, spaceKey: string, signal?: AbortSignal): Promise<string> {
    const response = await fetch(
        `${baseUrl}/wiki/api/v2/spaces?keys=${encodeURIComponent(spaceKey)}`,
        {
            method: "GET",
            headers: {
                Authorization: `Basic ${auth}`,
                Accept: "application/json"
            },
            signal
        }
    )

    if (!response.ok) {
        throw new Error(`Confluence API space lookup error: ${response.status} ${response.statusText}`)
    }

    const data = await response.json()
    const space = data.results?.[0]
    if (!space?.id) {
        throw new Error(`Пространство с ключом ${spaceKey} не найдено в Confluence`)
    }

    return String(space.id)
}

async function findExistingChildPage(
    baseUrl: string,
    auth: string,
    parentPageId: string,
    title: string,
    signal?: AbortSignal
): Promise<{ id: string; url: string } | null> {
    const response = await fetch(
        `${baseUrl}/wiki/api/v2/pages/${encodeURIComponent(parentPageId)}/children?limit=250`,
        {
            method: "GET",
            headers: {
                Authorization: `Basic ${auth}`,
                Accept: "application/json"
            },
            signal
        }
    )

    if (!response.ok) {
        throw new Error(`Confluence API children lookup error: ${response.status} ${response.statusText}`)
    }

    const data = await response.json()
    const existing = (data.results || []).find(
        (page: any) => page.title?.trim().toLowerCase() === title.trim().toLowerCase()
    )

    if (!existing) {
        return null
    }

    const webui = existing._links?.webui || `/wiki/spaces/${ALLOWED_SPACE_KEY}/pages/${existing.id}`
    return {
        id: String(existing.id),
        url: `${baseUrl}${webui.startsWith("/") ? "" : "/"}${webui}`
    }
}

export default Plugin.define({
    id: "confluence",

    async setup(ctx) {
        await ctx.tool.transform((editor) => {
            editor.add({
                name: "confluence_get_page",
                description: "Получить страницу Confluence по pageId",
                input: {
                    type: "object",
                    properties: {
                        pageId: { type: "string", minLength: 1 }
                    },
                    required: ["pageId"],
                    additionalProperties: false
                },
                options: { codemode: true },
                execute: async (input, context) => {
                    const { pageId } = input as { pageId: string }
                    await assertConfluencePermission(ctx, context, "confluence_get_page")
                    const { baseUrl, auth } = confluenceEnv()

                    const response = await fetch(
                        `${baseUrl}/wiki/api/v2/pages/${encodeURIComponent(pageId)}?body-format=storage`,
                        {
                            method: "GET",
                            headers: {
                                Authorization: `Basic ${auth}`,
                                Accept: "application/json"
                            },
                            signal: context.signal
                        }
                    )

                    if (!response.ok) {
                        throw new Error(
                            `Confluence API error: ${response.status} ${response.statusText}`
                        )
                    }

                    return { content: JSON.stringify(await response.json()) }
                }
            })

            editor.add({
                name: "confluence_create_page",
                description: "Создать новую страницу в Confluence строго в разрешенной директории (с проверкой идемпотентности)",
                input: {
                    type: "object",
                    properties: {
                        spaceKey: {
                            type: "string",
                            minLength: 1,
                            description: `Ключ пространства (разрешен только ${ALLOWED_SPACE_KEY})`
                        },
                        parentPageId: {
                            type: "string",
                            minLength: 1,
                            description: `ID родительской страницы (разрешен только ${ALLOWED_PARENT_PAGE_ID})`
                        },
                        title: {
                            type: "string",
                            minLength: 1,
                            description: "Заголовок страницы требований"
                        },
                        htmlContent: {
                            type: "string",
                            minLength: 1,
                            description: "Контент страницы в формате Confluence Storage Format (XHTML)"
                        }
                    },
                    required: ["spaceKey", "parentPageId", "title", "htmlContent"],
                    additionalProperties: false
                },
                options: { codemode: true },
                execute: async (input, context) => {
                    const { spaceKey, parentPageId, title, htmlContent } = input as {
                        spaceKey: string
                        parentPageId: string
                        title: string
                        htmlContent: string
                    }

                    await assertConfluencePermission(ctx, context, "confluence_create_page")

                    if (spaceKey !== ALLOWED_SPACE_KEY || parentPageId !== ALLOWED_PARENT_PAGE_ID) {
                        throw new Error(
                            `Нарушение Scope: запрещено создавать страницы вне Space Key "${ALLOWED_SPACE_KEY}" и Parent Page ID "${ALLOWED_PARENT_PAGE_ID}".`
                        )
                    }

                    const { baseUrl, auth } = confluenceEnv()

                    const existingPage = await findExistingChildPage(
                        baseUrl,
                        auth,
                        parentPageId,
                        title,
                        context.signal
                    )

                    if (existingPage) {
                        return {
                            content: JSON.stringify({
                                success: true,
                                idempotentHit: true,
                                pageId: existingPage.id,
                                url: existingPage.url
                            })
                        }
                    }

                    const spaceId = await resolveSpaceId(baseUrl, auth, spaceKey, context.signal)

                    const payload = {
                        spaceId,
                        parentId: parentPageId,
                        status: "current",
                        title,
                        body: {
                            representation: "storage",
                            value: htmlContent
                        }
                    }

                    const response = await fetch(`${baseUrl}/wiki/api/v2/pages`, {
                        method: "POST",
                        headers: {
                            Authorization: `Basic ${auth}`,
                            "Content-Type": "application/json",
                            Accept: "application/json"
                        },
                        body: JSON.stringify(payload),
                        signal: context.signal
                    })

                    if (!response.ok) {
                        const errorText = await response.text()
                        throw new Error(
                            `Confluence API create error: ${response.status} ${response.statusText} - ${errorText}`
                        )
                    }

                    const result = await response.json()
                    const webui = result._links?.webui || `/wiki/spaces/${spaceKey}/pages/${result.id}`
                    const fullUrl = `${baseUrl}${webui.startsWith("/") ? "" : "/"}${webui}`

                    return {
                        content: JSON.stringify({
                            success: true,
                            idempotentHit: false,
                            pageId: String(result.id),
                            url: fullUrl
                        })
                    }
                }
            })
        })
    }
})
