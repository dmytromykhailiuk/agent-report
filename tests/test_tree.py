import json
import unittest
import unittest.mock
from pathlib import Path

import helpers  # noqa: F401
from helpers import HOME, STATE, write_json
from reportlib import core, tree
from test_transcript import SID, install_fixture

HERDR_ID = "claude-111111"
HERDR_SID = "bbbbbbbb-0000-4000-8000-000000000002"
VERIFIER_ID = "verify-qa-222222"
VERIFIER_SID = "cccccccc-0000-4000-8000-000000000003"


class TreeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        install_fixture(HOME)
        cls.launches = HOME / "herdr-state" / "launches"
        cls.agent_dir = HOME / "tmp-agents" / HERDR_ID
        cls.agent_dir.mkdir(parents=True, exist_ok=True)
        (cls.agent_dir / "prompt.md").write_text("P" * 2000)
        (cls.agent_dir / "result.md").write_text("R" * 4000)
        write_json(
            cls.launches / f"{HERDR_SID}.json",
            {
                "kind": "spawn",
                "session_id": HERDR_SID,
                "name": HERDR_ID,
                "cwd": "/work/boom",
                "env": {
                    "HERDR_AGENT_ID": HERDR_ID,
                    "HERDR_AGENT_DEPTH": "1",
                    "HERDR_PARENT_SESSION_ID": SID,
                    "HERDR_ROOT_SESSION_ID": SID,
                },
                "args": ["--name", HERDR_ID, "--model", "opus", "--effort", "medium"],
                "agent_dir": str(cls.agent_dir),
                "created_at": 1794301300.0,
                "updated_at": 1794301400.0,
            },
        )
        write_json(
            cls.launches / f"{VERIFIER_SID}.json",
            {
                "session_id": VERIFIER_SID,
                "name": VERIFIER_ID,
                "env": {
                    "HERDR_AGENT_ID": VERIFIER_ID,
                    "HERDR_AGENT_DEPTH": "1",
                    "HERDR_PARENT_SESSION_ID": SID,
                    "HERDR_ROOT_SESSION_ID": SID,
                },
                "args": ["--model", "sonnet"],
                "created_at": 1794301500.0,
            },
        )
        write_json(
            cls.launches / "other.json",
            {
                "session_id": "zzzz",
                "name": "claude-other",
                "env": {"HERDR_AGENT_ID": "claude-other", "HERDR_ROOT_SESSION_ID": "another-root"},
            },
        )
        snap = core.session_dir(SID) / "snap" / "herdr" / HERDR_ID
        write_json(
            snap / "meta.json",
            {
                "id": HERDR_ID,
                "role": "claude",
                "session_id": HERDR_SID,
                "depth": 1,
                "model": "opus",
                "effort": "medium",
                "status": "dead",
                "created_at": 1794301300.0,
                "updated_at": 1794301450.0,
                "parent_session_id": SID,
            },
        )
        (snap / "result.md").write_text("snapshot result text")
        write_json(
            core.session_dir(SID) / "session.json",
            {
                "root": SID,
                "members": {
                    SID: {"cwd": "/work/boom"},
                    VERIFIER_SID: {"herdr_id": VERIFIER_ID, "purpose": "verify:qa", "role": "verify-qa"},
                },
            },
        )
        cls.agents = {a["id"]: a for a in tree.build_tree(SID, launches_dir=cls.launches)}

    def test_main(self):
        main = self.agents["main"]
        self.assertEqual(main["kind"], "main")
        self.assertEqual(main["depth"], 0)
        self.assertEqual(main["sid"], SID)
        self.assertIsNone(main["parent"])
        self.assertTrue(main["prompt_excerpt"].startswith("Add a retry option"))
        self.assertTrue(main["result_excerpt"].startswith("Done."))
        self.assertEqual(main["model"], "claude-opus-5-5")

    def test_herdr_agent_merges_launch_and_snapshot(self):
        a = self.agents[HERDR_ID]
        self.assertEqual(a["kind"], "herdr")
        self.assertEqual(a["parent"], "main")
        self.assertEqual(a["depth"], 1)
        self.assertEqual(a["model"], "opus")
        self.assertEqual(a["effort"], "medium")
        self.assertEqual(a["role"], "claude")
        self.assertEqual(a["sid"], HERDR_SID)
        self.assertEqual(len(a["prompt_excerpt"]), 1500)
        self.assertEqual(a["result_excerpt"], "snapshot result text")
        self.assertTrue(a["result_path"].endswith("result.md"))
        self.assertTrue(a["started_at"].startswith("2026-11-"))
        self.assertIsNotNone(a["ended_at"])
        self.assertFalse(a["verifier"])

    def test_result_excerpt_cut(self):
        long = Path(self.agent_dir) / "result.md"
        snap_result = core.session_dir(SID) / "snap" / "herdr" / HERDR_ID / "result.md"
        snap_result.write_text("R" * 4000)
        agents = {a["id"]: a for a in tree.build_tree(SID, launches_dir=self.launches)}
        self.assertEqual(len(agents[HERDR_ID]["result_excerpt"]), 3000)
        self.assertTrue(long.exists())
        snap_result.write_text("snapshot result text")

    def test_verifier_flag(self):
        v = self.agents[VERIFIER_ID]
        self.assertTrue(v["verifier"])
        self.assertEqual(v["purpose"], "verify:qa")
        self.assertEqual(v["model"], "sonnet")

    def test_builtin_subagents(self):
        explore = self.agents["agent-a1"]
        self.assertEqual(explore["kind"], "builtin")
        self.assertEqual(explore["parent"], "main")
        self.assertEqual(explore["depth"], 1)
        self.assertEqual(explore["role"], "Explore")
        self.assertEqual(explore["purpose"], "Find retry helpers")
        self.assertEqual(explore["result_excerpt"], "Found src/http.ts.")
        self.assertFalse(explore["verifier"])
        self.assertTrue(self.agents["agent-a2"]["verifier"])

    def test_other_root_excluded(self):
        self.assertNotIn("claude-other", self.agents)

    def test_cost_enrichment(self):
        cost = [
            {"id": HERDR_ID, "usd": 0.5, "wall_s": 120, "active_s": 100},
            {"session_id": SID, "usd": 2.0},
            {"id": "agent-a1", "usd": 0.1},
        ]
        agents = {a["id"]: a for a in tree.build_tree(SID, cost_agents=cost, launches_dir=self.launches)}
        self.assertEqual(agents[HERDR_ID]["usd"], 0.5)
        self.assertEqual(agents[HERDR_ID]["wall_s"], 120)
        self.assertEqual(agents["main"]["usd"], 2.0)
        self.assertEqual(agents["agent-a1"]["usd"], 0.1)

    def test_empty_root_still_has_main(self):
        agents = tree.build_tree("no-such-session", launches_dir=self.launches)
        self.assertEqual([a["id"] for a in agents], ["main"])

    def test_is_verifier(self):
        self.assertTrue(tree.is_verifier(role="verify-reviewer"))
        self.assertTrue(tree.is_verifier(purpose="verify:triage"))
        self.assertTrue(tree.is_verifier(role="agent-verify-loop:verify-qa"))
        self.assertFalse(tree.is_verifier(role="Explore", purpose="explore repo"))

    def test_json_serializable(self):
        json.dumps(list(self.agents.values()))

    def test_registry_herdr_key(self):
        root = "dddddddd-0000-4000-8000-000000000004"
        child = "eeeeeeee-0000-4000-8000-000000000005"
        write_json(
            core.session_dir(root) / "session.json",
            {"root": root, "members": {
                root: {"sid": root, "depth": 0, "herdr": None},
                child: {"sid": child, "parent": root, "depth": 1, "herdr": "explore-abc123", "model": "haiku",
                        "started_at": "2026-11-17T10:00:00+00:00", "ended_at": "2026-11-17T10:05:00+00:00"},
            }},
        )
        agents = {a["id"]: a for a in tree.build_tree(root, launches_dir=self.launches)}
        self.assertIn("explore-abc123", agents)
        sub = agents["explore-abc123"]
        self.assertEqual((sub["sid"], sub["parent"], sub["kind"], sub["model"]), (child, "main", "herdr", "haiku"))
        self.assertEqual(sub["ended_at"], "2026-11-17T10:05:00+00:00")

    def test_interactive_done_result(self):
        root = "ffffffff-0000-4000-8000-000000000006"
        hid = "planner-1a2b"
        snap = core.session_dir(root) / "snap" / "herdr" / hid
        write_json(snap / "meta.json", {"id": hid, "role": "planner", "session_id": "s-planner", "status": "done",
                                        "parent_session_id": root})
        (snap / "result.md").write_text("Done: status 'approved' recorded")
        live = HOME / "agent-session" / root / hid
        live.mkdir(parents=True, exist_ok=True)
        (live / "notes.md").write_text("live notes")
        write_json(snap / "done.json", {"status": "approved", "result_file": str(live / "plan.md"),
                                        "paths": {"plan": str(live / "plan.md"), "notes": str(live / "notes.md"),
                                                  "gone": str(live / "gone.md")}})
        (snap / "artifacts").mkdir(exist_ok=True)
        (snap / "artifacts" / "result-plan.md").write_text("the real plan")
        (snap / "artifacts" / "plan-plan.md").write_text("the real plan")
        write_json(core.session_dir(root) / "session.json", {"root": root, "members": {root: {}}})
        a = {x["id"]: x for x in tree.build_tree(root, launches_dir=self.launches)}[hid]
        self.assertEqual(a["done_status"], "approved")
        self.assertEqual(a["result_excerpt"], "the real plan")
        self.assertEqual(a["result_path"], str(snap / "artifacts" / "result-plan.md"))
        arts = {x["name"]: (x["path"], x["saved"]) for x in a["artifacts"]}
        self.assertEqual(arts["plan"], (str(snap / "artifacts" / "plan-plan.md"), True))
        self.assertEqual(arts["notes"], (str(live / "notes.md"), False))
        self.assertEqual(arts["gone"], (None, False))

    def test_done_without_result_copy_falls_back(self):
        root = "abababab-0000-4000-8000-000000000007"
        hid = "verify-9z9z"
        snap = core.session_dir(root) / "snap" / "herdr" / hid
        write_json(snap / "meta.json", {"id": hid, "session_id": "s-verify", "parent_session_id": root})
        (snap / "result.md").write_text("Done: status 'passed' recorded")
        write_json(snap / "done.json", {"status": "passed", "result_file": "/nowhere/verify-1.md", "paths": {}})
        write_json(core.session_dir(root) / "session.json", {"root": root, "members": {root: {}}})
        a = {x["id"]: x for x in tree.build_tree(root, launches_dir=self.launches)}[hid]
        self.assertEqual(a["done_status"], "passed")
        self.assertEqual(a["result_excerpt"], "Done: status 'passed' recorded")
        self.assertEqual(a["artifacts"], [{"name": "result", "path": None, "source": "/nowhere/verify-1.md",
                                           "saved": False}])

    def test_live_done_paths_validated(self):
        root = "cdcdcdcd-0000-4000-8000-000000000008"
        hid = "planner-live"
        snap = core.session_dir(root) / "snap" / "herdr" / hid
        write_json(snap / "meta.json", {"id": hid, "session_id": "s-live", "parent_session_id": root})
        (snap / "result.md").write_text("Done: status 'approved' recorded")
        live = HOME / "agent-session" / root
        secret = HOME / "secret-live"
        secret.mkdir(parents=True, exist_ok=True)
        (secret / "id_rsa").write_text("PRIVATE KEY")
        live.mkdir(parents=True, exist_ok=True)
        (live / "key.md").symlink_to(secret / "id_rsa")
        (live / "linked").symlink_to(secret)
        (live / "big.md").write_bytes(b"b" * 6000)
        (live / "ok.md").write_text("fine")
        write_json(snap / "done.json", {"status": "approved", "result_file": str(live / "key.md"),
                                        "paths": {"parent": str(live / "linked" / "id_rsa"), "rel": "ok.md",
                                                  "big": str(live / "big.md"), "ok": str(live / "ok.md")}})
        write_json(core.session_dir(root) / "session.json", {"root": root, "members": {root: {}}})
        cfg = Path(core.config_path())
        old = cfg.read_text() if cfg.exists() else None
        self.addCleanup(lambda: cfg.write_text(old) if old is not None else cfg.unlink(missing_ok=True))
        write_json(cfg, {"snapshot": {"max_file_mb": 0.005}})
        a = {x["id"]: x for x in tree.build_tree(root, launches_dir=self.launches)}[hid]
        self.assertEqual(a["result_excerpt"], "Done: status 'approved' recorded")
        self.assertNotIn("PRIVATE KEY", json.dumps(a))
        paths = {x["name"]: x["path"] for x in a["artifacts"]}
        self.assertEqual(paths, {"result": None, "parent": None, "rel": None, "big": None, "ok": str(live / "ok.md")})

    def test_live_result_read_is_capped(self):
        root = "efefefef-0000-4000-8000-000000000009"
        hid = "planner-cap"
        snap = core.session_dir(root) / "snap" / "herdr" / hid
        write_json(snap / "meta.json", {"id": hid, "session_id": "s-cap", "parent_session_id": root})
        live = HOME / "agent-session" / root
        live.mkdir(parents=True, exist_ok=True)
        (live / "plan.md").write_text("live plan")
        write_json(snap / "done.json", {"status": "approved", "result_file": str(live / "plan.md")})
        write_json(core.session_dir(root) / "session.json", {"root": root, "members": {root: {}}})
        a = {x["id"]: x for x in tree.build_tree(root, launches_dir=self.launches)}[hid]
        self.assertEqual((a["result_excerpt"], a["result_path"]), ("live plan", str(live / "plan.md")))
        with unittest.mock.patch.object(tree.snapshot, "read_untrusted", return_value=None) as m:
            b = {x["id"]: x for x in tree.build_tree(root, launches_dir=self.launches)}[hid]
        m.assert_called_once_with(str(live / "plan.md"), 5 * 1024 * 1024)
        self.assertEqual(b["result_excerpt"], "")

    def test_non_interactive_has_no_done(self):
        a = self.agents[HERDR_ID]
        self.assertIsNone(a["done_status"])
        self.assertEqual(a["artifacts"], [])


if __name__ == "__main__":
    unittest.main()
