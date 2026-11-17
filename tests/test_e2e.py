import json
import os
import shutil
import unittest
from pathlib import Path

import helpers  # noqa: F401
from helpers import HOME, run_cli, write_json
from reportlib import core
from test_readiness import FIX, Scenario, Transcript, git_out

RUN = "20261117-100000-boom-abcd"
APP_OLD = "def greet(name):\n    return 'Hello'\n"
NEW_PY = "X = 1 < 2\nY = '</script>'\n"
APP_NEW = "def greet(name):\n    return f'Hello, {name}'\n"


class EndToEnd(Scenario):
    def cli(self, *args, input=None):
        env = {k: os.environ[k] for k in ("VLOOP_CLI", "AGENT_COST_CLI", "FAKE_FIXTURES_DIR", "VERIFY_STATE_DIR",
                                          "HERDR_AGENT_ROOT", "HERDR_AGENTS_STATE_DIR")}
        env["CLAUDE_CODE_SESSION_ID"] = self.sid
        return run_cli(*args, env=env, input=input)

    def build_session(self, status="passed"):
        root = self.repo(files={"src/app.py": APP_OLD, "src/util.py": "def u():\n    pass\n", "README.md": "# Boom\n"})
        base = git_out(root, "rev-parse", "HEAD^{tree}")
        (root / "src" / "app.py").write_text(APP_NEW)
        (root / "src" / "new.py").write_text(NEW_PY)
        (root / "package-lock.json").write_text('{"lockfileVersion": 3}\n')
        (root / "README.md").write_text("# Boom\n\nGreets people.\n")
        t = Transcript(self.sid, root).user("Make greet use the name")
        t.tool("AskUserQuestion", {"questions": [{"question": "Which greeting?", "header": "Greeting",
                                                  "multiSelect": False,
                                                  "options": [{"label": "Hello (Recommended)"}, {"label": "Hi"}]}]},
               "answered", {"answers": {"Which greeting?": "Hello (Recommended)"}})
        t.plan()
        t.edit(root / "src" / "app.py", 2, ["    return 'Hello'"], ["    return f'Hello, {name}'"])
        t.write(root / "src" / "new.py", NEW_PY)
        t.say("greet now uses the name; verified by verify-loop.")
        transcript = t.save()
        if status == "passed":
            snap = core.session_dir(self.sid) / "snap" / "vloop" / RUN
            shutil.copytree(FIX / "collect" / "run", snap)
            write_json(snap / "context.json", {
                "schema": 1, "run_id": RUN, "kind": "loop", "session_id": self.sid, "status": "passed",
                "created_at": "2026-11-17T10:00:30Z",
                "repo": {"key": "k1", "root": str(root), "slug": "boom", "branch": "main"},
                "target": {"base_tree": base},
                "attempts": [{"n": 1, "begin_at": "2026-11-17T10:00:31Z", "result": "fail"},
                             {"n": 2, "begin_at": "2026-11-17T10:00:50Z", "result": "pass"}]})
            self.vloop(self.sid, {"k1": self.rs(root, touched=["src/app.py", "src/new.py", "package-lock.json",
                                                              "README.md"], status="passed", run_id=RUN,
                                                last_result="pass", attempt=2)})
        else:
            self.vloop(self.sid, {"k1": self.rs(root, touched=["src/app.py", "src/new.py"])}, pending=["k1"])
        cost = (FIX / "collect" / "cost.json").read_text().replace("SID", self.sid)
        p = self.fake / "vloop_state" / "cost" / f"{self.sid}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(cost)
        payload = json.dumps({"session_id": self.sid, "transcript_path": str(transcript), "cwd": str(root),
                              "hook_event_name": "SessionStart"})
        r = self.cli("hook", "session-start", input=payload)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((core.session_dir(self.sid) / "session.json").is_file())
        return root

    def narrative_sections(self, facts):
        run = facts["verification"]["runs"][0]
        a2 = run["attempts"][1]
        qa_pass = next(q for q in a2["qa"] if q["status"] == "pass")
        files = {f["path"]: f for f in facts["repos"][0]["files"]}
        grouped = {"lock", "generated", "vendored", "binary"}
        explained = [f for f in facts["repos"][0]["files"] if f["class"] not in grouped]
        lang = facts["language"]
        changes_files = []
        for f in explained:
            entry = {"ref": f["id"], "role": "role", "why": {"text": "why " + f["path"], "refs": ["p:1"]},
                     "comments": [], "trivial_hunks": []}
            for i, h in enumerate(f["hunks"]):
                if i == 0:
                    entry["comments"].append({"anchor": h["id"], "kind": "what", "text": "explains hunk",
                                              "refs": ["p:1"]})
                else:
                    entry["trivial_hunks"].append({"ref": h["id"], "reason": "formatting"})
            changes_files.append(entry)
        group_ids = [f["id"] for f in facts["repos"][0]["files"] if f["class"] in grouped]
        groups = [{"title": "Lock files", "class": "lock", "files": group_ids, "note": "generated"}] if group_ids else []
        claim = lambda text, *refs: {"text": text, "refs": list(refs)}  # noqa: E731
        app = files["src/app.py"]
        return {
            "summary": {"headline": "greet uses the name",
                        "tldr": [claim("greet now interpolates the name.", "p:1", app["id"])],
                        "outcome": {"status": "done", "text": "Verified.", "refs": [f"run:{RUN}"]}},
            "context": {"project": claim("A small demo project.", "file:boom/README.md"),
                        "where": {"text": "Greeting helper.", "refs": [app["id"]], "breadcrumb": ["src", "app.py"]},
                        "glossary": [{"term": "greet", "definition": "builds a greeting"}]},
            "task": {"requirements": [claim("Greet by name.", "p:1")],
                     "criteria": [{"ref": "ac:1", "text": "greets by name", "status": "met", "refs": [qa_pass["id"]],
                                   "note": None}],
                     "out_of_scope": [claim("Localisation.", "p:1")]},
            "decisions": [{"who": "user", "chosen": "Hello", "alternatives": [{"option": "Hi", "why_not": "not picked"}],
                           "why": "the user picked it", "refs": ["q:" + facts["questions"][0]["id"].split(":", 1)[1]],
                           "files": []},
                          {"who": "agent", "chosen": "f-string", "alternatives": [], "why": "simplest",
                           "refs": ["d:1"], "files": [app["id"]]}],
            "changes": {"reading_order": [f["id"] for f in explained], "files": changes_files, "groups": groups},
            "verification": {"summary": [claim("Verify-loop passed.", f"run:{RUN}/a2")],
                             "gaps": [claim("No browser QA.", app["id"])]},
            "result": {"works_now": [claim("greet interpolates.", qa_pass["id"])],
                       "how_to_try": [{"text": "Call it", "command": "python -c 'import app'", "refs": []}],
                       "not_done": [claim("Nothing.", "p:1")], "followups": [claim("None.", "d:1")]},
            "risks": [{"text": "name may be None", "severity": "low", "check": "call with None", "refs": [app["id"]]}],
            "retro": {"went_well": [claim("Loop caught an issue.", f"run:{RUN}")], "went_badly": [],
                      "source": "generated"},
            "_lang": lang,
        }

    def run_pipeline(self):
        r = self.cli("status", "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(json.loads(r.stdout)["ready"])
        r = self.cli("collect", "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = json.loads(r.stdout)
        rdir = Path(out["report_dir"])
        facts = core.read_json(rdir / "facts.json")
        r = self.cli("prepare", "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        tasks = json.loads(r.stdout)
        tasks = tasks["tasks"] if isinstance(tasks, dict) else tasks
        self.assertTrue(tasks)
        for t in tasks:
            text = Path(t["task_file"]).read_text()
            self.assertNotIn("{{", text)
            self.assertIn(out["report_id"], text)
        return out, rdir, facts

    def test_full_pipeline(self):
        self.build_session()
        r = self.cli("note", "decision", "Use an f-string", "--why", "simplest", "--files", "src/app.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        out, rdir, facts = self.run_pipeline()
        self.assertEqual(facts["notes"][0]["id"], "d:1")
        self.assertEqual(facts["language"], "en")
        sections = self.narrative_sections(facts)
        lang = sections.pop("_lang")
        for name, body in sections.items():
            r = self.cli("put", "--report", out["report_id"], "--section", name, input=json.dumps(body))
            self.assertEqual(r.returncode, 0, f"{name}: {r.stdout}{r.stderr}")
        r = self.cli("validate", "--report", out["report_id"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.cli("render", "--report", out["report_id"], "--no-open")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        last = r.stdout.strip().splitlines()[-1]
        self.assertTrue(os.path.isabs(last))
        self.assertEqual(Path(last), (rdir / "report.html").resolve())
        html = Path(last).read_text(encoding="utf-8")
        self.assertIn("greet uses the name", html)
        self.assertIn("\\u003c/script>", html)
        self.assertTrue((rdir / "report.md").is_file())
        self.assertEqual(list(rdir.glob("writer-task*.md")), [])
        self.assertFalse((rdir / "narrative.parts").exists())
        self.assertFalse((rdir / "validation.json").exists())
        self.assertFalse((rdir / "batches.json").exists())
        self.assertEqual(lang, "en")

    def test_ukrainian_language(self):
        write_json(HOME / "config.json", {"language": "uk"})
        self.addCleanup((HOME / "config.json").unlink)
        self.build_session()
        r = self.cli("note", "decision", "Use an f-string", "--why", "simplest", "--files", "src/app.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        out, rdir, facts = self.run_pipeline()
        self.assertEqual(facts["language"], "uk")
        sections = self.narrative_sections(facts)
        sections.pop("_lang")
        for name, body in sections.items():
            r = self.cli("put", "--report", out["report_id"], "--section", name, input=json.dumps(body))
            self.assertEqual(r.returncode, 0, f"{name}: {r.stdout}{r.stderr}")
        r = self.cli("validate", "--report", out["report_id"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.cli("render", "--report", out["report_id"], "--no-open")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        html = Path(r.stdout.strip().splitlines()[-1]).read_text(encoding="utf-8")
        from reportlib import i18n
        uk = i18n.labels("uk")
        self.assertNotEqual(uk, i18n.labels("en"))
        sample = next(v for k, v in uk.items() if isinstance(v, str) and v != i18n.labels("en").get(k))
        self.assertIn(json.dumps(sample, ensure_ascii=False)[1:-1].replace("<", "\\u003c"), html)
        self.assertIn('"lang":"uk"', html)

    def test_pending_blocks(self):
        self.build_session(status="pending")
        for cmd in ("status", "collect"):
            r = self.cli(cmd)
            self.assertEqual(r.returncode, 10, r.stdout + r.stderr)
            self.assertIn("Not ready for a report:\n- ", r.stdout)
            self.assertIn("not verified", r.stdout)
        self.assertFalse(core.reports_dir(self.sid).exists())


if __name__ == "__main__":
    unittest.main()
