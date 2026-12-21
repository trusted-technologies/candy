import { Plugin } from "@opencode/plugin"
import { createConnection } from "node:net"
import { createHash } from "node:crypto"
import { homedir } from "node:os"
import { join } from "node:path"
import { setTimeout as delay } from "node:timers/promises"
import { communicationContext } from "./communication"

type Destination = { route: string; title: string }
type Response = { error?: string; destinations?: Destination[]; status?: string; route?: string }
type Report = { route: string; report: string }

const directory =
  process.env.CANDY_TELEGRAM_STATE_DIR ?? join(process.env.XDG_STATE_HOME || join(homedir(), ".local/state"), "candy-telegram")
const socket = join(directory, "report.sock")

function broker(command: object): Promise<Response> {
  return new Promise((resolve, reject) => {
    const connection = createConnection(socket)
    let response = ""
    connection.setEncoding("utf8")
    connection.setTimeout(180_000, () => connection.destroy(new Error("Telegram report bridge timed out.")))
    connection.on("connect", () => connection.write(JSON.stringify(command) + "\n"))
    connection.on("data", (chunk: string) => {
      response += chunk
      if (response.length > 200_000) connection.destroy(new Error("Oversized response from report bridge."))
    })
    connection.on("error", reject)
    connection.on("end", () => {
      try {
        resolve(JSON.parse(response))
      } catch {
        reject(new Error("Invalid response from Telegram report bridge."))
      }
    })
  })
}

export default Plugin.define({
  id: "candy-telegram-reports",
  async setup(ctx) {
    await ctx.session.hook("context", async (event) => {
      const current = event.messages.findLast((message) => message.role === "user")
      if (current?.metadata?.candySubagent === true) {
        for (const name of ["telegram_report_to", "telegram_destinations", "telegram_voice"]) delete event.tools[name]
      }
      event.system.push({ type: "text", text: await communicationContext(current?.metadata, directory) })
      event.messages = event.messages.map((message) => {
        const origin = message.metadata?.candyTelegramOrigin
        if (message.role !== "user" || !origin) return message
        return {
          ...message,
          content: [{ type: "text", text: `[Источник этого сообщения в общем журнале: ${JSON.stringify(origin)}]` }, ...message.content],
        }
      })
    })

    async function sourcePrompt(sessionID: Parameters<typeof ctx.session.context>[0]["sessionID"], messageID: string) {
      const messages = await ctx.session.context({ sessionID })
      const assistant = messages.findIndex((message) => message.id === messageID)
      return assistant < 0 ? undefined : messages.slice(0, assistant).findLast((message) => message.type === "user")
    }
    await ctx.tool.transform((editor) => {
      editor.namespace({ name: "telegram", description: "Explicit report delivery to a different Telegram chat" })
      editor.add({
        name: "voice",
        options: { namespace: "telegram", codemode: false },
        description: "Speak the final answer when explicitly requested. Only replies to the originating Telegram message; do not resend it.",
        input: {
          type: "object",
          properties: { text: { type: "string", minLength: 1, maxLength: 4000 } },
          required: ["text"],
          additionalProperties: false,
        },
        execute: async (input, context) => {
          const prompt = await sourcePrompt(context.sessionID, context.messageID)
          if (!prompt) return { content: "No originating Telegram message." }
          const result = await broker({
            action: "voice", session: context.sessionID, prompt: prompt.id, text: (input as { text: string }).text,
          })
          return { content: result.error ?? result.status ?? "unknown" }
        },
      })
      editor.add({
        name: "destinations",
        options: { namespace: "telegram", codemode: false },
        description: "List Telegram chats known to the bridge. Only use when the user explicitly wants a report in a different chat.",
        input: { type: "object", properties: {}, additionalProperties: false },
        execute: async (_input, context) => {
          const prompt = await sourcePrompt(context.sessionID, context.messageID)
          if (!prompt) return { content: "Не найден исходный запрос." }
          const result = await broker({ action: "list", session: context.sessionID, prompt: prompt.id })
          return { content: result.error ?? JSON.stringify(result.destinations) }
        },
      })
      editor.add({
        name: "report_to",
        options: { namespace: "telegram", codemode: false },
        description: "Send just the prepared final report to a named other Telegram chat, only at the user's explicit request. Prompts the author for approval. On success acknowledge briefly in the source; do not repeat the report there.",
        input: {
          type: "object",
          properties: { route: { type: "string" }, report: { type: "string", minLength: 1, maxLength: 32000 } },
          required: ["route", "report"],
          additionalProperties: false,
        },
        execute: async (input, context) => {
          const { route, report } = input as Report
          const prompt = await sourcePrompt(context.sessionID, context.messageID)
          if (!prompt) return { content: "Не найден исходный запрос. Ничего не отправлено." }
          const listing = await broker({ action: "list", session: context.sessionID, prompt: prompt.id })
          const destination = listing.destinations?.find((item) => item.route === route)
          if (!destination) return { content: listing.error ?? "Не найдено такого чата. Ничего не отправлено." }
          const origin = prompt.metadata?.candyTelegramOrigin as { chatKind?: string } | undefined
          const publicSource = origin ? origin.chatKind !== "private"
            : String(prompt.metadata?.candyTelegramRoute ?? "").startsWith("-")
          const preview = publicSource ? "" : `\n\nНачало отчёта: ${report.slice(0, 360)}${report.length > 360 ? "…" : ""}`
          const audience = route.startsWith("-") ? "Все участники целевого чата увидят отчёт." : "Отчёт получит автор в личке с ботом."

          const form = await ctx.session.form.create({
            sessionID: context.sessionID,
            title: "Куда отправить отчёт",
            metadata: {
              kind: "question",
              tool: { messageID: context.messageID, id: context.id },
              telegramReport: { prompt: prompt.id, route, sha256: createHash("sha256").update(report).digest("hex") },
            },
            fields: [{
              key: "confirm",
              type: "string",
              title: "Перенаправить отчёт?",
              description: `Отправить только в «${destination.title}» (${route})? ${audience}${preview}`,
              options: [{ value: "send", label: "Отправить туда" }, { value: "stay", label: "Оставить здесь" }],
            }],
          })
          const end = Date.now() + 15 * 60_000
          try {
            while (Date.now() < end) {
              const status = (await ctx.session.form.get({ sessionID: context.sessionID, formID: form.id })).state
              if (status.status === "cancelled") return { content: "Публикация отменена. Ответь в исходном канале." }
              if (status.status === "answered") {
                if (status.answer.confirm !== "send") return { content: "Пользователь оставил отчёт в исходном канале." }
                const result = await broker({
                  action: "publish", session: context.sessionID, prompt: prompt.id, route, report, form: form.id,
                })
                return {
                  content: result.error ?? (result.status === "sent"
                    ? `Отчёт уже отправлен в ${result.route}. Здесь дай только короткое подтверждение.`
                    : "Доставка не подтверждена. Не публикуй копию автоматически; сообщи о неопределённом результате."),
                }
              }
              await delay(800, undefined, { signal: context.signal })
            }
            return { content: "Подтверждение не получено. Ничего не отправлено." }
          } finally {
            try {
              await ctx.session.form.cancel({ sessionID: context.sessionID, formID: form.id })
            } catch {
              // Answered or dismissed forms are already settled.
            }
          }
        },
      })
    })
  },
})
