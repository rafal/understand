"""Run a real OpenCode 2.x server against the scripted local model and check the understand
skill and plugin end to end: skill discovery, the skill folder reaching the model, session
binding from a tool result, the per-request reminder and the compaction brief. No real
model, account or user config is touched. Everything lives in a temporary folder, and the
skill and plugin are installed with install.sh.

    OPENCODE_BIN=/path/to/opencode python3 tests/opencode_live.py
"""

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from fake_model import REPO, free_port, seed_store, start, system_text, text_of, tool_results


def main():
    binary = os.environ.get("OPENCODE_BIN", "opencode")
    tmp = Path(tempfile.mkdtemp(prefix="understand-opencode-"))
    requests = []
    model, model_port = start(requests)
    server_port = free_port()

    config = tmp / "xdg" / "config" / "opencode"
    provider = {
        "npm": "@ai-sdk/openai-compatible",
        "name": "Fake tutor model",
        "options": {"baseURL": "http://127.0.0.1:%d/v1" % model_port, "apiKey": "unused"},
        "models": {"tutor": {"name": "tutor"}},
    }
    project = tmp / "project"
    project.mkdir()
    (tmp / "bin").mkdir()
    (tmp / "bin" / "opencode").symlink_to(shutil.which(binary) or binary)
    password = secrets.token_urlsafe(16)
    env = dict(os.environ, UNDERSTAND_HOME=str(tmp / "store"), UNDERSTAND_LOCAL=str(tmp / "local"), OPENCODE_SERVER_PASSWORD=password, OPENCODE_PASSWORD=password)
    env["PATH"] = str(tmp / "bin") + os.pathsep + env.get("PATH", "")
    for name in ("CONFIG", "DATA", "STATE", "CACHE"):
        env["XDG_%s_HOME" % name] = str(tmp / "xdg" / name.lower())
    subprocess.run(["sh", str(REPO / "install.sh"), "opencode"], env=env, check=True, capture_output=True)
    (config / "opencode.json").write_text(json.dumps({"provider": {"fake": provider}, "model": "fake/tutor"}))
    seed_store(env, sys.executable)

    log = open(tmp / "server.log", "w")
    server = subprocess.Popen(
        [binary, "serve", "--hostname", "127.0.0.1", "--port", str(server_port), "--print-logs", "--log-level", "debug"],
        cwd=project, env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    url = "http://127.0.0.1:%d" % server_port

    def api(operation, data=None, **params):
        cmd = [binary, "api", "--server", url, operation]
        for key, value in params.items():
            cmd += ["--param", "%s=%s" % (key, value)]
        if data is not None:
            cmd += ["--data", json.dumps(data)]
        run = subprocess.run(cmd, cwd=project, env=env, capture_output=True, text=True, timeout=60)
        if run.returncode:
            raise RuntimeError("%s failed: %s" % (operation, run.stderr.strip()[:500]))
        return json.loads(run.stdout) if run.stdout.strip() else None

    def wait_for(check, what, seconds=60):
        end = time.time() + seconds
        while time.time() < end:
            if check():
                return
            time.sleep(0.5)
        raise RuntimeError("timed out waiting for " + what)

    results = {}
    try:
        wait_for(lambda: "server listening" in (tmp / "server.log").read_text(), "the server")

        def skill_listed():
            skills = api("skill.list", **{"location[directory]": str(project)})["data"]
            return any(s["name"] == "understand" for s in skills)

        wait_for(skill_listed, "the skill list", 30)
        results["skill discovered"] = True
        server_log = (tmp / "server.log").read_text()
        results["installed plugin matches the OpenCode version"] = (config / "plugins" / "understand.js").resolve() == REPO / "opencode" / "understand.js"
        results["plugin loaded without error"] = "loading plugin" in server_log and "failed to load plugin" not in server_log

        session = api("session.create", {
            "location": {"directory": str(project)},
            "model": {"providerID": "fake", "id": "tutor"},
            "permissions": [{"action": "*", "resource": "*", "effect": "allow"}],
        })
        sid = (session.get("data") or session)["id"]
        api("session.prompt", {"text": "RUN-BRIEF please"}, sessionID=sid)
        wait_for(lambda: any(len(tool_results(r)) >= 2 for r in requests), "the shell result to reach the model")
        first = next(r for r in requests if r.get("tools"))
        after_skill = next(r for r in requests if len(tool_results(r)) == 1)
        after_shell = next(r for r in requests if len(tool_results(r)) == 2)
        skill_result = text_of(tool_results(after_skill)[0].get("content"))
        results["skill offered to the model"] = "<id>understand</id>" in system_text(first)
        results["skill tool gives the model the skill folder"] = any(
            str(folder) in skill_result for folder in (config / "skills" / "understand", REPO / "skills" / "understand")
        )
        results["no reminder before binding"] = "What does the demo change" not in system_text(after_skill)
        results["reminder after the tool printed the marker"] = "What does the demo change" in system_text(after_shell)

        seen = len(requests)
        api("session.compact", {}, sessionID=sid)
        wait_for(lambda: any("UNDERSTAND RESUME BRIEFING" in system_text(r) for r in requests[seen:]), "the compaction request", 60)
        results["brief in the compaction request"] = True
    except Exception as error:
        results["error"] = str(error)
    finally:
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()
        model.shutdown()
        log.close()

    (tmp / "requests.json").write_text(json.dumps(requests, indent=1))
    results["model requests"] = len(requests)
    results["workdir"] = str(tmp)
    print(json.dumps(results, indent=2))
    ok = "error" not in results and all(v for v in results.values() if isinstance(v, bool))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
