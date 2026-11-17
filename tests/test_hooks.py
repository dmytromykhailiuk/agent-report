import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
from reportlib import core

FIX = helpers.REPO / "tests" / "fixtures"


class HooksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = self.tmp / "state"
        self.env = {k: "" for k in os.environ if k.startswith("HERDR_") or k.startswith("CLAUDE_")}
        self.env.update(
            AGENT_REPORT_STATE_DIR=str(self.state),
            AGENT_REPORT_CONFIG=str(self.tmp / "config.json"),
            VLOOP_CLI=str(FIX / "bin" / "fake-vloop"),
            VERIFY_STATE_DIR=str(self.tmp / "vstate"),
            HERDR_AGENT_ROOT=str(self.tmp / "herdr"),
            CLAUDE_CONFIG_DIR=str(self.tmp / "claude"),
        )

    def hook(self, event, payload, **extra):
        env = dict(self.env, **extra)
        return helpers.run_cli("hook", event, env=env, input=json.dumps(payload) if payload is not None else "")

    def session(self, root):
        return core.read_json(self.state / "sessions" / root / "session.json")

    def test_session_start_registers_root_and_injects(self):
        r = self.hook("session-start", {"session_id": "s1", "transcript_path": "/t/s1.jsonl", "cwd": "/w", "model": "opus"})
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn(core.cli_path(), ctx)
        self.assertNotIn("{cli}", ctx)
        self.assertNotIn("decision", out)
        self.assertLess(len(ctx.split()), 90)
        m = self.session("s1")["members"]["s1"]
        self.assertEqual(m["transcript_path"], "/t/s1.jsonl")
        self.assertEqual(m["cwd"], "/w")
        self.assertEqual(m["model"], "opus")
        self.assertEqual(m["depth"], 0)
        self.assertTrue(m["started_at"])

    def test_session_start_child_registers_under_root(self):
        r = self.hook(
            "session-start",
            {"session_id": "c1", "transcript_path": "/t/c1.jsonl"},
            HERDR_ROOT_SESSION_ID="root-x",
            HERDR_PARENT_SESSION_ID="root-x",
            HERDR_AGENT_DEPTH="1",
            HERDR_AGENT_ID="ag-9",
        )
        self.assertEqual(r.returncode, 0)
        m = self.session("root-x")["members"]["c1"]
        self.assertEqual((m["parent"], m["depth"], m["herdr"]), ("root-x", 1, "ag-9"))

    def test_resume_keeps_started_at(self):
        self.hook("session-start", {"session_id": "s1"})
        first = self.session("s1")["members"]["s1"]["started_at"]
        time.sleep(1.1)
        self.hook("session-start", {"session_id": "s1", "transcript_path": "/new"})
        m = self.session("s1")["members"]["s1"]
        self.assertEqual(m["started_at"], first)
        self.assertEqual(m["transcript_path"], "/new")

    def test_inject_instruction_off(self):
        core.write_json(self.tmp / "config.json", {"inject_instruction": False})
        r = self.hook("session-start", {"session_id": "s1"})
        self.assertEqual(r.stdout.strip(), "")
        self.assertIn("s1", self.session("s1")["members"])

    def test_session_start_is_fast_and_triggers_gc_once(self):
        start = time.monotonic()
        self.hook("session-start", {"session_id": "s1"})
        self.assertLess(time.monotonic() - start, 2.0)
        marker = self.state / "last_gc"
        self.assertTrue(marker.is_file())
        before = marker.stat().st_mtime_ns
        self.hook("session-start", {"session_id": "s1"})
        self.assertEqual(marker.stat().st_mtime_ns, before)
        old = time.time() - 3 * 86400
        os.utime(marker, (old, old))
        self.hook("session-start", {"session_id": "s1"})
        self.assertGreater(marker.stat().st_mtime, old + 86400)

    def test_post_tool_ask(self):
        payload = {
            "session_id": "s1",
            "tool_name": "AskUserQuestion",
            "tool_use_id": "tu1",
            "tool_input": {"questions": [{"question": "Which?", "options": [{"label": "A"}, {"label": "B"}]}]},
            "tool_response": {"answers": {"Which?": "A"}, "annotations": {"Which?": {"notes": "n"}}},
        }
        r = self.hook("post-tool", payload)
        self.assertEqual(r.returncode, 0)
        ev = core.read_jsonl(self.state / "sessions" / "s1" / "events.jsonl")
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["event"], "ask")
        self.assertEqual(ev[0]["tool_use_id"], "tu1")
        self.assertEqual(ev[0]["questions"][0]["question"], "Which?")
        self.assertEqual(ev[0]["answers"], {"Which?": "A"})
        self.assertEqual(ev[0]["annotations"]["Which?"]["notes"], "n")

    def test_post_tool_plan_copies_file(self):
        plan = self.tmp / "my-plan.md"
        plan.write_text("# Plan\nstep")
        payload = {
            "session_id": "s1",
            "tool_name": "ExitPlanMode",
            "tool_use_id": "tu2",
            "tool_input": {"plan": "# Plan\nstep"},
            "tool_response": {"filePath": str(plan)},
        }
        self.hook("post-tool", payload)
        ev = core.read_jsonl(self.state / "sessions" / "s1" / "events.jsonl")
        self.assertEqual(ev[0]["event"], "plan")
        self.assertEqual(ev[0]["plan"], "# Plan\nstep")
        self.assertEqual(ev[0]["plan_file"], str(plan))
        self.assertEqual(ev[0]["state"], "approved")
        copied = self.state / "sessions" / "s1" / "snap" / "plans" / "1-my-plan.md"
        self.assertEqual(copied.read_text(), "# Plan\nstep")

    def test_post_tool_other_tool_ignored(self):
        self.hook("post-tool", {"session_id": "s1", "tool_name": "Bash", "tool_input": {}})
        self.assertFalse((self.state / "sessions" / "s1" / "events.jsonl").exists())

    def test_stop_sweeps(self):
        shutil.copytree(FIX / "vloop_state" / "runs", self.tmp / "vstate" / "runs")
        core.write_json(self.state / "sessions" / "root-1" / "session.json", {"root": "root-1", "members": {}})
        r = self.hook("stop", {"session_id": "root-1"}, HERDR_ROOT_SESSION_ID="root-1")
        self.assertEqual(r.returncode, 0)
        self.assertTrue((self.state / "sessions" / "root-1" / "snap" / "vloop" / "RUN1" / "context.json").is_file())

    def test_session_end_sweeps_and_marks_ended(self):
        shutil.copytree(FIX / "vloop_state" / "runs", self.tmp / "vstate" / "runs")
        self.hook("session-start", {"session_id": "root-1"})
        self.hook("session-end", {"session_id": "root-1"})
        self.assertTrue(self.session("root-1")["members"]["root-1"]["ended_at"])
        self.assertTrue((self.state / "sessions" / "root-1" / "snap" / "vloop" / "RUN1" / "brief.md").is_file())

    def test_errors_swallowed_and_logged(self):
        r = self.hook("post-tool", None)
        self.assertEqual(r.returncode, 0)
        r = self.hook("stop", {"session_id": "s1"}, AGENT_REPORT_STATE_DIR="/dev/null/nope")
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("decision", r.stdout)
        r = self.hook("bogus-event", {"session_id": "s1"})
        self.assertEqual(r.returncode, 0)

    def test_garbage_stdin(self):
        r = helpers.run_cli("hook", "session-start", env=self.env, input="not json{")
        self.assertEqual(r.returncode, 0)

    def test_hook_log_written_and_rotated(self):
        from reportlib import hooks

        with mock.patch.dict(os.environ, {"AGENT_REPORT_STATE_DIR": str(self.state)}):
            log = self.state / "hook.log"
            self.state.mkdir(parents=True, exist_ok=True)
            log.write_bytes(b"x" * (hooks.LOG_MAX_BYTES + 1))
            hooks._log("hello")
            self.assertTrue((self.state / "hook.log.1").is_file())
            self.assertIn("hello", log.read_text())


if __name__ == "__main__":
    unittest.main()
