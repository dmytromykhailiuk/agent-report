import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import helpers
from reportlib import i18n

TEMPLATE = helpers.SKILL / "assets" / "report.html"
PREVIEW = helpers.SKILL / "assets" / "preview.py"
FIX = helpers.REPO / "tests" / "fixtures" / "report"
OTHER = {"generated", "lock", "vendored", "binary"}


def template_keys():
    return set(re.findall(r'\bt\("([a-z0-9_]+)"', TEMPLATE.read_text(encoding="utf-8")))


class LabelsTest(unittest.TestCase):
    def test_same_keys_in_every_language(self):
        en = set(i18n.LABELS["en"])
        for lang, table in i18n.LABELS.items():
            self.assertEqual(set(table), en, lang)
            self.assertTrue(all(isinstance(v, str) and v for v in table.values()), lang)

    def test_template_uses_only_known_keys(self):
        used = template_keys()
        self.assertGreater(len(used), 100)
        self.assertEqual(used - set(i18n.LABELS["en"]), set())

    def test_no_unused_keys(self):
        self.assertEqual(set(i18n.LABELS["en"]) - template_keys(), set())

    def test_placeholders_match(self):
        for key, en in i18n.LABELS["en"].items():
            self.assertEqual(set(re.findall(r"\{(\w+)\}", en)), set(re.findall(r"\{(\w+)\}", i18n.LABELS["uk"][key])), key)

    def test_fallback(self):
        self.assertEqual(i18n.labels("uk")["sec_changes"], "Зміни")
        self.assertEqual(i18n.labels("fr")["sec_changes"], "Changes")
        self.assertEqual(i18n.labels(None), i18n.LABELS["en"])
        saved = i18n.LABELS["uk"].pop("sec_retro")
        try:
            self.assertEqual(i18n.labels("uk")["sec_retro"], "Retro")
        finally:
            i18n.LABELS["uk"]["sec_retro"] = saved


class TemplateTest(unittest.TestCase):
    def setUp(self):
        self.src = TEMPLATE.read_text(encoding="utf-8")

    def test_single_placeholder(self):
        self.assertEqual(self.src.count("/*__DATA__*/null"), 1)
        self.assertIn("const DATA = /*__DATA__*/null;", self.src)

    def test_self_contained_and_safe(self):
        urls = set(re.findall(r"https?://[^\s\"')]+", self.src))
        self.assertEqual(urls, {"http://www.w3.org/2000/svg"})
        self.assertNotIn("innerHTML", self.src)
        self.assertNotIn("insertAdjacentHTML", self.src)
        self.assertNotIn("document.write", self.src)

    def test_localstorage_guarded(self):
        for m in re.finditer(r"localStorage", self.src):
            line = self.src[self.src.rfind("\n", 0, m.start()):self.src.find("\n", m.start())]
            self.assertIn("try", line)


class PreviewTest(unittest.TestCase):
    def test_preview_builds_payload(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "r.html"
            r = subprocess.run([sys.executable, str(PREVIEW), str(FIX / "facts.json"), str(FIX / "narrative.json"), "--lang", "uk", "--out", str(out)],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip().splitlines()[-1], str(out.resolve()))
            html = out.read_text(encoding="utf-8")
            self.assertNotIn("/*__DATA__*/null", html)
            raw = re.search(r"const DATA = (.*?);\n\(function", html, re.S).group(1)
            self.assertNotIn("<", raw)
            payload = json.loads(raw)
            self.assertEqual(set(payload) - {"markdown"}, {"facts", "evidence", "narrative", "validation", "meta", "lang", "labels"})
            self.assertEqual(payload["lang"], "uk")
            self.assertEqual(payload["labels"]["sec_changes"], "Зміни")
            self.assertEqual(set(payload["meta"]), {"version", "writer_model", "generated_at", "report_md_path", "report_dir", "patch_paths"})
            self.assertEqual(set(payload["meta"]["patch_paths"]), {"fetchkit", "dashboard"})

    def test_preview_missing_input(self):
        r = subprocess.run([sys.executable, str(PREVIEW), "/nope/facts.json", "/nope/n.json"], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2)


class FixtureContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.facts = json.loads((FIX / "facts.json").read_text(encoding="utf-8"))
        cls.ev = json.loads((FIX / "evidence.json").read_text(encoding="utf-8"))
        cls.nar = json.loads((FIX / "narrative.json").read_text(encoding="utf-8"))
        cls.files = {f["id"]: f for r in cls.facts["repos"] for f in r["files"]}

    def line_ok(self, ref):
        m = re.fullmatch(r"line:(.+)#([RL])(\d+)(?:-(\d+))?", ref)
        if not m or "file:" + m.group(1) not in self.files:
            return False
        a, b = int(m.group(3)), int(m.group(4) or m.group(3))
        for hk in self.files["file:" + m.group(1)]["hunks"]:
            s, n = (hk["new_start"], hk["new_lines"]) if m.group(2) == "R" else (hk["old_start"], hk["old_lines"])
            if s <= a <= b < s + n:
                return True
        return False

    def valid(self, ref):
        return ref in self.ev or self.line_ok(ref)

    def walk_refs(self, o, path="narrative"):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "refs":
                    for r in v:
                        yield path, r
                elif k in ("ref", "anchor") and isinstance(v, str):
                    yield path + "." + k, v
                else:
                    yield from self.walk_refs(v, path + "." + k)
        elif isinstance(o, list):
            for i, v in enumerate(o):
                yield from self.walk_refs(v, "%s[%d]" % (path, i))

    def test_evidence_records(self):
        kinds = {"prompt", "question", "plan", "note", "agent", "run", "attempt", "finding", "qa", "criterion", "file", "hunk", "line", "cost"}
        for k, v in self.ev.items():
            self.assertIn(v["kind"], kinds, k)
            self.assertTrue(v["label"], k)

    def test_all_refs_valid(self):
        for path, ref in self.walk_refs(self.nar):
            if path.endswith("flow.nodes") or ref is None:
                continue
            self.assertTrue(self.valid(ref), "%s -> %s" % (path, ref))
        for fid in self.nar["changes"]["reading_order"]:
            self.assertIn(fid, self.ev)

    def test_every_hunk_covered(self):
        nfiles = {nf["ref"]: nf for nf in self.nar["changes"]["files"]}
        grouped = {fid for g in self.nar["changes"]["groups"] for fid in g["files"]}
        for fid, f in self.files.items():
            if f["class"] in OTHER or fid in grouped:
                continue
            nf = nfiles[fid]
            if f["class"] in ("source", "test", "config"):
                self.assertTrue(nf["why"]["text"] and nf["why"]["refs"], fid)
            for k, hk in enumerate(f["hunks"], 1):
                covered = any(c["anchor"] == hk["id"] for c in nf["comments"]) or any(t["ref"] == hk["id"] and t["reason"] for t in nf["trivial_hunks"])
                for c in nf["comments"]:
                    m = re.fullmatch(r"line:.+#R(\d+)(?:-(\d+))?", c["anchor"])
                    if c["anchor"].startswith("line:" + fid[5:] + "#") and m:
                        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
                        covered |= hk["new_start"] <= a and b < hk["new_start"] + hk["new_lines"]
                self.assertTrue(covered, hk["id"])

    def test_semantic_rules(self):
        for c in self.nar["task"]["criteria"]:
            if c["status"] == "met":
                self.assertTrue(any(r.split(":")[0] in ("qa", "line", "f", "run") for r in c["refs"]), c)
        for d in self.nar["decisions"]:
            self.assertTrue(d["refs"])
            if d["who"] == "user":
                self.assertTrue(any(r.split(":")[0] in ("p", "q", "plan") for r in d["refs"]), d)
        ids = {n["id"] for n in self.nar["flow"]["nodes"]}
        for n in self.nar["flow"]["nodes"]:
            if n["state"] in ("new", "changed"):
                self.assertRegex(n["ref"], r"^(file|hunk):")
                self.assertIn(n["ref"], self.ev)
        for e in self.nar["flow"]["edges"]:
            self.assertIn(e["from"], ids)
            self.assertIn(e["to"], ids)
        self.assertEqual(self.nar["language"], self.facts["language"])
        self.assertLessEqual(len(self.nar["context"]["glossary"]), 8)

    def test_fixture_is_rich(self):
        self.assertEqual(len(self.facts["repos"]), 2)
        classes = {f["class"] for f in self.files.values()}
        self.assertTrue({"source", "test", "docs", "config", "lock"} <= classes)
        who = {d["who"] for d in self.nar["decisions"]}
        self.assertEqual(who, {"user", "agent", "sub-agent", "assumption"})
        states = {f["state"] for r in self.facts["verification"]["runs"] for a in r["attempts"] for f in a["findings"]}
        self.assertEqual(states, {"resolved", "open"})
        self.assertTrue(any(x["trivial_hunks"] for x in self.nar["changes"]["files"]))
        self.assertEqual(len(self.nar["flow"]["nodes"]), 5)


if __name__ == "__main__":
    unittest.main()
