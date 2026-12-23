// OpenCode 2 runs no command hooks. This plugin calls OSK's start, input and stop hooks as setup
// wrote them in hooks.json, and registers the MCP server in mcp.json. It imports no package.
import { spawn } from "node:child_process"
import { readFileSync } from "node:fs"
import { join } from "node:path"

const NAME = "osk-system"
const ENDED = ["session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"]
const COMPACTED = "session.compaction.ended"

const read = (file) => {
  try {
    return JSON.parse(readFileSync(file, "utf8"))
  } catch {
    return {}   // setup removed it, or is writing it
  }
}

// The context one hook answers with. A hook that fails or runs past its limit gives none.
const run = (hook, input) =>
  new Promise((resolve) => {
    const child = spawn(hook.command, { shell: true, windowsHide: true, stdio: ["pipe", "pipe", "ignore"] })
    // Ending the shell can leave the interpreter under it holding the pipe, so do not wait for its close.
    const timer = setTimeout(() => {
      child.kill()
      resolve("")
    }, hook.timeout * 1000)
    const finish = (text) => {
      clearTimeout(timer)
      resolve(text)
    }
    let out = ""
    child.stdout.setEncoding("utf8").on("data", (text) => (out += text))
    child.stdin.on("error", () => {})
    child.on("error", () => finish(""))
    child.on("close", () => {
      try {
        finish(JSON.parse(out).hookSpecificOutput?.additionalContext ?? "")
      } catch {
        finish("")   // most calls answer nothing
      }
    })
    child.stdin.end(JSON.stringify(input))
  })

export const plugin = (folder) => ({
  id: NAME,
  async setup(ctx) {
    if (process.env.OSK_GROWTH_WORKER === "1") return

    // Read on every call: setup can change or remove the hooks while OpenCode runs. Nothing here may
    // throw: OpenCode drops a prompt whose hook fails.
    const call = async (event, sessionID, input) => {
      const env = { harness: "opencode", hook_event_name: event, session_id: sessionID, cwd: ctx.location.directory }
      try {
        const hooks = read(join(folder, "hooks.json")).hooks[event].flatMap((group) => group.hooks)
        return (await Promise.all(hooks.map((hook) => run(hook, { ...env, ...input })))).filter(Boolean)
      } catch {
        return []   // no hook is registered, or the entry is not one setup writes
      }
    }

    await ctx.mcp.transform((editor) => {
      const server = read(join(folder, "mcp.json")).servers?.[NAME]
      // An entry of the same name in the user's config gives way here, unless they turned it off.
      if (server && !editor.get(NAME)?.disabled) editor.set(NAME, server)
    })

    // Conversation → why its next prompt needs the start memory, or null once it has it. Only this
    // location's conversations are here, while events arrive from every location.
    const pending = new Map()

    await ctx.session.hook("prompt", async (event) => {
      const { sessionID, messageID } = event
      const source = pending.has(sessionID) ? pending.get(sessionID) : "startup"
      pending.set(sessionID, null)
      const texts = source ? await call("SessionStart", sessionID, { source }) : []
      texts.push(...(await call("UserPromptSubmit", sessionID, { prompt: event.prompt.text, turn_id: messageID })))
      if (texts.length) event.metadata = { ...event.metadata, [NAME]: { context: texts.join("\n\n") } }
    })

    // The stored message keeps the user's words alone. Its context joins it in every request, always
    // at the same place, so the provider's prompt cache keeps matching.
    await ctx.session.hook("context", (event) => {
      for (const message of event.messages) {
        const context = message.metadata?.[NAME]?.context
        if (context) message.content = [...message.content, { type: "text", text: context }]
      }
    })

    const controller = new AbortController()
    const listen = async () => {
      for await (const event of ctx.event.subscribe({ signal: controller.signal, types: [...ENDED, COMPACTED] })) {
        const { sessionID } = event.data
        if (!pending.has(sessionID)) continue
        if (event.type === COMPACTED) pending.set(sessionID, "compact")
        // The event's ID tells two stops of one conversation apart (`runs.first_call`).
        else void call("Stop", sessionID, { stop_id: event.id })
      }
    }
    void listen().catch(() => {})
    return () => controller.abort()
  },
})
