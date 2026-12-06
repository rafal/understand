"""Run DeepSeek Harness headless against the scripted local model and check the understand
skill end to end: skill discovery, the skill folder reaching the model, the harness shell
running the CLI, the always-on instruction, and that instruction coming back after a real
/compact. Network access other than localhost is blocked with sandbox-exec, telemetry is
disabled and the harness home is a temporary folder. The harness's own shell sandbox cannot
nest inside sandbox-exec, so the shell runs with danger-full-access here. It only ever runs
the scripted `brief` command.

    DSH_BIN=/path/to/dsh python3 tests/dsh_live.py
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from fake_model import REPO, SUMMARY, role_text, seed_store, start, text_of, tool_results

SANDBOX = """(version 1)
(allow default)
(deny network-outbound)
(allow network-outbound (remote ip "localhost:*"))
(allow network-outbound (remote unix-socket))
"""

PATCH = """- id: llm-pi-ai
  config:
    providers:
      fake:
        displayName: Fake tutor model
        apiKeyEnv: FAKE_TUTOR_KEY
        api: openai-completions
        baseURL: http://127.0.0.1:{port}/v1
        models:
          - id: tutor
            name: tutor
            contextWindow: 1000000
            maxTokens: 1024
- id: agent-default-model
  config:
    provider: fake
    model: tutor
- id: compaction-basic
  config:
    retainTokens: 1024
"""

INSTRUCTION = "after any context summary, compaction or restart"


def main():
    binary = os.environ.get("DSH_BIN", "dsh")
    tmp = Path(tempfile.mkdtemp(prefix="understand-dsh-"))
    requests = []
    model, port = start(requests, pressure=990000)

    home = tmp / "dsh-home"
    (tmp / "agents").mkdir()
    project = tmp / "project"
    project.mkdir()
    (tmp / "patch.yml").write_text(PATCH.format(port=port))
    (tmp / "sandbox.sb").write_text(SANDBOX)
    env = dict(
        os.environ,
        DSH_HOME=str(home),
        DSH_AGENTS_HOME=str(tmp / "agents"),
        DSH_PERMISSION_MODE="danger-full-access",
        DSH_TELEMETRY_MODE="DISABLED",
        DSH_TELEMETRY_OTLP_URL="http://127.0.0.1:%d/telemetry" % port,
        FAKE_TUTOR_KEY="unused",
        UNDERSTAND_HOME=str(tmp / "store"),
        UNDERSTAND_LOCAL=str(tmp / "local"),
    )
    subprocess.run(["sh", str(REPO / "install.sh"), "dsh"], env=env, check=True, capture_output=True)
    seed_store(env, sys.executable)
    outputs = []

    def headless(task, session=None):
        cmd = ["sandbox-exec", "-f", str(tmp / "sandbox.sb"), binary, "headless", "--patch", str(tmp / "patch.yml")]
        if session:
            cmd += ["--session-id", session]
        start_at = len(requests)
        run = subprocess.run(cmd + [task], cwd=project, env=env, capture_output=True, text=True, timeout=300)
        outputs.append("$ %s\n%s\n--- stderr ---\n%s" % (task, run.stdout, run.stderr))
        if run.returncode:
            raise RuntimeError("%r exited %d: %s" % (task, run.returncode, run.stderr.strip()[-500:]))
        return requests[start_at:]

    results = {}
    try:
        first_run = headless("RUN-BRIEF please")
        agent = [r for r in first_run if r.get("tools")]
        results["skill offered to the model"] = "understand" in role_text(agent[0], "user", "system")
        results["always-on instruction in the first request"] = INSTRUCTION in role_text(agent[0], "user", "system")
        loaded = next(r for r in first_run if len(tool_results(r)) == 1)
        skill_result = text_of(tool_results(loaded)[0].get("content"))
        results["skill tool gives the model the skill folder"] = "Base directory for this skill: %s" % (home / "skills" / "understand") in skill_result
        results["brief ran in the harness shell"] = any(
            "UNDERSTAND RESUME BRIEFING" in text_of(m.get("content")) for r in first_run for m in tool_results(r)
        )

        session = next((home / "sessions").glob("*/session-*")).name
        second_run = headless("Next question please", session)
        summarised = [r for r in second_run if SUMMARY in json.dumps(r.get("messages", []))]
        resumed = [r for r in summarised if "## Primary Request and Intent" not in text_of(r["messages"][-1].get("content"))]
        results["automatic compaction summarised the history"] = len(resumed) > 0
        messages = [role_text({"messages": [m]}, "user", "system", "assistant") for m in resumed[0]["messages"]]
        summary_at = next(i for i, text in enumerate(messages) if SUMMARY in text)
        results["always-on instruction re-added after compaction"] = any(
            INSTRUCTION in text for text in messages[summary_at + 1:]
        )
    except Exception as error:
        results["error"] = "%s: %s" % (type(error).__name__, error)
    finally:
        model.shutdown()
        (tmp / "output.txt").write_text("\n\n".join(outputs))
        (tmp / "requests.json").write_text(json.dumps(requests, indent=1))

    results["model requests"] = len(requests)
    results["workdir"] = str(tmp)
    print(json.dumps(results, indent=2))
    ok = "error" not in results and all(v for v in results.values() if isinstance(v, bool))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
