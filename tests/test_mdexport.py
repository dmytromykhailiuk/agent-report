import json
import unittest

import helpers

from reportlib import mdexport

FIX = helpers.REPO / "tests" / "fixtures" / "report"


def load(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


class MarkdownTest(unittest.TestCase):
    def setUp(self):
        self.facts = load("facts")
        self.nar = load("narrative")

    def test_uk_snapshot_sections(self):
        md = mdexport.to_markdown(self.facts, self.nar, "uk")
        lines = md.splitlines()
        self.assertEqual(lines[0], "# " + self.facts["title"])
        headings = [l for l in lines if l.startswith("## ")]
        from reportlib import i18n

        L = i18n.labels("uk")
        expected = [L[k] for k in ("sec_tldr", "sec_task", "sec_decisions", "sec_changes", "sec_verification", "sec_result", "sec_risks", "sec_retro", "sec_cost")]
        self.assertEqual([h[3:] for h in headings], expected)
        self.assertIn("| " + L["col_criterion"] + " | " + L["col_status"] + " |", md)
        self.assertIn("✗", md)
        self.assertIn("`fetchkit/src/retry.ts` (+47/−0)", md)
        self.assertIn("$4.87", md)
        self.assertTrue(md.endswith("\n"))
        self.assertFalse(md.endswith("\n\n"))

    def test_en_labels_differ(self):
        md = mdexport.to_markdown(self.facts, self.nar, "en")
        self.assertIn("## TL;DR", md)
        self.assertIn("## Decisions", md)
        self.assertNotIn("## Коротко", md)

    def test_deterministic(self):
        self.assertEqual(mdexport.to_markdown(self.facts, self.nar, "en"), mdexport.to_markdown(self.facts, self.nar, "en"))

    def test_no_evidence_ids(self):
        md = mdexport.to_markdown(self.facts, self.nar, "uk")
        for token in ("q:toolu", "run:2026", "hunk:fetchkit", "line:fetchkit", "ag:explore"):
            self.assertNotIn(token, md)

    def test_alternatives_and_pipes_escaped(self):
        nar = json.loads(json.dumps(self.nar))
        nar["task"]["criteria"][0]["text"] = "a | b"
        md = mdexport.to_markdown(self.facts, nar, "en")
        self.assertIn("a \\| b", md)
        self.assertIn("~~", md)

    def test_empty_narrative(self):
        md = mdexport.to_markdown({"title": "T", "repos": []}, {}, "en")
        self.assertEqual(md, "# T\n")

    def test_no_diff_in_output(self):
        md = mdexport.to_markdown(self.facts, self.nar, "en")
        self.assertNotIn("@@", md)
        self.assertNotIn("+export interface", md)


if __name__ == "__main__":
    unittest.main()
