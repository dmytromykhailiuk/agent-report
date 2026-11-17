import json
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

from . import core, render, validate

DAY_S = 86400


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _status(rdir):
    if (rdir / "report.html").is_file():
        return "rendered"
    if (rdir / "narrative.json").is_file() or (rdir / "narrative.parts").is_dir():
        return "written"
    return "collected"


def iter_reports():
    base = core.state_dir() / "reports"
    if not base.is_dir():
        return
    for root in sorted(base.iterdir()):
        if not root.is_dir():
            continue
        for rdir in sorted(root.iterdir()):
            if rdir.is_dir():
                yield root.name, rdir


def report_entries():
    out = []
    for root, rdir in iter_reports():
        facts = core.read_json(rdir / "facts.json", {})
        facts = facts if isinstance(facts, dict) else {}
        created = facts.get("generated")
        if not isinstance(created, str):
            created = _iso(rdir.stat().st_mtime)
        out.append(
            {
                "root": root,
                "id": rdir.name,
                "title": facts.get("title") or "",
                "created": created,
                "path": str(rdir / "report.html") if (rdir / "report.html").is_file() else str(rdir),
                "status": _status(rdir),
            }
        )
    out.sort(key=lambda e: e["created"], reverse=True)
    return out


def cmd_list(args) -> int:
    entries = report_entries()
    if args.json:
        print(json.dumps(entries, ensure_ascii=False))
        return core.EXIT_OK
    for e in entries:
        print(f"{e['root']}\t{e['id']}\t{e['status']}\t{e['created']}\t{e['title']}\t{e['path']}")
    return core.EXIT_OK


def cmd_open(args) -> int:
    rdir = validate.resolve_report_dir(args.report or "latest", args.session)
    if rdir is None:
        core.eprint(f"report '{args.report or 'latest'}' not found")
        return core.EXIT_USAGE
    html = rdir / "report.html"
    if not html.is_file():
        core.eprint(f"{rdir} has no report.html; run: agent-report render --report {rdir.name}")
        return core.EXIT_USAGE
    render.open_path(html.resolve())
    print(html.resolve())
    return core.EXIT_OK


def _last_activity(path):
    latest = path.stat().st_mtime
    for p in path.rglob("*"):
        try:
            latest = max(latest, p.lstat().st_mtime)
        except OSError:
            continue
    return latest


def _report_ts(rdir):
    try:
        return datetime.strptime(rdir.name[:15], "%Y%m%d-%H%M%S").timestamp()
    except ValueError:
        pass
    facts = core.read_json(rdir / "facts.json", {})
    gen = facts.get("generated") if isinstance(facts, dict) else None
    if isinstance(gen, str):
        try:
            return datetime.fromisoformat(gen).timestamp()
        except ValueError:
            pass
    return rdir.stat().st_mtime


def run_gc(now=None, dry_run=False):
    now = time.time() if now is None else now
    cfg = core.load_config()
    retention = float(cfg["retention_days"]) * DAY_S
    orphan = float(cfg["orphan_session_days"]) * DAY_S
    reports_base = core.state_dir() / "reports"
    deleted_reports = []
    deleted_sessions = []
    for root, rdir in list(iter_reports()):
        if now - _report_ts(rdir) > retention:
            deleted_reports.append(rdir)
            if not dry_run:
                shutil.rmtree(rdir, ignore_errors=True)

    def remaining(root):
        d = reports_base / root
        if not d.is_dir():
            return []
        return [p for p in d.iterdir() if p.is_dir() and p not in deleted_reports]

    sessions = core.sessions_dir()
    if sessions.is_dir():
        for sdir in sorted(sessions.iterdir()):
            if not sdir.is_dir():
                continue
            if remaining(sdir.name):
                continue
            if now - _last_activity(sdir) >= orphan:
                deleted_sessions.append(sdir)
                if not dry_run:
                    shutil.rmtree(sdir, ignore_errors=True)
    if not dry_run:
        for root_dir in reports_base.glob("*") if reports_base.is_dir() else []:
            if root_dir.is_dir() and not any(root_dir.iterdir()):
                root_dir.rmdir()
        marker = core.state_dir() / "last_gc"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    return deleted_reports, deleted_sessions


def cmd_gc(args) -> int:
    reports, sessions = run_gc(dry_run=args.dry_run)
    verb = "would delete" if args.dry_run else "deleted"
    for r in reports:
        print(f"{verb} report {r.parent.name}/{r.name}")
    for s in sessions:
        print(f"{verb} session {s.name}")
    if not reports and not sessions:
        print("nothing to delete")
    return core.EXIT_OK


def register(subparsers):
    p = subparsers.add_parser("list", help="list generated reports")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)
    p = subparsers.add_parser("open", help="open a report in the browser")
    p.add_argument("report", nargs="?", default="latest")
    p.add_argument("--session")
    p.set_defaults(func=cmd_open)
    p = subparsers.add_parser("gc", help="delete expired reports and sessions")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_gc)
