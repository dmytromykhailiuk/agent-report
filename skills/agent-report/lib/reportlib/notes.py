import hashlib
import json
import os

from . import core

KINDS = ("decision", "user-decision", "assumption", "risk", "followup", "deviation")


def notes_path(root):
    return core.session_dir(root) / "notes.jsonl"


def _hash(kind, text, why, alts, files):
    raw = json.dumps([kind, " ".join(text.split()), why or "", sorted(alts), sorted(files)], ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _split_files(value):
    return [f.strip() for f in (value or "").split(",") if f.strip()]


def _resolve_by(value):
    if value:
        return value
    return os.environ.get("HERDR_AGENT_ID") or core.session_id() or "main"


def add_note(root, kind, text, why=None, alts=None, files=None, by=None, refs=None):
    alts = list(alts or [])
    files = list(files or [])
    path = notes_path(root)
    h = _hash(kind, text, why, alts, files)
    existing = core.read_jsonl(path)
    for rec in existing:
        if rec.get("hash") == h:
            if by and by not in rec.get("by", "").split(","):
                merged = ",".join(filter(None, [rec.get("by", ""), by]))
                rec["by"] = merged
                _rewrite(path, existing)
            return rec["id"], False
    nid = f"d{len(existing) + 1}"
    rec = {
        "id": nid,
        "ts": core.now_iso(),
        "sid": core.session_id() or "",
        "kind": kind,
        "text": text,
        "why": why,
        "alternatives": alts,
        "files": files,
        "by": by or "main",
        "refs": list(refs or []),
        "hash": h,
    }
    core.append_jsonl(path, rec)
    return nid, True


def _rewrite(path, records):
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(path)


def _cmd_note(args) -> int:
    sid = core.session_id()
    root = core.root_session_id(sid)
    if not root:
        core.eprint("no session id: set CLAUDE_CODE_SESSION_ID or HERDR_ROOT_SESSION_ID")
        return core.EXIT_USAGE
    by = _resolve_by(args.by)
    nid, _ = add_note(
        root,
        args.kind,
        args.text,
        why=args.why,
        alts=args.alt,
        files=_split_files(args.files),
        by=by,
        refs=args.ref,
    )
    print(f"noted {nid}")
    return core.EXIT_OK


def _cmd_notes(args) -> int:
    root = core.root_session_id(core.session_id())
    records = core.read_jsonl(notes_path(root)) if root else []
    if args.json:
        print(json.dumps(records, ensure_ascii=False, indent=2))
        return core.EXIT_OK
    if not records:
        print("no notes")
        return core.EXIT_OK
    for r in records:
        line = f"{r['id']}\t{r['kind']}\t{r['text']}"
        if r.get("why"):
            line += f"  (why: {r['why']})"
        print(line)
    return core.EXIT_OK


def register(subparsers):
    p = subparsers.add_parser("note", help="record a decision, assumption, risk, followup or deviation")
    p.add_argument("kind", choices=KINDS)
    p.add_argument("text")
    p.add_argument("--why")
    p.add_argument("--alt", action="append", default=[])
    p.add_argument("--files")
    p.add_argument("--by")
    p.add_argument("--ref", action="append", default=[])
    p.set_defaults(func=_cmd_note)
    p = subparsers.add_parser("notes", help="list recorded notes")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_notes)
