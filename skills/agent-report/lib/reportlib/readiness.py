import json
import os
import re
import time
from pathlib import Path

from . import core, diffs, discover, snapshot, transcript

RUNNING_WINDOW_S = 600
FINAL_ANSWER_MIN = 300
TASK_TYPES = ("code", "docs", "plan", "investigation", "debug")
_DEBUG_RE = re.compile(
    r"\b(bug|bugs|error|errors|exception|traceback|stack ?trace|crash\w*|fail\w*|broken|regression|debug\w*|"
    r"fix|fixes|not working|doesn'?t work|why does|why is)\b|помилк|баг|не працю|падає|впав|чому",
    re.I,
)
_REPORT_PROMPT_RE = re.compile(r"\b(report|звіт\w*)\b", re.I)
_REPORT_SKILLS = ("agent-report", "agent-report:agent-report", "report")
_CLAUDE_TMP_RE = re.compile(r"/claude-\d+/")


def _scratch_path(path):
    if _CLAUDE_TMP_RE.search(path):
        return True
    plans = os.path.realpath(str(discover.claude_home() / "plans"))
    return _under(path, plans)


def _members(root):
    data = core.read_json(core.session_dir(root) / "session.json", {})
    members = data.get("members") if isinstance(data, dict) else None
    return {k: v for k, v in (members or {}).items() if isinstance(v, dict)}


def _is_report_skill_call(obj):
    if obj.get("type") != "assistant":
        return False
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
    for b in msg.get("content") or []:
        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Skill":
            skill = str((b.get("input") or {}).get("skill") or "")
            if skill in _REPORT_SKILLS:
                return True
    return False


def cut_report_tail(lines):
    cut = None
    last_prompt = None
    for i, obj in enumerate(lines):
        if transcript.is_report_command(obj):
            cut = i
            continue
        if transcript.real_prompt_text(obj) is not None:
            last_prompt = i
            continue
        if _is_report_skill_call(obj) and last_prompt is not None:
            text = transcript.real_prompt_text(lines[last_prompt]) or ""
            if _REPORT_PROMPT_RE.search(text) and len(text) < 300:
                cut = last_prompt
    if cut is None:
        return lines
    if any(transcript.real_prompt_text(o) is not None for o in lines[cut + 1:]):
        return lines
    return lines[:cut]


def parse_session_transcript(path, cut_tail=False):
    lines = transcript.read_lines(path)
    if cut_tail:
        lines = cut_report_tail(lines)
    return transcript.parse_lines(lines, path)


def _transcript_path(sid, member):
    p = member.get("transcript_path") if isinstance(member, dict) else None
    if isinstance(p, str) and os.path.isfile(p):
        return p
    return transcript.find_transcript(sid)


def _mtime(path):
    try:
        return os.stat(path).st_mtime
    except (OSError, TypeError):
        return None


class _GitRoots:
    def __init__(self):
        self.cache = {}

    def of(self, path):
        d = os.path.dirname(os.path.abspath(path)) if not os.path.isdir(path) else os.path.abspath(path)
        while d and not os.path.isdir(d):
            parent = os.path.dirname(d)
            if parent == d:
                return None
            d = parent
        if d not in self.cache:
            info = diffs.git_root(d)
            self.cache[d] = info["root"] if info else None
        return self.cache[d]


def _abs(path, cwd):
    if not isinstance(path, str) or not path:
        return None
    p = os.path.expanduser(path)
    if not os.path.isabs(p):
        if not cwd:
            return None
        p = os.path.join(cwd, p)
    return os.path.normpath(p)


def _under(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _env_dir(var, fallback_var, fallback, name):
    env = os.environ.get(var)
    if env:
        return os.path.expanduser(env)
    return os.path.join(os.environ.get(fallback_var) or fallback, name)


def _tool_state_dirs():
    home = str(Path.home())
    candidates = [
        ("agent-verify-loop", lambda: str(snapshot.vloop_state_dir())),
        ("agent-report", lambda: str(core.state_dir())),
        ("herdr-agents", lambda: _env_dir("HERDR_AGENTS_STATE_DIR", "XDG_STATE_HOME",
                                          os.path.join(home, ".local", "state"), "herdr-agents")),
        ("herdr-agents", lambda: _env_dir("HERDR_AGENTS_DATA_DIR", "XDG_DATA_HOME",
                                          os.path.join(home, ".local", "share"), "herdr-agents")),
        ("herdr-agents", lambda: _env_dir("HERDR_AGENT_ROOT", "TMPDIR", "/tmp", "herdr-agents")),
    ]
    out = []
    for tool, resolve in candidates:
        try:
            d = resolve()
        except (OSError, RuntimeError, KeyError):
            continue
        if not d:
            continue
        real = os.path.realpath(os.path.abspath(d))
        if (tool, real) not in out:
            out.append((tool, real))
    return out


def _tool_dir_of(real_path, dirs):
    best = None
    for tool, d in dirs:
        if _under(real_path, d) and (best is None or len(d) > len(best[1])):
            best = (tool, d)
    return best


def gather(root, *, now=None, vloop_cli=None, cost_cli=None, probe=True):
    now = time.time() if now is None else now
    members = _members(root)
    current = core.session_id()
    sids = [root] + sorted(s for s in members if s != root)
    ctx = {
        "root": root,
        "now": now,
        "current": current,
        "members": members,
        "sids": sids,
        "transcripts": {},
        "parsed": {},
        "subagents": {},
        "statuses": {},
        "pending": {},
        "vloop_cli": None,
        "cost_cli": None,
        "warnings": [],
        "events": core.read_jsonl(core.session_dir(root) / "events.jsonl"),
    }
    for sid in sids:
        path = _transcript_path(sid, members.get(sid, {}))
        ctx["transcripts"][sid] = path
        if path:
            ctx["parsed"][sid] = parse_session_transcript(path, cut_tail=(sid == root))
            ctx["subagents"][sid] = transcript.list_subagents(path)
    if not ctx["transcripts"].get(root):
        ctx["warnings"].append(f"No transcript found for session {root}; prompts, questions and plans may be missing.")
    if probe:
        ctx["vloop_cli"] = vloop_cli or discover.find_cli("vloop")
        ctx["cost_cli"] = cost_cli or discover.find_cli("agent-cost")
    else:
        ctx["vloop_cli"], ctx["cost_cli"] = vloop_cli, cost_cli
    if ctx["vloop_cli"]:
        for sid in sids:
            st = discover.run_json(ctx["vloop_cli"], ["status", "--json", "--session", sid], timeout=15)
            if isinstance(st, dict):
                ctx["statuses"][sid] = st
            rows = discover.run_json(ctx["vloop_cli"], ["pending", "--json", "--session", sid], timeout=15)
            if isinstance(rows, list):
                ctx["pending"][sid] = [r for r in rows if isinstance(r, dict)]
    else:
        snap_status = core.read_json(snapshot.snap_dir(root) / "vloop" / "status.json", None)
        if isinstance(snap_status, dict):
            ctx["statuses"] = {k: v for k, v in snap_status.items() if isinstance(v, dict)}
            ctx["warnings"].append("verify-loop CLI not found; using the last snapshotted verify state.")
        else:
            ctx["warnings"].append("verify-loop is not installed; changes are reported as not verified.")
    if probe and not ctx["cost_cli"]:
        ctx["warnings"].append("agent-cost is not installed; cost is approximated from the transcript.")
    ctx["repos"], ctx["tool_state"] = _collect_repos(ctx)
    _check_runs_present(ctx)
    return ctx


def all_edits(ctx):
    out = []
    for sid in ctx["sids"]:
        parsed = ctx["parsed"].get(sid)
        cwd = (ctx["members"].get(sid) or {}).get("cwd") or (parsed or {}).get("cwd")
        if parsed:
            for e in parsed["edits"]:
                out.append((sid, cwd, e))
        for sub in ctx["subagents"].get(sid) or []:
            for e in sub.get("edits") or []:
                out.append((sid, cwd, e))
    return out


def all_bash_edits(ctx):
    out = []
    for sid in ctx["sids"]:
        parsed = ctx["parsed"].get(sid)
        if not parsed:
            continue
        cwd = (ctx["members"].get(sid) or {}).get("cwd") or parsed.get("cwd")
        for b in parsed.get("bash_edits") or []:
            out.append((sid, cwd, b))
    return out


def _main_root_of(path):
    rc, so, _ = diffs._git(path, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir",
                           "--git-common-dir", timeout=15)
    lines = so.strip().splitlines() if rc == 0 else []
    if len(lines) < 3 or not lines[0]:
        return None
    top, git_dir, common = (os.path.realpath(x) for x in lines[:3])
    if git_dir == common:
        return top
    rc, so, _ = diffs._git(path, "worktree", "list", "--porcelain", timeout=15)
    if rc == 0:
        for entry in so.split("\n\n"):
            rows = entry.strip().splitlines()
            if not rows or "bare" in rows:
                continue
            if rows[0].startswith("worktree ") and rows[0][9:].strip():
                return os.path.realpath(rows[0][9:].strip())
            break
    if os.path.basename(common) == ".git":
        return os.path.dirname(common)
    return top


def _collect_repos(ctx):
    roots = _GitRoots()
    by_root = {}
    tool_dirs = _tool_state_dirs()
    tool_paths = {}

    def entry(root_path, git):
        real = os.path.realpath(root_path)
        rec = by_root.get(real)
        if rec is None:
            rec = by_root[real] = {
                "root": real,
                "slug": os.path.basename(real) or "repo",
                "git": git,
                "vloop": [],
                "touched": set(),
                "edited": set(),
                "bash": set(),
            }
        return rec

    for sid in ctx["sids"]:
        st = ctx["statuses"].get(sid)
        repos = st.get("repos") if isinstance(st, dict) else None
        pend_keys = set(st.get("pending") or []) if isinstance(st, dict) else set()
        for row in ctx["pending"].get(sid) or []:
            if row.get("key"):
                pend_keys.add(row["key"])
        for key, rs in (repos or {}).items():
            if not isinstance(rs, dict) or not rs.get("root"):
                continue
            rec = entry(rs["root"], True)
            if rs.get("slug"):
                rec["slug"] = rs["slug"]
            if isinstance(rs.get("main_root"), str) and rs["main_root"]:
                rec["main_root"] = os.path.realpath(rs["main_root"])
            rows = [r for r in ctx["pending"].get(sid) or [] if r.get("key") == key]
            rec["vloop"].append({"sid": sid, "key": key, "rs": rs, "pending": key in pend_keys,
                                 "pending_row": rows[0] if rows else None})
            for t in rs.get("touched") or []:
                if isinstance(t, str) and t:
                    rec["touched"].add(t.replace(os.sep, "/"))

    for sid, cwd, e in all_edits(ctx):
        p = _abs(e.get("file_path"), cwd)
        if not p:
            continue
        groot = roots.of(p)
        if groot:
            rec = entry(groot, True)
        elif _scratch_path(os.path.realpath(p)):
            continue
        elif (hit := _tool_dir_of(os.path.realpath(p), tool_dirs)) is not None:
            tool_paths.setdefault(hit, set()).add(os.path.realpath(p))
            continue
        else:
            base = cwd if cwd and _under(p, os.path.normpath(cwd)) else os.path.dirname(p)
            rec = entry(base, False)
        rec["edited"].add(os.path.realpath(p))

    for sid, cwd, b in all_bash_edits(ctx):
        for t in b.get("targets") or []:
            p = _abs(t, cwd)
            if not p:
                continue
            groot = roots.of(p)
            if groot:
                entry(groot, True)["bash"].add(os.path.realpath(p))

    taken = set()
    out = []
    for real in sorted(by_root):
        rec = by_root[real]
        if not (rec["touched"] or rec["edited"] or rec["bash"] or rec["vloop"]):
            continue
        if rec["git"]:
            main = rec.get("main_root") or _main_root_of(real)
            if main and main != real:
                rec["slug"] = f"{os.path.basename(main)} (worktree {os.path.basename(real)})"
        rec["rk"] = diffs.repo_key(real, taken)
        out.append(rec)
    tool_state = [{"tool": tool, "dir": d, "paths": sorted(paths)}
                  for (tool, d), paths in sorted(tool_paths.items())]
    return out, tool_state


def _run_known(root, run):
    if (snapshot.snap_dir(root) / "vloop" / run).is_dir():
        return True
    return (snapshot.vloop_state_dir() / "runs" / run).is_dir()


def _check_runs_present(ctx):
    seen = set()
    for rec in ctx["repos"]:
        for v in rec["vloop"]:
            run = (v["rs"].get("loop") or {}).get("run_id")
            if isinstance(run, str) and run not in seen:
                seen.add(run)
                if not _run_known(ctx["root"], run):
                    ctx["warnings"].append(
                        f"vloop run {run} was deleted before it was snapshotted; its details are missing.")


def _files_word(n):
    return f"{n} changed file is" if n == 1 else f"{n} changed files are"


def _primary_vloop(rec, root):
    if not rec["vloop"]:
        return None
    for v in rec["vloop"]:
        if v["sid"] == root:
            return v
    return rec["vloop"][0]


def verify_state(rec, root):
    v = _primary_vloop(rec, root)
    base = {"root": rec["root"], "slug": rec["slug"], "git": rec["git"], "runs": [], "run_id": None,
            "skip_reason": None, "loop_status": None, "pending": False, "touched": len(rec["touched"])}
    for x in rec["vloop"]:
        rid = (x["rs"].get("loop") or {}).get("run_id")
        if isinstance(rid, str) and rid not in base["runs"]:
            base["runs"].append(rid)
    if not rec["git"] or v is None:
        return {**base, "state": "none", "badge": "not-verified", "blocker": None}
    rs = v["rs"]
    loop = rs.get("loop") or {}
    ls = loop.get("status") or "idle"
    run = loop.get("run_id")
    slug = rec["slug"]
    n = len(rs.get("touched") or [])
    if v.get("pending_row") and isinstance(v["pending_row"].get("touched"), int):
        n = v["pending_row"]["touched"]
    base.update(loop_status=ls, run_id=run, pending=v["pending"], touched=n)
    if loop.get("inflight_since"):
        return {**base, "state": "pending", "badge": "running",
                "blocker": f"Repo {slug}: verify-loop run {run or '?'} is still running. Wait for it to finish."}
    if ls == "escalated":
        return {**base, "state": "escalated", "badge": "escalated",
                "blocker": f"Repo {slug}: verify-loop run {run or '?'} is escalated and waits for the user's decision "
                           f"(vloop decide)."}
    failed = loop.get("last_result") in ("fail", "inconclusive") and ls in ("open", "idle")
    if failed and (v["pending"] or ls == "open"):
        return {**base, "state": "failed", "badge": "failed",
                "blocker": f"Repo {slug}: verification failed (run {run or '?'}, attempt {loop.get('attempt') or '?'}). "
                           f"Fix the findings and re-run /verify-loop, or decide with the user."}
    if v["pending"]:
        word = ls if ls in ("idle", "open") else f"last run {ls}"
        return {**base, "state": "pending", "badge": "pending",
                "blocker": f"Repo {slug}: {_files_word(n)} not verified (verify-loop {word}). Run /verify-loop, or skip "
                           f"it explicitly."}
    if ls == "open":
        return {**base, "state": "pending", "badge": "running",
                "blocker": f"Repo {slug}: verify-loop run {run or '?'} is open and not judged yet. Finish /verify-loop."}
    if ls in ("skipped", "abandoned"):
        return {**base, "state": "skipped", "badge": "skipped", "skip_reason": loop.get("closed_reason"),
                "blocker": None}
    if ls in ("passed", "accepted") or loop.get("last_result") == "pass":
        return {**base, "state": "passed", "badge": "passed", "blocker": None,
                "accepted": ls == "accepted", "skip_reason": loop.get("closed_reason") if ls == "accepted" else None}
    return {**base, "state": "none", "badge": "not-verified", "blocker": None}


def _running_members(ctx):
    out = []
    root, current, now = ctx["root"], ctx["current"], ctx["now"]
    for sid, m in ctx["members"].items():
        if sid in (root, current) or m.get("ended_at"):
            continue
        mt = _mtime(ctx["transcripts"].get(sid))
        if mt is not None and now - mt < RUNNING_WINDOW_S:
            out.append(m.get("herdr") or m.get("herdr_id") or sid[:8])
    for sid in ctx["sids"]:
        if sid == current and sid != root:
            continue
        for sub in ctx["subagents"].get(sid) or []:
            if sub.get("finished") is not False:
                continue
            mt = _mtime(sub.get("transcript_path"))
            if mt is not None and now - mt < RUNNING_WINDOW_S:
                out.append(sub.get("agent_type") and f"{sub['agent_type']} ({sub['id']})" or sub["id"])
    return out


def _plans(ctx):
    parsed = ctx["parsed"].get(ctx["root"])
    plans = list((parsed or {}).get("plans") or [])
    if not plans:
        for ev in ctx["events"]:
            if ev.get("event") == "plan" and ev.get("sid") == ctx["root"]:
                plans.append({"text": ev.get("plan") or "", "approved": ev.get("state") == "approved",
                              "ts": ev.get("ts"), "path": ev.get("snapshot") or ev.get("plan_file")})
    return plans


def changed_paths(rec):
    out = set(rec["touched"])
    for p in rec["edited"] | rec["bash"]:
        rel = os.path.relpath(p, rec["root"]).replace(os.sep, "/")
        if not rel.startswith("../"):
            out.add(rel)
    return out


def detect_task_type(ctx):
    paths = set()
    for rec in ctx["repos"]:
        paths |= changed_paths(rec)
    if paths:
        classes = {diffs.classify(p) for p in paths}
        return "docs" if classes == {"docs"} else "code"
    if _plans(ctx):
        return "plan"
    parsed = ctx["parsed"].get(ctx["root"]) or {}
    text = " ".join(p["text"] for p in parsed.get("prompts") or [])
    return "debug" if _DEBUG_RE.search(text) else "investigation"


def _short(text, n=80):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def evaluate(ctx, task_type=None):
    blockers, warnings = [], list(ctx["warnings"])
    for name in _running_members(ctx):
        blockers.append(f"Sub-agent {name} is still running. Wait for it to finish.")
    repos = {}
    has_diff = False
    for rec in ctx["repos"]:
        vs = verify_state(rec, ctx["root"])
        if changed_paths(rec):
            has_diff = True
        if vs.get("blocker"):
            blockers.append(vs["blocker"])
        if vs.get("accepted"):
            warnings.append(f"Repo {rec['slug']}: verification was accepted with open findings.")
        repos[rec["rk"]] = vs
    tool_state = sorted((dict(t) for t in ctx.get("tool_state") or []), key=lambda t: (t["tool"], t["dir"]))
    for t in tool_state:
        warnings.append(f"{len(t['paths'])} edited file(s) are in the {t['tool']} state dir {t['dir']}; "
                        f"they are listed under tool_state, not as repos.")
    detected = detect_task_type(ctx)
    ttype = task_type or detected
    final = (ctx["parsed"].get(ctx["root"]) or {}).get("last_assistant") or {}
    asking = bool(final.get("is_question"))
    plans = _plans(ctx)
    if asking:
        blockers.append(f"The last assistant message asks the user a question (\"{_short(final.get('text'))}\"). "
                        f"Answer it first.")
    if ttype in ("code", "docs"):
        if not has_diff:
            if plans and plans[-1].get("approved") is True:
                blockers.append("The plan was approved, but nothing is implemented yet.")
            elif not asking:
                blockers.append("Nothing to report yet: no changed files were found.")
    elif ttype == "plan":
        if not plans:
            blockers.append("Nothing to report yet: no plan was found in this session.")
        elif not has_diff and plans[-1].get("approved") is True and task_type != "plan":
            blockers.append("The plan was approved, but nothing is implemented yet.")
    elif ttype in ("investigation", "debug"):
        if not asking and int(final.get("length") or 0) < FINAL_ANSWER_MIN:
            blockers.append("Nothing to report yet: no changes, no plan and no final answer "
                            f"(at least {FINAL_ANSWER_MIN} characters).")
    return {"ready": not blockers, "task_type": ttype, "blockers": blockers, "warnings": warnings, "repos": repos,
            "tool_state": tool_state}


def check(root, *, now=None, task_type=None):
    return evaluate(gather(root, now=now), task_type)


def format_plain(verdict):
    if not verdict["ready"]:
        return "Not ready for a report:\n" + "\n".join(f"- {b}" for b in verdict["blockers"])
    lines = [f"Ready for a report (task type: {verdict['task_type']})."]
    for rk, vs in verdict["repos"].items():
        extra = f" ({vs['skip_reason']})" if vs.get("skip_reason") else ""
        lines.append(f"- {rk}: {vs['badge']}{extra}")
    if verdict["warnings"]:
        lines.append("Warnings:")
        lines += [f"- {w}" for w in verdict["warnings"]]
    return "\n".join(lines)


def resolve_root(explicit=None):
    if explicit:
        return core.root_session_id(explicit, explicit=True) or explicit
    return core.root_session_id(core.session_id())


def _cmd_status(args) -> int:
    root = resolve_root(args.session)
    if not root:
        core.eprint("no session id: set CLAUDE_CODE_SESSION_ID or pass --session")
        return core.EXIT_USAGE
    verdict = check(root, task_type=args.type)
    if args.json:
        print(json.dumps(verdict, ensure_ascii=False, indent=2))
    else:
        print(format_plain(verdict))
    return core.EXIT_OK if verdict["ready"] else core.EXIT_NOT_READY


def register(subparsers):
    p = subparsers.add_parser("status", help="check whether the session is ready for a report")
    p.add_argument("--json", action="store_true")
    p.add_argument("--session", default=None)
    p.add_argument("--type", choices=TASK_TYPES, default=None)
    p.set_defaults(func=_cmd_status)
