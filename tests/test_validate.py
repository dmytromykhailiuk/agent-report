import copy
import json
import unittest
from pathlib import Path

from helpers import STATE, run_cli

from reportlib import validate

FX = Path(__file__).resolve().parent / "fixtures" / "validate"
A = "demo/src/app.py"
T = "demo/tests/test_app.py"
R = "demo/README.md"


def load(rel):
    return json.loads((FX / rel).read_text(encoding="utf-8"))


FACTS = load("facts.json")
EVIDENCE = load("evidence.json")


def good_narrative():
    parts = {p.stem: load(f"good/{p.name}") for p in (FX / "good").glob("*.json") if not p.stem.startswith("changes")}
    nar = {"schema": 1, "language": "en", **parts}
    nar["changes"] = validate.merge_changes([load("good/changes.1.json"), load("good/changes.2.json")])
    return nar


def codes(res):
    return [e["code"] for e in res["errors"]]


def soft_codes(res):
    return [e["code"] for e in res["soft"]]


class ValidateAllTests(unittest.TestCase):
    def check(self, nar):
        return validate.validate_all(nar, FACTS, EVIDENCE)

    def test_good_passes_with_coverage(self):
        res = self.check(good_narrative())
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["soft"], [])
        self.assertEqual(res["coverage"], {"hunks_total": 4, "hunks_commented": 3, "hunks_trivial": 1})

    def test_language_mismatch(self):
        nar = good_narrative()
        nar["language"] = "uk"
        self.assertIn("language", codes(self.check(nar)))

    def test_missing_required_section(self):
        nar = good_narrative()
        del nar["risks"]
        res = self.check(nar)
        self.assertIn("missing-section", codes(res))
        self.assertIn("risks", res["invalid_sections"])

    def test_claim_without_refs(self):
        nar = good_narrative()
        nar["summary"]["tldr"][0]["refs"] = []
        self.assertIn("claim-no-refs", codes(self.check(nar)))

    def test_bad_ref_has_suggestion(self):
        nar = good_narrative()
        nar["summary"]["tldr"][0]["refs"] = ["p:11"]
        res = self.check(nar)
        err = next(e for e in res["errors"] if e["code"] == "bad-ref")
        self.assertEqual(err["path"], "summary.tldr[0].refs[0]")
        self.assertIn("p:1", err["hint"])

    def test_headline_too_long(self):
        nar = good_narrative()
        nar["summary"]["headline"] = "x" * 141
        self.assertIn("limit", codes(self.check(nar)))

    def test_anchor_crossing_hunk_boundary(self):
        nar = good_narrative()
        nar["changes"]["files"][0]["comments"][1]["anchor"] = f"line:{A}#R11-43"
        self.assertIn("anchor-outside-hunk", codes(self.check(nar)))

    def test_anchor_on_other_file(self):
        nar = good_narrative()
        nar["changes"]["files"][0]["comments"][0]["anchor"] = f"hunk:{T}#H1"
        self.assertIn("anchor-wrong-file", codes(self.check(nar)))

    def test_old_side_line_anchor(self):
        nar = good_narrative()
        nar["changes"]["files"][0]["comments"][1]["anchor"] = f"line:{A}#L40-41"
        res = self.check(nar)
        self.assertTrue(res["ok"], res["errors"])

    def test_missing_why_for_source(self):
        nar = good_narrative()
        nar["changes"]["files"][0]["why"] = None
        self.assertIn("missing-why", codes(self.check(nar)))

    def test_uncovered_hunk(self):
        nar = good_narrative()
        nar["changes"]["files"][0]["comments"].pop(1)
        res = self.check(nar)
        err = next(e for e in res["errors"] if e["code"] == "uncovered-hunk")
        self.assertEqual(err["value"], f"hunk:{A}#H2")
        self.assertEqual(res["coverage"]["hunks_commented"], 2)

    def test_trivial_needs_reason(self):
        nar = good_narrative()
        nar["changes"]["files"][2]["trivial_hunks"][0]["reason"] = " "
        res = self.check(nar)
        self.assertIn("schema", codes(res))
        self.assertIn("uncovered-hunk", codes(res))

    def test_trivial_hunk_of_other_file(self):
        nar = good_narrative()
        nar["changes"]["files"][2]["trivial_hunks"][0]["ref"] = f"hunk:{A}#H1"
        self.assertIn("bad-ref", codes(self.check(nar)))

    def test_missing_file_in_complete_mode(self):
        nar = good_narrative()
        nar["changes"]["files"].pop(1)
        self.assertIn("file-missing", codes(self.check(nar)))

    def test_generated_group_needs_no_comments(self):
        res = self.check(good_narrative())
        self.assertNotIn("uncovered-hunk", codes(res))

    def test_criterion_met_needs_proof(self):
        nar = good_narrative()
        nar["task"]["criteria"][0]["refs"] = ["p:1"]
        self.assertIn("criterion-unproven", codes(self.check(nar)))

    def test_user_decision_needs_user_ref(self):
        nar = good_narrative()
        nar["decisions"][0]["refs"] = ["d:1"]
        self.assertIn("user-decision-ref", codes(self.check(nar)))

    def test_decision_without_refs(self):
        nar = good_narrative()
        nar["decisions"][1]["refs"] = []
        self.assertIn("claim-no-refs", codes(self.check(nar)))

    def test_flow_new_node_needs_file_ref(self):
        nar = good_narrative()
        nar["flow"]["nodes"][0]["ref"] = None
        self.assertIn("flow-ref", codes(self.check(nar)))

    def test_flow_edge_to_missing_node(self):
        nar = good_narrative()
        nar["flow"]["edges"][0]["to"] = "zzz"
        self.assertIn("flow-edge", codes(self.check(nar)))

    def test_flow_node_cap(self):
        nar = good_narrative()
        nar["flow"]["nodes"] = [{"id": f"n{i}", "label": "x", "state": "unchanged", "ref": None, "note": None} for i in range(15)]
        nar["flow"]["edges"] = []
        self.assertIn("limit", codes(self.check(nar)))

    def test_retro_cap_is_hard(self):
        nar = good_narrative()
        nar["retro"]["went_well"] = [{"text": "x", "refs": ["run:r1"]}] * 6
        self.assertIn("limit", codes(self.check(nar)))

    def test_investigation_required_for_debug(self):
        facts = copy.deepcopy(FACTS)
        facts["task_type"] = "debug"
        res = validate.validate_all(good_narrative(), facts, EVIDENCE)
        self.assertIn("missing-section", codes(res))


class SoftRuleTests(unittest.TestCase):
    def test_glossary_over_limit_is_soft_and_stripped(self):
        nar = good_narrative()
        nar["context"]["glossary"] = [{"term": f"t{i}", "definition": "d"} for i in range(10)]
        res = validate.validate_all(nar, FACTS, EVIDENCE)
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(soft_codes(res).count("limit"), 2)
        out = validate.strip_soft(nar, res)
        self.assertEqual(len(out["context"]["glossary"]), 8)
        self.assertEqual(len(nar["context"]["glossary"]), 10)

    def test_risk_with_bad_ref_is_soft(self):
        nar = good_narrative()
        nar["risks"].append({"text": "bad", "severity": "low", "check": None, "refs": ["p:77"]})
        res = validate.validate_all(nar, FACTS, EVIDENCE)
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["stripped"], ["risks[1]"])
        self.assertEqual(len(validate.strip_soft(nar, res)["risks"]), 1)

    def test_followup_and_retro_claims_soft(self):
        nar = good_narrative()
        nar["result"]["followups"].append({"text": "x", "refs": []})
        nar["retro"]["went_badly"].append({"text": "y", "refs": ["nope"]})
        res = validate.validate_all(nar, FACTS, EVIDENCE)
        self.assertTrue(res["ok"], res["errors"])
        out = validate.strip_soft(nar, res)
        self.assertEqual(len(out["result"]["followups"]), 1)
        self.assertEqual(out["retro"]["went_badly"], [])

    def test_duplicate_anchor_is_soft_and_dropped(self):
        nar = good_narrative()
        dup = copy.deepcopy(nar["changes"]["files"][0]["comments"][0])
        nar["changes"]["files"][0]["comments"].append(dup)
        res = validate.validate_all(nar, FACTS, EVIDENCE)
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(soft_codes(res), ["duplicate-anchor"])
        out = validate.strip_soft(nar, res)
        self.assertEqual(len(out["changes"]["files"][0]["comments"]), 2)

    def test_multiple_strips_in_one_list_keep_order(self):
        nar = good_narrative()
        nar["risks"] = [
            {"text": "a", "severity": "low", "check": None, "refs": ["zz"]},
            {"text": "b", "severity": "low", "check": None, "refs": ["run:r1"]},
            {"text": "c", "severity": "low", "check": None, "refs": []},
        ]
        res = validate.validate_all(nar, FACTS, EVIDENCE)
        self.assertEqual([r["text"] for r in validate.strip_soft(nar, res)["risks"]], ["b"])


class ValidateSectionTests(unittest.TestCase):
    def test_batch_changes_partial_is_ok(self):
        res = validate.validate_section("changes", load("good/changes.1.json"), FACTS, EVIDENCE)
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["coverage"]["hunks_total"], 2)

    def test_bad_uncovered_fixture(self):
        res = validate.validate_section("changes", load("bad/changes.uncovered.json"), FACTS, EVIDENCE)
        self.assertEqual(codes(res), ["uncovered-hunk"])

    def test_bad_anchor_fixture(self):
        res = validate.validate_section("changes", load("bad/changes.badanchor.json"), FACTS, EVIDENCE)
        self.assertIn("anchor-outside-hunk", codes(res))
        self.assertIn("uncovered-hunk", codes(res))

    def test_bad_refs_fixture(self):
        res = validate.validate_section("summary", load("bad/summary.badrefs.json"), FACTS, EVIDENCE)
        self.assertEqual(sorted(codes(res)), ["bad-ref", "claim-no-refs"])

    def test_unknown_section(self):
        with self.assertRaises(ValueError):
            validate.validate_section("nope", {}, FACTS, EVIDENCE)

    def test_non_object_section(self):
        res = validate.validate_section("task", [], FACTS, EVIDENCE)
        self.assertEqual(codes(res), ["schema"])


class CliTests(unittest.TestCase):
    ROOT = "root-validate"

    @classmethod
    def setUpClass(cls):
        rd = STATE / "agent-report" / "reports" / cls.ROOT / "20261117-100000"
        rd.mkdir(parents=True)
        (rd / "facts.json").write_text(json.dumps(FACTS))
        (rd / "evidence.json").write_text(json.dumps(EVIDENCE))
        cls.rdir = rd
        cls.env = {"HERDR_ROOT_SESSION_ID": cls.ROOT}

    def put(self, section, data, batch=None, *extra):
        args = ["put", "--report", "latest", "--section", section, *extra]
        if batch is not None:
            args += ["--batch", str(batch)]
        return run_cli(*args, env=self.env, input=json.dumps(data))

    def test_flow(self):
        for name in ("summary", "context", "task", "flow", "decisions", "verification", "result", "risks", "retro"):
            r = self.put(name, load(f"good/{name}.json"))
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stdout)
        bad = self.put("summary", load("bad/summary.badrefs.json"))
        self.assertEqual(bad.returncode, 3)
        self.assertIn("1. summary.tldr[0].refs[0] [bad-ref]", bad.stdout)
        self.assertIn("hint:", bad.stdout)
        badj = self.put("summary", load("bad/summary.badrefs.json"), None, "--json")
        self.assertEqual(len(json.loads(badj.stdout)["errors"]), 2)

        r = run_cli("validate", "--report", "latest", env=self.env)
        self.assertEqual(r.returncode, 3)
        self.assertIn("missing-section", r.stdout)

        self.assertEqual(self.put("changes", load("bad/changes.uncovered.json"), 1).returncode, 3)
        self.assertEqual(self.put("changes", load("good/changes.1.json"), 1).returncode, 0)
        self.assertEqual(self.put("changes", load("good/changes.2.json"), 2).returncode, 0)

        r = run_cli("validate", "--report", "20261117-100000", "--json", env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout)
        res = json.loads(r.stdout)
        self.assertTrue(res["ok"])
        self.assertEqual(res["coverage"]["hunks_total"], 4)
        merged = json.loads((self.rdir / "narrative.json").read_text())
        self.assertEqual(merged["language"], "en")
        self.assertEqual(len(merged["changes"]["files"]), 3)
        self.assertTrue((self.rdir / "validation.json").is_file())

    def test_put_rejects_bad_json_and_section(self):
        r = run_cli("put", "--report", "latest", "--section", "summary", env=self.env, input="{nope")
        self.assertEqual(r.returncode, 3)
        self.assertIn("[json]", r.stdout)
        r = run_cli("put", "--report", "latest", "--section", "bogus", env=self.env, input="{}")
        self.assertEqual(r.returncode, 2)

    def test_unknown_report(self):
        r = run_cli("validate", "--report", "19990101-000000", env=self.env)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
