import json
import os
import sys
import unittest
from unittest import mock

import helpers  # noqa: F401
from helpers import HOME, STATE, run_cli, write_json
from reportlib import CONTRACT, NAME, VERSION, core


class VersionTest(unittest.TestCase):
    def test_version_json(self):
        r = run_cli("version", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["name"], "agent-report")
        self.assertEqual(data["version"], VERSION)
        self.assertEqual(data["contract"], 1)
        self.assertTrue(data["cli"].endswith("bin/agent-report"))
        self.assertTrue(os.path.isabs(data["skill_dir"]))

    def test_constants(self):
        self.assertEqual((NAME, VERSION, CONTRACT), ("agent-report", "0.1.4", 1))

    def test_hook_always_exits_zero(self):
        self.assertEqual(run_cli("hook", "session-start").returncode, 0)
        self.assertEqual(run_cli("hook").returncode, 0)

    def test_hook_does_not_block_on_open_stdin(self):
        import subprocess
        import time

        proc = subprocess.Popen(
            [sys.executable, str(helpers.CLI), "hook", "session-start"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        start = time.time()
        proc.wait(timeout=10)
        self.assertEqual(proc.returncode, 0)
        self.assertLess(time.time() - start, 5)
        proc.stdin.close()
        proc.stdout.close()
        proc.stderr.close()

    def test_no_command_prints_help(self):
        r = run_cli()
        self.assertEqual(r.returncode, core.EXIT_USAGE)


class ConfigTest(unittest.TestCase):
    def tearDown(self):
        p = core.config_path()
        if p.exists():
            p.unlink()

    def test_defaults(self):
        cfg = core.load_config()
        self.assertEqual(cfg["language"], "en")
        self.assertEqual(cfg["writer"], {"model": "opus", "effort": "medium", "timeout_s": 1500, "max_rounds": 3, "files_per_batch": 15})
        self.assertTrue(cfg["inject_instruction"])
        self.assertEqual(cfg["retention_days"], 20)
        self.assertEqual(cfg["orphan_session_days"], 10)
        self.assertEqual(cfg["snapshot"], {"max_file_mb": 5})

    def test_deep_merge(self):
        write_json(core.config_path(), {"language": "uk", "writer": {"model": "sonnet"}})
        cfg = core.load_config()
        self.assertEqual(cfg["language"], "uk")
        self.assertEqual(cfg["writer"]["model"], "sonnet")
        self.assertEqual(cfg["writer"]["max_rounds"], 3)

    def test_broken_config_falls_back(self):
        core.config_path().write_text("{nope", encoding="utf-8")
        self.assertEqual(core.load_config()["language"], "en")

    def test_paths(self):
        self.assertEqual(core.config_path(), HOME / "config.json")
        self.assertEqual(core.state_dir(), STATE / "agent-report")
        self.assertEqual(core.session_dir("r1"), STATE / "agent-report" / "sessions" / "r1")
        self.assertEqual(core.reports_dir("r1"), STATE / "agent-report" / "reports" / "r1")

    def test_state_dir_xdg(self):
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": "/x/y"}):
            os.environ.pop("AGENT_REPORT_STATE_DIR")
            self.assertEqual(str(core.state_dir()), "/x/y/agent-report")


class IoTest(unittest.TestCase):
    def test_atomic_write_replaces_and_leaves_no_tmp(self):
        p = STATE / "io" / "a.json"
        core.write_json(p, {"a": 1})
        core.write_json(p, {"a": 2, "u": "ї"})
        self.assertEqual(core.read_json(p), {"a": 2, "u": "ї"})
        self.assertEqual([x.name for x in p.parent.iterdir()], ["a.json"])

    def test_write_failure_keeps_old_file(self):
        p = STATE / "io" / "b.json"
        core.write_json(p, {"ok": True})
        with self.assertRaises(TypeError):
            core.write_json(p, {"bad": object()})
        self.assertEqual(core.read_json(p), {"ok": True})
        self.assertEqual([x.name for x in p.parent.iterdir() if x.name.startswith("b")], ["b.json"])

    def test_read_json_default(self):
        self.assertEqual(core.read_json(STATE / "missing.json", 5), 5)

    def test_jsonl_roundtrip_skips_bad_lines(self):
        p = STATE / "io" / "c.jsonl"
        core.append_jsonl(p, {"n": 1})
        core.append_jsonl(p, {"n": 2})
        with open(p, "a", encoding="utf-8") as f:
            f.write("garbage\n")
        self.assertEqual(core.read_jsonl(p), [{"n": 1}, {"n": 2}])

    def test_now_iso(self):
        self.assertRegex(core.now_iso(), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")


class SessionResolutionTest(unittest.TestCase):
    def setUp(self):
        for var in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "HERDR_ROOT_SESSION_ID"):
            os.environ.pop(var, None)

    def tearDown(self):
        self.setUp()

    def test_session_id_order(self):
        self.assertIsNone(core.session_id())
        os.environ["CLAUDE_SESSION_ID"] = "old"
        self.assertEqual(core.session_id(), "old")
        os.environ["CLAUDE_CODE_SESSION_ID"] = "new"
        self.assertEqual(core.session_id(), "new")
        self.assertEqual(core.session_id("explicit"), "explicit")

    def test_root_from_env(self):
        os.environ["HERDR_ROOT_SESSION_ID"] = "root-env"
        self.assertEqual(core.root_session_id("child"), "root-env")

    def test_root_from_registry(self):
        write_json(core.session_dir("root-reg") / "session.json", {"root": "root-reg", "members": {"child-1": {}}})
        self.assertEqual(core.root_session_id("child-1"), "root-reg")

    def test_root_falls_back_to_own_id(self):
        self.assertEqual(core.root_session_id("lonely"), "lonely")
        self.assertIsNone(core.root_session_id(None))


class AgentSyncTest(unittest.TestCase):
    def test_sync_check_passes(self):
        import subprocess
        import sys

        r = subprocess.run([sys.executable, str(helpers.REPO / "scripts" / "sync_agents.py"), "--check"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)


class AgentFilesTest(unittest.TestCase):
    AGENT = helpers.REPO / "skills" / "agent-report" / "agents" / "report-orchestrator.md"
    SKILL = helpers.REPO / "skills" / "agent-report" / "SKILL.md"

    def test_orchestrator_frontmatter(self):
        self.assertTrue(self.AGENT.is_file())
        head = self.AGENT.read_text().split("---")[1]
        fields = dict(line.split(":", 1) for line in head.strip().splitlines() if ":" in line)
        self.assertEqual(fields["name"].strip(), "report-orchestrator")
        tools = [t.strip() for t in fields["tools"].split(",")]
        for tool in ("Read", "Write", "Bash", "AskUserQuestion"):
            self.assertIn(tool, tools)

    def test_skill_dispatches_orchestrator(self):
        text = self.SKILL.read_text()
        for needle in ("agent-report:report-orchestrator", "--delegate", "--interactive"):
            self.assertIn(needle, text)

    def test_orchestrator_result_contract(self):
        text = self.AGENT.read_text()
        self.assertIn("report-result.md", text)
        self.assertIn("done --status done", text)


if __name__ == "__main__":
    unittest.main()
