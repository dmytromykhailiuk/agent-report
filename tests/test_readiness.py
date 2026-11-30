import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from helpers import HOME, run_cli, write_json
from reportlib import core, readiness

FIX = Path(__file__).resolve().parent / "fixtures"
FAKE_VLOOP = FIX / "bin" / "fake-vloop"
FAKE_COST = FIX / "bin" / "fake-agent-cost"
LONG_ANSWER = "The root cause is the cache key. " * 12


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t"})


def git_out(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


class Transcript:
    def __init__(self, sid, cwd):
        self.sid = sid
        self.cwd = str(cwd)
        self.lines = []
        self.t = 0

    def ts(self):
        self.t += 1
        return f"2026-11-17T10:{self.t // 60:02d}:{self.t % 60:02d}.000Z"

    def _base(self, kind):
        return {"type": kind, "timestamp": self.ts(), "sessionId": self.sid, "cwd": self.cwd,
                "uuid": str(uuid.uuid4()), "gitBranch": "main"}

    def user(self, text):
        self.lines.append({**self._base("user"), "message": {"role": "user", "content": text}})
        return self

    def say(self, text):
        self.lines.append({**self._base("assistant"),
                           "message": {"model": "claude-opus-5-5", "content": [{"type": "text", "text": text}]}})
        return self

    def tool(self, name, inp, result_text="ok", tur=None, answered=True):
        tid = f"toolu_{uuid.uuid4().hex[:10]}"
        self.lines.append({**self._base("assistant"), "message": {
            "model": "claude-opus-5-5", "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}})
        if answered:
            rec = {**self._base("user"), "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": result_text}]}}
            if tur is not None:
                rec["toolUseResult"] = tur
            self.lines.append(rec)
        return tid

    def edit(self, path, old_start=1, removed=("a",), added=("b",)):
        patch = [{"oldStart": old_start, "oldLines": len(removed), "newStart": old_start, "newLines": len(added),
                  "lines": [f"-{x}" for x in removed] + [f"+{x}" for x in added]}]
        return self.tool("Edit", {"file_path": str(path), "old_string": "a", "new_string": "b"}, "updated",
                         {"filePath": str(path), "type": "update", "structuredPatch": patch})

    def write(self, path, content):
        return self.tool("Write", {"file_path": str(path), "content": content}, "created",
                         {"filePath": str(path), "type": "create", "content": content, "structuredPatch": []})

    def plan(self, approved=True):
        text = "User has approved your plan. You can now start coding." if approved else "Plan saved for later."
        return self.tool("ExitPlanMode", {"plan": "# Plan\n1. Do it"}, text, {"plan": "# Plan\n1. Do it"})

    def report_command(self):
        self.lines.append({**self._base("user"), "message": {"role": "user", "content":
                           "<command-name>/report</command-name>\n<command-message>report</command-message>"}})
        return self

    def save(self, mtime=None):
        path = HOME / ".claude" / "projects" / "-tests" / f"{self.sid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(x) + "\n" for x in self.lines), encoding="utf-8")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path


class Scenario(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-ready-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sid = f"root-{uuid.uuid4().hex[:8]}"
        self.fake = self.tmp / "fake"
        self.env = mock.patch.dict(os.environ, {
            "VLOOP_CLI": str(FAKE_VLOOP), "AGENT_COST_CLI": str(FAKE_COST), "FAKE_FIXTURES_DIR": str(self.fake),
            "VERIFY_STATE_DIR": str(self.tmp / "vstate"), "HERDR_AGENT_ROOT": str(self.tmp / "herdr"),
            "HERDR_AGENTS_STATE_DIR": str(self.tmp / "herdr-state"),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        for var in ("CLAUDE_CODE_SESSION_ID", "HERDR_ROOT_SESSION_ID"):
            os.environ.pop(var, None)
        self.members = {self.sid: {"sid": self.sid, "parent": None, "depth": 0, "herdr": None,
                                   "transcript_path": None, "cwd": str(self.tmp), "started_at": core.now_iso()}}

    def repo(self, name="boom", files=None):
        root = self.tmp / name
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        for rel, text in (files or {"a.txt": "a\n"}).items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "init")
        return Path(os.path.realpath(root))

    def transcript(self, cwd=None):
        return Transcript(self.sid, cwd or self.tmp)

    def save_registry(self):
        write_json(core.session_dir(self.sid) / "session.json", {"root": self.sid, "members": self.members})

    def vloop(self, sid, repos, pending=()):
        write_json(self.fake / "vloop_state" / "status" / f"{sid}.json",
                   {"schema": 1, "session_id": sid, "repos": repos, "pending": list(pending)})

    @staticmethod
    def rs(root, touched=("a.py",), **loop):
        base = {"run_id": None, "status": "idle", "attempt": 0, "failed_attempts": 0, "last_result": None,
                "inflight_since": None, "closed_reason": None}
        base.update(loop)
        return {"root": str(root), "slug": os.path.basename(str(root)), "touched": list(touched), "loop": base}

    def check(self, **kw):
        self.save_registry()
        return readiness.check(self.sid, **kw)

    def code_session(self, **loop):
        root = self.repo(files={"a.py": "a\n"})
        (root / "a.py").write_text("b\n")
        t = self.transcript(root).user("Change a to b")
        t.edit(root / "a.py")
        t.say("Changed a.txt.").save()
        pending = ["k1"] if loop.pop("_pending", False) else []
        self.vloop(self.sid, {"k1": self.rs(root, **loop)}, pending)
        return root


class ReadinessMatrix(Scenario):
    def test_pending_blocks(self):
        self.code_session(_pending=True)
        v = self.check()
        self.assertFalse(v["ready"])
        self.assertIn("Repo boom: 1 changed file is not verified (verify-loop idle). Run /verify-loop, or skip it "
                      "explicitly.", v["blockers"])
        self.assertEqual(v["repos"]["boom"]["badge"], "pending")

    def test_failed_blocks(self):
        self.code_session(_pending=True, status="open", run_id="R1", attempt=1, last_result="fail")
        v = self.check()
        self.assertFalse(v["ready"])
        self.assertTrue(any("verification failed (run R1, attempt 1)" in b for b in v["blockers"]), v["blockers"])

    def test_escalated_blocks(self):
        self.code_session(status="escalated", run_id="R2", last_result="fail")
        v = self.check()
        self.assertFalse(v["ready"])
        self.assertTrue(any("R2 is escalated" in b for b in v["blockers"]))

    def test_inflight_blocks(self):
        self.code_session(status="open", run_id="R3", inflight_since="2026-11-17T10:00:00Z")
        v = self.check()
        self.assertTrue(any("R3 is still running" in b for b in v["blockers"]))

    def test_skipped_is_ready_with_badge(self):
        self.code_session(status="skipped", run_id=None, closed_reason="user said no")
        v = self.check()
        self.assertTrue(v["ready"], v["blockers"])
        self.assertEqual(v["task_type"], "code")
        self.assertEqual(v["repos"]["boom"]["badge"], "skipped")
        self.assertEqual(v["repos"]["boom"]["skip_reason"], "user said no")

    def test_passed_is_ready(self):
        self.code_session(status="passed", run_id="R4", last_result="pass")
        v = self.check()
        self.assertTrue(v["ready"], v["blockers"])
        self.assertEqual(v["repos"]["boom"]["state"], "passed")
        self.assertTrue(any("vloop run R4 was deleted" in w for w in v["warnings"]))

    def test_no_vloop_is_not_verified(self):
        self.code_session()
        os.environ["VLOOP_CLI"] = str(self.tmp / "missing")
        v = self.check()
        self.assertTrue(v["ready"], v["blockers"])
        self.assertEqual(v["repos"]["boom"]["badge"], "not-verified")
        self.assertTrue(any("verify-loop is not installed" in w for w in v["warnings"]))

    def test_non_git_dir_is_not_verified(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        (plain / "notes.md").write_text("x\n")
        t = self.transcript(plain).user("Write notes")
        t.write(plain / "notes.md", "x\n")
        t.say("Wrote the notes.").save()
        v = self.check()
        self.assertTrue(v["ready"], v["blockers"])
        self.assertEqual(v["task_type"], "docs")
        [(rk, vs)] = v["repos"].items()
        self.assertFalse(vs["git"])
        self.assertEqual(vs["badge"], "not-verified")

    def _tool_state_session(self, with_tool_paths):
        root = self.repo(files={"a.py": "a\n"})
        (root / "a.py").write_text("b\n")
        plain = self.tmp / "plain"
        plain.mkdir()
        vstate = self.tmp / "vstate" / "runs" / "r1"
        herdr = self.tmp / "herdr-state" / "done"
        tool_files = [vstate / "attempt-1" / "x.json", vstate / "qa-logs" / "qa.log", herdr / "rec.json"]
        for f in tool_files:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("{}\n")
        t = self.transcript(root).user("Change a to b")
        t.edit(root / "a.py")
        t.write(plain / "notes.md", "x\n")
        if with_tool_paths:
            for f in tool_files:
                t.write(f, "{}\n")
        t.say("Changed a.py.").save()
        self.vloop(self.sid, {"k1": self.rs(root, status="passed", last_result="pass")})
        return root, plain, tool_files

    def test_tool_state_paths_are_not_repos(self):
        _, _, tool_files = self._tool_state_session(True)
        v = self.check()
        plain_rk = self.tmp.name
        self.assertEqual(sorted(v["repos"]), sorted(["boom", plain_rk]))
        self.assertTrue(v["repos"]["boom"]["git"])
        self.assertEqual(v["repos"]["boom"]["badge"], "passed")
        self.assertFalse(v["repos"][plain_rk]["git"])
        self.assertEqual(v["repos"][plain_rk]["badge"], "not-verified")
        vdir = os.path.realpath(self.tmp / "vstate")
        hdir = os.path.realpath(self.tmp / "herdr-state")
        self.assertEqual(v["tool_state"], [
            {"tool": "agent-verify-loop", "dir": vdir,
             "paths": sorted(os.path.realpath(f) for f in tool_files[:2])},
            {"tool": "herdr-agents", "dir": hdir, "paths": [os.path.realpath(tool_files[2])]},
        ])
        self.assertIn(f"2 edited file(s) are in the agent-verify-loop state dir {vdir}; they are listed under "
                      f"tool_state, not as repos.", v["warnings"])
        self.assertIn(f"1 edited file(s) are in the herdr-agents state dir {hdir}; they are listed under "
                      f"tool_state, not as repos.", v["warnings"])
        env = {k: os.environ[k] for k in ("VLOOP_CLI", "AGENT_COST_CLI", "FAKE_FIXTURES_DIR", "VERIFY_STATE_DIR",
                                          "HERDR_AGENT_ROOT", "HERDR_AGENTS_STATE_DIR")}
        env["CLAUDE_CODE_SESSION_ID"] = self.sid
        out = json.loads(run_cli("status", "--json", env=env).stdout)
        self.assertEqual(sorted(out["repos"]), sorted(["boom", plain_rk]))
        self.assertEqual(out["tool_state"], v["tool_state"])

    def test_tool_state_keeps_blockers(self):
        self._tool_state_session(True)
        with_tools = self.check()
        shutil.rmtree(self.tmp / "boom")
        shutil.rmtree(self.tmp / "plain")
        self._tool_state_session(False)
        without = self.check()
        self.assertEqual(without["tool_state"], [])
        self.assertEqual((with_tools["ready"], with_tools["blockers"]), (without["ready"], without["blockers"]))
        self.assertEqual(with_tools["repos"], without["repos"])

    def test_tool_state_via_symlink(self):
        real = self.tmp / "vstate"
        real.mkdir()
        link = self.tmp / "vlink"
        link.symlink_to(real)
        os.environ["VERIFY_STATE_DIR"] = str(link)
        t = self.transcript().user("x")
        t.write(real / "runs" / "r1" / "attempt-2" / "y.json", "{}\n")
        t.say(LONG_ANSWER).save()
        v = self.check()
        self.assertEqual(v["repos"], {})
        [item] = v["tool_state"]
        self.assertEqual(item["tool"], "agent-verify-loop")
        self.assertEqual(item["dir"], os.path.realpath(real))

    def test_tool_state_dirs_resolution(self):
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.tmp / "data"), "TMPDIR": str(self.tmp / "t")}):
            for var in ("HERDR_AGENTS_DATA_DIR", "HERDR_AGENT_ROOT"):
                os.environ.pop(var, None)
            dirs = readiness._tool_state_dirs()
        real = os.path.realpath
        self.assertIn(("agent-verify-loop", real(self.tmp / "vstate")), dirs)
        self.assertIn(("agent-report", real(core.state_dir())), dirs)
        self.assertIn(("herdr-agents", real(self.tmp / "herdr-state")), dirs)
        self.assertIn(("herdr-agents", real(self.tmp / "data" / "herdr-agents")), dirs)
        self.assertIn(("herdr-agents", real(self.tmp / "t" / "herdr-agents")), dirs)

    def test_running_sub_agent_blocks(self):
        root = self.code_session(status="passed", last_result="pass")
        child = f"child-{uuid.uuid4().hex[:6]}"
        Transcript(child, root).user("sub task").say("working").save()
        self.members[child] = {"sid": child, "parent": self.sid, "depth": 1, "herdr": "explore-cbbde0",
                               "cwd": str(root)}
        v = self.check()
        self.assertIn("Sub-agent explore-cbbde0 is still running. Wait for it to finish.", v["blockers"])
        v = self.check(now=time.time() + 3600)
        self.assertTrue(v["ready"], v["blockers"])
        os.environ["CLAUDE_CODE_SESSION_ID"] = child
        self.assertTrue(self.check()["ready"])
        os.environ.pop("CLAUDE_CODE_SESSION_ID")
        self.members[child]["ended_at"] = core.now_iso()
        self.assertTrue(self.check()["ready"])

    def test_explicit_session_wins_over_herdr_root_env(self):
        os.environ["HERDR_ROOT_SESSION_ID"] = "env-root-y"
        os.environ["CLAUDE_CODE_SESSION_ID"] = "child-tab"
        self.assertEqual(readiness.resolve_root("explicit-x"), "explicit-x")
        self.assertEqual(readiness.resolve_root(None), "env-root-y")

    def test_plan_approved_not_implemented(self):
        t = self.transcript().user("Plan a cache layer")
        t.plan(approved=True)
        t.say("Plan approved.").save()
        v = self.check()
        self.assertEqual(v["task_type"], "plan")
        self.assertIn("The plan was approved, but nothing is implemented yet.", v["blockers"])

    def test_plan_and_scratch_files_are_not_changes(self):
        plan_file = HOME / ".claude" / "plans" / f"{self.sid}.md"
        plan_file.parent.mkdir(parents=True, exist_ok=True)
        plan_file.write_text("# Plan\n")
        t = self.transcript().user("Plan the cache layer")
        t.write(plan_file, "# Plan\n")
        t.write("/private/tmp/claude-501/x/scratchpad/notes.md", "n\n")
        t.plan(approved=False)
        t.say("Here is the plan.").save()
        v = self.check()
        self.assertEqual(v["repos"], {})
        self.assertEqual(v["task_type"], "plan")
        self.assertTrue(v["ready"], v["blockers"])

    def test_plan_only_is_ready(self):
        t = self.transcript().user("Only plan the cache layer, do not implement")
        t.plan(approved=False)
        t.say("Here is the plan.").save()
        v = self.check()
        self.assertTrue(v["ready"], v["blockers"])
        self.assertEqual(v["task_type"], "plan")

    def test_investigation_ready(self):
        self.transcript().user("How does the cache work?").say(LONG_ANSWER).save()
        v = self.check()
        self.assertTrue(v["ready"], v["blockers"])
        self.assertEqual(v["task_type"], "investigation")

    def test_debug_type(self):
        self.transcript().user("Why does the login fail with an error?").say(LONG_ANSWER).save()
        self.assertEqual(self.check()["task_type"], "debug")

    def test_waiting_for_answer(self):
        self.transcript().user("Investigate the cache").say(LONG_ANSWER + "\nShould I also fix it?").save()
        v = self.check()
        self.assertFalse(v["ready"])
        self.assertTrue(any("asks the user a question" in b for b in v["blockers"]))

    def test_pending_ask_user_question(self):
        root = self.code_session(status="passed", last_result="pass")
        t = Transcript(self.sid, root)
        t.lines = [json.loads(x) for x in (HOME / ".claude" / "projects" / "-tests" / f"{self.sid}.jsonl")
                   .read_text().splitlines()]
        t.tool("AskUserQuestion", {"questions": [{"question": "Which?", "header": "H", "multiSelect": False,
                                                  "options": [{"label": "A"}, {"label": "B"}]}]}, answered=False)
        t.save()
        self.assertFalse(self.check()["ready"])

    def test_nothing_to_report(self):
        self.transcript().user("hi").say("Hello!").save()
        v = self.check()
        self.assertFalse(v["ready"])
        self.assertTrue(any(b.startswith("Nothing to report yet") for b in v["blockers"]))

    def test_report_tail_is_ignored(self):
        t = self.transcript().user("How does the cache work?").say(LONG_ANSWER)
        t.report_command().say("Running collect.")
        t.save()
        v = self.check()
        self.assertTrue(v["ready"], v["blockers"])

    def test_type_override(self):
        t = self.transcript().user("Plan a cache layer")
        t.plan(approved=True)
        t.say("Plan approved.").save()
        v = self.check(task_type="plan")
        self.assertTrue(v["ready"], v["blockers"])

    def test_status_cli_plain_and_json(self):
        self.code_session(_pending=True)
        self.save_registry()
        env = {k: os.environ[k] for k in ("VLOOP_CLI", "AGENT_COST_CLI", "FAKE_FIXTURES_DIR", "VERIFY_STATE_DIR",
                                          "HERDR_AGENT_ROOT", "HERDR_AGENTS_STATE_DIR")}
        env["CLAUDE_CODE_SESSION_ID"] = self.sid
        p = run_cli("status", env=env)
        self.assertEqual(p.returncode, 10, p.stderr)
        self.assertTrue(p.stdout.startswith("Not ready for a report:\n- Repo boom: 1 changed file is not verified"))
        p = run_cli("status", "--json", env=env)
        self.assertEqual(p.returncode, 10)
        self.assertFalse(json.loads(p.stdout)["ready"])


if __name__ == "__main__":
    unittest.main()
