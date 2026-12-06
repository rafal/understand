import { spawnSync } from "node:child_process"
import { realpathSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

const here = dirname(realpathSync(fileURLToPath(import.meta.url)))
const CLI = process.env.UNDERSTAND_CLI || join(here, "..", "skills", "understand", "scripts", "understand.py")
const MARKER = /\[understand subject=([a-z0-9][a-z0-9._-]*) home=([^\]"\n]+)\]/g

function cli(args, input) {
  const result = spawnSync("python3", [CLI, ...args], { input, encoding: "utf8", timeout: 10000 })
  return result.status === 0 ? result.stdout || "" : ""
}

function hookContext(payload) {
  try {
    return JSON.parse(cli(["hook"], JSON.stringify(payload))).hookSpecificOutput.additionalContext || ""
  } catch {
    return ""
  }
}

export const UnderstandPlugin = async ({ directory }) => {
  const markers = new Map()
  return {
    "tool.execute.after": async (input, output) => {
      const found = [...String(output?.output ?? "").matchAll(MARKER)]
      if (found.length) markers.set(input.sessionID, found[found.length - 1])
    },
    "experimental.chat.system.transform": async (input, output) => {
      const marker = input.sessionID && markers.get(input.sessionID)
      if (!marker) return
      const text = hookContext({
        hook_event_name: "UserPromptSubmit",
        session_id: input.sessionID,
        transcript_text: marker[0],
        cwd: directory,
      })
      if (text) output.system.push(text)
    },
    "experimental.session.compacting": async (input, output) => {
      const marker = markers.get(input.sessionID)
      if (!marker) return
      const text = cli(["--home", marker[2], "brief", marker[1]])
      if (text) {
        output.context.push(
          "This conversation runs a Socratic tutoring session with the understand skill. Keep this state block in the summary so the tutor can resume:\n\n" +
            text,
        )
      }
    },
  }
}
