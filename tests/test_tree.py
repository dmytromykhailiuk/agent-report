import json
import unittest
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


if __name__ == "__main__":
    unittest.main()
