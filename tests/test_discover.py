import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers
from reportlib import discover

PY_DIR = str(Path(sys.executable).resolve().parent)
BIN = helpers.REPO / "tests" / "fixtures" / "bin"


class DiscoverTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {
            "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
            "PATH": PY_DIR,
            "VLOOP_CLI": "",
            "AGENT_COST_CLI": "",
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_env_var_wins(self):
        self.assertEqual(discover.find_cli("vloop"), None)
        with mock.patch.dict(os.environ, {"VLOOP_CLI": str(BIN / "fake-vloop")}):
            self.assertEqual(discover.find_cli("vloop"), str(BIN / "fake-vloop"))

    def test_wrong_name_rejected(self):
        with mock.patch.dict(os.environ, {"VLOOP_CLI": str(BIN / "fake-agent-cost")}):
            self.assertIsNone(discover.find_cli("vloop"))

    def test_wrong_contract_rejected(self):
        with mock.patch.dict(os.environ, {"AGENT_COST_CLI": str(BIN / "fake-agent-cost"), "FAKE_AGENT_COST_CONTRACT": "2"}):
            self.assertIsNone(discover.find_cli("agent-cost"))

    def test_path_lookup(self):
        d = self.tmp / "pathbin"
        d.mkdir()
        shutil.copy(BIN / "fake-agent-cost", d / "agent-cost")
        with mock.patch.dict(os.environ, {"PATH": str(d) + os.pathsep + PY_DIR}):
            self.assertEqual(discover.find_cli("agent-cost"), str(d / "agent-cost"))

    def test_plugin_cache_highest_version(self):
        base = self.tmp / "claude" / "plugins" / "cache" / "agent-verify-loop" / "agent-verify-loop"
        for ver in ("0.2.0", "0.10.0", "0.9.0"):
            b = base / ver / "skills" / "verify-loop" / "bin"
            b.mkdir(parents=True)
            shutil.copy(BIN / "fake-vloop", b / "vloop")
        found = discover.find_cli("vloop")
        self.assertIn("0.10.0", found)

    def test_non_executable_skipped(self):
        d = self.tmp / "noexec"
        d.mkdir()
        shutil.copy(BIN / "fake-vloop", d / "fake")
        (d / "fake").chmod(0o644)
        with mock.patch.dict(os.environ, {"VLOOP_CLI": str(d / "fake")}):
            self.assertIsNone(discover.find_cli("vloop"))

    def test_run_json(self):
        data = discover.run_json(BIN / "fake-vloop", ["version", "--json"])
        self.assertEqual(data["name"], "agent-verify-loop")
        self.assertIsNone(discover.run_json(BIN / "fake-vloop", ["bogus"]))
        self.assertIsNone(discover.run_json(self.tmp / "missing", []))


if __name__ == "__main__":
    unittest.main()
