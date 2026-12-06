"""Run Codex against a scripted local model and check the understand plugin end to end: the
plugin installs from this folder as a marketplace, its hooks run, `brief` runs in the
Codex shell, the next prompt of that thread gets the tutoring reminder, and a new thread in
the same folder (ordinary work) gets nothing.

Codex runs hooks only once they are reviewed in /hooks. Here that review is skipped with
--dangerously-bypass-hook-trust, and the shell runs without its sandbox because the
sandbox cannot nest inside sandbox-exec, which blocks all network except localhost.

    CODEX_BIN=/path/to/codex python3 tests/codex_live.py
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fake_model import CLI, REPO, seed_store

SANDBOX = """(version 1)
(allow default)
(deny network-outbound)
(allow network-outbound (remote ip "localhost:*"))
(allow network-outbound (remote unix-socket))
"""
REMINDER = "tutoring demo is active"


def stream(items):
    usage = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12,
             "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}
    out = ["event: response.created\ndata: %s\n\n" % json.dumps({"type": "response.created", "response": {"id": "r"}})]
    for index, item in enumerate(items):
        out.append("event: response.output_item.done\ndata: %s\n\n" % json.dumps(
            {"type": "response.output_item.done", "output_index": index, "item": item}))
    out.append("event: response.completed\ndata: %s\n\n" % json.dumps(
        {"type": "response.completed", "response": {"id": "r", "usage": usage}}))
    return "".join(out)


def fake_model(requests, store):
    def reply(body):
        text = json.dumps(body.get("input", []))
        if "RUN-BRIEF" in text and "function_call_output" not in text:
            command = "python3 '%s' --home '%s' brief demo" % (CLI, store)
            return stream([{"type": "function_call", "id": "fc1", "call_id": "c1", "name": "exec_command",
                            "arguments": json.dumps({"cmd": command})}])
        return stream([{"type": "message", "id": "m1", "role": "assistant",
                        "content": [{"type": "output_text", "text": "Recorded."}]}])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            requests.append(body)
            data = reply(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            data = b'{"models": []}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main():
    binary = os.environ.get("CODEX_BIN", "codex")
    tmp = Path(tempfile.mkdtemp(prefix="understand-codex-"))
    home, project, store = tmp / "codex-home", tmp / "project", tmp / "store"
    home.mkdir()
    project.mkdir()
    (tmp / "sandbox.sb").write_text(SANDBOX)
    requests = []
    model = fake_model(requests, store)
    (home / "config.toml").write_text(
        'model = "tutor"\nmodel_provider = "fake"\napproval_policy = "never"\nsandbox_mode = "danger-full-access"\n'
        '[model_providers.fake]\nname = "fake"\nbase_url = "http://127.0.0.1:%d/v1"\nwire_api = "responses"\n'
        'env_key = "FAKE_TUTOR_KEY"\n' % model.server_address[1]
    )
    env = dict(os.environ, CODEX_HOME=str(home), HOME=str(tmp), FAKE_TUTOR_KEY="unused",
               UNDERSTAND_HOME=str(store), UNDERSTAND_LOCAL=str(tmp / "local"))
    env.pop("CODEX_THREAD_ID", None)
    outputs = []

    def codex(*args):
        cmd = ["sandbox-exec", "-f", str(tmp / "sandbox.sb"), binary] + list(args)
        run = subprocess.run(cmd, cwd=project, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
        outputs.append("$ codex %s\n%s\n--- stderr ---\n%s" % (" ".join(args), run.stdout, run.stderr))
        if run.returncode:
            raise RuntimeError("codex %s exited %d: %s" % (args[0], run.returncode, run.stderr.strip()[-600:]))
        return run

    results = {}
    try:
        codex("plugin", "marketplace", "add", str(REPO))
        codex("plugin", "add", "understand@understand-tutor")
        seed_store(env, sys.executable)

        start = len(requests)
        first = codex("exec", "--skip-git-repo-check", "--dangerously-bypass-hook-trust", "RUN-BRIEF please")
        thread = re.search(r"session id: (\S+)", first.stderr).group(1)
        first_run = requests[start:]
        results["skill offered to the model"] = "Socratic tutoring that builds" in json.dumps(first_run[0])
        results["no reminder before the brief"] = REMINDER not in json.dumps(first_run)
        results["brief ran in the Codex shell"] = "UNDERSTAND RESUME BRIEFING" in json.dumps(first_run[-1])

        start = len(requests)
        codex("exec", "--skip-git-repo-check", "--dangerously-bypass-hook-trust", "resume", thread, "It adds a cache")
        results["hook reminder on the thread's next prompt"] = REMINDER in json.dumps(requests[start:])

        start = len(requests)
        codex("exec", "--skip-git-repo-check", "--dangerously-bypass-hook-trust", "Fix the failing build")
        results["a new thread in the same folder gets nothing"] = len(requests) > start and REMINDER not in json.dumps(requests[start:])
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
