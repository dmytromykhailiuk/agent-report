import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from helpers import HOME
from reportlib import transcript

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "transcripts"
SID = "aaaaaaaa-0000-4000-8000-000000000001"


def install_fixture(home):
    dest = Path(home) / ".claude" / "projects"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(FIXTURES / "projects", dest)
    return dest / "-work-boom" / f"{SID}.jsonl"


class ParseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = install_fixture(HOME)
        cls.parsed = transcript.parse_transcript(cls.path)

    def test_prompts_only_real_user_text(self):
        texts = [p["text"] for p in self.parsed["prompts"]]
        self.assertEqual(
            texts,
            [
                "Add a retry option to the fetch helper in src/http.ts",
                "Also make the default retry count configurable",
            ],
        )
        self.assertEqual([p["id"] for p in self.parsed["prompts"]], ["p:1", "p:2"])
        self.assertEqual(self.parsed["prompts"][0]["ts"], "2026-11-10T09:00:05.000Z")

    def test_question_with_answers(self):
        self.assertEqual(len(self.parsed["questions"]), 1)
        call = self.parsed["questions"][0]
        self.assertEqual(call["id"], "q:toolu_ask1")
        q0, q1 = call["questions"]
        self.assertEqual(q0["id"], "q:toolu_ask1.0")
        self.assertEqual(q0["answer"], ["Exponential backoff (Recommended)"])
        self.assertEqual([o["recommended"] for o in q0["options"]], [True, False])
        self.assertEqual(q0["notes"], "keeps load low")
        self.assertTrue(q1["multi"])
        self.assertEqual(q1["answer"], ["Jitter", "Max, capped"])
        self.assertFalse(call["rejected"])

    def test_plan(self):
        self.assertEqual(len(self.parsed["plans"]), 1)
        plan = self.parsed["plans"][0]
        self.assertEqual(plan["id"], "plan:1")
        self.assertTrue(plan["approved"])
        self.assertEqual(plan["path"], "/home/u/.claude/plans/p1.md")
        self.assertIn("Edit src/http.ts", plan["text"])

    def test_edits_skip_errors(self):
        paths = [(e["tool"], e["file_path"], e["type"]) for e in self.parsed["edits"]]
        self.assertEqual(
            paths,
            [
                ("Edit", "/work/boom/src/http.ts", "update"),
                ("Write", "/work/boom/src/retry.ts", "create"),
            ],
        )
        edit = self.parsed["edits"][0]
        self.assertEqual(edit["original_file"], "export const a = 1\n")
        self.assertEqual(edit["structured_patch"][0]["newLines"], 2)

    def test_bash_edit_flags(self):
        flagged = {b["tool_use_id"]: b for b in self.parsed["bash_edits"]}
        self.assertEqual(list(flagged), ["toolu_bash1"])
        self.assertIn("sed-in-place", flagged["toolu_bash1"]["reasons"])
        self.assertEqual(flagged["toolu_bash1"]["targets"], ["notes.txt"])

    def test_last_assistant_question(self):
        la = self.parsed["last_assistant"]
        self.assertTrue(la["is_question"])
        self.assertTrue(la["text"].startswith("Done."))
        self.assertEqual(la["length"], len(la["text"]))

    def test_meta(self):
        self.assertEqual(self.parsed["ai_title"], "Retry option for fetch helper")
        self.assertEqual(self.parsed["models"], ["claude-opus-5-5"])
        self.assertEqual(self.parsed["first_ts"], "2026-11-10T09:00:00.000Z")
        self.assertEqual(self.parsed["last_ts"], "2026-11-10T09:07:05.000Z")
        self.assertEqual(self.parsed["cwd"], "/work/boom")
        self.assertEqual(self.parsed["git_branch"], "feature/x")
        cost = self.parsed["cost_state"]
        self.assertEqual(cost["total_cost_usd"], 1.25)
        self.assertEqual(cost["lines_added"], 12)
        self.assertEqual(cost["lines_removed"], 3)
        self.assertIn("claude-opus-5-5", cost["model_usage"])

    def test_missing_file_is_empty(self):
        parsed = transcript.parse_transcript(HOME / "nope.jsonl")
        self.assertEqual(parsed["prompts"], [])
        self.assertIsNone(parsed["cost_state"])
        self.assertFalse(parsed["last_assistant"]["is_question"])


class RejectedTest(unittest.TestCase):
    def test_rejected_plan_and_question(self):
        lines = [
            {"type": "assistant", "timestamp": "2026-11-10T10:00:00Z", "message": {"model": "m", "content": [
                {"type": "tool_use", "id": "t1", "name": "ExitPlanMode", "input": {"plan": "P"}},
                {"type": "tool_use", "id": "t2", "name": "AskUserQuestion", "input": {"questions": [
                    {"question": "Q?", "header": "h", "multiSelect": False, "options": [{"label": "A", "description": ""}, {"label": "B", "description": ""}]}]}},
            ]}},
            {"type": "user", "timestamp": "2026-11-10T10:00:05Z", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "The user doesn't want to proceed with this tool use. The tool use was rejected", "is_error": True}]}},
        ]
        parsed = transcript.parse_lines(lines)
        self.assertFalse(parsed["plans"][0]["approved"])
        self.assertEqual(parsed["plans"][0]["text"], "P")
        self.assertEqual(parsed["questions"][0]["questions"][0]["answer"], None)
        self.assertTrue(parsed["last_assistant"]["pending_question"])
        self.assertTrue(parsed["last_assistant"]["is_question"])


class FindTest(unittest.TestCase):
    def test_find_transcript(self):
        path = install_fixture(HOME)
        self.assertEqual(Path(transcript.find_transcript(SID)), path)
        self.assertIsNone(transcript.find_transcript("missing-sid"))
        self.assertIsNone(transcript.find_transcript("../etc"))

    def test_find_in_other_config_dir(self):
        other = HOME / ".claude-work" / "projects" / "-x"
        other.mkdir(parents=True, exist_ok=True)
        f = other / "bbbb.jsonl"
        f.write_text("{}\n")
        self.assertEqual(Path(transcript.find_transcript("bbbb")), f)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(HOME / "custom")}):
            custom = HOME / "custom" / "projects" / "-y"
            custom.mkdir(parents=True, exist_ok=True)
            (custom / "cccc.jsonl").write_text("{}\n")
            self.assertEqual(Path(transcript.find_transcript("cccc")), custom / "cccc.jsonl")

    def test_subagents(self):
        path = install_fixture(HOME)
        subs = transcript.list_subagents(path)
        self.assertEqual([s["id"] for s in subs], ["agent-a1", "agent-a2"])
        explore = subs[0]
        self.assertEqual(explore["agent_type"], "Explore")
        self.assertEqual(explore["description"], "Find retry helpers")
        self.assertEqual(explore["first_prompt"], "Search the repo for retry helpers.")
        self.assertEqual(explore["last_text"], "Found src/http.ts.")
        self.assertEqual(explore["models"], ["claude-sonnet-5-5"])
        self.assertEqual(explore["first_ts"], "2026-11-10T09:00:20.000Z")


if __name__ == "__main__":
    unittest.main()
