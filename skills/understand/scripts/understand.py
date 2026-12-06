#!/usr/bin/env python3
"""Persistent understanding tree for Socratic tutoring.

Every command folds the append-only event logs in <home>/logs, one file per computer, so no
view depends on what an agent remembers and a synced store never has two writers for one
file. The tutoring protocol lives in ../SKILL.md.
"""
import argparse
import contextlib
import datetime as dt
import difflib
import hashlib
import heapq
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hook import ACTIVE_HOURS, SESSIONS_NAME, local_dir  # noqa: E402

SCHEMA = 1
TOOL_VERSION = "0.1.0"
MAX_LEVEL = 5
LEVEL_NAMES = ["unknown", "gist", "explain", "trace", "analyze", "transfer"]
RESULTS = ("pass", "partial", "fail", "skip")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")
STORE_MARK = ".understand-store"
LOG_NAME = "log.jsonl"
LOGS_DIR = "logs"
MARKER_RE = re.compile(r"\[understand subject=([a-z0-9][a-z0-9._-]*) home=([^\]\"\n]+)\]")
REVIEWS_PER_SESSION = 3
DIAGNOSTIC_MAX = 6
CONFIRM_GAP_HOURS = 12.0
FRESH_GAP_HOURS = 6.0
MAX_INTERVAL_DAYS = 180.0
HOOK_SCAN_BYTES = {"SessionStart": 64 * 1024 * 1024, "UserPromptSubmit": 1024 * 1024}
BRIEF_TREE_LINES = 120


class OpError(Exception):
    pass


def now_iso():
    forced = os.environ.get("UNDERSTAND_NOW")
    if forced:
        return forced
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def parse_ts(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def hours_between(a, b):
    return abs((parse_ts(b) - parse_ts(a)).total_seconds()) / 3600.0


def add_days(ts, days):
    return (parse_ts(ts) + dt.timedelta(days=days)).replace(microsecond=0).isoformat()


def default_home():
    return Path(os.environ.get("UNDERSTAND_HOME") or (Path.home() / ".understand")).expanduser()


def device_id():
    forced = os.environ.get("UNDERSTAND_DEVICE")
    if forced:
        return re.sub(r"[^A-Za-z0-9_.-]", "-", forced)
    path = local_dir() / "device"
    try:
        known = path.read_text(encoding="utf-8").strip()
        if known:
            return known
    except OSError:
        pass
    host = re.sub(r"[^a-z0-9]+", "-", socket.gethostname().split(".")[0].lower()).strip("-")
    device = "%s-%s" % ((host or "computer")[:24], os.urandom(3).hex())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(device + "\n", encoding="utf-8")
    return device


def git_identity(home):
    """Commit as the user when git knows them, else as the tool, so a fresh computer can sync."""
    known = subprocess.run(["git", "-C", str(home), "config", "user.email"], capture_output=True, text=True)
    return [] if known.stdout.strip() else ["-c", "user.name=understand", "-c", "user.email=understand@localhost"]


def required_level(depth, ring):
    """Level a node at `depth` must reach in `ring`: each ring adds one layer of depth and
    raises every shallower layer one level, so deeper nodes trail their parents by one."""
    if depth > ring:
        return 0
    return min(MAX_LEVEL, ring - depth + 2)


def bar(level):
    return "█" * level + "░" * (MAX_LEVEL - level)


def short(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def as_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v).strip()]
    return [str(value)] if str(value).strip() else []


def new_progress():
    return {
        "level": 0,
        "claimed": None,
        "provisional": None,
        "interval": 0.0,
        "due": None,
        "last_credit": None,
        "grades": [],
        "taught": [],
        "misconceptions": [],
    }


def next_level(old, probed, effective):
    if effective == "pass":
        return max(old, probed)
    if effective in ("assisted", "partial"):
        if old >= probed:
            return old
        return max(old, min(probed - 1, old + 1))
    if effective == "fail":
        return probed - 1 if old >= probed else old
    return old


def event_order(event):
    seen = event.get("seen")
    return str(event.get("ts", "")), seen if isinstance(seen, int) else 0


class Store:
    def __init__(self, home):
        self.home = Path(home).expanduser()
        self.legacy = self.home / LOG_NAME
        self.logs = self.home / LOGS_DIR

    @property
    def log(self):
        return self.logs / (device_id() + ".jsonl")

    def exists(self):
        return (self.home / STORE_MARK).is_file()

    def init(self, git=False):
        self.home.mkdir(parents=True, exist_ok=True)
        mark = self.home / STORE_MARK
        if not mark.exists():
            mark.write_text(json.dumps({"schema": SCHEMA, "created": now_iso()}) + "\n", encoding="utf-8")
        self.logs.mkdir(exist_ok=True)
        if git and not (self.home / ".git").exists():
            subprocess.run(["git", "init", "-q", str(self.home)], check=False)
            subprocess.run(["git", "-C", str(self.home), "symbolic-ref", "HEAD", "refs/heads/main"], check=False)
            (self.home / ".gitignore").write_text(".lock\n", encoding="utf-8")

    @contextlib.contextmanager
    def lock(self):
        self.home.mkdir(parents=True, exist_ok=True)
        handle = (self.home / ".lock").open("a+")
        try:
            try:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            except ImportError:
                try:
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                except (ImportError, OSError):
                    pass
            yield
        finally:
            handle.close()

    def log_files(self):
        files = [self.legacy] if self.legacy.is_file() else []
        return files + (sorted(self.logs.glob("*.jsonl")) if self.logs.is_dir() else [])

    def read(self):
        """All computers' events in order of (time, events the writer had seen). Writers never
        stamp an event earlier than the newest one they saw, so an event always sorts after
        everything it was checked against, whatever the computers' clocks say."""
        streams, problems = [], []
        for path in self.log_files():
            events = []
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for number, line in enumerate(handle, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                        if not isinstance(event, dict) or "op" not in event:
                            raise ValueError("not an event")
                        events.append(event)
                    except ValueError as exc:
                        problems.append("%s line %d skipped: %s" % (path.relative_to(self.home).as_posix(), number, exc))
            streams.append(events)
        return list(heapq.merge(*streams, key=event_order)), problems

    def append(self, events):
        self.logs.mkdir(parents=True, exist_ok=True)
        with self.log.open("a+b") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() > 0:
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    handle.write(b"\n")
            for event in events:
                handle.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())

    def snapshot(self, message):
        if not (self.home / ".git").exists():
            return
        subprocess.run(["git", "-C", str(self.home), "add", "-A"], check=False, capture_output=True)
        subprocess.run(["git", "-C", str(self.home)] + git_identity(self.home) + ["commit", "-q", "-m", message], check=False, capture_output=True)


class State:
    def __init__(self):
        self.nodes = {}
        self.children = {}
        self.progress = {}
        self.subjects = {}
        self.active = None
        self.session = None
        self.sessions = []
        self.bindings = {}
        self.profile = []
        self.warnings = []
        self.last_ts = None
        self.count = 0
        self.seen = 0
        self.newest = ""
        self.changes = []

    @classmethod
    def fold(cls, events):
        state = cls()
        for event in events:
            state.apply(event, strict=False)
        state.changes = []
        return state

    def apply(self, event, strict=True):
        handler = getattr(self, "_op_" + str(event.get("op")), None)
        try:
            if handler is None:
                raise OpError("unknown op %r" % event.get("op"))
            if "ts" not in event:
                raise OpError("event without ts")
            handler(event)
        except (OpError, KeyError, TypeError, ValueError) as exc:
            if strict:
                raise OpError(str(exc)) from exc
            self.warnings.append("skipped %s event at %s: %s" % (event.get("op"), event.get("ts"), exc))
            return
        self.count += 1
        self.last_ts = event["ts"]
        if self.session is not None and event.get("op") != "session_end":
            self.session["events"] += 1
            self.session["last"] = event["ts"]

    def _suggest(self, node_id):
        close = difflib.get_close_matches(node_id, list(self.nodes), n=3, cutoff=0.5)
        return " (did you mean: %s?)" % ", ".join(close) if close else ""

    def _need_node(self, node_id):
        if node_id not in self.nodes:
            raise OpError("unknown node %r%s" % (node_id, self._suggest(str(node_id))))
        return self.nodes[node_id]

    def _check_id(self, node_id):
        if not isinstance(node_id, str) or not ID_RE.match(node_id):
            raise OpError("bad id %r: use lowercase letters, digits, '.', '_' or '-'" % (node_id,))

    def _level(self, event, key="level"):
        level = event.get(key)
        if not isinstance(level, int) or isinstance(level, bool) or not 1 <= level <= MAX_LEVEL:
            raise OpError("%s must be an integer 1-%d, got %r" % (key, MAX_LEVEL, level))
        return level

    def _subject_of(self, event):
        slug = event.get("subject") or self.active
        if not slug:
            raise OpError('no active subject: add "subject" to the op')
        if slug not in self.subjects:
            raise OpError("unknown subject %r%s" % (slug, self._suggest(str(slug))))
        return slug

    def _reachable(self, start, target):
        stack, seen = [start], set()
        while stack:
            current = stack.pop()
            if current == target:
                return True
            if current in seen:
                continue
            seen.add(current)
            stack.extend(self.children.get(current, []))
        return False

    def _link(self, child, parent):
        self._need_node(parent)
        if parent == child or self._reachable(child, parent):
            raise OpError("linking %s under %s would create a cycle" % (child, parent))
        node = self.nodes[child]
        if parent not in node["parents"]:
            node["parents"].append(parent)
            self.children.setdefault(parent, []).append(child)

    def _set_fields(self, node, event):
        for field in ("title", "summary"):
            if event.get(field) is not None:
                node[field] = str(event[field]).strip()
        if "key_points" in event:
            node["key_points"] = as_list(event["key_points"])
        for source in as_list(event.get("sources")):
            if source not in node["sources"]:
                node["sources"].append(source)
        for flag in ("atomic", "verified"):
            if flag in event:
                node[flag] = bool(event[flag])

    def _op_subject(self, event):
        slug = event.get("slug") or event.get("id")
        self._check_id(slug)
        subject = self.subjects.get(slug)
        if subject is None:
            if slug in self.nodes:
                raise OpError("id %r is already a concept node" % slug)
            if not event.get("title"):
                raise OpError("new subject %r needs a title" % slug)
            subject = {
                "slug": slug,
                "title": "",
                "goal": "",
                "kind": "topic",
                "sources": [],
                "created": event["ts"],
                "diagnostic_done": False,
                "focus": None,
                "focus_ring": None,
                "pending": None,
                "retry": None,
                "notes": [],
            }
            self.subjects[slug] = subject
            self.nodes[slug] = {
                "id": slug,
                "title": "",
                "kind": "subject",
                "summary": "",
                "key_points": [],
                "sources": [],
                "parents": [],
                "atomic": False,
                "verified": False,
                "created": event["ts"],
            }
            self.children.setdefault(slug, [])
            self.progress.setdefault(slug, new_progress())
        for field in ("title", "goal", "kind"):
            if event.get(field):
                subject[field] = str(event[field]).strip()
        for source in as_list(event.get("sources")):
            if source not in subject["sources"]:
                subject["sources"].append(source)
        self.nodes[slug]["title"] = subject["title"]
        self._set_fields(self.nodes[slug], {k: v for k, v in event.items() if k != "title"})
        self.active = slug

    def _op_node(self, event):
        node_id = event.get("id")
        self._check_id(node_id)
        parents = as_list(event.get("parents")) + as_list(event.get("parent"))
        for parent in parents:
            self._need_node(parent)
        node = self.nodes.get(node_id)
        if node is None:
            if not event.get("title"):
                raise OpError("new node %r needs a title" % node_id)
            if not parents:
                raise OpError("new node %r needs a parent" % node_id)
            node = {
                "id": node_id,
                "title": "",
                "kind": "concept",
                "summary": "",
                "key_points": [],
                "sources": [],
                "parents": [],
                "atomic": False,
                "verified": False,
                "created": event["ts"],
            }
            self.nodes[node_id] = node
            self.children.setdefault(node_id, [])
            self.progress.setdefault(node_id, new_progress())
            self.changes.append("added %s" % node_id)
        elif parents and node["kind"] == "subject":
            raise OpError("subject %r cannot have parents" % node_id)
        for parent in parents:
            self._link(node_id, parent)
        self._set_fields(node, event)

    def _op_link(self, event):
        child, parent = event.get("child"), event.get("parent")
        node = self._need_node(child)
        if node["kind"] == "subject":
            raise OpError("subject %r cannot have parents" % child)
        self._link(child, parent)

    def _op_unlink(self, event):
        child, parent = event.get("child"), event.get("parent")
        node = self._need_node(child)
        if parent not in node["parents"]:
            raise OpError("%s is not under %s" % (child, parent))
        if len(node["parents"]) == 1:
            raise OpError("%s would lose its only parent; link it elsewhere first" % child)
        node["parents"].remove(parent)
        self.children[parent].remove(child)

    def _op_ask(self, event):
        slug = self._subject_of(event)
        node_id = event.get("node")
        self._need_node(node_id)
        level = self._level(event)
        question = str(event.get("question") or "").strip()
        if not question:
            raise OpError("ask needs the question text")
        previous = self.subjects[slug]["pending"]
        retry = self.subjects[slug].get("retry")
        attempts = 1
        if previous and previous["node"] == node_id:
            attempts = previous.get("attempts", 1) + 1
        elif retry and retry["node"] == node_id:
            attempts = retry["attempts"] + 1
        self.subjects[slug]["pending"] = {
            "node": node_id,
            "level": level,
            "question": question,
            "ts": event["ts"],
            "attempts": attempts,
        }

    def _taught_recently(self, progress, event):
        for taught in progress["taught"]:
            if event.get("sid") and taught.get("sid") == event.get("sid"):
                return True
            if hours_between(taught["ts"], event["ts"]) < FRESH_GAP_HOURS:
                return True
        return False

    def _op_grade(self, event):
        slug = self._subject_of(event)
        node_id = event.get("node")
        self._need_node(node_id)
        probed = self._level(event)
        result = event.get("result")
        if result not in RESULTS:
            raise OpError("result must be one of %s" % ", ".join(RESULTS))
        evidence = str(event.get("evidence") or "").strip()
        if result != "skip" and not evidence:
            raise OpError("grade needs evidence: quote or closely paraphrase the learner's answer")
        progress = self.progress[node_id]
        ts = event["ts"]
        hinted = bool(event.get("hinted"))
        fresh = not self._taught_recently(progress, event)
        effective = result
        if result == "pass" and (hinted or not fresh):
            effective = "assisted"
        review = bool(progress["due"] and progress["level"] >= 1 and parse_ts(progress["due"]) <= parse_ts(ts))
        old = progress["level"]
        new = next_level(old, probed, effective)
        progress["level"] = new

        if effective == "pass":
            if progress["provisional"] and probed >= progress["provisional"]:
                progress["provisional"] = None
        elif effective == "assisted" and probed > new:
            progress["provisional"] = max(progress["provisional"] or 0, probed)
        elif effective == "fail":
            progress["provisional"] = None

        interval = progress["interval"]
        if effective == "pass":
            recent = progress["last_credit"] and hours_between(progress["last_credit"], ts) < CONFIRM_GAP_HOURS
            if interval <= 0:
                interval = 1.0
            elif not recent:
                interval = min(interval * 2.5, MAX_INTERVAL_DAYS)
            progress["last_credit"] = ts
        elif effective == "assisted":
            interval = 1.0
        elif effective == "partial":
            interval = max(1.0, interval * 0.5) if interval > 0 else 1.0
        elif effective == "fail":
            interval = 1.0
        if effective != "skip":
            progress["interval"] = interval
            tracked = progress["level"] >= 1 or progress["provisional"]
            progress["due"] = add_days(ts, interval) if tracked else None

        progress["grades"].append(
            {
                "ts": ts,
                "sid": event.get("sid"),
                "level": probed,
                "result": result,
                "effective": effective,
                "hinted": hinted,
                "review": review,
                "evidence": evidence,
                "missed": as_list(event.get("missed")),
                "note": str(event.get("note") or ""),
            }
        )
        if event.get("misconception"):
            progress["misconceptions"].append({"text": str(event["misconception"]), "open": True, "ts": ts})
        pending = self.subjects[slug]["pending"]
        if pending and pending["node"] == node_id:
            self.subjects[slug]["pending"] = None
            if result in ("partial", "fail"):
                self.subjects[slug]["retry"] = {"node": node_id, "attempts": pending.get("attempts", 1)}
            else:
                self.subjects[slug]["retry"] = None
        if review and self.session is not None:
            self.session["reviews"] += 1
        if new != old or effective == "assisted":
            change = "%s L%d -> L%d" % (node_id, old, new)
            if progress["provisional"]:
                change += " (L%d pending a fresh recall in a later session)" % progress["provisional"]
            self.changes.append(change)

    def _op_teach(self, event):
        node_id = event.get("node")
        self._need_node(node_id)
        note = str(event.get("note") or "").strip()
        if not note:
            raise OpError("teach needs a note saying what was explained")
        self.progress[node_id]["taught"].append({"ts": event["ts"], "sid": event.get("sid"), "note": note})

    def _op_claim(self, event):
        node_id = event.get("node")
        self._need_node(node_id)
        level = self._level(event)
        self.progress[node_id]["claimed"] = {"level": level, "ts": event["ts"], "note": str(event.get("note") or "")}

    def _op_misconception(self, event):
        node_id = event.get("node")
        self._need_node(node_id)
        text = str(event.get("text") or "").strip()
        if not text:
            raise OpError("misconception needs text")
        self.progress[node_id]["misconceptions"].append({"text": text, "open": True, "ts": event["ts"]})

    def _op_resolve(self, event):
        node_id = event.get("node")
        self._need_node(node_id)
        needle = str(event.get("text") or "").lower()
        matched = 0
        for item in self.progress[node_id]["misconceptions"]:
            if item["open"] and needle in item["text"].lower():
                item["open"] = False
                item["resolved"] = event["ts"]
                matched += 1
        if not matched:
            raise OpError("no open misconception on %s matches %r" % (node_id, needle))

    def _op_focus(self, event):
        slug = self._subject_of(event)
        node_id = event.get("node")
        if node_id:
            self._need_node(node_id)
            if not self._reachable(slug, node_id):
                raise OpError("%s is not inside subject %s" % (node_id, slug))
        ring = event.get("ring")
        if ring is not None and (not isinstance(ring, int) or ring < 0):
            raise OpError("ring must be a non-negative integer")
        self.subjects[slug]["focus"] = node_id or None
        self.subjects[slug]["focus_ring"] = ring if node_id else None

    def _op_session_start(self, event):
        slug = self._subject_of(event)
        if self.session is not None:
            self._end_session(event["ts"], "implicitly ended by a new session")
        self.session = {
            "sid": event["new_sid"],
            "subject": slug,
            "started": event["ts"],
            "last": event["ts"],
            "events": 0,
            "reviews": 0,
            "agent_session": event.get("agent_session"),
            "tool": event.get("tool"),
            "cwd": event.get("cwd"),
        }
        if event.get("agent_session"):
            self.bindings[event["agent_session"]] = slug
        self.active = slug

    def _end_session(self, ts, summary):
        record = dict(self.session)
        record["ended"] = ts
        record["summary"] = summary
        self.sessions.append(record)
        self.session = None

    def _op_session_end(self, event):
        if self.session is None:
            raise OpError("no active session")
        self._end_session(event["ts"], str(event.get("summary") or ""))

    def _op_diagnostic_done(self, event):
        self.subjects[self._subject_of(event)]["diagnostic_done"] = True

    def _op_profile(self, event):
        if event.get("remove"):
            needle = str(event["remove"]).lower()
            before = len(self.profile)
            self.profile = [p for p in self.profile if needle not in p["text"].lower()]
            if len(self.profile) == before:
                raise OpError("no profile entry matches %r" % needle)
            return
        text = str(event.get("text") or "").strip()
        if not text:
            raise OpError("profile needs text or remove")
        self.profile.append({"ts": event["ts"], "text": text})

    def _op_note(self, event):
        slug = self._subject_of(event)
        text = str(event.get("text") or "").strip()
        if not text:
            raise OpError("note needs text")
        if event.get("node"):
            self._need_node(event["node"])
        self.subjects[slug]["notes"].append({"ts": event["ts"], "node": event.get("node"), "text": text})

    def reach(self, root):
        depth = {root: 0}
        queue = [root]
        while queue:
            current = queue.pop(0)
            for child in self.children.get(current, []):
                if child not in depth:
                    depth[child] = depth[current] + 1
                    queue.append(child)
        return depth

    def walk(self, root):
        """Yield (event, node) in DFS order, 'enter' before children and 'exit' after, first visit only."""
        seen = {root}
        stack = [("exit", root), ("enter", root)]
        while stack:
            kind, current = stack.pop()
            yield kind, current
            if kind == "enter":
                for child in reversed(self.children.get(current, [])):
                    if child not in seen:
                        seen.add(child)
                        stack.append(("exit", child))
                        stack.append(("enter", child))

    def ring_items(self, root, ring, base=0):
        depth = self.reach(root)
        items = []
        for kind, node_id in self.walk(root):
            d = depth[node_id] + base
            if d > ring:
                continue
            node = self.nodes[node_id]
            if kind == "enter":
                if d < ring and not self.children.get(node_id) and not node["atomic"]:
                    items.append({"do": "expand", "node": node_id, "depth": d})
            else:
                need = required_level(d, ring)
                if self.progress[node_id]["level"] < need:
                    items.append({"do": "probe", "node": node_id, "level": need, "depth": d})
        return items

    def current_ring(self, root, start=0, base=0):
        depth = self.reach(root)
        limit = max(depth.values()) + base + MAX_LEVEL + 2
        ring = start
        while ring <= limit:
            items = self.ring_items(root, ring, base)
            if items:
                return ring, items
            ring += 1
        return None, []

    def subtree(self, root):
        return set(self.reach(root))

    def next_steps(self, slug, now=None):
        now = now or now_iso()
        subject = self.subjects[slug]
        nodes = self.reach(slug)
        steps = []
        pending = subject["pending"]
        if pending:
            steps.append(
                {
                    "do": "await",
                    "node": pending["node"],
                    "level": pending["level"],
                    "why": 'awaiting the answer to: "%s" (attempt %d)' % (pending["question"], pending.get("attempts", 1)),
                }
            )
        for node_id in nodes:
            for item in self.progress[node_id]["misconceptions"]:
                if item["open"]:
                    steps.append(
                        {
                            "do": "fix-misconception",
                            "node": node_id,
                            "level": max(1, min(MAX_LEVEL, self.progress[node_id]["level"] + 1)),
                            "why": "open misconception: %s" % item["text"],
                        }
                    )
        if not subject["diagnostic_done"]:
            candidates = [slug] + self.children.get(slug, [])[: DIAGNOSTIC_MAX - 1]
            for node_id in candidates:
                if not self.progress[node_id]["grades"]:
                    steps.append(
                        {
                            "do": "diagnose",
                            "node": node_id,
                            "level": 2,
                            "why": "placement: no evidence yet; ask, do not teach",
                        }
                    )
        for node_id in nodes:
            progress = self.progress[node_id]
            claim = progress["claimed"]
            if claim and claim["level"] > progress["level"]:
                graded_after = any(g["ts"] >= claim["ts"] for g in progress["grades"])
                if not graded_after:
                    steps.append(
                        {
                            "do": "verify-claim",
                            "node": node_id,
                            "level": claim["level"],
                            "why": "learner claims L%d; one probe at that level" % claim["level"],
                        }
                    )
        reviews_left = REVIEWS_PER_SESSION - (self.session["reviews"] if self.session else 0)
        if reviews_left > 0:
            due = []
            for node_id in nodes:
                progress = self.progress[node_id]
                if progress["due"] and parse_ts(progress["due"]) <= parse_ts(now):
                    level = progress["provisional"] or progress["level"]
                    if level >= 1 and not self._graded_this_session(progress):
                        due.append((progress["due"], node_id, level))
            for _, node_id, level in sorted(due)[:reviews_left]:
                steps.append(
                    {"do": "review", "node": node_id, "level": level, "why": "spaced review is due (no warning)"}
                )
        ring, items = self.current_ring(slug)
        focus = subject["focus"]
        if focus and focus in nodes:
            inside = self.subtree(focus)
            local = [item for item in items if item["node"] in inside]
            if not local:
                start = subject["focus_ring"]
                if start is None:
                    start = max(0, (ring if ring is not None else 0) - nodes[focus] + 1)
                local_ring, local_items = self.current_ring(focus, start=start)
                for item in local_items:
                    item["why"] = "deeper on focus %s (local ring %d)" % (focus, local_ring)
                local = local_items
            else:
                for item in local:
                    item["why"] = "focus %s, ring %d" % (focus, ring)
            steps.extend(local)
        for item in items:
            item.setdefault("why", "ring %d" % ring)
            steps.append(item)
        if not steps:
            steps.append({"do": "done", "node": slug, "level": MAX_LEVEL, "why": "every node is at L5 and atomic"})
        seen, unique = set(), []
        for step in steps:
            key = (step["do"], step["node"])
            if key not in seen:
                seen.add(key)
                unique.append(step)
        return unique, ring

    def recent_accuracy(self, slug, window=10):
        grades = []
        for node_id in self.reach(slug):
            grades.extend(g for g in self.progress[node_id]["grades"] if g["result"] != "skip")
        grades.sort(key=lambda g: g["ts"])
        recent = grades[-window:]
        if not recent:
            return None
        score = sum(1.0 if g["effective"] == "pass" else 0.5 if g["effective"] in ("assisted", "partial") else 0.0 for g in recent)
        return score / len(recent), len(recent)

    def pacing(self, slug):
        accuracy = self.recent_accuracy(slug)
        if not accuracy or accuracy[1] < 4:
            return None
        ratio, count = accuracy
        if ratio > 0.85:
            advice = "too easy: ask harder or deeper questions"
        elif ratio < 0.6:
            advice = "too hard: narrow the questions, scaffold, or step back a level"
        else:
            advice = "in the productive band"
        return "recent accuracy %d%% over %d answers (aim ~80%%): %s" % (round(ratio * 100), count, advice)

    def _graded_this_session(self, progress):
        if self.session is None:
            return False
        return any(g.get("sid") == self.session["sid"] for g in progress["grades"])

    def confirmed(self, node_id):
        progress = self.progress[node_id]
        level = progress["level"]
        if level < 1:
            return False
        credits = [g for g in progress["grades"] if g["effective"] == "pass" and g["level"] >= level]
        for i, first in enumerate(credits):
            for second in credits[i + 1 :]:
                if hours_between(first["ts"], second["ts"]) >= CONFIRM_GAP_HOURS:
                    return True
        return False

    def subjects_of(self, node_id):
        return [slug for slug in self.subjects if self._reachable(slug, node_id)]

    def render_tree(self, slug, learner=False, max_lines=None, now=None):
        now = now or now_iso()
        subject = self.subjects[slug]
        depth = self.reach(slug)
        ring, _ = self.current_ring(slug)
        pending = subject["pending"]
        rows = []
        seen = set()

        def visit(node_id, prefix, connector, child_prefix):
            node = self.nodes[node_id]
            progress = self.progress[node_id]
            label = short(node["title"], 60) if learner else "%s [%s]" % (short(node["title"], 44), node_id)
            if node_id in seen:
                rows.append((prefix + connector + label + "  ⇄ shown above", ""))
                return
            seen.add(node_id)
            marks = []
            if self.confirmed(node_id):
                marks.append("✓")
            if progress["provisional"]:
                marks.append("L%d pending recall" % progress["provisional"] if learner else "↑%d?" % progress["provisional"])
            need = required_level(depth[node_id], ring) if ring is not None else 0
            if progress["level"] < need:
                marks.append("next: L%d" % need)
            if subject["focus"] == node_id:
                marks.append("◎ focus")
            if not learner:
                if pending and pending["node"] == node_id:
                    marks.append("? asked L%d" % pending["level"])
                if any(m["open"] for m in progress["misconceptions"]):
                    marks.append("! misconception")
                if progress["due"] and parse_ts(progress["due"]) <= parse_ts(now):
                    marks.append("review due")
                if not self.children.get(node_id) and not node["atomic"]:
                    marks.append("+expandable")
                if not node["verified"]:
                    marks.append("~unverified")
                if progress["claimed"] and progress["claimed"]["level"] > progress["level"]:
                    marks.append("claims L%d" % progress["claimed"]["level"])
            right = "%s L%d %s" % (bar(progress["level"]), progress["level"], " ".join(marks))
            rows.append((prefix + connector + label, right.rstrip()))
            kids = self.children.get(node_id, [])
            for index, child in enumerate(kids):
                last = index == len(kids) - 1
                visit(child, child_prefix, "└─ " if last else "├─ ", child_prefix + ("   " if last else "│  "))

        old_limit = sys.getrecursionlimit()
        sys.setrecursionlimit(max(old_limit, 10000))
        try:
            visit(slug, "", "", "")
        finally:
            sys.setrecursionlimit(old_limit)
        width = min(80, max(len(left) for left, _ in rows)) + 2
        lines = []
        for left, right in rows:
            lines.append((left.ljust(width) + right).rstrip() if right else left)
        total = len(depth)
        overall = sum(self.progress[n]["level"] for n in depth) * 100 // (MAX_LEVEL * total)
        if ring is None:
            ring_text = "all rings complete"
        else:
            met = sum(
                1 for n, d in depth.items() if d <= ring and self.progress[n]["level"] >= required_level(d, ring)
            )
            inside = sum(1 for d in depth.values() if d <= ring)
            needs = ", ".join("depth %d → L%d" % (d, required_level(d, ring)) for d in range(0, min(ring, 5) + 1))
            ring_text = "ring %d: %d/%d nodes at target (%s)" % (ring, met, inside, needs)
        header = "%s · overall %s %d%% · %s" % (subject["title"], bar(round(overall / 20)), overall, ring_text)
        if max_lines and len(lines) > max_lines:
            hidden = len(lines) - max_lines
            lines = lines[:max_lines] + ["… %d more lines (run tree)" % hidden]
        return header + "\n" + "\n".join(lines)

    def describe_step(self, step):
        node = self.nodes.get(step["node"], {"title": step["node"]})
        level = step.get("level")
        verb = {
            "await": "wait for and grade the answer on",
            "fix-misconception": "repair misconception on",
            "diagnose": "diagnostic probe",
            "verify-claim": "verify claim on",
            "review": "spaced review of",
            "probe": "probe/teach",
            "expand": "expand (add 2-6 children to)",
            "done": "nothing left in",
        }[step["do"]]
        target = " at L%d (%s)" % (level, LEVEL_NAMES[level]) if level and step["do"] not in ("expand", "done") else ""
        if step["do"] == "expand":
            target = " for depth %d" % (step["depth"] + 1)
        now_level = self.progress[step["node"]]["level"] if step["node"] in self.progress else 0
        return "%s %s [%s]%s, now L%d — %s" % (verb, short(node["title"], 60), step["node"], target, now_level, step.get("why", ""))

    def node_detail(self, node_id, grades=5):
        node = self.nodes[node_id]
        progress = self.progress[node_id]
        lines = ["%s [%s] · L%d %s%s" % (node["title"], node_id, progress["level"], LEVEL_NAMES[progress["level"]], " ✓ confirmed" if self.confirmed(node_id) else "")]
        if node["summary"]:
            lines.append("summary: " + node["summary"])
        for point in node["key_points"]:
            lines.append("  key point: " + point)
        for source in node["sources"]:
            lines.append("  source: " + source)
        if not node["verified"]:
            lines.append("  ~ unverified: check the sources before asserting anything about this node")
        if node["parents"]:
            lines.append("parents: " + ", ".join(node["parents"]))
        if self.children.get(node_id):
            lines.append("children: " + ", ".join(self.children[node_id]))
        if progress["provisional"]:
            lines.append("provisional L%d: passed with help or right after teaching; re-probe in a later session" % progress["provisional"])
        if progress["claimed"]:
            lines.append("claimed L%d at %s" % (progress["claimed"]["level"], progress["claimed"]["ts"]))
        if progress["due"]:
            lines.append("review due %s (interval %.1f d)" % (progress["due"], progress["interval"]))
        for item in progress["misconceptions"]:
            lines.append("  %s misconception: %s" % ("OPEN" if item["open"] else "fixed", item["text"]))
        for taught in progress["taught"][-3:]:
            lines.append("  taught %s: %s" % (taught["ts"], short(taught["note"], 160)))
        for grade in progress["grades"][-grades:]:
            extra = " missed: " + "; ".join(grade["missed"]) if grade["missed"] else ""
            lines.append(
                '  %s L%d %s%s: "%s"%s'
                % (
                    grade["ts"],
                    grade["level"],
                    grade["result"],
                    " (counted as assisted)" if grade["effective"] == "assisted" else "",
                    short(grade["evidence"], 200),
                    extra,
                )
            )
        return "\n".join(lines)

    def brief(self, slug, home):
        now = now_iso()
        subject = self.subjects[slug]
        steps, _ = self.next_steps(slug, now)
        out = ["UNDERSTAND RESUME BRIEFING (rebuilt from the log; trust this over memory)"]
        out.append("subject %s: %s [%s]" % (slug, subject["title"], subject["kind"]))
        out.append("cli: " + cli_command(home))
        if subject["goal"]:
            out.append("goal: " + subject["goal"])
        for source in subject["sources"]:
            out.append("source: " + source)
        if self.session and self.session["subject"] == slug:
            out.append(
                "session %s active since %s, %d events, %d reviews"
                % (self.session["sid"], self.session["started"], self.session["events"], self.session["reviews"])
            )
        else:
            out.append("no active session for this subject: start one with session_start")
        previous = [s for s in self.sessions if s["subject"] == slug and s.get("summary")]
        if previous:
            out.append("last session summary: " + short(previous[-1]["summary"], 400))
        if self.profile:
            out.append("learner profile (apply these):")
            out.extend("  - " + p["text"] for p in self.profile[-15:])
        for note in subject["notes"][-5:]:
            out.append("note: " + short(note["text"], 200))
        out.append("")
        out.append(self.render_tree(slug, max_lines=BRIEF_TREE_LINES, now=now))
        pacing = self.pacing(slug)
        if pacing:
            out.append(pacing)
        retry = subject.get("retry")
        if retry and not subject["pending"]:
            out.append(
                "last answer on %s was not a pass (attempt %d): ask a narrower question; after attempt 3, explain briefly,"
                " record teach, then re-test from another angle" % (retry["node"], retry["attempts"])
            )
        out.append("")
        out.append("next steps:")
        out.extend("  %d. %s" % (i + 1, self.describe_step(s)) for i, s in enumerate(steps[:4]))
        detail_ids = []
        if subject["pending"]:
            detail_ids.append(subject["pending"]["node"])
        if steps and steps[0]["node"] not in detail_ids and steps[0]["node"] in self.nodes:
            detail_ids.append(steps[0]["node"])
        for node_id in detail_ids:
            out.append("")
            out.append(self.node_detail(node_id, grades=3))
        out.append("")
        out.append(
            "protocol: one question per message, then stop. Grade every answer against the key points and"
            " record it with apply (grade, plus ask for the next question) before replying. Never give credit"
            " the log does not show. Read sources before asserting facts about unverified nodes."
        )
        out.append(marker(slug, home))
        return "\n".join(out)


def marker(slug, home):
    return "[understand subject=%s home=%s]" % (slug, Path(home).expanduser().as_posix())


def cli_command(home):
    return 'python3 "%s" --home "%s"' % (Path(__file__).resolve().as_posix(), Path(home).expanduser().as_posix())


def load(store):
    events, problems = store.read()
    state = State.fold(events)
    state.warnings = problems + state.warnings
    state.seen = len(events)
    state.newest = str(events[-1].get("ts", "")) if events else ""
    return state


def note_open_session(store, state):
    """Keep this computer's list of open sessions current, so hooks can skip normal work."""
    path = local_dir() / SESSIONS_NAME
    try:
        sessions = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sessions = {}
    if not isinstance(sessions, dict):
        sessions = {}
    key = str(store.home.resolve())
    if state.session:
        sessions[key] = {"subject": state.session["subject"], "last": parse_ts(state.session["last"]).timestamp()}
    else:
        sessions.pop(key, None)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
        temp.write_text(json.dumps(sessions, indent=1), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        pass


def read_ops(args):
    if args.json:
        raw = args.json
    elif args.file and args.file != "-":
        raw = Path(args.file).read_text(encoding="utf-8")
    else:
        raw = sys.stdin.read()
    data = json.loads(raw)
    if isinstance(data, dict) and "ops" in data:
        data = data["ops"]
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not all(isinstance(op, dict) for op in data):
        raise OpError('expected an op object, a list of ops or {"ops": [...]}')
    return data


def new_sid(state, ts):
    base = "s" + re.sub(r"[^0-9T]", "", ts)[:15]
    taken = {s["sid"] for s in state.sessions} | ({state.session["sid"]} if state.session else set())
    sid, suffix = base, 2
    while sid in taken:
        sid = "%s-%d" % (base, suffix)
        suffix += 1
    return sid


def cmd_apply(store, args):
    ops = read_ops(args)
    if not store.exists():
        store.init()
        print("initialised store at %s" % store.home)
    with store.lock():
        state = load(store)
        state.changes = []
        events = []
        for index, op in enumerate(ops):
            stamp = max(now_iso(), state.newest)
            event = {"v": SCHEMA, "ts": stamp}
            event.update(op)
            event["ts"] = stamp
            event["seen"] = state.seen + index
            event["sid"] = state.session["sid"] if state.session else None
            if event.get("op") == "session_start":
                event["new_sid"] = new_sid(state, event["ts"])
                event.setdefault("agent_session", os.environ.get("UNDERSTAND_AGENT_SESSION") or os.environ.get("CODEX_THREAD_ID") or None)
                event["tool"] = TOOL_VERSION
                event.setdefault("cwd", os.getcwd())
            try:
                state.apply(event, strict=True)
            except OpError as exc:
                raise OpError("op %d (%s) rejected, nothing written: %s" % (index + 1, op.get("op"), exc))
            events.append(event)
        store.append(events)
    note_open_session(store, state)
    print("recorded %d op(s)" % len(events))
    for change in state.changes:
        print("  " + change)
    if any(e["op"] == "session_end" for e in events):
        store.snapshot("understand: session end %s" % (state.active or ""))
    slug = state.active
    if slug and slug in state.subjects:
        steps, _ = state.next_steps(slug)
        print("next: " + state.describe_step(steps[0]))
        print(marker(slug, store.home))


def pick_subject(state, wanted):
    slug = wanted or state.active
    if not slug:
        raise OpError("no subject yet: create one with apply {\"op\": \"subject\", ...}")
    if slug not in state.subjects:
        raise OpError("unknown subject %r%s" % (slug, state._suggest(slug)))
    return slug


def cmd_tree(store, args):
    state = load(store)
    slug = pick_subject(state, args.subject)
    print(state.render_tree(slug, learner=args.learner))
    if not args.learner:
        print(marker(slug, store.home))


def cmd_next(store, args):
    state = load(store)
    slug = pick_subject(state, args.subject)
    steps, _ = state.next_steps(slug)
    if args.json:
        print(json.dumps(steps[: args.n], indent=1))
        return
    for i, step in enumerate(steps[: args.n]):
        print("%d. %s" % (i + 1, state.describe_step(step)))
    print(marker(slug, store.home))


def cmd_brief(store, args):
    state = load(store)
    slug = pick_subject(state, args.subject)
    print(state.brief(slug, store.home))


def cmd_show(store, args):
    state = load(store)
    state._need_node(args.node)
    print(state.node_detail(args.node, grades=args.grades))
    print("in subjects: " + ", ".join(state.subjects_of(args.node)))


def cmd_find(store, args):
    state = load(store)
    words = [w for w in re.split(r"\W+", args.query.lower()) if w]
    scored = []
    for node_id, node in state.nodes.items():
        hay = " ".join([node_id, node["title"], node["summary"], " ".join(node["key_points"])]).lower()
        score = sum(hay.count(w) for w in words) + (3 if args.query.lower() in hay else 0)
        if score:
            scored.append((-score, node_id))
    if not scored:
        print("no match; a new node is fine")
    for _, node_id in sorted(scored)[:12]:
        node = state.nodes[node_id]
        print(
            "%s [%s] L%d · in %s · %s"
            % (node["title"], node_id, state.progress[node_id]["level"], ", ".join(state.subjects_of(node_id)) or "-", short(node["summary"], 90))
        )


def cmd_subjects(store, args):
    state = load(store)
    if not state.subjects:
        print("no subjects yet")
    for slug, subject in state.subjects.items():
        depth = state.reach(slug)
        ring, _ = state.current_ring(slug)
        active = " (active session)" if state.session and state.session["subject"] == slug else ""
        print(
            "%s%s · %s · %d nodes · ring %s%s"
            % ("* " if slug == state.active else "  ", slug, subject["title"], len(depth), "done" if ring is None else ring, active)
        )


def cmd_log(store, args):
    events, problems = store.read()
    for event in events[-args.n :]:
        body = {k: v for k, v in event.items() if k not in ("v", "ts", "sid", "op")}
        print("%s %s %s" % (event.get("ts"), event.get("op"), short(json.dumps(body, ensure_ascii=False), 220)))
    for problem in problems:
        print("! " + problem)


def cmd_doctor(store, args):
    if not store.exists():
        print("no store at %s (it is created on the first apply)" % store.home)
        return
    state = load(store)
    reachable = set()
    for slug in state.subjects:
        reachable |= state.subtree(slug)
    orphans = sorted(set(state.nodes) - reachable)
    no_points = sorted(n for n, node in state.nodes.items() if not node["key_points"] and node["kind"] != "subject")
    unverified = sorted(n for n, node in state.nodes.items() if not node["verified"])
    print("store %s: %d events, %d nodes, %d subjects" % (store.home, state.count, len(state.nodes), len(state.subjects)))
    for warning in state.warnings:
        print("! " + warning)
    if orphans:
        print("orphans (no subject reaches them): " + ", ".join(orphans))
    if no_points:
        print("nodes without key points (grading has no answer key): " + ", ".join(no_points))
    if unverified:
        print("unverified nodes: " + ", ".join(unverified))
    if not (state.warnings or orphans or no_points):
        print("ok")


def scan_transcript(path, limit):
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    chunk = 256 * 1024
    end = size
    tail = b""
    with open(path, "rb") as handle:
        while end > 0 and size - end < limit:
            start = max(0, end - chunk)
            handle.seek(start)
            data = handle.read(end - start) + tail[:400]
            found = last_marker(data.decode("utf-8", errors="ignore"))
            if found:
                return found
            tail = data
            end = start
    return None


def same_dir(a, b):
    try:
        return bool(a and b) and os.path.realpath(a) == os.path.realpath(b)
    except (TypeError, ValueError):
        return False


def last_marker(text):
    matches = list(MARKER_RE.finditer(text or ""))
    if not matches:
        return None
    return matches[-1].group(1), matches[-1].group(2).replace("\\\\", "\\").strip()


def normalize_payload(payload):
    """Map Antigravity's camelCase hook input onto the Claude Code / Codex field names."""
    if "hookEventName" not in payload:
        return payload, "claude"
    paths = payload.get("workspacePaths") or [None]
    return {
        "hook_event_name": {"PreInvocation": "UserPromptSubmit"}.get(payload["hookEventName"], payload["hookEventName"]),
        "session_id": payload.get("conversationId"),
        "transcript_path": payload.get("transcriptPath"),
        "cwd": payload.get("cwd") or paths[0],
        "prompt": payload.get("lastUserInput"),
        "source": "startup",
    }, "antigravity"


def first_time_for_prompt(payload):
    """Antigravity's PreInvocation fires before every model call, so remind once per user message."""
    path = local_dir() / "hook-state.json"
    try:
        seen = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = {}
    key = str(payload.get("session_id"))
    digest = hashlib.sha1(str(payload.get("prompt")).encode("utf-8")).hexdigest()[:16]
    if seen.get(key) == digest:
        return False
    seen[key] = digest
    if len(seen) > 200:
        seen = dict(list(seen.items())[-100:])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(seen), encoding="utf-8")
    return True


def hook_target(payload):
    """Find the tutoring session this agent session belongs to: the agent-session binding,
    then the marker in the transcript, then, only when neither exists (SessionStart only,
    so inexact), the recent session started from the same directory. A transcript without
    the marker, or a session bound to another agent session, is ordinary work."""
    session_id = payload.get("session_id") or ""
    event = payload.get("hook_event_name", "")
    store = Store(default_home())
    state = load(store) if store.exists() else None
    if state and session_id in state.bindings:
        return store, state, state.bindings[session_id], True
    transcript = payload.get("transcript_path")
    found = last_marker(payload.get("transcript_text"))
    if not found and transcript:
        found = scan_transcript(transcript, HOOK_SCAN_BYTES.get(event, 1024 * 1024))
    if found:
        slug, found_home = found
        marked = Store(found_home)
        if marked.exists():
            marked_state = load(marked)
            if slug in marked_state.subjects:
                return marked, marked_state, slug, True
    if transcript and Path(transcript).is_file():
        return None
    if state and event == "SessionStart" and state.session and not state.session.get("agent_session"):
        session = state.session
        recent = hours_between(session["last"], now_iso()) < ACTIVE_HOURS
        if recent and same_dir(session.get("cwd"), payload.get("cwd")):
            return store, state, session["subject"], False
    return None


def emit_context(event, text, flavor="claude"):
    if flavor == "antigravity":
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]}))
        return
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}))


def cmd_hook(store, args):
    run_hook(sys.stdin.read())


def run_hook(raw):
    try:
        payload, flavor = normalize_payload(json.loads(raw or "{}"))
        event = payload.get("hook_event_name", "")
        session_id = re.sub(r"[^A-Za-z0-9_-]", "", str(payload.get("session_id") or ""))
        env_file = os.environ.get("CLAUDE_ENV_FILE")
        if event == "SessionStart" and env_file and session_id:
            with open(env_file, "a", encoding="utf-8") as handle:
                handle.write("export UNDERSTAND_AGENT_SESSION=%s\n" % session_id)
        target = hook_target(payload)
        if not target:
            return
        target_store, state, slug, exact = target
        session = state.session
        if not session or session["subject"] != slug:
            return
        if event == "SessionStart" and payload.get("source") in ("compact", "resume"):
            if exact:
                lead = "A Socratic tutoring session from the understand skill was running in this conversation. Resume it from this briefing, not from the summary:"
            else:
                lead = (
                    "If this conversation was running a Socratic tutoring session with the understand skill,"
                    " resume it from this briefing, not from the summary. Otherwise ignore this note:"
                )
            emit_context(event, lead + "\n\n" + state.brief(slug, target_store.home), flavor)
        elif event == "UserPromptSubmit" and hours_between(session["last"], now_iso()) < ACTIVE_HOURS:
            if flavor == "antigravity" and not first_time_for_prompt(payload):
                return
            pending = state.subjects[slug]["pending"]
            text = "[understand] tutoring %s is active." % slug
            if pending:
                text += ' This message likely answers [%s L%d]: "%s".' % (pending["node"], pending["level"], short(pending["question"], 200))
            text += (
                " Grade it and record it with apply before replying; one question per message;"
                " if your context was summarised or you are unsure of state, first run: %s brief %s"
                % (cli_command(target_store.home), slug)
            )
            emit_context(event, text, flavor)
    except Exception as exc:  # a hook must never break the agent's turn
        try:
            local_dir().mkdir(parents=True, exist_ok=True)
            with (local_dir() / "hook-errors.log").open("a", encoding="utf-8") as handle:
                handle.write("%s %r\n" % (now_iso(), exc))
        except OSError:
            pass


def git_run(home, *args, timeout=120, check=True):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        run = subprocess.run(["git", "-C", str(home)] + list(args), capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise OpError("git %s timed out after %d s" % (args[0], timeout))
    if check and run.returncode:
        raise OpError("git %s failed: %s" % (args[0], (run.stderr or run.stdout).strip()[-400:]))
    return run


def remote_url(store):
    if not (store.home / ".git").exists():
        return None
    run = git_run(store.home, "remote", "get-url", "origin", check=False)
    return run.stdout.strip() if run.returncode == 0 else None


def commit_all(store, message):
    git_run(store.home, "add", "-A")
    if git_run(store.home, "diff", "--cached", "--quiet", check=False).returncode:
        git_run(store.home, *(git_identity(store.home) + ["commit", "-q", "-m", message]))


def remote_branch(store, local):
    """The remote branch to follow, or None while the remote is still empty."""
    heads = [line.split("refs/heads/", 1)[1] for line in git_run(store.home, "ls-remote", "--heads", "origin").stdout.splitlines()]
    if not heads or local in heads:
        return local if heads else None
    if len(heads) > 1:
        raise OpError("the remote has several branches and none is %s" % local)
    return heads[0]


def combine_with_fetched(store):
    """Each computer only adds its own log file, so a rebase never conflicts. Two stores that
    grew apart before their first sync have no shared history and are merged once instead."""
    if git_run(store.home, "merge-base", "HEAD", "FETCH_HEAD", check=False).returncode:
        if store.legacy.exists():
            git_run(store.home, "mv", LOG_NAME, "%s/%s-legacy.jsonl" % (LOGS_DIR, device_id()))
            commit_all(store, "understand: keep %s's older log" % device_id())
        merge = ["merge", "-q", "--no-edit", "--allow-unrelated-histories", "-X", "ours", "FETCH_HEAD"]
        git_run(store.home, *(git_identity(store.home) + merge))
        return
    rebase = git_run(store.home, *(git_identity(store.home) + ["rebase", "-q", "FETCH_HEAD"]), check=False)
    if rebase.returncode:
        git_run(store.home, "rebase", "--abort", check=False)
        raise OpError("could not combine with the remote: %s" % (rebase.stderr or rebase.stdout).strip()[-400:])


def setup_remote(store, url):
    home = store.home
    if not store.exists() and not (home.exists() and any(home.iterdir())):
        home.parent.mkdir(parents=True, exist_ok=True)
        cloned = subprocess.run(["git", "clone", "-q", url, str(home)], capture_output=True, text=True, timeout=300,
                                env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
        if cloned.returncode:
            raise OpError("git clone failed: %s" % cloned.stderr.strip()[-400:])
    elif not store.exists():
        raise OpError("%s is not empty and is not an understand store" % home)
    store.init(git=not (home / ".git").exists())
    if not (home / ".gitignore").exists():
        (home / ".gitignore").write_text(".lock\n", encoding="utf-8")
    current = remote_url(store)
    if current and current != url:
        raise OpError("this store already syncs with another remote (git -C %s remote -v)" % home)
    if not current:
        git_run(home, "remote", "add", "origin", url)


def cmd_sync(store, args):
    if args.remote:
        setup_remote(store, args.remote)
    if not store.exists() or not remote_url(store):
        print("sync is off for %s, so progress stays on this computer. To continue on other computers, "
              "create an empty private git repository and run: %s sync --remote <its url>" % (store.home, cli_command(store.home)))
        return
    with store.lock():
        before = len(store.read()[0])
        commit_all(store, "understand: %s" % device_id())
        local = git_run(store.home, "symbolic-ref", "--short", "HEAD").stdout.strip()
        for attempt in (1, 2):
            branch = remote_branch(store, local)
            if branch:
                git_run(store.home, "fetch", "-q", "origin", branch)
                combine_with_fetched(store)
            pushed = git_run(store.home, "push", "-q", "origin", "HEAD:%s" % (branch or local), check=attempt == 2)
            if pushed.returncode == 0:
                break
        state = load(store)
    note_open_session(store, state)
    arrived = len(store.read()[0]) - before
    print("synced: %d event(s) arrived from other computers, and this computer's events are on the remote" % arrived)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="understand", description="Persistent understanding tree for Socratic tutoring.")
    parser.add_argument("--home", help="store directory (default $UNDERSTAND_HOME or ~/.understand)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init", help="create the store")
    p.add_argument("--git", action="store_true", help="also git-init the store and snapshot on session_end")
    p = sub.add_parser("apply", help="apply JSON ops atomically (stdin, --file or --json)")
    p.add_argument("--file")
    p.add_argument("--json")
    for name in ("tree", "next", "brief"):
        p = sub.add_parser(name)
        p.add_argument("subject", nargs="?")
        if name == "tree":
            p.add_argument("--learner", action="store_true", help="hide ids and tutor-only markers")
        if name == "next":
            p.add_argument("-n", type=int, default=3)
            p.add_argument("--json", action="store_true")
    p = sub.add_parser("show")
    p.add_argument("node")
    p.add_argument("--grades", type=int, default=10)
    p = sub.add_parser("find")
    p.add_argument("query")
    sub.add_parser("subjects")
    p = sub.add_parser("log")
    p.add_argument("-n", type=int, default=30)
    sub.add_parser("doctor")
    sub.add_parser("hook", help="hook entrypoint without the fast exit in hook.py (reads hook JSON on stdin)")
    p = sub.add_parser("sync", help="share progress with your other computers through a private git remote")
    p.add_argument("--remote", help="set up syncing with this git URL (an empty private repository the first time)")
    args = parser.parse_args(argv)
    store = Store(args.home or default_home())
    if args.cmd == "hook":
        cmd_hook(store, args)
        return 0
    if args.cmd == "init":
        store.init(git=args.git)
        print("store ready at %s" % store.home)
        return 0
    if args.cmd == "sync":
        try:
            cmd_sync(store, args)
        except OpError as exc:
            print("sync failed, progress is safe on this computer: %s" % exc, file=sys.stderr)
            return 2
        return 0
    if args.cmd != "apply" and args.cmd != "doctor" and not store.exists():
        print("no store at %s yet: the first apply creates it" % store.home, file=sys.stderr)
        return 1
    handlers = {
        "apply": cmd_apply,
        "tree": cmd_tree,
        "next": cmd_next,
        "brief": cmd_brief,
        "show": cmd_show,
        "find": cmd_find,
        "subjects": cmd_subjects,
        "log": cmd_log,
        "doctor": cmd_doctor,
    }
    try:
        handlers[args.cmd](store, args)
    except (OpError, json.JSONDecodeError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
