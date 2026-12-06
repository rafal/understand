"""A scripted OpenAI-compatible chat model for the live harness checks. It answers a prompt
containing RUN-BRIEF by loading the understand skill, then running `brief demo` in the
harness shell, then replying. Any other request (titles, summaries) gets a summary line,
and a compaction request gets a checkpoint in the format DeepSeek Harness asks for."""

import json
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CLI = REPO / "skills" / "understand" / "scripts" / "understand.py"
SUMMARY = "Summary: tutoring session demo in progress."
CHECKPOINT = "\n\n".join(
    "## %s\n- %s" % (heading, SUMMARY if heading == "Current Work" else "(none)")
    for heading in (
        "Primary Request and Intent", "Key Technical Concepts", "Files and Code", "Errors and Fixes",
        "Pending Jobs", "Current Work", "Next Step", "Critical Context",
    )
)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def role_text(body, *roles):
    return "\n".join(text_of(m.get("content")) for m in body.get("messages", []) if m.get("role") in roles)


def system_text(body):
    return role_text(body, "system", "developer")


def tool_results(body):
    return [m for m in body.get("messages", []) if m.get("role") == "tool"]


def first_required(tool, fallback):
    required = tool.get("parameters", {}).get("required", [])
    return required[0] if required else fallback


class FakeModel(BaseHTTPRequestHandler):
    requests = None
    pressure = None

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.reply_json({"object": "list", "data": [{"id": "tutor", "object": "model"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        self.requests.append(body)
        messages = body.get("messages", [])
        last = messages[-1] if messages else {}
        tools = {t.get("function", {}).get("name"): t["function"] for t in body.get("tools", [])}
        shell = tools.get("shell") or tools.get("bash")
        done = len(tool_results(body))
        started = "RUN-BRIEF" in role_text(body, "user")
        usage = len(json.dumps(body)) // 4
        if last.get("role") == "user" and "## Primary Request and Intent" in text_of(last.get("content")):
            self.reply(text=CHECKPOINT, body=body, usage=usage)
        elif started and "skill" in tools and last.get("role") == "user" and done == 0:
            args = {first_required(tools["skill"], "name"): "understand"}
            self.reply(tool=("skill", json.dumps(args)), body=body, usage=usage)
        elif started and shell and last.get("role") == "tool" and done == 1:
            args = {"command": "python3 '%s' brief demo" % CLI}
            for name in shell.get("parameters", {}).get("required", []):
                args.setdefault(name, "Show the tutoring brief")
            self.reply(tool=(shell["name"], json.dumps(args)), body=body, usage=usage)
        elif last.get("role") == "tool":
            self.reply(text="Recorded.", body=body, usage=self.pressure or usage)
        else:
            self.reply(text=SUMMARY, body=body, usage=usage)

    def reply_json(self, payload):
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def reply(self, body, usage, text=None, tool=None):
        counts = {"prompt_tokens": usage, "completion_tokens": 5, "total_tokens": usage + 5}
        if tool:
            call = {"index": 0, "id": "call_" + secrets.token_hex(4), "type": "function", "function": {"name": tool[0], "arguments": tool[1]}}
            delta, finish = {"role": "assistant", "tool_calls": [call]}, "tool_calls"
        else:
            delta, finish = {"role": "assistant", "content": text}, "stop"
        base = {"id": "chatcmpl-" + secrets.token_hex(4), "created": int(time.time()), "model": body.get("model", "tutor")}
        if not body.get("stream"):
            message = dict(delta)
            if tool:
                message["tool_calls"] = [{k: v for k, v in call.items() if k != "index"}]
                message["content"] = None
            self.reply_json(dict(base, object="chat.completion", choices=[{"index": 0, "message": message, "finish_reason": finish}], usage=counts))
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunks = [
            dict(base, object="chat.completion.chunk", choices=[{"index": 0, "delta": delta, "finish_reason": None}]),
            dict(base, object="chat.completion.chunk", choices=[{"index": 0, "delta": {}, "finish_reason": finish}]),
            dict(base, object="chat.completion.chunk", choices=[], usage=counts),
        ]
        for chunk in chunks:
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def start(requests, pressure=None):
    handler = type("Handler", (FakeModel,), {"requests": requests, "pressure": pressure})
    server = ThreadingHTTPServer(("127.0.0.1", free_port()), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def seed_store(env, python):
    import subprocess

    ops = [
        {"op": "subject", "slug": "demo", "title": "Demo", "key_points": ["demo point"]},
        {"op": "node", "id": "demo-a", "title": "A", "parent": "demo", "key_points": ["a1"]},
        {"op": "session_start", "subject": "demo"},
        {"op": "ask", "node": "demo", "level": 2, "question": "What does the demo change, and why?"},
    ]
    subprocess.run([python, str(CLI), "init"], env=env, check=True, capture_output=True)
    subprocess.run([python, str(CLI), "apply"], input=json.dumps(ops), text=True, env=env, check=True, capture_output=True)
