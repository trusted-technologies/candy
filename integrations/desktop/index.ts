import { Plugin } from "@opencode/plugin"
import { execFile } from "node:child_process"
import { promisify } from "node:util"
import { fileURLToPath } from "node:url"

const run = promisify(execFile)
const adapter = fileURLToPath(new URL("./xfce-desktop.py", import.meta.url))
const actions = [
  "status", "snapshot", "find", "screenshot", "get", "is", "click", "double-click", "right-click",
  "type", "set-value", "clear", "focus", "select", "toggle", "check", "uncheck", "expand", "collapse",
  "scroll", "scroll-to", "press", "hover", "drag", "mouse-move", "mouse-click", "mouse-wheel",
  "launch", "close-app", "list-windows", "list-displays", "list-apps", "focus-window", "resize-window",
  "move-window", "minimize", "maximize", "restore", "skills",
]

export default Plugin.define({
  id: "candy-computer",
  async setup(ctx) {
    await ctx.tool.transform((editor) => {
      editor.add({
        name: "computer",
        options: { codemode: false },
        description: "Operate the current user's XFCE desktop. Use snapshot --app NAME, act on @refs, verify with a fresh snapshot. Scope screenshots to --window-id ID. Pass arguments separately; use --help for action details. Use --headed only for explicitly requested physical interaction.",
        input: {
          type: "object",
          properties: {
            action: { type: "string", enum: actions },
            args: { type: "array", items: { type: "string" } },
          },
          required: ["action"],
          additionalProperties: false,
        },
        execute: async (input, context) => {
          const { action, args = [] } = input as { action: string; args?: string[] }
          const { stdout } = await run("python3", [adapter, action, ...args], {
            signal: context.signal, timeout: 60000, maxBuffer: 16000000,
          })
          if (action === "screenshot" && !args.includes("--help")) {
            const image = JSON.parse(stdout).data?.base64
            if (image) return { content: [{ type: "file", mime: "image/png", uri: `data:image/png;base64,${image}` }] }
          }
          return { content: stdout.slice(0, 80000) }
        },
      })
    })
  },
})
