import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from reportlib import core, notes


class NotesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        patcher = mock.patch.dict(
            os.environ,
            {"AGENT_REPORT_STATE_DIR": self.tmp, "CLAUDE_CODE_SESSION_ID": "s1", "HERDR_ROOT_SESSION_ID": "root-n"},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def records(self):
        return core.read_jsonl(Path(self.tmp) / "sessions" / "root-n" / "notes.jsonl")

    def test_note_appends_with_sequential_ids(self):
        r = helpers.run_cli("note", "decision", "use sqlite", "--why", "simple", "--alt", "postgres",
                            "--files", "a.py,b.py", env=dict(os.environ))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "noted d1")
        r = helpers.run_cli("note", "risk", "may be slow", env=dict(os.environ))
        self.assertEqual(r.stdout.strip(), "noted d2")
        recs = self.records()
        self.assertEqual([x["id"] for x in recs], ["d1", "d2"])
        self.assertEqual(recs[0]["alternatives"], ["postgres"])
        self.assertEqual(recs[0]["files"], ["a.py", "b.py"])
        self.assertEqual(recs[0]["why"], "simple")
        self.assertEqual(recs[0]["sid"], "s1")
        self.assertTrue(recs[0]["hash"])

    def test_duplicate_merges_by(self):
        helpers.run_cli("note", "decision", "use sqlite", "--by", "agent-a", env=dict(os.environ))
        r = helpers.run_cli("note", "decision", "use  sqlite", "--by", "agent-b", env=dict(os.environ))
        self.assertEqual(r.stdout.strip(), "noted d1")
        recs = self.records()
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["by"], "agent-a,agent-b")

    def test_invalid_kind_rejected(self):
        r = helpers.run_cli("note", "nonsense", "x", env=dict(os.environ))
        self.assertEqual(r.returncode, 2)

    def test_notes_json_and_text(self):
        helpers.run_cli("note", "assumption", "input is utf-8", env=dict(os.environ))
        r = helpers.run_cli("notes", "--json", env=dict(os.environ))
        data = json.loads(r.stdout)
        self.assertEqual(data[0]["kind"], "assumption")
        r = helpers.run_cli("notes", env=dict(os.environ))
        self.assertIn("d1", r.stdout)

    def test_notes_empty(self):
        r = helpers.run_cli("notes", "--json", env=dict(os.environ))
        self.assertEqual(json.loads(r.stdout), [])

    def test_note_without_session(self):
        env = dict(os.environ, CLAUDE_CODE_SESSION_ID="", CLAUDE_SESSION_ID="", HERDR_ROOT_SESSION_ID="")
        r = helpers.run_cli("note", "risk", "x", env=env)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
