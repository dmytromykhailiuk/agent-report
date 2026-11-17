import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers
from helpers import write_png
from reportlib import core, snapshot

FIX = helpers.REPO / "tests" / "fixtures"


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vstate = self.tmp / "vstate"
        shutil.copytree(FIX / "vloop_state" / "runs", self.vstate / "runs")
        write_png(self.vstate / "runs" / "RUN1" / "attempt-1" / "qa-artifacts" / "shot.png")
        self.herdr = self.tmp / "herdr"
        shutil.copytree(FIX / "herdr", self.herdr)
        self.state = self.tmp / "state"
        env = {
            "AGENT_REPORT_STATE_DIR": str(self.state),
            "VERIFY_STATE_DIR": str(self.vstate),
            "HERDR_AGENT_ROOT": str(self.herdr),
            "VLOOP_CLI": str(FIX / "bin" / "fake-vloop"),
            "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
            "AGENT_REPORT_CONFIG": str(self.tmp / "config.json"),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        core.write_json(
            self.state / "sessions" / "root-1" / "session.json",
            {"root": "root-1", "members": {"root-1": {"sid": "root-1"}, "child-1": {"sid": "child-1", "herdr": "ag-1"}}},
        )
        self.snap = self.state / "sessions" / "root-1" / "snap"

    def test_sweep_copies_run_and_herdr(self):
        res = snapshot.sweep("root-1")
        self.assertEqual(res["runs"], ["RUN1"])
        base = self.snap / "vloop" / "RUN1"
        for rel in (
            "context.json", "brief.md", "prompts.md",
            "attempt-1/diff.patch", "attempt-1/diff.numstat.json", "attempt-1/triage.json",
            "attempt-1/plan.json", "attempt-1/judge.json", "attempt-1/reviewer.json", "attempt-1/qa.json",
            "attempt-1/qa-artifacts/shot.png", "attempt-1/qa-logs/tsc.log", "retro/result.md",
        ):
            self.assertTrue((base / rel).is_file(), rel)
        self.assertFalse((base / "attempt-1" / "reviewer.prompt.md").exists())
        self.assertFalse((self.snap / "vloop" / "OTHER").exists())
        self.assertTrue((self.snap / "vloop" / "status.json").is_file())
        h = self.snap / "herdr" / "ag-1"
        for name in ("meta.json", "prompt.md", "result.md", "result.json"):
            self.assertTrue((h / name).is_file(), name)
        self.assertFalse((h / "settings.json").exists())
        self.assertFalse((self.snap / "herdr" / "ag-2").exists())
        self.assertTrue((self.snap / "manifest.json").is_file())

    def test_noop_when_unchanged(self):
        snapshot.sweep("root-1")
        manifest = (self.snap / "manifest.json").read_text()
        mtime = (self.snap / "manifest.json").stat().st_mtime_ns
        res = snapshot.sweep("root-1")
        self.assertEqual(res["copied"], 0)
        self.assertEqual((self.snap / "manifest.json").stat().st_mtime_ns, mtime)
        self.assertEqual((self.snap / "manifest.json").read_text(), manifest)

    def test_changed_file_is_recopied(self):
        snapshot.sweep("root-1")
        f = self.vstate / "runs" / "RUN1" / "attempt-1" / "reviewer.json"
        f.write_text('{"verdict":"fail","findings":[1]}')
        res = snapshot.sweep("root-1")
        self.assertEqual(res["copied"], 1)
        copied = self.snap / "vloop" / "RUN1" / "attempt-1" / "reviewer.json"
        self.assertIn("fail", copied.read_text())

    def test_log_tail_capped(self):
        log = self.vstate / "runs" / "RUN1" / "attempt-1" / "qa-logs" / "big.log"
        log.write_bytes(b"x" * (snapshot.LOG_TAIL_BYTES * 3) + b"END")
        snapshot.sweep("root-1")
        out = self.snap / "vloop" / "RUN1" / "attempt-1" / "qa-logs" / "big.log"
        self.assertEqual(out.stat().st_size, snapshot.LOG_TAIL_BYTES)
        self.assertTrue(out.read_bytes().endswith(b"END"))

    def test_large_file_skipped_and_listed(self):
        core.write_json(os.environ["AGENT_REPORT_CONFIG"], {"snapshot": {"max_file_mb": 0.001}})
        patch = self.vstate / "runs" / "RUN1" / "attempt-1" / "diff.patch"
        patch.write_bytes(b"d" * 5000)
        snapshot.sweep("root-1")
        self.assertFalse((self.snap / "vloop" / "RUN1" / "attempt-1" / "diff.patch").exists())
        manifest = core.read_json(self.snap / "manifest.json")
        self.assertTrue(any(s["path"].endswith("diff.patch") for s in manifest["skipped"]))

    def test_run_found_by_context_session_without_status(self):
        with mock.patch.dict(os.environ, {"VLOOP_CLI": ""}, clear=False), mock.patch.dict(
            os.environ, {"PATH": str(self.tmp / "nowhere")}
        ):
            res = snapshot.sweep("root-1")
        self.assertEqual(res["runs"], ["RUN1"])

    def test_sweep_command(self):
        env = dict(os.environ, CLAUDE_CODE_SESSION_ID="root-1")
        r = helpers.run_cli("sweep", "--json", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"runs": ["RUN1"]', r.stdout)

    def test_missing_dirs_are_fine(self):
        shutil.rmtree(self.vstate)
        shutil.rmtree(self.herdr)
        res = snapshot.sweep("root-1")
        self.assertEqual(res["runs"], [])


if __name__ == "__main__":
    unittest.main()
