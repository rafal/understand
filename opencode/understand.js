import { execFile } from "node:child_process"
import { realpathSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

const here = dirname(realpathSync(fileURLToPath(import.meta.url)))
const CLI = process.env.UNDERSTAND_CLI || join(here, "..", "skills", "understand", "scripts", "understand.py")
const MARKER = /\[understand subject=([a-z0-9][a-z0-9._-]*) home=([^\]"\n]+)\]/g
const KEEP =
  "This conversation runs a Socratic tutoring session with the understand skill. Keep this state block in the summary so the tutor can resume:\n\n"

function cli(args, input) {
  return new Promise((resolve) => {
    const child = execFile("python3", [CLI, ...args], { encoding: "utf8", timeout: 10000 }, (error, stdout) =>
      resolve(error ? "" : stdout || ""),
    )
    child.stdin.end(input ?? "")
  })
}

async function hookContext(payload) {
  try {
    return JSON.parse(await cli(["hook"], JSON.stringify(payload))).hookSpecificOutput.additionalContext || ""
  } catch {
    return ""
  }
}

function lastMarker(value) {
  const texts = []
  const collect = (item) => {
    if (typeof item === "string") texts.push(item)
    else if (item && typeof item === "object") Object.values(item).forEach(collect)
  }
  collect(value)
  const found = texts.flatMap((text) => [...text.matchAll(MARKER)])
  return found[found.length - 1]
}

export default {
  id: "understand",
  async setup(ctx) {
    const markers = new Map()
    const directory = ctx.location?.directory
    const markerFor = (event) => {
      if (!markers.has(event.sessionID)) {
        const found = lastMarker(event.messages)
        if (found) markers.set(event.sessionID, found)
      }
      return markers.get(event.sessionID)
    }

    await ctx.tool.hook("execute.after", (event) => {
      if (event.status !== "completed" || !event.sessionID) return
      const found = lastMarker(event.result)
      if (found) markers.set(event.sessionID, found)
    })

    await ctx.session.hook("context", async (event) => {
      const marker = markerFor(event)
      if (!marker || !Array.isArray(event.system)) return
      const text = await hookContext({
        hook_event_name: "UserPromptSubmit",
        session_id: event.sessionID,
        transcript_text: marker[0],
        cwd: directory,
      })
      if (text) event.system.push({ type: "text", text })
    })

    await ctx.session.hook("compaction", async (event) => {
      const marker = markerFor(event)
      if (!marker || !Array.isArray(event.system)) return
      const text = await cli(["--home", marker[2], "brief", marker[1]])
      if (text) event.system.push({ type: "text", text: KEEP + text })
    })
  },
}
