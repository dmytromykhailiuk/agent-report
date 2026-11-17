import json
import os
import shutil
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

import helpers
from helpers import run_cli

from reportlib import admin, core, render

DAY = 86400
FIX = helpers.REPO / "tests" / "fixtures" / "report"


def clean_state():
    shutil.rmtree(core.state_dir(), ignore_errors=True)
    core.state_dir().mkdir(parents=True)


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def make(root, name, age_days=0, html=True, now=None):
    now = now or time.time()
    rdir = core.reports_dir(root) / name
    rdir.mkdir(parents=True)
    generated = f"2026-11-{10 + int(name[-1]):02d}T10:00:00+00:00" if not age_days else _iso(now - age_days * DAY)
    core.write_json(rdir / "facts.json", {"title": f"T {name}", "generated": generated})
    if html:
        (rdir / "report.html").write_text("<html></html>", encoding="utf-8")
    t = now - age_days * DAY
    os.utime(rdir, (t, t))
    return rdir


def make_session(root, age_days=0, now=None):
    now = now or time.time()
    sdir = core.session_dir(root)
    sdir.mkdir(parents=True)
    (sdir / "events.jsonl").write_text("{}\n", encoding="utf-8")
    t = now - age_days * DAY
    for p in (sdir / "events.jsonl", sdir):
        os.utime(p, (t, t))
    return sdir


class ListOpenTest(unittest.TestCase):
    def setUp(self):
        clean_state()
        make("rootA", "r1")
        make("rootB", "r2", html=False)

    def test_list_json(self):
        r = run_cli("list", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual([e["id"] for e in data], ["r2", "r1"])
        by_id = {e["id"]: e for e in data}
        self.assertEqual(by_id["r1"]["status"], "rendered")
        self.assertEqual(by_id["r1"]["root"], "rootA")
        self.assertEqual(by_id["r1"]["title"], "T r1")
        self.assertTrue(by_id["r1"]["path"].endswith("report.html"))
        self.assertEqual(by_id["r2"]["status"], "collected")
        self.assertEqual(set(by_id["r1"]), {"root", "id", "title", "created", "path", "status"})

    def test_list_text(self):
        r = run_cli("list")
        self.assertEqual(len(r.stdout.strip().splitlines()), 2)

    def test_open_by_id_and_latest(self):
        opened = []
        with mock.patch.object(render, "open_path", lambda p: opened.append(str(p))):
            args = mock.Mock(report="r1", session=None)
            with mock.patch("builtins.print") as pr:
                self.assertEqual(admin.cmd_open(args), 0)
            expect = str((core.reports_dir("rootA") / "r1" / "report.html").resolve())
            self.assertEqual(opened, [expect])
            self.assertEqual(pr.call_args[0][0], (core.reports_dir("rootA") / "r1" / "report.html").resolve())

    def test_open_without_html_fails(self):
        r = run_cli("open", "r2")
        self.assertEqual(r.returncode, core.EXIT_USAGE)

    def test_open_unknown(self):
        r = run_cli("open", "zzz")
        self.assertEqual(r.returncode, core.EXIT_USAGE)


class GcTest(unittest.TestCase):
    def setUp(self):
        clean_state()
        self.now = time.time()
        make("oldroot", "r1", age_days=25, now=self.now)
        make_session("oldroot", age_days=25, now=self.now)
        make("mixed", "r1", age_days=25, now=self.now)
        make("mixed", "r2", age_days=1, now=self.now)
        make_session("mixed", age_days=1, now=self.now)
        make_session("orphan-old", age_days=11, now=self.now)
        make_session("orphan-new", age_days=2, now=self.now)

    def test_dry_run_deletes_nothing(self):
        reports, sessions = admin.run_gc(now=self.now, dry_run=True)
        self.assertEqual(sorted(f"{r.parent.name}/{r.name}" for r in reports), ["mixed/r1", "oldroot/r1"])
        self.assertEqual(sorted(s.name for s in sessions), ["oldroot", "orphan-old"])
        self.assertTrue((core.reports_dir("oldroot") / "r1").is_dir())
        self.assertTrue(core.session_dir("orphan-old").is_dir())
        self.assertFalse((core.state_dir() / "last_gc").exists())

    def test_real_run(self):
        admin.run_gc(now=self.now)
        self.assertFalse(core.reports_dir("oldroot").exists())
        self.assertFalse(core.session_dir("oldroot").exists())
        self.assertFalse(core.session_dir("orphan-old").exists())
        self.assertFalse((core.reports_dir("mixed") / "r1").exists())
        self.assertTrue((core.reports_dir("mixed") / "r2").is_dir())
        self.assertTrue(core.session_dir("mixed").is_dir())
        self.assertTrue(core.session_dir("orphan-new").is_dir())
        self.assertTrue((core.state_dir() / "last_gc").is_file())

    def test_session_with_recent_file_is_not_orphan(self):
        sdir = core.session_dir("orphan-old")
        (sdir / "notes.jsonl").write_text("{}\n", encoding="utf-8")
        _, sessions = admin.run_gc(now=self.now, dry_run=True)
        self.assertNotIn("orphan-old", [s.name for s in sessions])

    def test_config_retention_respected(self):
        core.write_json(core.config_path(), {"retention_days": 30})
        self.addCleanup(lambda: core.config_path().unlink())
        reports, _ = admin.run_gc(now=self.now, dry_run=True)
        self.assertEqual(reports, [])

    def _stamped(self, root, days):
        name = datetime.fromtimestamp(self.now - days * DAY).strftime("%Y%m%d-%H%M%S")
        rdir = core.reports_dir(root) / name
        rdir.mkdir(parents=True)
        return rdir

    def test_resumed_session_keeps_dir_when_report_expires(self):
        rdir = self._stamped("resumed", 25)
        sdir = make_session("resumed", age_days=1, now=self.now)
        reports, sessions = admin.run_gc(now=self.now)
        self.assertIn(rdir, reports)
        self.assertFalse(rdir.exists())
        self.assertTrue(sdir.is_dir())
        self.assertNotIn("resumed", [s.name for s in sessions])

    def test_inactive_session_with_expired_report_is_deleted(self):
        rdir = self._stamped("idle", 25)
        sdir = make_session("idle", age_days=12, now=self.now)
        reports, sessions = admin.run_gc(now=self.now)
        self.assertFalse(rdir.exists())
        self.assertFalse(sdir.exists())
        self.assertIn("idle", [s.name for s in sessions])

    def test_report_age_from_id_not_mtime(self):
        old = self._stamped("agecheck", 25)
        t = self.now
        os.utime(old, (t, t))
        new = self._stamped("agecheck", 1)
        fresh = self.now - 40 * DAY
        os.utime(new, (fresh, fresh))
        admin.run_gc(now=self.now)
        self.assertFalse(old.exists())
        self.assertTrue(new.is_dir())

    def test_cli_output(self):
        r = run_cli("gc", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("would delete report mixed/r1", r.stdout)
        r = run_cli("gc")
        self.assertEqual(r.returncode, 0)
        self.assertTrue((core.state_dir() / "last_gc").is_file())


if __name__ == "__main__":
    unittest.main()
