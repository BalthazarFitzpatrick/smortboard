// runs inside the container: opencode has no hooks that call a command, so this hands each tool call
// to the same script claude code and codex call, in the words that script knows
import { spawn } from "node:child_process"
import { fileURLToPath } from "node:url"

const HOOK = fileURLToPath(new URL("../hook.py", import.meta.url))
const NAMES = { shell: "Bash", read: "Read", edit: "Edit", write: "Write", glob: "Glob", grep: "Grep", webfetch: "WebFetch", skill: "Skill" }
const FILES = ["read", "edit", "write"]

export default {
  id: "smortboard",
  async setup(ctx) {
    const servers = [...(ctx.options?.servers ?? [])].sort((a, b) => b.length - a.length)
    const named = tool => {
      const server = servers.find(name => tool.startsWith(name + "_"))
      return NAMES[tool] ?? (server ? `mcp__${server}__${tool.slice(server.length + 1)}` : tool)
    }
    const ask = (when, event) => new Promise(done => {
      const input = event.input ?? {}
      // only for these is it the file the call is about, elsewhere a match has to see all of the input
      const given = FILES.includes(event.tool) ? { ...input, file_path: input.path } : input
      const call = { hook_event_name: when, tool_name: named(event.tool), cwd: process.cwd(), tool_input: given }
      const script = spawn("python3", [HOOK], { stdio: ["pipe", "pipe", "ignore"] })
      let said = ""
      script.stdout.on("data", part => (said += part))
      script.on("error", () => done({}))
      // a hook that breaks must not end the turn
      script.on("close", () => { try { done(JSON.parse(said)) } catch { done({}) } })
      script.stdin.on("error", () => {})
      script.stdin.end(JSON.stringify(call))
    })
    await ctx.tool.hook("execute.before", async event => {
      const said = (await ask("PreToolUse", event)).hookSpecificOutput
      if (said?.permissionDecision === "deny") throw new Error(said.permissionDecisionReason)
    })
    await ctx.tool.hook("execute.after", async event => {
      const said = await ask("PostToolUse", event)
      const text = [said.hookSpecificOutput?.additionalContext, said.reason].filter(Boolean).join("\n")
      if (text && event.status === "completed") event.result = { ...event.result, content: [...(event.result.content ?? []), { type: "text", text }] }
    })
  },
}
