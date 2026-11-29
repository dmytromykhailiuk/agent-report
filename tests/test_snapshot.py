import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers
from helpers import write_png
from reportlib import core, snapshot, tree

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

    def _done(self, **paths):
        sess = self.tmp / "repo" / ".agent-session" / "root-1" / "plan-x"
        sess.mkdir(parents=True)
        result = sess / "plan.md"
        result.write_text("# Plan\nreal plan body")
        (sess / "verify-1.md").write_text("verify body")
        full = {"plan": str(result), "verify-1": str(sess / "verify-1.md")}
        full.update(paths)
        core.write_json(
            self.herdr / "ag-1" / "done.json",
            {"status": "approved", "result_file": str(result), "paths": full, "at_ns": 1, "session_id": "child-1"},
        )
        (self.herdr / "ag-1" / "result.md").write_text("Done: status 'approved' recorded")
        return sess

    def test_done_artifacts_copied(self):
        sess = self._done()
        os.symlink(sess / "verify-1.md", sess / "link.md")
        core.write_json(
            self.herdr / "ag-1" / "done.json",
            {**core.read_json(self.herdr / "ag-1" / "done.json"),
             "paths": {"plan": str(sess / "plan.md"), "verify-1": str(sess / "verify-1.md"),
                       "link": str(sess / "link.md"), "gone": str(sess / "missing.md"), "dir": str(sess),
                       "rel": "plan.md"}},
        )
        snapshot.sweep("root-1")
        h = self.snap / "herdr" / "ag-1"
        self.assertTrue((h / "done.json").is_file())
        arts = sorted(p.name for p in (h / "artifacts").iterdir())
        self.assertEqual(arts, ["plan-plan.md", "result-plan.md", "verify-1-verify-1.md"])
        self.assertEqual((h / "artifacts" / "result-plan.md").read_text(), "# Plan\nreal plan body")

    def test_done_artifacts_survive_source_removal(self):
        sess = self._done()
        snapshot.sweep("root-1")
        shutil.rmtree(sess)
        shutil.rmtree(self.herdr / "ag-1")
        snapshot.sweep("root-1")
        agents = {a["id"]: a for a in tree.build_tree("root-1", launches_dir=self.tmp / "no-launches")}
        a = agents["ag-1"]
        self.assertEqual(a["done_status"], "approved")
        self.assertEqual(a["result_excerpt"], "# Plan\nreal plan body")
        self.assertTrue(a["result_path"].endswith("artifacts/result-plan.md"))
        self.assertEqual({x["name"]: x["saved"] for x in a["artifacts"]},
                         {"result": True, "plan": True, "verify-1": True})

    def test_large_done_artifact_skipped(self):
        core.write_json(os.environ["AGENT_REPORT_CONFIG"], {"snapshot": {"max_file_mb": 0.001}})
        sess = self._done()
        (sess / "verify-1.md").write_bytes(b"v" * 5000)
        snapshot.sweep("root-1")
        h = self.snap / "herdr" / "ag-1" / "artifacts"
        self.assertFalse((h / "verify-1-verify-1.md").exists())
        self.assertTrue((h / "result-plan.md").is_file())
        manifest = core.read_json(self.snap / "manifest.json")
        self.assertTrue(any(s["path"].endswith("verify-1-verify-1.md") for s in manifest["skipped"]))

    def test_untrusted_done_paths_refused(self):
        secret = self.tmp / "secret"
        secret.mkdir()
        (secret / "id_rsa").write_text("PRIVATE KEY")
        sess = self._done()
        os.symlink(secret / "id_rsa", sess / "key.md")
        os.symlink(secret, sess / "linked")
        (sess / "big.md").write_bytes(b"b" * 6000)
        core.write_json(os.environ["AGENT_REPORT_CONFIG"], {"snapshot": {"max_file_mb": 0.005}})
        core.write_json(
            self.herdr / "ag-1" / "done.json",
            {"status": "approved", "result_file": str(sess / "key.md"),
             "paths": {"parent": str(sess / "linked" / "id_rsa"), "rel": "plan.md",
                       "dotdot": f"{sess}/../plan-x/plan.md", "big": str(sess / "big.md"),
                       "plan": str(sess / "plan.md")}},
        )
        snapshot.sweep("root-1")
        h = self.snap / "herdr" / "ag-1" / "artifacts"
        self.assertEqual(sorted(p.name for p in h.iterdir()), ["plan-plan.md"])
        for f in self.snap.rglob("*"):
            if f.is_file():
                self.assertNotIn(b"PRIVATE KEY", f.read_bytes(), f)
        reasons = {s["path"].rsplit("/", 1)[1]: s["reason"]
                   for s in core.read_json(self.snap / "manifest.json")["skipped"]}
        self.assertEqual(reasons, {"result-key.md": "symlink", "parent-id_rsa": "symlinked-parent",
                                   "rel-plan.md": "not-absolute", "dotdot-plan.md": "not-normalized",
                                   "big-big.md": "too-large"})

    def test_system_symlinks_allowed(self):
        self.assertIsNone(snapshot.source_problem(os.path.realpath("/etc/hosts"), 10 ** 9))
        if os.path.islink("/etc") and os.lstat("/etc").st_uid == 0:
            self.assertIsNone(snapshot.source_problem("/etc/hosts", 10 ** 9))
        self.assertEqual(snapshot.source_problem(str(self.tmp), 10 ** 9), "not-regular")

    def test_artifact_names_unique(self):
        arts = snapshot.done_artifacts({"result_file": "/a/r.md",
                                        "paths": {"a b": "/x/f.md", "a_b": "/y/f.md", "a_b-f": "/z/2.md",
                                                  "c": "/z/f-2.md"}})
        rels = [a["rel"] for a in arts]
        self.assertEqual(len(rels), len(set(rels)))
        self.assertEqual(rels[1:3], ["artifacts/a_b-f.md", "artifacts/a_b-f-2.md"])

    def test_done_artifacts_helper(self):
        arts = snapshot.done_artifacts({"result_file": "/a/r.md", "paths": {"plan": "/a/p.md", "result": "/x", "n": 3}})
        self.assertEqual([(a["name"], a["rel"]) for a in arts],
                         [("result", "artifacts/result-r.md"), ("plan", "artifacts/plan-p.md")])
        self.assertEqual(snapshot.done_artifacts(None), [])
        self.assertEqual(snapshot.done_artifacts({"status": "x"}), [])

    def test_missing_dirs_are_fine(self):
        shutil.rmtree(self.vstate)
        shutil.rmtree(self.herdr)
        res = snapshot.sweep("root-1")
        self.assertEqual(res["runs"], [])


class DoneIndexTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.herdr = self.tmp / "herdr"
        self.herdr.mkdir()
        self.state = self.tmp / "state"
        self.hstate = self.tmp / "hstate"
        env = {
            "AGENT_REPORT_STATE_DIR": str(self.state),
            "VERIFY_STATE_DIR": str(self.tmp / "vstate"),
            "HERDR_AGENT_ROOT": str(self.herdr),
            "HERDR_AGENTS_STATE_DIR": str(self.hstate),
            "VLOOP_CLI": str(self.tmp / "no-vloop"),
            "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
            "AGENT_REPORT_CONFIG": str(self.tmp / "config.json"),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        core.write_json(self.state / "sessions" / "root-1" / "session.json",
                        {"root": "root-1", "members": {"root-1": {"sid": "root-1"}}})
        self.snap = self.state / "sessions" / "root-1" / "snap"
        self.sess = self.tmp / "repo" / ".agent-session" / "root-1" / "plan-x"
        self.sess.mkdir(parents=True)
        (self.sess / "plan.md").write_text("# Plan\nreal plan body")
        (self.sess / "critic-1.md").write_text("critic body")

    def _record(self, aid="planner-1", root="root-1", **extra):
        doc = {"schema": 1, "agent_id": aid, "kind": "planner", "role": "planner",
               "agent": "herdr-agents:planner-orchestrator", "status": "approved",
               "result_file": str(self.sess / "plan.md"), "paths": {"critic": str(self.sess / "critic-1.md")},
               "at_ns": 1764370000000000000, "session_id": "child-1", "parent_session_id": "root-1",
               "root_session_id": root, "parent_agent_id": None, "depth": 1, "cwd": str(self.tmp / "repo"),
               "artifacts_dir": str(self.sess), "model": "opus", "effort": "high", "herdr_socket": None,
               "future_key": {"x": 1}}
        doc.update(extra)
        return core.write_json(self.hstate / "done" / root / f"{aid}.json", doc), doc

    def _tree(self):
        return {a["id"]: a for a in tree.build_tree("root-1", launches_dir=self.tmp / "no-launches")}

    def test_index_record_when_agent_dir_removed(self):
        agent = self.herdr / "planner-1"
        core.write_json(agent / "meta.json", {"id": "planner-1", "session_id": "child-1", "role": "planner",
                                              "parent_session_id": "root-1", "status": "working"})
        (agent / "result.md").write_text("Done: status 'approved' recorded")
        core.write_json(self.state / "sessions" / "root-1" / "session.json",
                        {"root": "root-1", "members": {"root-1": {"sid": "root-1"},
                                                       "child-1": {"sid": "child-1", "herdr": "planner-1"}}})
        snapshot.sweep("root-1")
        self.assertFalse((self.snap / "herdr" / "planner-1" / "done.json").exists())
        shutil.rmtree(agent)
        self._record()
        snapshot.sweep("root-1")
        h = self.snap / "herdr" / "planner-1"
        self.assertEqual(core.read_json(h / "done.json")["status"], "approved")
        self.assertEqual(sorted(p.name for p in (h / "artifacts").iterdir()), ["critic-critic-1.md", "result-plan.md"])
        shutil.rmtree(self.sess)
        a = self._tree()["planner-1"]
        self.assertEqual(a["done_status"], "approved")
        self.assertEqual(a["result_excerpt"], "# Plan\nreal plan body")
        self.assertTrue(a["result_path"].endswith("artifacts/result-plan.md"))
        self.assertEqual({x["name"]: x["saved"] for x in a["artifacts"]}, {"result": True, "critic": True})
        self.assertEqual(a["sid"], "child-1")

    def test_index_record_alone_builds_agent(self):
        self._record()
        snapshot.sweep("root-1")
        a = self._tree()["planner-1"]
        self.assertEqual((a["done_status"], a["role"], a["model"], a["effort"], a["depth"], a["sid"]),
                         ("approved", "planner", "opus", "high", 1, "child-1"))
        self.assertEqual(a["parent"], "main")
        self.assertTrue(a["ended_at"].startswith("2025-11-28"))
        self.assertEqual(a["result_excerpt"], "# Plan\nreal plan body")

    def test_live_index_read_without_sweep(self):
        self._record()
        a = self._tree()["planner-1"]
        self.assertEqual(a["done_status"], "approved")
        self.assertEqual(a["result_excerpt"], "# Plan\nreal plan body")
        self.assertEqual({x["name"]: x["saved"] for x in a["artifacts"]}, {"result": False, "critic": False})

    def test_agent_dir_done_still_wins(self):
        core.write_json(self.herdr / "planner-1" / "meta.json", {"id": "planner-1", "session_id": "child-1"})
        core.write_json(self.herdr / "planner-1" / "done.json",
                        {"status": "done", "result_file": str(self.sess / "critic-1.md"), "session_id": "child-1"})
        core.write_json(self.state / "sessions" / "root-1" / "session.json",
                        {"root": "root-1", "members": {"root-1": {"sid": "root-1"},
                                                       "child-1": {"sid": "child-1", "herdr": "planner-1"}}})
        self._record()
        snapshot.sweep("root-1")
        a = self._tree()["planner-1"]
        self.assertEqual(a["done_status"], "done")
        self.assertEqual(a["result_excerpt"], "critic body")

    def test_index_scoped_to_root_and_safe(self):
        self._record(aid="other-1", root="root-2")
        self._record(aid="foreign-1", root_session_id="root-2")
        self._record(aid="mismatch-1", agent_id="someone-else")
        bad = self.hstate / "done" / "root-1"
        (bad / "broken-1.json").write_text("{not json")
        os.symlink(self.sess / "plan.md", bad / "link-1.json")
        (bad / ".hidden.json").write_text("{}")
        self.assertEqual(snapshot.done_index_records("root-1"), {})
        self.assertEqual(snapshot.done_index_records("../root-1"), {})
        self.assertEqual(set(snapshot.done_index_records("root-2")), {"other-1"})
        snapshot.sweep("root-1")
        self.assertFalse((self.snap / "herdr").exists())

    def test_index_artifacts_use_safe_copier(self):
        secret = self.tmp / "secret"
        secret.mkdir()
        (secret / "id_rsa").write_text("PRIVATE KEY")
        os.symlink(secret / "id_rsa", self.sess / "key.md")
        self._record(result_file=str(self.sess / "key.md"),
                     paths={"rel": "plan.md", "plan": str(self.sess / "plan.md")})
        snapshot.sweep("root-1")
        h = self.snap / "herdr" / "planner-1" / "artifacts"
        self.assertEqual(sorted(p.name for p in h.iterdir()), ["plan-plan.md"])
        for f in self.snap.rglob("*"):
            if f.is_file():
                self.assertNotIn(b"PRIVATE KEY", f.read_bytes(), f)

    def test_state_dir_resolution(self):
        with mock.patch.dict(os.environ, {"HERDR_AGENTS_STATE_DIR": "~/hs"}):
            self.assertEqual(snapshot.herdr_state_dir(), Path.home() / "hs")
        env = {k: v for k, v in os.environ.items() if k != "HERDR_AGENTS_STATE_DIR"}
        with mock.patch.dict(os.environ, dict(env, XDG_STATE_HOME="/x/state"), clear=True):
            self.assertEqual(snapshot.herdr_state_dir(), Path("/x/state/herdr-agents"))
        env.pop("XDG_STATE_HOME", None)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(snapshot.herdr_state_dir(), Path.home() / ".local" / "state" / "herdr-agents")


if __name__ == "__main__":
    unittest.main()
