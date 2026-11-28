import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from helpers import HOME, run_cli, write_json, write_png
from reportlib import collect, core, diffs, notes, validate
from test_readiness import FIX, Scenario, Transcript, git_out

RUN = "20261117-100000-boom-abcd"
APP_OLD = "def greet(name):\n    return 'Hello'\n"
APP_NEW = "def greet(name):\n    return f'Hello, {name}'\n"


def all_ids(facts):
    ids = []
    ids += [p["id"] for p in facts["prompts"]]
    for q in facts["questions"]:
        ids.append(q["id"])
        ids += [s["id"] for s in q["questions"]]
    ids += [p["id"] for p in facts["plans"]]
    ids += [n["id"] for n in facts["notes"]]
    ids += [a["id"] for a in facts["agents"]]
    for r in facts["repos"]:
        for f in r["files"]:
            ids.append(f["id"])
            ids += [h["id"] for h in f["hunks"]]
        ids += r["verify"]["runs"]
    for run in facts["verification"]["runs"]:
        ids.append(run["id"])
        ids += [c["id"] for c in run["criteria"]]
        for a in run["attempts"]:
            ids.append(a["id"])
            ids += [f["id"] for f in a["findings"]]
            for q in a["qa"]:
                ids.append(q["id"])
                ids += [s["id"] for s in q["screenshots"]]
    ids += [t["ref"] for t in facts["timeline"]]
    ids.append("cost:total")
    return ids


class CollectTest(Scenario):
    def full_session(self):
        root = self.repo(files={"src/app.py": APP_OLD, "src/util.py": "def u():\n    pass\n", "README.md": "# Boom\n"})
        base = git_out(root, "rev-parse", "HEAD^{tree}")
        (root / "src" / "app.py").write_text(APP_NEW)
        (root / "src" / "new.py").write_text("X = 1\nY = 2\n")
        (root / "package-lock.json").write_text('{"lockfileVersion": 3}\n')
        (root / "README.md").write_text("# Boom\n\nGreets people.\n")
        t = Transcript(self.sid, root).user("Make greet use the name")
        t.tool("AskUserQuestion", {"questions": [{"question": "Which greeting?", "header": "Greeting",
                                                  "multiSelect": False,
                                                  "options": [{"label": "Hello (Recommended)"}, {"label": "Hi"}]}]},
               "answered", {"answers": {"Which greeting?": "Hello (Recommended)"}})
        t.edit(root / "src" / "app.py", 2, ["    return 'Hello'"], ["    return f'Hello, {name}'"])
        t.write(root / "src" / "new.py", "X = 1\nY = 2\n")
        t.say("greet now uses the name; verified by verify-loop.").save()
        snap = core.session_dir(self.sid) / "snap" / "vloop" / RUN
        shutil.copytree(FIX / "collect" / "run", snap)
        write_png(snap / "attempt-1" / "qa-artifacts" / "greet.png")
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
        cost = (FIX / "collect" / "cost.json").read_text().replace("SID", self.sid)
        p = self.fake / "vloop_state" / "cost" / f"{self.sid}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(cost)
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": self.sid}):
            notes.add_note(self.sid, "decision", "Use an f-string", why="simplest", files=["src/app.py"])
        self.save_registry()
        return root, base

    def collect(self, **kw):
        rc, out = collect.collect(self.sid, **kw)
        self.assertEqual(rc, 0, out)
        rdir = Path(out["report_dir"])
        return out, rdir, core.read_json(rdir / "facts.json"), core.read_json(rdir / "evidence.json")

    def test_full_collect(self):
        root, base = self.full_session()
        out, rdir, facts, ev = self.collect(lang="uk")
        self.assertEqual(out["task_type"], "code")
        self.assertEqual(facts["language"], "uk")
        self.assertEqual(facts["root_session"], self.sid)
        missing = [i for i in all_ids(facts) if i not in ev]
        self.assertEqual(missing, [])
        for rec in ev.values():
            self.assertTrue(rec["kind"] and rec["label"])
        [repo] = facts["repos"]
        self.assertEqual(repo["rk"], "boom")
        self.assertEqual(repo["base"], base)
        self.assertEqual(repo["diff_source"], "git")
        self.assertEqual(repo["verify"], {"state": "passed", "badge": "passed", "runs": [f"run:{RUN}"],
                                          "skip_reason": None})
        self.assertTrue((rdir / repo["patch"]).is_file())
        files = {f["path"]: f for f in repo["files"]}
        self.assertEqual(set(files), {"src/app.py", "src/new.py", "package-lock.json", "README.md"})
        self.assertEqual(files["package-lock.json"]["class"], "lock")
        self.assertEqual(files["src/new.py"]["status"], "added")
        self.assertEqual(files["src/app.py"]["rank"], 1)
        self.assertEqual(files["src/app.py"]["hunks"][0]["lines"][0][:3], [" ", 1, 1])
        self.assertIn(["+", None, 2, "    return f'Hello, {name}'"], files["src/app.py"]["hunks"][0]["lines"])
        [run] = facts["verification"]["runs"]
        self.assertEqual(run["repo"], "boom")
        self.assertEqual([c["id"] for c in run["criteria"]], ["ac:1", "ac:2"])
        a1, a2 = run["attempts"]
        states = {f["id"]: f["state"] for f in a1["findings"] + a2["findings"]}
        self.assertEqual(states[f"f:{RUN}/a1/R1"], "resolved")
        self.assertEqual(states[f"f:{RUN}/a2/R1"], "resolved")
        self.assertEqual(states[f"f:{RUN}/a2/R2"], "open")
        self.assertEqual(a1["verdict"], "fail")
        self.assertEqual(a1["triage"]["qa_scope"], "checks")
        self.assertEqual(a1["qa"][0]["screenshots"][0]["id"], f"qa:{RUN}/a1/shot1")
        self.assertTrue(Path(a1["qa"][0]["screenshots"][0]["path"]).is_file())
        self.assertEqual([q["status"] for q in a2["qa"]], ["pass", "skip"])
        self.assertEqual(run["retro"]["went_well"], ["The reviewer caught the unused name argument."])
        self.assertEqual(facts["cost"]["source"], "agent-cost")
        self.assertAlmostEqual(facts["cost"]["total_usd"], 2.5)
        self.assertEqual(facts["cost"]["time"]["wall_s"], 600.0)
        [call] = facts["questions"]
        self.assertEqual(call["questions"][0]["answer"], ["Hello (Recommended)"])
        self.assertTrue(call["questions"][0]["options"][0]["recommended"])
        self.assertEqual(facts["notes"][0]["id"], "d:1")
        self.assertEqual(facts["prompts"][0]["id"], "p:1")
        self.assertEqual(facts["agents"][0]["id"], "ag:main")
        stamps = [t["ts"] for t in facts["timeline"]]
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(ev[f"file:boom/src/app.py"]["target"], "changes.file:boom/src/app.py")

    def test_done_agent_facts(self):
        self.full_session()
        hid = "planner-done1"
        snap = core.session_dir(self.sid) / "snap" / "herdr" / hid
        write_json(snap / "meta.json", {"id": hid, "role": "planner", "session_id": "s-planner-done",
                                        "status": "done", "parent_session_id": self.sid})
        (snap / "result.md").write_text("Done: status 'approved' recorded")
        write_json(snap / "done.json", {"status": "approved", "result_file": "/gone/plan.md",
                                        "paths": {"plan": "/gone/plan.md", "notes": "/gone/notes.md"}})
        (snap / "artifacts").mkdir()
        (snap / "artifacts" / "result-plan.md").write_text("the real plan")
        (snap / "artifacts" / "plan-plan.md").write_text("the real plan")
        _, _, facts, _ = self.collect(lang="en")
        [a] = [x for x in facts["agents"] if x["done_status"] is not None]
        self.assertEqual(a["done_status"], "approved")
        self.assertEqual(a["result_excerpt"], "the real plan")
        self.assertEqual(a["artifacts"], [
            {"name": "result", "path": str(snap / "artifacts" / "result-plan.md"), "saved": True},
            {"name": "notes", "path": None, "saved": False},
            {"name": "plan", "path": str(snap / "artifacts" / "plan-plan.md"), "saved": True},
        ])
        main = facts["agents"][0]
        self.assertEqual((main["done_status"], main["artifacts"]), (None, []))

    def test_prepare_batches_and_scoped_validate(self):
        self.full_session()
        out, rdir, facts, ev = self.collect()
        cfg = HOME / "config.json"
        write_json(cfg, {"writer": {"files_per_batch": 1, "model": "sonnet"}})
        self.addCleanup(cfg.unlink)
        tasks = collect.prepare(rdir)
        self.assertEqual([t["kind"] for t in tasks], ["main", "batch", "batch"])
        self.assertEqual([t["batch"] for t in tasks], [1, 2, 3])
        self.assertTrue(all(t["agent"] == "agent-report:report-writer" and t["model"] == "sonnet" for t in tasks))
        plan = core.read_json(rdir / "batches.json")
        self.assertEqual(plan["grouped"], ["file:boom/package-lock.json"])
        self.assertEqual(plan["batches"][0]["files"], ["file:boom/src/app.py"])
        main = Path(tasks[0]["task_file"]).read_text()
        self.assertNotIn("{{", main)
        self.assertIn("- file:boom/src/app.py", main)
        self.assertIn("--scope main", main)
        self.assertIn("file:boom/package-lock.json", main)
        self.assertIn(out["report_id"], main)
        batch = Path(tasks[1]["task_file"]).read_text()
        self.assertIn("--section changes --batch 2", batch)
        self.assertIn("Mode: changes-only batch 2", batch)

        [app] = [f for f in facts["repos"][0]["files"] if f["path"] == "src/app.py"]
        part = {"reading_order": [app["id"]], "files": [{
            "ref": app["id"], "role": "greeting", "why": {"text": "uses the name", "refs": ["p:1"]},
            "comments": [{"anchor": h["id"], "kind": "what", "text": "x", "refs": ["p:1"]} for h in app["hunks"]],
            "trivial_hunks": []}], "groups": []}
        narrative = {"changes": part}
        res_all = validate.validate_all(narrative, facts, ev)
        missing = {e["value"] for e in res_all["errors"] if e["code"] == "file-missing"}
        self.assertEqual(missing, {"file:boom/src/new.py", "file:boom/README.md"} & missing)
        self.assertTrue(missing)
        ignored = validate.batch_ignored(rdir, "main")
        res_main = validate.validate_all(narrative, facts, ev, ignore_files=ignored)
        self.assertFalse([e for e in res_main["errors"] if e["section"] == "changes"], res_main["errors"])
        write_json(rdir / "narrative.parts" / "changes.json", part)
        p = run_cli("validate", "--report", out["report_id"], "--scope", "main", "--json")
        data = json.loads(p.stdout)
        self.assertFalse([e for e in data["errors"] if e["section"] == "changes"])
        self.assertFalse((rdir / "validation.json").exists())
        p = run_cli("validate", "--report", out["report_id"], "--json")
        self.assertEqual(p.returncode, 3)
        self.assertTrue((rdir / "validation.json").exists())

    def test_line_budget_carries_across_repos(self):
        os.environ["VLOOP_CLI"] = str(self.tmp / "missing")
        alpha = self.repo("alpha", files={"a.py": "1\n2\n3\n"})
        beta = self.repo("beta", files={"b.py": "1\n2\n3\n"})
        (alpha / "a.py").write_text("1\nX\n3\n")
        (beta / "b.py").write_text("1\nY\n3\n")
        t = Transcript(self.sid, self.tmp).user("Change both repos")
        t.edit(alpha / "a.py", 2, ["2"], ["X"])
        t.edit(beta / "b.py", 2, ["2"], ["Y"])
        t.say("Done in both repos.").save()
        self.save_registry()
        with mock.patch.object(diffs, "LINE_BUDGET", 4):
            out, rdir, facts, ev = self.collect()
        a, b = facts["repos"]
        self.assertEqual((a["rk"], b["rk"]), ("alpha", "beta"))
        self.assertEqual(a["verify"]["badge"], "not-verified")
        self.assertEqual(a["lines_embedded"], 4)
        self.assertFalse(a["truncated"])
        self.assertTrue(b["truncated"])
        self.assertEqual(b["lines_embedded"], 0)
        self.assertEqual(b["files"][0]["hunks"][0]["lines"], [])
        self.assertIn(b["files"][0]["hunks"][0]["id"], ev)
        self.assertEqual(facts["cost"]["source"], "transcript")

    def test_non_git_uses_transcript_edits(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        (plain / "tool.py").write_text("A = 1\nB = 2\n")
        t = Transcript(self.sid, plain).user("Write the tool")
        t.write(plain / "tool.py", "A = 1\nB = 2\n")
        t.say("Wrote the tool.").save()
        self.members[self.sid]["cwd"] = str(plain)
        self.save_registry()
        out, rdir, facts, ev = self.collect()
        [repo] = facts["repos"]
        self.assertFalse(repo["git"])
        self.assertEqual(repo["diff_source"], "transcript")
        [f] = repo["files"]
        self.assertEqual((f["path"], f["status"], f["added"]), ("tool.py", "added", 2))
        self.assertEqual(f["hunks"][0]["lines"][1], ["+", None, 2, "B = 2"])

    def test_not_ready_exit_10(self):
        self.code_session(_pending=True)
        self.save_registry()
        rc, verdict = collect.collect(self.sid)
        self.assertEqual(rc, 10)
        self.assertFalse(verdict["ready"])
        self.assertFalse(core.reports_dir(self.sid).exists())
        env = {k: os.environ[k] for k in ("VLOOP_CLI", "AGENT_COST_CLI", "FAKE_FIXTURES_DIR", "VERIFY_STATE_DIR",
                                          "HERDR_AGENT_ROOT", "HERDR_AGENTS_STATE_DIR")}
        p = run_cli("collect", "--json", "--session", self.sid, env=env)
        self.assertEqual(p.returncode, 10, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(set(data), {"ready", "blockers", "warnings"})
        self.assertFalse(data["ready"])
        p = run_cli("collect", "--session", self.sid, env=env)
        self.assertTrue(p.stdout.startswith("Not ready for a report:\n- "))


if __name__ == "__main__":
    unittest.main()
