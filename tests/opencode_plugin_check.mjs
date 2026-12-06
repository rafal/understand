import { readFileSync } from "node:fs"
import plugin from "../opencode/understand.js"
import { UnderstandPlugin } from "../opencode/understand-v1.js"

const toolOutput = readFileSync(process.argv[2], "utf8")

async function checkV1() {
  const hooks = await UnderstandPlugin({ directory: process.cwd() })
  const result = {}
  const before = { system: [] }
  await hooks["experimental.chat.system.transform"]({ sessionID: "ses_1", model: {} }, before)
  result.beforeMarker = before.system.length
  await hooks["tool.execute.after"](
    { tool: "bash", sessionID: "ses_1", callID: "c1", args: {} },
    { title: "", output: toolOutput, metadata: {} },
  )
  const after = { system: [] }
  await hooks["experimental.chat.system.transform"]({ sessionID: "ses_1", model: {} }, after)
  result.reminder = after.system[0] || ""
  const compacting = { context: [] }
  await hooks["experimental.session.compacting"]({ sessionID: "ses_1" }, compacting)
  result.compaction = compacting.context[0] || ""
  const other = { system: [] }
  await hooks["experimental.chat.system.transform"]({ sessionID: "ses_2", model: {} }, other)
  result.otherSession = other.system.length
  const otherCompacting = { context: [] }
  await hooks["experimental.session.compacting"]({ sessionID: "ses_2" }, otherCompacting)
  result.otherCompaction = otherCompacting.context.length
  return result
}

async function checkV2() {
  const hooks = {}
  const register = (kind) => async (name, fn) => {
    hooks[`${kind}:${name}`] = fn
    return { dispose() {} }
  }
  await plugin.setup({ location: { directory: process.cwd() }, tool: { hook: register("tool") }, session: { hook: register("session") } })
  const result = { id: plugin.id }
  const before = { sessionID: "ses_1", system: [], messages: [] }
  await hooks["session:context"](before)
  result.beforeMarker = before.system.length
  await hooks["tool:execute.after"]({ sessionID: "ses_1", tool: "shell", status: "completed", result: { output: toolOutput } })
  const after = { sessionID: "ses_1", system: [], messages: [] }
  await hooks["session:context"](after)
  result.reminder = after.system[0]?.text || ""
  const compacting = { sessionID: "ses_1", system: [], messages: [] }
  await hooks["session:compaction"](compacting)
  result.compaction = compacting.system[0]?.text || ""
  const other = { sessionID: "ses_2", system: [], messages: [] }
  await hooks["session:context"](other)
  result.otherSession = other.system.length
  const otherCompacting = { sessionID: "ses_2", system: [], messages: [] }
  await hooks["session:compaction"](otherCompacting)
  result.otherCompaction = otherCompacting.system.length
  const restarted = { sessionID: "ses_3", system: [], messages: [{ role: "tool", content: [{ type: "text", text: toolOutput }] }] }
  await hooks["session:context"](restarted)
  result.fromMessages = restarted.system[0]?.text || ""
  return result
}

console.log(JSON.stringify({ v1: await checkV1(), v2: await checkV2() }))
