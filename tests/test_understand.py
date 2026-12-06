import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "understand" / "scripts" / "understand.py"
spec = importlib.util.spec_from_file_location("understand", SCRIPT)
ut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ut)

DAY1 = "2026-01-01T10:00:00+00:00"
DAY1_LATER = "2026-01-01T11:00:00+00:00"
DAY3 = "2026-01-03T10:00:00+00:00"


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "store"
        self.env = {}
        self._saved = {k: os.environ.get(k) for k in ("UNDERSTAND_NOW", "UNDERSTAND_HOME", "UNDERSTAND_AGENT_SESSION", "CLAUDE_ENV_FILE", "UNDERSTAND_DEVICE", "UNDERSTAND_LOCAL", "CODEX_THREAD_ID")}
        os.environ["UNDERSTAND_HOME"] = str(self.home)
        os.environ["UNDERSTAND_DEVICE"] = "laptop"
        os.environ["UNDERSTAND_LOCAL"] = str(Path(self.tmp.name) / "local")
        os.environ.pop("UNDERSTAND_AGENT_SESSION", None)
        os.environ.pop("CLAUDE_ENV_FILE", None)
        os.environ.pop("CODEX_THREAD_ID", None)
        self.at(DAY1)

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def at(self, ts):
        os.environ["UNDERSTAND_NOW"] = ts

    def run_cli(self, *argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        old_stdin = ut.sys.stdin
        if stdin is not None:
            ut.sys.stdin = io.StringIO(stdin)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ut.main(list(argv))
        finally:
            ut.sys.stdin = old_stdin
        return code, out.getvalue(), err.getvalue()

    def apply(self, *ops):
        code, out, err = self.run_cli("apply", "--json", json.dumps(list(ops)))
        self.assertEqual(code, 0, err)
        return out

    def state(self):
        return ut.load(ut.Store(self.home))

    def seed(self):
        self.apply(
            {"op": "subject", "slug": "pr-1", "title": "PR 1", "key_points": ["moves cache"]},
            {"op": "node", "id": "a", "title": "A", "parent": "pr-1", "key_points": ["a1"]},
            {"op": "node", "id": "b", "title": "B", "parent": "pr-1", "key_points": ["b1"]},
            {"op": "session_start", "subject": "pr-1"},
        )


class LevelRules(unittest.TestCase):
    def test_pass_jumps_to_probed_level(self):
        self.assertEqual(ut.next_level(0, 4, "pass"), 4)

    def test_assisted_and_partial_rise_one_step_at_most(self):
        self.assertEqual(ut.next_level(0, 3, "assisted"), 1)
        self.assertEqual(ut.next_level(1, 3, "partial"), 2)
        self.assertEqual(ut.next_level(3, 3, "partial"), 3)

    def test_fail_at_or_below_held_level_drops_below_it(self):
        self.assertEqual(ut.next_level(4, 2, "fail"), 1)
        self.assertEqual(ut.next_level(1, 3, "fail"), 1)

    def test_rings_add_depth_and_raise_shallower_layers(self):
        self.assertEqual([ut.required_level(d, 0) for d in range(3)], [2, 0, 0])
        self.assertEqual([ut.required_level(d, 2) for d in range(4)], [4, 3, 2, 0])
        self.assertEqual(ut.required_level(0, 9), 5)


class ApplyAndFold(Harness):
    def test_rejected_op_writes_nothing(self):
        self.seed()
        before = ut.Store(self.home).log.read_text()
        code, _, err = self.run_cli(
            "apply", "--json", json.dumps([{"op": "note", "text": "ok"}, {"op": "grade", "node": "nope", "level": 2, "result": "pass", "evidence": "x"}])
        )
        self.assertEqual(code, 2)
        self.assertIn("nothing written", err)
        self.assertEqual(ut.Store(self.home).log.read_text(), before)

    def test_grade_requires_learner_evidence(self):
        self.seed()
        code, _, err = self.run_cli("apply", "--json", json.dumps({"op": "grade", "node": "a", "level": 2, "result": "pass"}))
        self.assertEqual(code, 2)
        self.assertIn("evidence", err)

    def test_cycle_is_rejected(self):
        self.seed()
        self.apply({"op": "node", "id": "a1", "title": "A1", "parent": "a"})
        code, _, err = self.run_cli("apply", "--json", json.dumps({"op": "link", "child": "a", "parent": "a1"}))
        self.assertEqual(code, 2)
        self.assertIn("cycle", err)

    def test_torn_last_line_is_skipped_and_next_append_starts_clean(self):
        self.seed()
        with ut.Store(self.home).log.open("a") as handle:
            handle.write('{"op": "note", "ts": "broken')
        self.apply({"op": "note", "text": "after crash"})
        state = self.state()
        self.assertEqual(state.subjects["pr-1"]["notes"][-1]["text"], "after crash")
        self.assertTrue(any("skipped" in w for w in state.warnings))

    def test_teaching_defers_credit_to_a_later_session(self):
        self.seed()
        self.apply(
            {"op": "teach", "node": "a", "note": "explained a1"},
            {"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "a1 because..."},
        )
        progress = self.state().progress["a"]
        self.assertEqual(progress["level"], 1)
        self.assertEqual(progress["provisional"], 2)
        self.assertEqual(progress["due"], "2026-01-02T10:00:00+00:00")
        self.at(DAY3)
        self.apply(
            {"op": "session_start", "subject": "pr-1"},
            {"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "a1 again, unaided"},
        )
        progress = self.state().progress["a"]
        self.assertEqual(progress["level"], 2)
        self.assertIsNone(progress["provisional"])

    def test_confirmation_needs_two_credited_passes_hours_apart(self):
        self.seed()
        self.apply({"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "x"})
        self.at(DAY1_LATER)
        self.apply({"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "y"})
        self.assertFalse(self.state().confirmed("a"))
        self.at(DAY3)
        self.apply({"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "z"})
        self.assertTrue(self.state().confirmed("a"))

    def test_same_day_passes_do_not_inflate_the_interval(self):
        self.seed()
        self.apply({"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "x"})
        self.apply({"op": "grade", "node": "a", "level": 3, "result": "pass", "evidence": "y"})
        self.assertEqual(self.state().progress["a"]["interval"], 1.0)

    def test_pending_question_clears_on_grade_and_counts_attempts(self):
        self.seed()
        self.apply({"op": "ask", "node": "a", "level": 2, "question": "Why A?"})
        self.assertEqual(self.state().subjects["pr-1"]["pending"]["node"], "a")
        self.apply(
            {"op": "grade", "node": "a", "level": 2, "result": "fail", "evidence": "dunno"},
            {"op": "ask", "node": "a", "level": 1, "question": "What does A touch?"},
        )
        self.assertEqual(self.state().subjects["pr-1"]["pending"]["attempts"], 2)

    def test_claims_never_raise_levels(self):
        self.seed()
        self.apply({"op": "claim", "node": "b", "level": 4})
        state = self.state()
        self.assertEqual(state.progress["b"]["level"], 0)
        steps, _ = state.next_steps("pr-1")
        self.assertIn(("verify-claim", "b"), [(s["do"], s["node"]) for s in steps])


class NextSteps(Harness):
    def steps(self):
        steps, ring = self.state().next_steps("pr-1")
        return [(s["do"], s["node"], s.get("level")) for s in steps], ring

    def test_diagnostic_comes_first_then_parts_before_the_whole(self):
        self.seed()
        steps, ring = self.steps()
        self.assertEqual(steps[0], ("diagnose", "pr-1", 2))
        self.apply({"op": "diagnostic_done"}, {"op": "grade", "node": "pr-1", "level": 2, "result": "pass", "evidence": "gist"})
        steps, ring = self.steps()
        self.assertEqual(ring, 1)
        self.assertEqual(steps[:3], [("probe", "a", 2), ("probe", "b", 2), ("probe", "pr-1", 3)])

    def test_next_ring_asks_for_expansion_of_unexpanded_parts(self):
        self.seed()
        self.apply(
            {"op": "diagnostic_done"},
            {"op": "grade", "node": "pr-1", "level": 3, "result": "pass", "evidence": "x"},
            {"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "x"},
            {"op": "grade", "node": "b", "level": 2, "result": "pass", "evidence": "x"},
            {"op": "node", "id": "b", "atomic": True},
        )
        steps, ring = self.steps()
        self.assertEqual(ring, 2)
        self.assertEqual(steps[0], ("expand", "a", None))
        self.assertNotIn(("expand", "b", None), steps)

    def test_focus_goes_deeper_locally_once_the_global_ring_is_met(self):
        self.seed()
        self.apply(
            {"op": "diagnostic_done"},
            {"op": "grade", "node": "pr-1", "level": 2, "result": "pass", "evidence": "x"},
            {"op": "node", "id": "a2", "title": "A2", "parent": "a"},
            {"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "x"},
            {"op": "focus", "node": "a"},
        )
        steps, ring = self.steps()
        self.assertEqual(ring, 1)
        self.assertEqual(steps[0], ("probe", "a2", 2))

    def test_reviews_surface_when_due_and_are_capped_per_session(self):
        self.seed()
        self.apply(
            {"op": "diagnostic_done"},
            {"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "x"},
            {"op": "session_end", "summary": "day one"},
        )
        self.at(DAY3)
        self.apply({"op": "session_start", "subject": "pr-1"})
        steps, _ = self.steps()
        self.assertIn(("review", "a", 2), steps)


class Rendering(Harness):
    def test_tree_and_brief_mention_state_and_marker(self):
        self.seed()
        self.apply({"op": "ask", "node": "a", "level": 2, "question": "Why A?"})
        code, out, _ = self.run_cli("brief")
        self.assertEqual(code, 0)
        self.assertIn("UNDERSTAND RESUME BRIEFING", out)
        self.assertIn('awaiting the answer to: "Why A?"', out)
        self.assertIn("key point: a1", out)
        self.assertIn("[understand subject=pr-1 home=%s]" % self.home.as_posix(), out)
        code, learner, _ = self.run_cli("tree", "--learner")
        self.assertNotIn("[a]", learner)
        self.assertNotIn("asked", learner)

    def test_shared_node_renders_once(self):
        self.seed()
        self.apply({"op": "node", "id": "shared", "title": "Shared", "parents": ["a", "b"]})
        _, out, _ = self.run_cli("tree")
        self.assertEqual(out.count("Shared [shared]"), 2)
        self.assertIn("shown above", out)


class Hooks(Harness):
    def hook(self, payload):
        return self.run_cli("hook", stdin=json.dumps(payload))[1]

    def transcript(self, text):
        path = Path(self.tmp.name) / "t.jsonl"
        path.write_text(json.dumps({"type": "tool_result", "content": text}) + "\n")
        return str(path)

    def test_session_start_records_agent_session_and_binds_it(self):
        env_file = Path(self.tmp.name) / "env"
        os.environ["CLAUDE_ENV_FILE"] = str(env_file)
        self.hook({"hook_event_name": "SessionStart", "source": "startup", "session_id": "abc-123"})
        self.assertIn("export UNDERSTAND_AGENT_SESSION=abc-123", env_file.read_text())
        os.environ["UNDERSTAND_AGENT_SESSION"] = "abc-123"
        self.seed()
        out = self.hook({"hook_event_name": "SessionStart", "source": "compact", "session_id": "abc-123"})
        context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("UNDERSTAND RESUME BRIEFING", context)

    def test_marker_in_transcript_is_the_fallback(self):
        self.seed()
        transcript = self.transcript("noise\n[understand subject=pr-1 home=%s]\n" % self.home.as_posix())
        out = self.hook({"hook_event_name": "SessionStart", "source": "compact", "session_id": "x", "transcript_path": transcript})
        self.assertIn("pr-1", out)
        self.apply({"op": "ask", "node": "a", "level": 2, "question": "Why A?"})
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "x", "transcript_path": transcript})
        self.assertIn("Why A?", json.loads(out)["hookSpecificOutput"]["additionalContext"])

    def test_silent_for_unrelated_or_finished_sessions(self):
        self.seed()
        unrelated = self.transcript("just coding")
        self.assertEqual(self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "y", "transcript_path": unrelated}), "")
        related = self.transcript("[understand subject=pr-1 home=%s]" % self.home.as_posix())
        self.apply({"op": "session_end", "summary": "done"})
        self.assertEqual(self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "y", "transcript_path": related}), "")

    def test_marker_pointing_at_a_non_store_is_ignored(self):
        self.seed()
        transcript = self.transcript("[understand subject=pr-1 home=%s]" % Path(self.tmp.name).as_posix())
        self.assertEqual(self.hook({"hook_event_name": "SessionStart", "source": "compact", "session_id": "z", "transcript_path": transcript}), "")

    def test_codex_style_payload_falls_back_to_the_session_directory(self):
        self.seed()
        payload = {"hook_event_name": "SessionStart", "source": "compact", "session_id": "thr_1", "transcript_path": None, "cwd": os.getcwd()}
        context = json.loads(self.hook(payload))["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(context.startswith("If this conversation was running"))
        self.assertIn("UNDERSTAND RESUME BRIEFING", context)
        self.assertEqual(self.hook(dict(payload, cwd=self.tmp.name)), "")
        prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "thr_1", "transcript_path": None, "cwd": os.getcwd()}
        self.assertEqual(self.hook(prompt), "")

    def test_codex_thread_binds_exactly_and_other_codex_threads_get_nothing(self):
        os.environ["CODEX_THREAD_ID"] = "thr_tutor"
        self.seed()
        self.apply({"op": "ask", "node": "a", "level": 2, "question": "Why A?"})
        tutor = {"hook_event_name": "UserPromptSubmit", "session_id": "thr_tutor", "transcript_path": None, "cwd": os.getcwd()}
        self.assertIn("Why A?", json.loads(self.hook(tutor))["hookSpecificOutput"]["additionalContext"])
        other = {"hook_event_name": "SessionStart", "source": "compact", "session_id": "thr_work", "transcript_path": None, "cwd": os.getcwd()}
        self.assertEqual(self.hook(other), "")

    def test_ordinary_conversation_in_the_same_folder_gets_nothing_after_compaction(self):
        self.seed()
        work = self.transcript("refactoring the payment client")
        payload = {"hook_event_name": "SessionStart", "source": "compact", "session_id": "w1", "transcript_path": work, "cwd": os.getcwd()}
        self.assertEqual(self.hook(payload), "")

    def test_antigravity_reminds_once_per_user_message_in_its_output_format(self):
        self.seed()
        transcript = self.transcript("[understand subject=pr-1 home=%s]" % self.home.as_posix())
        self.apply({"op": "ask", "node": "a", "level": 2, "question": "Why A?"})
        payload = {"hookEventName": "PreInvocation", "conversationId": "c1", "transcriptPath": transcript, "lastUserInput": "because", "invocationNum": 0}
        steps = json.loads(self.hook(payload))["injectSteps"]
        self.assertIn("Why A?", steps[0]["systemMessage"]["systemMessage"])
        self.assertEqual(self.hook(dict(payload, invocationNum=1)), "")
        self.assertNotEqual(self.hook(dict(payload, lastUserInput="next answer")), "")
        self.assertEqual(self.hook({"hookEventName": "SessionStart", "conversationId": "c2", "transcriptPath": transcript, "cwd": os.getcwd()}), "")

    def test_antigravity_reminds_when_the_default_store_is_missing(self):
        self.seed()
        transcript = self.transcript("[understand subject=pr-1 home=%s]" % self.home.as_posix())
        os.environ["UNDERSTAND_HOME"] = str(Path(self.tmp.name) / "absent")
        payload = {"hookEventName": "PreInvocation", "conversationId": "c1", "transcriptPath": transcript, "lastUserInput": "hi"}
        self.assertIn("tutoring pr-1 is active", self.hook(payload))
        self.assertFalse((Path(self.tmp.name) / "absent").exists())

    def test_transcript_text_is_scanned_like_a_transcript_file(self):
        self.seed()
        text = "tool output\n[understand subject=pr-1 home=%s]" % self.home.as_posix()
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "oc1", "transcript_text": text})
        reminder = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("tutoring pr-1 is active", reminder)
        self.assertIn('understand.py" --home "%s" brief pr-1' % self.home.as_posix(), reminder)
        code, brief, _ = self.run_cli("brief", "pr-1")
        self.assertIn('cli: python3 "%s" --home' % SCRIPT.resolve().as_posix(), brief)

    def test_broken_input_never_raises(self):
        code, out, _ = self.run_cli("hook", stdin="not json")
        self.assertEqual((code, out), (0, ""))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class OpenCodePlugin(Harness):
    def test_plugin_reminds_bound_sessions_and_feeds_compaction(self):
        self.seed()
        out = self.apply({"op": "ask", "node": "a", "level": 2, "question": "Why A?"})
        tool_output = Path(self.tmp.name) / "tool-output.txt"
        tool_output.write_text(out)
        check = Path(__file__).with_name("opencode_plugin_check.mjs")
        run = subprocess.run(["node", str(check), str(tool_output)], capture_output=True, text=True, env=dict(os.environ), timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        results = json.loads(run.stdout)
        self.assertEqual(results["v2"]["id"], "understand")
        self.assertIn("Why A?", results["v2"]["fromMessages"])
        for version, result in results.items():
            with self.subTest(version=version):
                self.assertEqual(result["beforeMarker"], 0)
                self.assertIn("Why A?", result["reminder"])
                self.assertIn("UNDERSTAND RESUME BRIEFING", result["compaction"])
                self.assertEqual(result["otherSession"], 0)
                self.assertEqual(result["otherCompaction"], 0)


HOOK = SCRIPT.with_name("hook.py")
hook_spec = importlib.util.spec_from_file_location("understand_hook", HOOK)
hook_module = importlib.util.module_from_spec(hook_spec)
hook_spec.loader.exec_module(hook_module)


class HookGate(Harness):
    def run_hook_entry(self, payload):
        run = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout

    def test_only_an_open_recent_session_lets_prompt_hooks_through(self):
        recent = {"/s": {"subject": "x", "last": hook_module.now_epoch() - 3600}}
        stale = {"/s": {"subject": "x", "last": hook_module.now_epoch() - 7 * 3600}}
        self.assertTrue(hook_module.needed("UserPromptSubmit", None))
        self.assertFalse(hook_module.needed("UserPromptSubmit", {}))
        self.assertFalse(hook_module.needed("SessionStart", {}))
        self.assertTrue(hook_module.needed("UserPromptSubmit", recent))
        self.assertFalse(hook_module.needed("UserPromptSubmit", stale))
        self.assertTrue(hook_module.needed("SessionStart", stale))

    def test_a_computer_that_never_tutored_skips_the_hook(self):
        self.assertEqual(hook_module.open_sessions(), {})
        self.seed()
        (Path(os.environ["UNDERSTAND_LOCAL"]) / "sessions.json").unlink()
        self.assertIsNone(hook_module.open_sessions())

    def test_ending_the_session_silences_the_hook_entry(self):
        self.seed()
        self.apply({"op": "ask", "node": "a", "level": 2, "question": "Why A?"})
        sessions = json.loads((Path(os.environ["UNDERSTAND_LOCAL"]) / "sessions.json").read_text())
        self.assertEqual(sessions[str(self.home.resolve())]["subject"], "pr-1")
        transcript = Path(self.tmp.name) / "t.jsonl"
        transcript.write_text("[understand subject=pr-1 home=%s]" % self.home.as_posix())
        payload = {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "transcript_path": str(transcript)}
        self.assertIn("Why A?", self.run_hook_entry(payload))
        self.apply({"op": "session_end", "summary": "done"})
        self.assertEqual(json.loads((Path(os.environ["UNDERSTAND_LOCAL"]) / "sessions.json").read_text()), {})
        self.assertEqual(self.run_hook_entry(payload), "")
        self.assertEqual(self.run_hook_entry(dict(payload, hook_event_name="SessionStart", source="compact")), "")


class Computers(Harness):
    """Each computer is a store folder plus its own device name and per-computer folder."""

    def setUp(self):
        super().setUp()
        for key in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"):
            self._saved[key] = os.environ.get(key)
        empty = Path(self.tmp.name) / "gitconfig"
        empty.write_text("")
        os.environ["GIT_CONFIG_GLOBAL"] = str(empty)
        os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
        self.remote = Path(self.tmp.name) / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)

    def on(self, name, *argv, home=None):
        os.environ["UNDERSTAND_DEVICE"] = name
        os.environ["UNDERSTAND_LOCAL"] = str(Path(self.tmp.name) / ("local-" + name))
        self.home = home or Path(self.tmp.name) / name
        os.environ["UNDERSTAND_HOME"] = str(self.home)
        if argv:
            code, out, err = self.run_cli(*argv)
            self.assertEqual(code, 0, err)
            return out

    def notes(self):
        return [n["text"] for n in self.state().subjects["pr-1"]["notes"]]

    def test_two_computers_continue_each_others_session(self):
        self.on("work-mac")
        self.seed()
        self.apply({"op": "ask", "node": "a", "level": 2, "question": "Why A?"})
        self.assertIn("synced", self.on("work-mac", "sync", "--remote", str(self.remote)))
        self.on("home-pc", "sync", "--remote", str(self.remote))
        self.assertIn('awaiting the answer to: "Why A?"', self.on("home-pc", "brief", "pr-1"))
        self.at(DAY1_LATER)
        self.apply({"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "a1 because"})
        self.on("home-pc", "sync")
        self.assertIn("1 event(s) arrived", self.on("work-mac", "sync"))
        self.assertEqual(self.state().progress["a"]["level"], 2)
        self.at(DAY3)
        self.on("work-mac")
        self.apply({"op": "note", "text": "from the mac"})
        self.on("home-pc")
        self.apply({"op": "note", "text": "from the pc"})
        for name in ("work-mac", "home-pc", "work-mac"):
            self.on(name, "sync")
        mac_notes = self.notes()
        self.on("home-pc")
        self.assertEqual(sorted(self.notes()), sorted(mac_notes))
        self.assertEqual(sorted(mac_notes), ["from the mac", "from the pc"])
        self.assertEqual(sorted(p.name for p in (self.home / "logs").iterdir()), ["home-pc.jsonl", "work-mac.jsonl"])

    def test_first_sync_merges_two_stores_that_grew_apart(self):
        for name, slug in (("work-mac", "pr-1"), ("home-pc", "pr-2")):
            self.on(name)
            self.apply({"op": "subject", "slug": slug, "title": slug, "key_points": ["k"]})
            ut.Store(self.home).log.rename(self.home / ut.LOG_NAME)
        self.on("work-mac", "sync", "--remote", str(self.remote))
        self.on("home-pc", "sync", "--remote", str(self.remote))
        self.assertEqual(sorted(self.state().subjects), ["pr-1", "pr-2"])
        self.on("work-mac", "sync")
        self.assertEqual(sorted(self.state().subjects), ["pr-1", "pr-2"])
        self.assertEqual(self.state().warnings, [])

    def test_a_shared_folder_works_without_git(self):
        shared = Path(self.tmp.name) / "drive" / "understand"
        self.on("work-mac", home=shared)
        self.seed()
        self.on("home-pc", home=shared)
        self.apply({"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "a1 because"})
        self.assertEqual(self.state().progress["a"]["level"], 2)
        self.assertEqual(sorted(p.name for p in (shared / "logs").iterdir()), ["home-pc.jsonl", "work-mac.jsonl"])

    def test_a_slow_clock_cannot_put_an_answer_before_its_question(self):
        shared = Path(self.tmp.name) / "drive" / "understand"
        self.on("work-mac", home=shared)
        self.at(DAY3)
        self.seed()
        self.apply({"op": "ask", "node": "a", "level": 2, "question": "Why A?"})
        self.on("home-pc", home=shared)
        self.at(DAY1)
        self.apply({"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "a1 because"})
        state = self.state()
        self.assertEqual(state.warnings, [])
        self.assertEqual(state.progress["a"]["level"], 2)

    def test_an_old_single_log_is_read_and_left_unchanged(self):
        self.on("work-mac")
        self.seed()
        ut.Store(self.home).log.rename(self.home / ut.LOG_NAME)
        before = (self.home / ut.LOG_NAME).read_text()
        self.apply({"op": "note", "text": "after upgrade"})
        self.assertEqual((self.home / ut.LOG_NAME).read_text(), before)
        self.assertEqual(self.notes(), ["after upgrade"])
        self.assertEqual(self.state().session["subject"], "pr-1")

    def test_sync_is_off_until_a_remote_is_set(self):
        self.on("work-mac")
        self.seed()
        out = self.on("work-mac", "sync")
        self.assertIn("sync is off", out)
        self.assertFalse((self.home / ".git").exists())


def free_tcp_port():
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@unittest.skipUnless(shutil.which("git"), "needs git")
class NetworkSync(unittest.TestCase):
    """Two computers that share nothing but a git server reached over TCP: separate homes,
    git config, per-computer folders and generated device names, driving the real CLI."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q", "--bare", str(root / "served" / "progress.git")], check=True)
        (root / "served" / "progress.git" / "git-daemon-export-ok").touch()
        self.port = free_tcp_port()
        self.url = "git://127.0.0.1:%d/progress.git" % self.port
        self.daemon = None
        self.start_server()
        self.addCleanup(self.stop_server)

    def start_server(self):
        root = Path(self.tmp.name) / "served"
        self.daemon = subprocess.Popen(
            ["git", "daemon", "--reuseaddr", "--listen=127.0.0.1", "--port=%d" % self.port, "--base-path=%s" % root,
             "--enable=receive-pack", "--export-all", str(root)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(100):
            if subprocess.run(["git", "ls-remote", self.url], capture_output=True).returncode == 0:
                return
            import time

            time.sleep(0.1)
        self.fail("git daemon did not start")

    def stop_server(self):
        if self.daemon:
            self.daemon.terminate()
            self.daemon.wait(10)
            self.daemon = None

    def computer(self, name, *argv, ops=None, expect=0):
        root = Path(self.tmp.name) / name
        (root / "home").mkdir(parents=True, exist_ok=True)
        (root / "gitconfig").touch()
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(root / "home"), "GIT_CONFIG_GLOBAL": str(root / "gitconfig"),
               "GIT_CONFIG_NOSYSTEM": "1", "XDG_CONFIG_HOME": str(root / "home" / ".config")}
        run = subprocess.run([sys.executable, str(SCRIPT)] + list(argv), input=json.dumps(ops) if ops else None,
                             env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, expect, run.stdout + run.stderr)
        return run.stdout + run.stderr

    def test_progress_moves_both_ways_and_survives_going_offline(self):
        self.computer("mac", "apply", ops=[
            {"op": "subject", "slug": "pr-1", "title": "PR 1", "key_points": ["k"]},
            {"op": "node", "id": "a", "title": "A", "parent": "pr-1", "key_points": ["a1"]},
            {"op": "session_start", "subject": "pr-1"},
            {"op": "ask", "node": "a", "level": 2, "question": "Why A?"},
            {"op": "session_end", "summary": "stopped at A"},
        ])
        self.assertIn("0 event(s) arrived", self.computer("mac", "sync", "--remote", self.url))
        self.computer("pc", "sync", "--remote", self.url)
        self.assertIn('awaiting the answer to: "Why A?"', self.computer("pc", "brief", "pr-1"))
        self.computer("pc", "apply", ops=[
            {"op": "session_start", "subject": "pr-1"},
            {"op": "grade", "node": "a", "level": 2, "result": "pass", "evidence": "a1 because"},
            {"op": "session_end", "summary": "A done"},
        ])
        self.computer("pc", "sync")
        self.assertIn("3 event(s) arrived", self.computer("mac", "sync"))
        self.assertIn("L2", self.computer("mac", "show", "a"))

        self.stop_server()
        self.computer("mac", "apply", ops=[{"op": "note", "text": "written offline"}])
        self.assertIn("sync failed, progress is safe", self.computer("mac", "sync", expect=2))
        self.start_server()
        self.computer("mac", "sync")
        self.computer("pc", "sync")
        self.assertIn("written offline", self.computer("pc", "log", "-n", "3"))
        devices = sorted(p.name for p in (Path(self.tmp.name) / "pc" / "home" / ".understand" / "logs").iterdir())
        self.assertEqual(len(devices), 2)
        self.assertEqual(self.computer("pc", "doctor").count("skipped"), 0)


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}

    def install(self, *targets, **env):
        script = SCRIPT.parents[3] / "install.sh"
        return subprocess.run(["sh", str(script), *targets], env=dict(self.env, **env), capture_output=True, text=True, timeout=60)

    def test_antigravity_gets_a_self_contained_plugin(self):
        self.assertEqual(self.install("antigravity").returncode, 0)
        plugin = self.home / ".gemini" / "config" / "plugins" / "understand"
        self.assertEqual(json.loads((plugin / "plugin.json").read_text())["name"], "understand")
        command = json.loads((plugin / "hooks.json").read_text())["understand-tutor"]["PreInvocation"][0]["command"]
        self.assertEqual(command, 'python3 "%s"' % SCRIPT.with_name("hook.py"))
        self.assertEqual((plugin / "skills" / "understand").resolve(), SCRIPT.parents[1])
        self.assertIn(str(SCRIPT), (plugin / "rules" / "AGENTS.md").read_text())

    def test_antigravity_leaves_a_foreign_plugin_alone(self):
        foreign = self.home / ".gemini" / "config" / "plugins" / "understand"
        foreign.mkdir(parents=True)
        run = self.install("antigravity")
        self.assertEqual(run.returncode, 0)
        self.assertIn("left alone", run.stderr)
        self.assertEqual(list(foreign.iterdir()), [])

    def test_deepseek_instructions_are_added_once_and_keep_existing_text(self):
        dsh = self.home / "dsh"
        dsh.mkdir()
        (dsh / "AGENTS.md").write_text("# mine\nkeep this\n")
        for _ in range(2):
            self.assertEqual(self.install("dsh", DSH_HOME=str(dsh)).returncode, 0)
        text = (dsh / "AGENTS.md").read_text()
        self.assertTrue(text.startswith("# mine\nkeep this\n"))
        self.assertEqual(text.count("<!-- understand: begin -->"), 1)
        self.assertIn(str(SCRIPT), text)
        self.assertEqual((dsh / "skills" / "understand").resolve(), SCRIPT.parents[1])

    def test_opencode_plugin_follows_the_installed_version(self):
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "opencode"
        for version, plugin in (("1.18.27", "understand-v1.js"), ("opencode v2.4.3", "understand.js")):
            fake.write_text("#!/bin/sh\necho '%s'\n" % version)
            fake.chmod(0o755)
            self.assertEqual(self.install("opencode", PATH="%s:/usr/bin:/bin" % bin_dir).returncode, 0)
            linked = self.home / ".config" / "opencode" / "plugins" / "understand.js"
            self.assertEqual(linked.resolve().name, plugin)


@unittest.skipUnless(os.environ.get("OPENCODE_BIN"), "set OPENCODE_BIN to an OpenCode 2.x binary")
class OpenCodeLive(unittest.TestCase):
    def test_real_server_with_a_scripted_model(self):
        live = Path(__file__).with_name("opencode_live.py")
        run = subprocess.run([sys.executable, str(live)], capture_output=True, text=True, timeout=300)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


@unittest.skipUnless(os.environ.get("DSH_BIN") and shutil.which("sandbox-exec"), "set DSH_BIN on macOS")
class DeepSeekHarnessLive(unittest.TestCase):
    def test_headless_runs_with_a_scripted_model_and_compaction(self):
        live = Path(__file__).with_name("dsh_live.py")
        run = subprocess.run([sys.executable, str(live)], capture_output=True, text=True, timeout=900)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)



@unittest.skipUnless(os.environ.get("CODEX_BIN") and shutil.which("sandbox-exec"), "set CODEX_BIN on macOS")
class CodexLive(unittest.TestCase):
    def test_exec_runs_the_plugin_hooks_with_a_scripted_model(self):
        live = Path(__file__).with_name("codex_live.py")
        run = subprocess.run([sys.executable, str(live)], capture_output=True, text=True, timeout=600)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


@unittest.skipUnless(shutil.which("sandbox-exec") and Path(os.environ.get("AGY_LS_BIN", "")).is_file(), "set AGY_LS_BIN on macOS")
class AntigravityLive(unittest.TestCase):
    def test_language_server_runs_the_plugin_with_a_scripted_model(self):
        live = Path(__file__).with_name("antigravity_live.py")
        run = subprocess.run([sys.executable, str(live)], capture_output=True, text=True, timeout=300)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

if __name__ == "__main__":
    unittest.main()
