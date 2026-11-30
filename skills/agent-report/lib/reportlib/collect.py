import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from . import core, diffs, discover, notes, readiness, snapshot, transcript, tree, validate

TITLE_MAX = 120
EXCERPT = 400
BRIEF_EXCERPT = 1200
GROUP_CLASSES = ("generated", "lock", "vendored", "binary")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
CLOSED_FINDING = ("fixed", "withdrawn")
AUDIENCE = "an engineer who does not know this project and reads the report without access to the session"
WRITER_AGENT = "agent-report:report-writer"


def _short(text, n=100):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _epoch(ts):
    if isinstance(ts, (int, float)):
        return float(ts) / (1000.0 if ts > 1e12 else 1.0)
    return transcript._ts_to_epoch(ts)


def _iso(ts):
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        return transcript.epoch_to_iso(ts)
    return ts if isinstance(ts, str) else None


class Evidence(dict):
    def add(self, eid, kind, label, target=None, **extra):
        rec = {"kind": kind, "label": _short(label, 160) or eid}
        if target:
            rec["target"] = target
        for k, v in extra.items():
            if v not in (None, ""):
                rec[k] = v
        self[eid] = rec
        return eid


def _git_out(root, *args):
    try:
        p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=15,
                           env=diffs._clean_env())
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def _snap_runs(root):
    base = snapshot.snap_dir(root) / "vloop"
    out = {}
    if base.is_dir():
        for d in sorted(base.iterdir()):
            ctx = core.read_json(d / "context.json", None)
            if d.is_dir() and isinstance(ctx, dict):
                out[d.name] = (d, ctx)
    live = snapshot.vloop_state_dir() / "runs"
    return out, live


def _runs_by_repo(ctx, verdict):
    snaps, live = _snap_runs(ctx["root"])
    wanted = set(snaps)
    for vs in verdict["repos"].values():
        wanted |= set(vs.get("runs") or [])
    runs = {}
    for run in sorted(wanted):
        if run in snaps:
            runs[run] = snaps[run]
            continue
        d = live / run
        c = core.read_json(d / "context.json", None)
        if isinstance(c, dict):
            runs[run] = (d, c)
    by_root = {}
    for run, (d, c) in runs.items():
        if c.get("kind") not in (None, "loop"):
            continue
        r = (c.get("repo") or {}).get("root")
        if not r:
            continue
        by_root.setdefault(os.path.realpath(r), []).append((run, d, c))
    for lst in by_root.values():
        lst.sort(key=lambda x: (x[2].get("created_at") or "", x[0]))
    return by_root


def _attempt_dirs(run_dir):
    out = []
    try:
        for d in Path(run_dir).iterdir():
            m = re.fullmatch(r"attempt-(\d+)", d.name)
            if m and d.is_dir():
                out.append((int(m.group(1)), d))
    except OSError:
        pass
    return sorted(out)


def _edit_shape(cwd, e, write_inputs):
    path = readiness._abs(e.get("file_path"), cwd)
    if not path:
        return None
    out = {"file_path": path, "tool": e.get("tool"), "type": e.get("type"),
           "structuredPatch": e.get("structured_patch") or []}
    if not out["structuredPatch"]:
        content = write_inputs.get(e.get("tool_use_id"))
        if content is not None:
            out["content"] = content
    return out


def _write_inputs(paths):
    out = {}
    for p in paths:
        for obj in transcript.read_lines(p):
            if obj.get("type") != "assistant":
                continue
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            for b in msg.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Write":
                    c = (b.get("input") or {}).get("content")
                    if isinstance(c, str):
                        out[b.get("id")] = c
    return out


def _brief_criteria(text):
    out, inside = [], False
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("#"):
            inside = s.lstrip("#").strip().lower() == "acceptance criteria"
            continue
        if inside and s.startswith(("- ", "* ")):
            out.append(s[2:].strip())
    return out


def _parse_retro(text):
    if not text:
        return None
    well, bad, cur = [], [], None
    for line in text.splitlines():
        s = line.strip()
        low = s.lower().rstrip(":")
        if low in ("went well", "## went well", "### went well"):
            cur = well
            continue
        if low in ("went badly", "## went badly", "### went badly", "went wrong"):
            cur = bad
            continue
        if cur is not None and s[:1] in ("•", "-", "*") and len(s) > 1:
            cur.append(s[1:].strip())
        elif cur is not None and s and not s[:1] in ("•", "-", "*"):
            cur = None
    return {"source": "vloop-retro", "went_well": well, "went_badly": bad, "text": text[:4000]}


def _read_text(p):
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


class Builder:
    def __init__(self, ctx, verdict, rdir, language):
        self.ctx = ctx
        self.verdict = verdict
        self.rdir = Path(rdir)
        self.language = language
        self.ev = Evidence()
        self.warnings = list(verdict["warnings"])
        self.timeline = []
        self.root_parsed = ctx["parsed"].get(ctx["root"]) or {}
        self.ac_n = 0

    def tl(self, ts, kind, ref, text):
        if ts:
            self.timeline.append({"ts": _iso(ts), "kind": kind, "ref": ref, "text": _short(text, 160)})

    def prompts(self):
        out = []
        for i, p in enumerate(self.root_parsed.get("prompts") or []):
            pid = p["id"]
            out.append({"id": pid, "ts": p.get("ts"), "text": p["text"], "source": "user"})
            self.ev.add(pid, "prompt", f"Prompt {i + 1}: {p['text']}", f"task.prompts.{i}",
                        excerpt=p["text"][:EXCERPT], ts=p.get("ts"))
            self.tl(p.get("ts"), "prompt", pid, p["text"])
        return out

    def questions(self):
        calls, seen = [], set()
        for sid in self.ctx["sids"]:
            for q in (self.ctx["parsed"].get(sid) or {}).get("questions") or []:
                if q["id"] in seen:
                    continue
                seen.add(q["id"])
                calls.append(q)
        for evn in self.ctx["events"]:
            tid = evn.get("tool_use_id")
            if evn.get("event") != "ask" or not tid or f"q:{tid}" in seen:
                continue
            use = {"id": tid, "input": {"questions": evn.get("questions") or []}}
            res = {"tur": {"answers": evn.get("answers") or {}, "annotations": evn.get("annotations") or {}},
                   "text": "", "is_error": False}
            q = transcript._build_question_call(use, evn.get("ts"), res)
            q["ts"] = evn.get("ts")
            seen.add(q["id"])
            calls.append(q)
        calls.sort(key=lambda q: _epoch(q.get("ts")) or 0)
        out = []
        for c in calls:
            subs = []
            for sq in c.get("questions") or []:
                subs.append({k: sq.get(k) for k in ("id", "header", "question", "options", "multi", "answer",
                                                    "notes", "answered_by")})
                answer = ", ".join(sq.get("answer") or []) or "no answer"
                self.ev.add(sq["id"], "question", f"{sq.get('question')} → {answer}", f"decisions.{sq['id']}",
                            excerpt=str(sq.get("question"))[:EXCERPT], ts=c.get("ts"))
            if c["id"] not in self.ev:
                first = subs[0]["question"] if subs else "question"
                self.ev.add(c["id"], "question", first, f"decisions.{c['id']}", ts=c.get("ts"))
            out.append({"id": c["id"], "ts": c.get("ts"), "questions": subs, "rejected": bool(c.get("rejected"))})
            self.tl(c.get("ts"), "question", c["id"], subs[0]["question"] if subs else "")
        return out

    def plans(self):
        plans = readiness._plans(self.ctx)
        snaps = [e.get("snapshot") for e in self.ctx["events"] if e.get("event") == "plan"]
        out = []
        for i, p in enumerate(plans, 1):
            pid = f"plan:{i}"
            path = p.get("path")
            if (not path or not os.path.isfile(path)) and i - 1 < len(snaps) and snaps[i - 1]:
                path = snaps[i - 1]
            text = p.get("text") or (_read_text(path) if path else "") or ""
            out.append({"id": pid, "ts": p.get("ts"), "text": text, "path": path, "approved": p.get("approved")})
            state = {True: "approved", False: "rejected"}.get(p.get("approved"), "not decided")
            self.ev.add(pid, "plan", f"Plan {i} ({state})", f"decisions.{pid}", excerpt=text[:EXCERPT],
                        ts=p.get("ts"), source=path)
            self.tl(p.get("ts"), "plan", pid, f"Plan {i} ({state})")
        return out

    def notes(self):
        out = []
        for rec in core.read_jsonl(notes.notes_path(self.ctx["root"])):
            m = re.fullmatch(r"d(\d+)", str(rec.get("id") or ""))
            if not m:
                continue
            nid = f"d:{m.group(1)}"
            item = {"id": nid, "ts": rec.get("ts"), "kind": rec.get("kind"), "text": rec.get("text") or "",
                    "why": rec.get("why"), "alternatives": list(rec.get("alternatives") or []),
                    "files": list(rec.get("files") or []), "by": rec.get("by") or "main", "sid": rec.get("sid")}
            out.append(item)
            self.ev.add(nid, "note", f"{item['kind']}: {item['text']}", f"decisions.{nid}",
                        excerpt=(item["text"] + (f" — {item['why']}" if item["why"] else ""))[:EXCERPT],
                        ts=item["ts"])
            self.tl(item["ts"], "note", nid, item["text"])
        return out

    def cost_export(self):
        cli = self.ctx.get("cost_cli")
        if not cli:
            return None
        data = discover.run_json(cli, ["export", "--session", self.ctx["root"], "--json"], timeout=60)
        if not isinstance(data, dict) or "error" in data:
            self.warnings.append("agent-cost export failed; cost is approximated from the transcript.")
            return None
        return data

    def agents(self, export):
        cost_agents = []
        for a in (export or {}).get("agents") or []:
            if not isinstance(a, dict):
                continue
            t = a.get("time") or {}
            cost_agents.append({
                "id": a.get("herdr_id") or a.get("session_id"), "session_id": a.get("session_id"),
                "usd": a.get("usd"), "model": a.get("model"),
                "wall_s": (t.get("wall_ms") or 0) / 1000.0 if t else None,
                "active_s": (t.get("active_ms") or 0) / 1000.0 if t else None,
            })
        try:
            nodes = tree.build_tree(self.ctx["root"], cost_agents=cost_agents)
        except Exception as e:
            self.warnings.append(f"agent tree unavailable: {e}")
            nodes = []
        main_cost = (export or {}).get("main") or {}
        self.agent_ids = {}
        out = []
        for a in nodes:
            aid = f"ag:{a['id']}"
            if a["kind"] == "main" and main_cost:
                t = main_cost.get("time") or {}
                a["usd"] = a["usd"] if a["usd"] is not None else main_cost.get("usd")
                a["wall_s"] = a["wall_s"] or (t.get("wall_ms") or 0) / 1000.0
                a["active_s"] = a["active_s"] or (t.get("active_ms") or 0) / 1000.0
            wall = a.get("wall_s")
            if wall is None:
                s, e = _epoch(a.get("started_at")), _epoch(a.get("ended_at"))
                wall = round(e - s, 1) if s is not None and e is not None and e >= s else None
            for key in (a.get("sid"), a.get("id")):
                if key:
                    self.agent_ids[key] = aid
            item = {
                "id": aid, "parent": f"ag:{a['parent']}" if a.get("parent") else None,
                "role": a.get("role") or a["kind"], "kind": a["kind"], "purpose": a.get("purpose"),
                "model": a.get("model"), "effort": a.get("effort"), "usd": a.get("usd"), "wall_s": wall,
                "active_s": a.get("active_s"), "start": _iso(a.get("started_at")), "end": _iso(a.get("ended_at")),
                "running": False, "verifier": bool(a.get("verifier")),
                "prompt_excerpt": a.get("prompt_excerpt") or "", "result_excerpt": a.get("result_excerpt") or "",
                "done_status": a.get("done_status"),
                "artifacts": [{"name": x["name"], "path": x["path"], "saved": x["saved"]}
                              for x in a.get("artifacts") or [] if isinstance(x, dict)],
            }
            out.append(item)
            label = f"{item['role']} ({item['model']})" if item["model"] else item["role"]
            if a["kind"] != "main":
                label = f"Sub-agent {a['id']}: {label}"
            self.ev.add(aid, "agent", label, f"cost.{aid}", excerpt=item["prompt_excerpt"][:EXCERPT],
                        ts=item["start"])
            if a["kind"] != "main":
                self.tl(item["start"], "agent", aid, label)
        return out

    def repos(self, runs_by_root):
        all_edits = readiness.all_edits(self.ctx)
        tpaths = [p for p in self.ctx["transcripts"].values() if p]
        for sid in self.ctx["sids"]:
            tpaths += [s["transcript_path"] for s in self.ctx["subagents"].get(sid) or []]
        winputs = _write_inputs(tpaths)
        edits = [x for x in (_edit_shape(cwd, e, winputs) for _, cwd, e in all_edits) if x]
        note_files = []
        for rec in core.read_jsonl(notes.notes_path(self.ctx["root"])):
            for f in rec.get("files") or []:
                note_files.append(f)
        budget = diffs.LINE_BUDGET
        taken = set()
        out = []
        self.findings_by_root = {}
        for rec in self.ctx["repos"]:
            rk = rec["rk"]
            taken.add(rk)
            vs = self.verdict["repos"].get(rk) or {}
            runs = runs_by_root.get(rec["root"], [])
            base = None
            fallback, numstat = [], []
            for run, d, c in runs:
                if base is None:
                    base = (c.get("target") or {}).get("base_tree")
                atts = _attempt_dirs(d)
                if atts:
                    last = atts[-1][1]
                    if (last / "diff.patch").is_file():
                        fallback.append(str(last / "diff.patch"))
                    rows = core.read_json(last / "diff.numstat.json", None)
                    if isinstance(rows, list):
                        numstat += [r for r in rows if isinstance(r, dict)]
            from_runs = base is not None
            if base is None and rec["git"]:
                base = _git_out(rec["root"], "rev-parse", "HEAD^{tree}") or diffs.EMPTY_TREE
            findings = self._finding_counts(runs, rec["root"])
            note_counts = {}
            for f in note_files:
                p = readiness._abs(f, rec["root"])
                if p and readiness._under(p, rec["root"]):
                    rel = os.path.relpath(p, rec["root"]).replace(os.sep, "/")
                    note_counts[rel] = note_counts.get(rel, 0) + 1
            touched = sorted(readiness.changed_paths(rec))
            kwargs = dict(rk=rk, numstat=numstat, findings=findings, notes=note_counts, via_bash=sorted(rec["bash"]),
                          line_budget=budget)
            res = diffs.build_repo_diff(rec["root"], base, touched, self.rdir, fallback, edits, **kwargs)
            if not from_runs and rec["git"] and not res["files"] and edits:
                res = diffs.build_repo_diff(rec["root"], None, touched, self.rdir, fallback, edits, **kwargs)
            budget = max(0, budget - int(res.get("lines_embedded") or 0))
            for w in res.pop("warnings", []):
                self.warnings.append(f"{rk}: {w}")
            branch = None
            if rec["git"]:
                branch = _git_out(rec["root"], "rev-parse", "--abbrev-ref", "HEAD")
            if not branch and runs:
                branch = (runs[-1][2].get("repo") or {}).get("branch")
            if not branch:
                branch = self.root_parsed.get("git_branch")
            run_ids = [f"run:{r}" for r, _, _ in runs]
            for r in vs.get("runs") or []:
                if f"run:{r}" not in run_ids and r in {x for x, _, _ in runs}:
                    run_ids.append(f"run:{r}")
            repo = {
                "rk": rk, "path": res["path"], "branch": branch, "base": res["base"], "git": rec["git"],
                "diff_source": res["diff_source"], "patch": res["patch"],
                "verify": {"state": vs.get("state", "none"), "badge": vs.get("badge", "not-verified"),
                           "runs": run_ids, "skip_reason": vs.get("skip_reason")},
                "summary": res["summary"], "truncated": res["truncated"], "lines_embedded": res["lines_embedded"],
                "files": res["files"],
            }
            for f in repo["files"]:
                self.ev.add(f["id"], "file", f"{f['path']} ({f['status']}, +{f['added']}/-{f['removed']})",
                            f"changes.{f['id']}")
                for h in f["hunks"]:
                    self.ev.add(h["id"], "hunk",
                                f"{f['path']} @@ -{h['old_start']},{h['old_lines']} +{h['new_start']},{h['new_lines']} @@"
                                + (f" {h['header']}" if h.get("header") else ""), f"changes.{h['id']}")
            out.append(repo)
        return out

    def _finding_counts(self, runs, root):
        counts = {}
        for run, d, c in runs:
            for n, ad in _attempt_dirs(d):
                for f in self._raw_findings(ad):
                    path = f.get("file")
                    if isinstance(path, str) and path:
                        p = readiness._abs(path, root)
                        rel = os.path.relpath(p, root).replace(os.sep, "/") if p else path
                        counts[rel] = counts.get(rel, 0) + 1
        return counts

    @staticmethod
    def _raw_findings(ad):
        j = core.read_json(ad / "judge.json", None)
        if isinstance(j, dict) and isinstance(j.get("findings"), list):
            return [f for f in j["findings"] if isinstance(f, dict)]
        out = []
        for role, name in (("reviewer", "reviewer.json"), ("qa", "qa.json")):
            data = core.read_json(ad / name, None)
            if isinstance(data, dict):
                for f in data.get("findings") or []:
                    if isinstance(f, dict):
                        out.append({**f, "role": f.get("role") or role})
        return out

    def verification(self, runs_by_root, repos):
        rk_by_root = {os.path.realpath(r["path"]): r["rk"] for r in repos}
        out = []
        for root_path, runs in sorted(runs_by_root.items()):
            for run, d, c in runs:
                out.append(self._run(run, d, c, rk_by_root.get(root_path)))
        return {"runs": out}

    def _run(self, run, d, c, rk):
        rid = f"run:{run}"
        brief = _read_text(d / "brief.md") or ""
        criteria = []
        for text in _brief_criteria(brief):
            self.ac_n += 1
            cid = f"ac:{self.ac_n}"
            criteria.append({"id": cid, "text": text, "run": rid})
            self.ev.add(cid, "criterion", text, f"verification.{cid}", excerpt=text[:EXCERPT])
        state = c.get("status") or "unknown"
        self.ev.add(rid, "run", f"verify-loop run {run} ({state})", f"verification.{rid}",
                    excerpt=brief[:EXCERPT], ts=c.get("created_at"), source=str(d))
        att_meta = {a.get("n"): a for a in c.get("attempts") or [] if isinstance(a, dict)}
        attempts = []
        raw = []
        for n, ad in _attempt_dirs(d):
            raw.append((n, ad, self._raw_findings(ad)))
        last_n = raw[-1][0] if raw else 0
        latest = {}
        for n, ad, fs in raw:
            for f in fs:
                latest[(f.get("role"), f.get("id"))] = (n, f.get("status"), bool(f.get("waived")))
        for n, ad, fs in raw:
            aid = f"{rid}/a{n}"
            judge = core.read_json(ad / "judge.json", None)
            meta = att_meta.get(n) or {}
            verdict = (judge or {}).get("result") or meta.get("result")
            if not verdict:
                rv = core.read_json(ad / "reviewer.json", None)
                verdict = (rv or {}).get("verdict") if isinstance(rv, dict) else None
            triage = core.read_json(ad / "triage.json", None)
            findings = []
            for f in fs:
                fid = f"f:{run}/a{n}/{f.get('id')}"
                ln, st, waived = latest.get((f.get("role"), f.get("id")), (n, f.get("status"), False))
                resolved = ln < last_n or st in CLOSED_FINDING or waived or bool(f.get("waived"))
                text = f.get("title") or f.get("problem") or f.get("text") or ""
                item = {"id": fid, "role": f.get("role"), "severity": f.get("severity") or "minor",
                        "text": text, "problem": f.get("problem"), "suggestion": f.get("suggestion"),
                        "file": f.get("file") or None, "line": f.get("line"), "blocking": bool(f.get("blocking")),
                        "state": "resolved" if resolved else "open"}
                findings.append(item)
                self.ev.add(fid, "finding", f"{item['severity']}: {text}", f"verification.{fid}",
                            excerpt=(f.get("problem") or text)[:EXCERPT])
            qa = self._qa(run, n, ad)
            attempts.append({"id": aid, "n": n, "triage": triage if isinstance(triage, dict) else None,
                             "findings": findings, "qa": qa, "verdict": verdict or "unknown",
                             "begin_at": meta.get("begin_at"), "elapsed_s": meta.get("elapsed_s")})
            self.ev.add(aid, "attempt", f"Attempt {n} of run {run}: {verdict or 'not judged'}",
                        f"verification.{aid}", ts=meta.get("begin_at"))
            self.tl(meta.get("begin_at"), "verify", aid, f"verify-loop attempt {n}: {verdict or 'not judged'}")
        retro = _parse_retro(_read_text(d / "retro" / "result.md"))
        return {"id": rid, "repo": rk, "state": state, "brief_excerpt": brief[:BRIEF_EXCERPT], "criteria": criteria,
                "attempts": attempts, "retro": retro}

    def _qa(self, run, n, ad):
        data = core.read_json(ad / "qa.json", None)
        checks = []
        for c in (data or {}).get("checks") or [] if isinstance(data, dict) else []:
            if not isinstance(c, dict) or not c.get("id"):
                continue
            result = c.get("result")
            status = result if result in ("pass", "fail", "skip") else "skip"
            ev_lines = [str(x) for x in c.get("evidence") or []]
            detail = "\n".join([c.get("notes") or ""] + ev_lines).strip()
            qid = f"qa:{run}/a{n}/{c['id']}"
            checks.append({"id": qid, "name": c.get("criterion") or c["id"], "status": status, "detail": detail,
                           "method": c.get("method"), "screenshots": [], "_evidence": " ".join(ev_lines)})
            self.ev.add(qid, "qa", f"QA {c['id']} {status}: {c.get('criterion') or ''}", f"verification.{qid}",
                        excerpt=detail[:EXCERPT])
        art = ad / "qa-artifacts"
        shots = sorted(p for p in art.iterdir() if p.suffix.lower() in IMAGE_EXTS) if art.is_dir() else []
        for k, p in enumerate(shots, 1):
            sid = f"qa:{run}/a{n}/shot{k}"
            target = next((c for c in checks if p.name in c["_evidence"]), None)
            if target is None:
                if not checks:
                    checks.append({"id": f"qa:{run}/a{n}/shots", "name": "Screenshots", "status": "skip", "detail": "",
                                   "method": None, "screenshots": [], "_evidence": ""})
                    self.ev.add(checks[-1]["id"], "qa", "QA screenshots", f"verification.{checks[-1]['id']}")
                target = checks[-1]
            target["screenshots"].append({"id": sid, "path": str(p)})
            self.ev.add(sid, "qa", f"Screenshot {p.name}", f"verification.{sid}", source=str(p))
        for c in checks:
            c.pop("_evidence", None)
        return checks

    def cost(self, export, agents):
        if export:
            main = export.get("main") or {}
            t = main.get("time") or {}
            models = {}
            for m, row in (main.get("models") or {}).items():
                models.setdefault(m, {"model": m, "usd": 0.0, "tokens": {}})
                models[m]["usd"] += float(row.get("usd") or 0)
                models[m]["tokens"] = row.get("tokens") or {}
            per_agent = []
            total = float(main.get("usd") or 0)
            for a in export.get("agents") or []:
                usd = float(a.get("usd") or 0)
                total += usd
                if a.get("model"):
                    row = models.setdefault(a["model"], {"model": a["model"], "usd": 0.0, "tokens": {}})
                    row["usd"] += usd
                aid = self.agent_ids.get(a.get("herdr_id")) or self.agent_ids.get(a.get("session_id")) \
                    or f"ag:{a.get('herdr_id') or a.get('session_id')}"
                per_agent.append({"id": aid, "usd": round(usd, 6), "purpose": a.get("purpose"),
                                  "run_id": a.get("run_id")})
            cost = {"total_usd": round(total, 6), "approximate": False, "source": "agent-cost",
                    "time": {"wall_s": (t.get("wall_ms") or 0) / 1000.0, "active_s": (t.get("active_ms") or 0) / 1000.0,
                             "waiting_s": (t.get("waiting_ms") or 0) / 1000.0, "idle_s": (t.get("idle_ms") or 0) / 1000.0},
                    "models": sorted(({**v, "usd": round(v["usd"], 6)} for v in models.values()),
                                     key=lambda r: -r["usd"]),
                    "agents": per_agent}
        else:
            cs = self.root_parsed.get("cost_state") or {}
            models = []
            for m, row in (cs.get("model_usage") or {}).items():
                if isinstance(row, dict):
                    models.append({"model": m, "usd": row.get("costUSD"), "tokens": {
                        "input": row.get("inputTokens"), "output": row.get("outputTokens"),
                        "cache_read": row.get("cacheReadInputTokens"),
                        "cache_creation": row.get("cacheCreationInputTokens")}})
            wall = (cs.get("total_duration_ms") or 0) / 1000.0 if cs else None
            active = (cs.get("api_duration_ms") or 0) / 1000.0 + (cs.get("tool_duration_ms") or 0) / 1000.0 if cs else None
            if wall is not None and active is not None:
                active = min(active, wall)
            cost = {"total_usd": cs.get("total_cost_usd") if cs else None, "approximate": True, "source": "transcript",
                    "time": {"wall_s": wall, "active_s": active,
                             "waiting_s": None, "idle_s": (wall - active) if wall is not None and active is not None else None},
                    "models": models, "agents": []}
        total = cost["total_usd"]
        approx = " (approximate)" if cost["approximate"] else ""
        self.ev.add("cost:total", "cost", f"Total cost ${total:.2f}{approx}" if isinstance(total, (int, float))
                    else "Total cost unknown", "cost.total")
        wall = cost["time"].get("wall_s")
        self.ev.add("cost:time", "cost", f"Wall time {int(wall // 60)} min" if wall else "Time unknown", "cost.time")
        for m in cost["models"]:
            usd = m.get("usd")
            self.ev.add(f"cost:model/{m['model']}", "cost",
                        f"{m['model']}: ${usd:.2f}" if isinstance(usd, (int, float)) else m["model"], "cost.models")
        for a in cost["agents"]:
            key = a["id"][3:] if a["id"].startswith("ag:") else a["id"]
            self.ev.add(f"cost:agent/{key}", "cost", f"{key}: ${a['usd']:.2f}", f"cost.{a['id']}")
        return cost

    def period(self, agents):
        starts, ends = [], []
        for parsed in self.ctx["parsed"].values():
            if parsed.get("first_ts"):
                starts.append(parsed["first_ts"])
            if parsed.get("last_ts"):
                ends.append(parsed["last_ts"])
        for a in agents:
            if a.get("start"):
                starts.append(a["start"])
            if a.get("end"):
                ends.append(a["end"])
        s = min(starts, key=lambda x: _epoch(x) or float("inf")) if starts else None
        e = max(ends, key=lambda x: _epoch(x) or 0) if ends else None
        return {"start": _iso(s), "end": _iso(e)}

    def title(self, prompts):
        t = self.root_parsed.get("ai_title")
        if not t and prompts:
            t = prompts[0]["text"].splitlines()[0] if prompts[0]["text"] else ""
        t = " ".join((t or "Session report").split())
        return t if len(t) <= TITLE_MAX else t[: TITLE_MAX - 1] + "…"

    def build(self):
        prompts = self.prompts()
        questions = self.questions()
        plans = self.plans()
        notes_ = self.notes()
        export = self.cost_export()
        agents = self.agents(export)
        runs_by_root = _runs_by_repo(self.ctx, self.verdict)
        repos = self.repos(runs_by_root)
        verification = self.verification(runs_by_root, repos)
        cost = self.cost(export, agents)
        self.timeline.sort(key=lambda r: _epoch(r["ts"]) or 0)
        if self.verdict["task_type"] in ("code", "docs") and not any(r["files"] for r in repos):
            self.warnings.append("No changed lines were found in any repository.")
        facts = {
            "schema": 1, "generated": core.now_iso(), "root_session": self.ctx["root"],
            "title": self.title(prompts), "task_type": self.verdict["task_type"], "language": self.language,
            "period": self.period(agents), "prompts": prompts, "questions": questions, "plans": plans,
            "notes": notes_, "agents": agents, "repos": repos, "tool_state": list(self.verdict.get("tool_state") or []),
            "verification": verification, "cost": cost,
            "timeline": self.timeline, "final_answer": (self.root_parsed.get("last_assistant") or {}).get("text") or "",
            "warnings": list(dict.fromkeys(self.warnings)),
        }
        return facts, dict(self.ev)


def new_report_dir(root):
    base = core.reports_dir(root)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name, n = stamp, 2
    while (base / name).exists():
        name = f"{stamp}-{n}"
        n += 1
    d = base / name
    d.mkdir(parents=True, exist_ok=False)
    return name, d


def collect(root, *, lang=None, task_type=None, now=None, sweep=True):
    if sweep:
        try:
            snapshot.sweep(root)
        except Exception as e:
            core.eprint(f"sweep failed: {e}")
    ctx = readiness.gather(root, now=now)
    verdict = readiness.evaluate(ctx, task_type)
    if not verdict["ready"]:
        return core.EXIT_NOT_READY, verdict
    language = lang or core.load_config().get("language") or "en"
    report_id, rdir = new_report_dir(root)
    try:
        facts, evidence = Builder(ctx, verdict, rdir, language).build()
        core.write_json(rdir / "facts.json", facts)
        core.write_json(rdir / "evidence.json", evidence)
    except BaseException:
        shutil.rmtree(rdir, ignore_errors=True)
        raise
    return core.EXIT_OK, {"report_id": report_id, "report_dir": str(rdir), "task_type": facts["task_type"],
                          "ready": True, "warnings": facts["warnings"]}


def _cmd_collect(args) -> int:
    root = readiness.resolve_root(args.session)
    if not root:
        core.eprint("no session id: set CLAUDE_CODE_SESSION_ID or pass --session")
        return core.EXIT_USAGE
    rc, out = collect(root, lang=args.lang, task_type=args.type)
    if rc == core.EXIT_NOT_READY:
        if args.json:
            print(json.dumps({"ready": False, "blockers": out["blockers"], "warnings": out["warnings"]},
                             ensure_ascii=False, indent=2))
        else:
            print(readiness.format_plain(out))
        return rc
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"report {out['report_id']} ({out['task_type']}): {out['report_dir']}")
        for w in out["warnings"]:
            print(f"warning: {w}")
    return rc


def plan_batches(facts, per_batch):
    per_batch = max(1, int(per_batch or 15))
    explain, grouped = [], []
    for repo in facts.get("repos") or []:
        for f in repo.get("files") or []:
            (grouped if f.get("class") in GROUP_CLASSES else explain).append((repo.get("rk"), f))
    explain.sort(key=lambda x: (-int(x[1].get("priority") or 0), int(x[1].get("rank") or 0), x[0], x[1]["path"]))
    ids = [f["id"] for _, f in explain]
    chunks = [ids[i:i + per_batch] for i in range(0, len(ids), per_batch)] or [[]]
    batches = [{"n": i, "kind": "main" if i == 1 else "batch", "files": c} for i, c in enumerate(chunks, 1)]
    return {"files_per_batch": per_batch, "batches": batches, "grouped": [f["id"] for _, f in grouped]}


def _fill(template, values):
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values.get(m.group(1), m.group(0))), template)


def _lines(items, empty="- (none)"):
    return "\n".join(f"- {x}" for x in items) if items else empty


def prepare(rdir):
    rdir = Path(rdir)
    facts = core.read_json(rdir / "facts.json", None)
    if not isinstance(facts, dict):
        raise ValueError(f"facts.json missing or unreadable in {rdir}")
    cfg = core.load_config()
    writer = cfg.get("writer") or {}
    plan = plan_batches(facts, writer.get("files_per_batch"))
    core.write_json(rdir / "batches.json", plan)
    template = (core.SKILL_DIR / "prompts" / "writer-task.md").read_text(encoding="utf-8")
    cli = core.cli_path()
    rid = rdir.name
    repos = facts.get("repos") or []
    common = {
        "skill_dir": str(core.SKILL_DIR), "report_id": rid, "report_dir": str(rdir),
        "facts_path": str(rdir / "facts.json"), "evidence_path": str(rdir / "evidence.json"),
        "schema_path": str(core.SKILL_DIR / "reference" / "narrative-schema.md"), "cli": cli,
        "language": facts.get("language") or "en", "max_rounds": writer.get("max_rounds", 3), "audience": AUDIENCE,
        "patch_paths": _lines([f"{r['rk']}: {rdir / r['patch']}" for r in repos if r.get("patch")]),
        "repo_roots": _lines([f"{r['rk']}: {r['path']}" for r in repos]),
    }
    total = len(plan["batches"])
    tasks = []
    for b in plan["batches"]:
        n = b["n"]
        if b["kind"] == "main":
            others = [x for x in plan["batches"] if x["n"] != 1]
            notes_ = []
            if others:
                ranges = ", ".join(str(x["n"]) for x in others)
                notes_.append(f"The other changed files are explained by {len(others)} parallel batch writer(s) "
                              f"(batches {ranges}); do not write them, but you may list every file in "
                              f"`changes.reading_order`. Run `{cli} validate --report {rid} --scope main`, which ignores "
                              f"coverage of the other batches.")
            if plan["grouped"]:
                notes_.append("Put these generated/lock/vendored/binary files into `changes.groups` (no comments "
                              "needed):\n" + _lines(plan["grouped"]))
            if not b["files"] and not plan["grouped"]:
                notes_.append("There are no changed files: write `changes` as "
                              "`{\"reading_order\": [], \"files\": [], \"groups\": []}`.")
            values = {**common, "mode": "main",
                      "mode_line": "every narrative section and the `changes` entries of the first batch of files",
                      "batch_files": _lines(b["files"]), "batch_note": "\n\n".join(notes_)}
            path = rdir / "writer-task.md"
        else:
            values = {**common, "mode": f"changes-only batch {n}",
                      "mode_line": f"only the `changes` section for batch {n} of {total}",
                      "batch_files": _lines(b["files"]),
                      "batch_note": f"Store it with `{cli} put --report {rid} --section changes --batch {n}` as "
                                    f"`{{\"files\": [...]}}` for exactly the files above. Do not write other sections "
                                    f"and do not run validate."}
            path = rdir / f"writer-task-batch-{n}.md"
        path.write_text(_fill(template, values), encoding="utf-8")
        tasks.append({"task_file": str(path), "model": writer.get("model", "opus"),
                      "effort": writer.get("effort", "medium"), "agent": WRITER_AGENT, "kind": b["kind"], "batch": n,
                      "files": len(b["files"])})
    return tasks


def _cmd_prepare(args) -> int:
    rdir = validate.resolve_report_dir(args.report, args.session)
    if rdir is None:
        core.eprint(f"report '{args.report}' not found")
        return core.EXIT_USAGE
    try:
        tasks = prepare(rdir)
    except (OSError, ValueError) as e:
        core.eprint(str(e))
        return core.EXIT_USAGE
    if args.json:
        print(json.dumps(tasks, ensure_ascii=False, indent=2))
    else:
        for t in tasks:
            print(f"{t['kind']} {t['batch']}: {t['task_file']} ({t['files']} files)")
    return core.EXIT_OK


def register(subparsers):
    p = subparsers.add_parser("collect", help="collect facts and evidence for a report (exit 10 when not ready)")
    p.add_argument("--lang", default=None)
    p.add_argument("--type", choices=readiness.TASK_TYPES, default=None)
    p.add_argument("--session", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_collect)
    p = subparsers.add_parser("prepare", help="write the report-writer task files")
    p.add_argument("--report", default="latest")
    p.add_argument("--session", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_prepare)
