#!/usr/bin/env python3
"""Hook entry point for every harness. Hooks fire on every prompt, so outside a tutoring
session this exits after reading one small per-computer file, before loading the CLI."""
import json
import os
import sys
import time
from pathlib import Path

ACTIVE_HOURS = 6.0
SESSIONS_NAME = "sessions.json"


def local_dir():
    """Per-computer state that must never be synced: device id, open sessions, hook state."""
    forced = os.environ.get("UNDERSTAND_LOCAL")
    if forced:
        return Path(forced).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or (os.environ.get("APPDATA") if os.name == "nt" else None)
    return Path(base or Path.home() / ".config") / "understand"


def now_epoch():
    forced = os.environ.get("UNDERSTAND_NOW")
    if not forced:
        return time.time()
    import datetime as dt

    return dt.datetime.fromisoformat(forced.replace("Z", "+00:00")).timestamp()


def open_sessions():
    """Open tutoring sessions on this computer, or None when unknown, which means run in full.
    The list is missing until the first write, and a store written before it existed may
    still have a session open."""
    try:
        data = json.loads((local_dir() / SESSIONS_NAME).read_text(encoding="utf-8"))
    except OSError:
        home = Path(os.environ.get("UNDERSTAND_HOME") or Path.home() / ".understand").expanduser()
        return None if (home / ".understand-store").is_file() else {}
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def needed(event, sessions):
    if sessions is None:
        return True
    if event == "SessionStart":
        return bool(sessions)
    cutoff = now_epoch() - ACTIVE_HOURS * 3600
    return any(isinstance(s, dict) and s.get("last", 0) >= cutoff for s in sessions.values())


def main():
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw or "{}")
        event = payload.get("hook_event_name") or payload.get("hookEventName") or ""
    except (ValueError, AttributeError):
        return
    if not needed({"PreInvocation": "UserPromptSubmit"}.get(event, event), open_sessions()):
        return
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import understand

    understand.run_hook(raw)


if __name__ == "__main__":
    main()
