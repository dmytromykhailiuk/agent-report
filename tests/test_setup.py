import json
import os
import unittest
from datetime import datetime, timedelta, timezone

from helpers import CLI, HOME, STATE, run_cli

from reportlib import core, setup

SETTINGS = HOME / "settings-test.json"
CONFIG = HOME / "config.json"
STALE = "Bash(/x/plugins/cache/agent-report/agent-report/0.0.1/skills/agent-report/bin/agent-report *)"


def cli(*args):
    return run_cli(*args, "--settings", str(SETTINGS)) if args[0] in ("setup", "doctor") else run_cli(*args)


def allow():
    return json.loads(SETTINGS.read_text())["permissions"]["allow"]


class SetupTests(unittest.TestCase):
    def setUp(self):
        for p in (SETTINGS, CONFIG):
            if p.exists():
                p.unlink()
        for p in HOME.glob("settings-test.json.bak-*"):
            p.unlink()
        os.environ.pop("AGENT_REPORT_FAKE", None)

    def test_dry_run_changes_nothing(self):
        r = cli("setup")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("would add", r.stdout)
        self.assertFalse(SETTINGS.exists())
        self.assertFalse(CONFIG.exists())

    def test_apply_creates_rule_and_config(self):
        r = cli("setup", "--apply", "--lang", "uk")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"Bash({core.cli_path()} *)", allow())
        cfg = json.loads(CONFIG.read_text())
        self.assertEqual(cfg["language"], "uk")
        self.assertEqual(cfg["writer"]["model"], "opus")
        self.assertTrue(SETTINGS.read_text().startswith('{\n  "'))

    def test_apply_replaces_stale_keeps_others_and_backs_up(self):
        SETTINGS.write_text(json.dumps({"model": "x", "permissions": {"allow": ["Bash(ls *)", STALE]}}))
        r = cli("setup", "--apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(allow(), ["Bash(ls *)", f"Bash({core.cli_path()} *)"])
        self.assertEqual(json.loads(SETTINGS.read_text())["model"], "x")
        self.assertEqual(len(list(HOME.glob("settings-test.json.bak-*"))), 1)

    def test_apply_idempotent(self):
        cli("setup", "--apply")
        before = SETTINGS.read_text()
        r = cli("setup", "--apply")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(SETTINGS.read_text(), before)
        self.assertEqual(len(allow()), 1)

    def test_config_not_overwritten_unless_lang(self):
        CONFIG.write_text(json.dumps({"language": "en", "retention_days": 3}))
        cli("setup", "--apply")
        self.assertEqual(json.loads(CONFIG.read_text()), {"language": "en", "retention_days": 3})
        cli("setup", "--apply", "--lang", "de")
        self.assertEqual(json.loads(CONFIG.read_text()), {"language": "de", "retention_days": 3})

    def test_uninstall_removes_only_ours(self):
        SETTINGS.write_text(json.dumps({"permissions": {"allow": ["Bash(ls *)", STALE, f"Bash({core.cli_path()} *)"]}}))
        r = cli("setup", "--uninstall")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(allow(), ["Bash(ls *)"])

    def test_uninstall_drops_empty_permissions(self):
        cli("setup", "--apply")
        cli("setup", "--uninstall")
        self.assertNotIn("permissions", json.loads(SETTINGS.read_text()))

    def test_invalid_settings_untouched(self):
        SETTINGS.write_text("{nope")
        r = cli("setup", "--apply")
        self.assertEqual(r.returncode, core.EXIT_INVALID)
        self.assertEqual(SETTINGS.read_text(), "{nope")

    def test_stale_rules_helper(self):
        self.assertEqual(setup.stale_rules(["Bash(ls *)", STALE, f"Bash({core.cli_path()} *)"]), [STALE])


class DoctorTests(unittest.TestCase):
    def setUp(self):
        for p in (SETTINGS, CONFIG, STATE / "agent-report" / "hook.log"):
            if p.exists():
                p.unlink()

    def doctor(self):
        r = cli("doctor", "--json")
        return r.returncode, json.loads(r.stdout)

    def by_name(self, data):
        return {c["name"]: c for c in data["checks"]}

    def test_missing_permission_is_warning_exit_zero(self):
        code, data = self.doctor()
        self.assertEqual(code, 0, data)
        self.assertEqual(self.by_name(data)["permission"]["level"], "warning")

    def test_permission_ok_after_setup(self):
        cli("setup", "--apply")
        code, data = self.doctor()
        self.assertEqual(self.by_name(data)["permission"]["level"], "ok")

    def test_stale_rule_flagged(self):
        SETTINGS.write_text(json.dumps({"permissions": {"allow": [STALE]}}))
        _, data = self.doctor()
        c = self.by_name(data)["permission"]
        self.assertEqual(c["level"], "warning")
        self.assertIn("stale", c["detail"])

    def test_invalid_config_is_error(self):
        CONFIG.write_text("{bad")
        code, data = self.doctor()
        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        self.assertEqual(self.by_name(data)["config"]["level"], "error")

    def test_hook_log_recent_errors(self):
        log = STATE / "agent-report" / "hook.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat(timespec="seconds")
        new = datetime.now(timezone.utc).isoformat(timespec="seconds")
        log.write_text(f"{old} stop: error old\n{new} stop: error boom\n")
        _, data = self.doctor()
        c = self.by_name(data)["hook_log"]
        self.assertEqual(c["level"], "warning")
        self.assertIn("1 error", c["detail"])

    def test_hooks_json_and_python_ok(self):
        _, data = self.doctor()
        names = self.by_name(data)
        self.assertEqual(names["hooks.json"]["level"], "ok")
        self.assertEqual(names["python"]["level"], "ok")

    def test_text_output(self):
        r = cli("doctor")
        self.assertIn("error(s)", r.stdout)


if __name__ == "__main__":
    unittest.main()
