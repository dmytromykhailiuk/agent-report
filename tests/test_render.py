import copy
import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

import helpers
from helpers import STATE, run_cli

from reportlib import core, render

FIX = helpers.REPO / "tests" / "fixtures" / "report"


def make_report(name="20261117-100000", root="rootA", narrative=True, parts=False):
    rdir = core.reports_dir(root) / name
    if rdir.exists():
        shutil.rmtree(rdir)
    rdir.mkdir(parents=True)
    for f in ("facts", "evidence"):
        shutil.copy(FIX / f"{f}.json", rdir / f"{f}.json")
    if narrative:
        shutil.copy(FIX / "narrative.json", rdir / "narrative.json")
    (rdir / "writer-task.md").write_text("task", encoding="utf-8")
    (rdir / "narrative.parts").mkdir()
    stale = rdir / "narrative.parts" / "summary.json"
    stale.write_text("{}", encoding="utf-8")
    os.utime(stale, (1, 1))
    return rdir


def data_of(html):
    marker = "const DATA = "
    start = html.index(marker) + len(marker)
    end = html.index(";\n", start)
    return json.loads(html[start:end])


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.rdir = make_report()
        self.opened = []
        p = mock.patch.object(render, "open_path", lambda path: self.opened.append(str(path)))
        p.start()
        self.addCleanup(p.stop)

    def test_payload_injected_and_escaped(self):
        facts = json.loads((self.rdir / "facts.json").read_text())
        facts["title"] = "</script><b>x</b>"
        (self.rdir / "facts.json").write_text(json.dumps(facts), encoding="utf-8")
        res, rc = render.render_report(self.rdir, open_browser=False)
        self.assertEqual(rc, 0)
        html = (self.rdir / "report.html").read_text(encoding="utf-8")
        self.assertNotIn("</script><b>", html)
        self.assertIn("\\u003c/script>", html)
        self.assertEqual(data_of(html)["facts"]["title"], "</script><b>x</b>")

    def test_payload_shape(self):
        render.render_report(self.rdir, open_browser=False)
        data = data_of((self.rdir / "report.html").read_text(encoding="utf-8"))
        self.assertEqual(data["lang"], "uk")
        self.assertTrue(data["markdown"].startswith("# "))
        self.assertEqual(data["meta"]["report_md_path"], str((self.rdir / "report.md").resolve()))
        self.assertIn("fetchkit", data["meta"]["patch_paths"])
        self.assertFalse(data["validation"]["incomplete"])
        self.assertTrue((self.rdir / "report.md").is_file())

    def test_lang_overrides_labels_only(self):
        render.render_report(self.rdir, lang="en", open_browser=False)
        data = data_of((self.rdir / "report.html").read_text(encoding="utf-8"))
        self.assertEqual(data["lang"], "en")
        self.assertEqual(data["labels"]["sec_tldr"], "TL;DR")
        self.assertEqual(data["narrative"]["language"], "uk")

    def test_intermediates_deleted_and_kept(self):
        render.render_report(self.rdir, open_browser=False)
        names = {p.name for p in self.rdir.iterdir()}
        for gone in ("writer-task.md", "narrative.parts", "validation.json"):
            self.assertNotIn(gone, names)
        for kept in ("facts.json", "evidence.json", "narrative.json", "report.html", "report.md"):
            self.assertIn(kept, names)

    def test_incomplete_banner_keeps_valid_parts(self):
        nar = json.loads((FIX / "narrative.json").read_text())
        nar["result"] = {"works_now": [{"text": "no refs here"}]}
        (self.rdir / "narrative.json").write_text(json.dumps(nar), encoding="utf-8")
        shutil.rmtree(self.rdir / "narrative.parts")
        res, rc = render.render_report(self.rdir, open_browser=False)
        _, validation = res
        self.assertTrue(validation["incomplete"])
        self.assertIn("result", validation["sections"])
        data = data_of((self.rdir / "report.html").read_text(encoding="utf-8"))
        self.assertNotIn("result", data["narrative"])
        self.assertIn("summary", data["narrative"])
        self.assertTrue(data["validation"]["incomplete"])
        self.assertTrue((self.rdir / "validation.json").is_file())
        self.assertTrue((self.rdir / "writer-task.md").is_file())

    def test_incomplete_drops_only_bad_file_entry(self):
        nar = json.loads((FIX / "narrative.json").read_text())
        victim = nar["changes"]["files"][0]
        victim["why"] = None
        (self.rdir / "narrative.json").write_text(json.dumps(nar), encoding="utf-8")
        shutil.rmtree(self.rdir / "narrative.parts")
        res, _ = render.render_report(self.rdir, open_browser=False)
        self.assertTrue(res[1]["incomplete"])
        data = data_of((self.rdir / "report.html").read_text(encoding="utf-8"))
        refs = [f["ref"] for f in data["narrative"]["changes"]["files"]]
        self.assertNotIn(victim["ref"], refs)
        self.assertTrue(refs)

    def test_soft_items_stripped(self):
        res, _ = render.render_report(self.rdir, open_browser=False)
        self.assertEqual(res[1]["refs_dropped"], len(res[1]["soft"]))

    def test_merges_parts_when_narrative_missing(self):
        (self.rdir / "narrative.json").unlink()
        nar = json.loads((FIX / "narrative.json").read_text())
        parts = self.rdir / "narrative.parts"
        for name, value in nar.items():
            if name in ("schema", "language", "changes") or value is None:
                continue
            (parts / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")
        (parts / "changes.1.json").write_text(json.dumps(nar["changes"]), encoding="utf-8")
        res, rc = render.render_report(self.rdir, open_browser=False)
        self.assertEqual(rc, 0)
        self.assertFalse(res[1]["incomplete"], res[1]["errors"])
        self.assertTrue((self.rdir / "narrative.json").is_file())

    def test_screenshots_embedded_with_limits(self):
        facts = json.loads((self.rdir / "facts.json").read_text())
        qa = facts["verification"]["runs"][0]["attempts"][0]["qa"][0]
        (self.rdir / "ok.png").write_bytes(b"\x89PNG" + b"0" * 100)
        (self.rdir / "big.png").write_bytes(b"0" * (render.SHOT_MAX_BYTES + 1))
        qa["screenshots"] = [
            {"id": "qa:x/shot1", "path": "ok.png"},
            {"id": "qa:x/shot2", "path": "big.png"},
            {"id": "qa:x/shot3", "path": "missing.png"},
        ]
        shots = render.embed_screenshots(facts, self.rdir)
        self.assertEqual(list(shots), ["qa:x/shot1"])
        self.assertTrue(shots["qa:x/shot1"].startswith("data:image/png;base64,"))
        with mock.patch.object(render, "SHOTS_TOTAL_BYTES", 50):
            self.assertEqual(render.embed_screenshots(facts, self.rdir), {})

    def test_open_called_unless_no_open(self):
        render.render_report(self.rdir, open_browser=True)
        self.assertEqual(self.opened, [str((self.rdir / "report.html").resolve())])
        self.opened.clear()
        render.render_report(self.rdir, open_browser=False)
        self.assertEqual(self.opened, [])

    def test_missing_narrative(self):
        (self.rdir / "narrative.json").unlink()
        shutil.rmtree(self.rdir / "narrative.parts")
        res, rc = render.render_report(self.rdir, open_browser=False)
        self.assertIsNone(res)
        self.assertEqual(rc, core.EXIT_USAGE)


class RenderCliTest(unittest.TestCase):
    def test_last_line_is_absolute_html_path(self):
        rdir = make_report("20261117-110000", "rootCli")
        r = run_cli("render", "--report", rdir.name, "--no-open")
        self.assertEqual(r.returncode, 0, r.stderr)
        last = r.stdout.strip().splitlines()[-1]
        self.assertTrue(Path(last).is_absolute())
        self.assertEqual(last, str((rdir / "report.html").resolve()))
        self.assertTrue(Path(last).is_file())

    def test_unknown_report(self):
        r = run_cli("render", "--report", "nope", "--no-open")
        self.assertEqual(r.returncode, core.EXIT_USAGE)


class PreviewTest(unittest.TestCase):
    def test_preview_still_works(self):
        import subprocess
        import sys

        out = STATE / "preview.html"
        r = subprocess.run(
            [sys.executable, str(helpers.SKILL / "assets" / "preview.py"), str(FIX / "facts.json"), str(FIX / "narrative.json"), "--out", str(out)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip().splitlines()[-1], str(out.resolve()))
        self.assertIn("const DATA = {", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
