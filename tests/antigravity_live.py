"""Run Antigravity's own language server headless against a scripted local model and check the
understand plugin end to end: the plugin, skill, rule and hook load, the skill and the
always-on rule reach the model, the harness shell runs `brief`, and the PreInvocation hook
injects the tutoring reminder once the marker is in the transcript.

The server is the binary shipped inside Antigravity.app. Its Google endpoints (account check,
model list, feature flags, model calls) are pointed at a local fake, the OAuth prompt gets an
empty answer, and all other network access is blocked with sandbox-exec. Customizations sit
behind server-side feature flags, so the fake turns those on as the hosted service does.
Everything lives in a temporary home. The one shell command the scripted model asks for is
approved through the same RPC the IDE's Allow button uses.

    AGY_LS_BIN=/Applications/Antigravity.app/Contents/Resources/bin/language_server python3 tests/antigravity_live.py
"""

import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fake_model import CLI, REPO, seed_store

DEFAULT_BIN = "/Applications/Antigravity.app/Contents/Resources/bin/language_server"
SANDBOX = """(version 1)
(allow default)
(deny network-outbound)
(allow network-outbound (remote ip "localhost:*"))
(allow network-outbound (remote unix-socket))
"""
MODEL = "MODEL_GOOGLE_GEMINI_2_5_FLASH"
MODELS = {
    "models": {MODEL: {"displayName": "tutor", "model": MODEL, "apiProvider": "API_PROVIDER_GOOGLE_GEMINI",
                       "modelProvider": "MODEL_PROVIDER_GOOGLE", "maxTokens": 1000000, "maxOutputTokens": 8192}},
    "defaultAgentModelId": MODEL,
}
FLAGS = [
    "enable-agent-plugins-spec", "enable-agent-plugins-spec-1-1", "enable-plugins", "enable-hook-status",
    "enable-customization-kind-plugin", "enable-customization-kind-skill", "enable-customization-kind-rule",
    "enable-customization-kind-hooks",
]
INSTRUCTION = "after any context summary, compaction or restart"
REMINDER = "tutoring demo is active"
HOOKED = json.dumps("injected by a PreInvocation hook:\n[understand] " + REMINDER)[1:-1]


def sse(parts):
    return "data: %s\n\n" % json.dumps({"response": {
        "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2, "totalTokenCount": 12},
    }})


def fake_service(requests, store):
    def model_reply(body):
        text = json.dumps(body["request"]["contents"])
        if "RUN-BRIEF" in text and "functionResponse" not in text:
            command = "python3 '%s' --home '%s' brief demo" % (CLI, store)
            return sse([{"functionCall": {"name": "run_command", "args": {
                "CommandLine": command, "toolSummary": "Tutor brief", "WaitMsBeforeAsync": 10000}}}])
        return sse([{"text": "Recorded."}])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if "fetchAvailableModels" in self.path:
                reply = json.dumps(MODELS)
            elif "listExperiments" in self.path:
                reply = json.dumps({"flags": [{"name": flag, "boolValue": True} for flag in FLAGS]})
            elif "streamGenerateContent" in self.path:
                body = json.loads(raw)
                requests.append(body)
                reply = model_reply(body)
            else:
                reply = "{}"
            data = reply.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if "alt=sse" in self.path else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, "http://127.0.0.1:%d" % server.server_address[1]


def wait_for(check, what, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        found = check()
        if found:
            return found
        time.sleep(0.5)
    raise RuntimeError("timed out waiting for " + what)


def main():
    binary = os.environ.get("AGY_LS_BIN", DEFAULT_BIN)
    tmp = Path(tempfile.mkdtemp(prefix="understand-antigravity-"))
    home, project, store = tmp / "home", tmp / "project", tmp / "store"
    home.mkdir()
    project.mkdir()
    (tmp / "sandbox.sb").write_text(SANDBOX)
    env = {k: v for k, v in os.environ.items() if k != "UNDERSTAND_HOME"}
    env["HOME"] = str(home)
    env["UNDERSTAND_LOCAL"] = str(tmp / "local")
    subprocess.run(["sh", str(REPO / "install.sh"), "antigravity"], env=env, check=True, capture_output=True)
    seed_store(dict(env, UNDERSTAND_HOME=str(store)), sys.executable)

    requests = []
    service, service_url = fake_service(requests, store)
    token = secrets.token_hex(16)
    log_path = tmp / "server.log"
    log = open(log_path, "w")
    server = subprocess.Popen(
        ["sandbox-exec", "-f", str(tmp / "sandbox.sb"), binary, "-standalone", "-headless", "-disable_telemetry",
         "-csrf_token", token, "-gemini_dir", str(home / ".gemini"), "-cloud_code_endpoint", service_url,
         "-inference_api_server_url", service_url, "-api_server_url", service_url],
        cwd=project, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
    )

    def rpc(method, body):
        req = urllib.request.Request(
            "http://127.0.0.1:%d/exa.language_server_pb.LanguageServerService/%s" % (port, method),
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "x-codeium-csrf-token": token},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as error:
            raise RuntimeError("%s failed: %s" % (method, error.read().decode()[:500]))

    def send(cascade, text):
        rpc("SendUserCascadeMessage", {"cascadeId": cascade, "items": [{"text": text}],
                                       "cascadeConfig": {"plannerConfig": {"planModel": MODEL}}})

    results = {}
    try:
        port = int(wait_for(lambda: re.search(r"random port at (\d+) for HTTP\n", log_path.read_text()), "the server").group(1))
        wait_for(lambda: "initialized server successfully" in log_path.read_text(), "server start")

        def ours():
            states = rpc("GetCustomizationStates", {}).get("states", [])
            return {s["type"]: s["status"] for s in states if s.get("pluginName") == "understand" or s.get("name") == "understand"}

        found = wait_for(lambda: len(ours()) == 4 and ours(), "the plugin to load", 30)
        results["plugin, skill, rule and hook enabled"] = all(status == "STATUS_ENABLED" for status in found.values())

        cascade = rpc("StartCascade", {"source": "CORTEX_TRAJECTORY_SOURCE_INTERACTIVE_CASCADE",
                                       "workspaceUris": [project.as_uri()]})["cascadeId"]
        send(cascade, "RUN-BRIEF please")
        first = wait_for(lambda: requests and requests[0], "the first model request")
        first_text = json.dumps(first)
        results["skill offered to the model"] = "Socratic tutoring that builds" in first_text
        results["always-on rule in the first request"] = INSTRUCTION in first_text
        results["no reminder before binding"] = REMINDER not in first_text

        def waiting_step():
            steps = rpc("GetCascadeTrajectorySteps", {"cascadeId": cascade}).get("steps", [])
            for index, step in enumerate(steps):
                if step.get("status") == "CORTEX_STEP_STATUS_WAITING" and "permission" in step.get("requestedInteraction", {}):
                    return index, step["metadata"]["sourceTrajectoryStepInfo"]["trajectoryId"]
            return None

        index, trajectory = wait_for(waiting_step, "the shell permission prompt", 30)
        rpc("HandleCascadeUserInteraction", {"cascadeId": cascade, "interaction": {
            "trajectoryId": trajectory, "stepIndex": index, "permission": {"allow": True}}})
        after_shell = wait_for(lambda: next((r for r in requests if "functionResponse" in json.dumps(r)), None), "the shell result", 60)
        after_text = json.dumps(after_shell)
        results["brief ran in the harness shell"] = "UNDERSTAND RESUME BRIEFING" in after_text
        results["hook reminder after the tool printed the marker"] = HOOKED in after_text

        seen = len(requests)
        send(cascade, "It adds a cache")
        reply = wait_for(lambda: len(requests) > seen and requests[seen], "the second model request")
        results["hook reminder for the next user message"] = HOOKED in json.dumps(reply["request"]["contents"][-1])
    except Exception as error:
        results["error"] = "%s: %s" % (type(error).__name__, error)
    finally:
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()
        service.shutdown()
        log.close()
        (tmp / "requests.json").write_text(json.dumps(requests, indent=1))

    results["model requests"] = len(requests)
    results["workdir"] = str(tmp)
    print(json.dumps(results, indent=2))
    ok = "error" not in results and all(v for v in results.values() if isinstance(v, bool))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
