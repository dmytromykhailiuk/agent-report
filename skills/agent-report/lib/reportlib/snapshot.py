import json
import os
import shutil
import tempfile
import time
from pathlib import Path

from . import core, discover

LOG_TAIL_BYTES = 256 * 1024
ATTEMPT_FILES = (
    "diff.patch",
    "diff.numstat.json",
    "triage.json",
    "plan.json",
    "judge.json",
    "reviewer.json",
    "qa.json",
    "tree",
)
RUN_FILES = ("context.json", "brief.md", "prompts.md")
HERDR_FILES = ("meta.json", "prompt.md", "result.md", "result.json")
STATUS_BUDGET_S = 8.0


def vloop_state_dir() -> Path:
    env = os.environ.get("VERIFY_STATE_DIR")
    if env:
        return Path(env).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / "agent-verify-loop"


def herdr_agents_dir() -> Path:
    env = os.environ.get("HERDR_AGENT_ROOT")
    if env:
        return Path(env).expanduser()
    return Path(os.environ.get("TMPDIR") or tempfile.gettempdir()) / "herdr-agents"


def snap_dir(root) -> Path:
    return core.session_dir(root) / "snap"


class Copier:
    def __init__(self, root, max_bytes):
        self.snap = snap_dir(root)
        self.max_bytes = max_bytes
        manifest = core.read_json(self.snap / "manifest.json", None)
        if not isinstance(manifest, dict):
            manifest = {}
        self.files = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
        self.skipped = manifest.get("skipped") if isinstance(manifest.get("skipped"), list) else []
        self.dirty = False
        self.copied = 0

    def copy(self, src: Path, rel: str, tail=None):
        try:
            st = src.stat()
        except OSError:
            return
        if not src.is_file():
            return
        sig = [st.st_mtime_ns, st.st_size]
        if self.files.get(rel) == sig:
            return
        if tail is None and st.st_size > self.max_bytes:
            entry = {"path": rel, "source": str(src), "size": st.st_size}
            if entry not in self.skipped:
                self.skipped.append(entry)
                self.dirty = True
            self.files[rel] = sig
            return
        dest = self.snap / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            if tail is not None and st.st_size > tail:
                with open(src, "rb") as f:
                    f.seek(-tail, os.SEEK_END)
                    data = f.read()
                dest.write_bytes(data)
            else:
                shutil.copyfile(src, dest)
        except OSError:
            return
        self.files[rel] = sig
        self.copied += 1
        self.dirty = True

    def save(self):
        if not self.dirty:
            return
        core.write_json(
            self.snap / "manifest.json",
            {"updated": core.now_iso(), "files": self.files, "skipped": self.skipped},
        )
        self.dirty = False


def _members(root):
    data = core.read_json(core.session_dir(root) / "session.json", {})
    members = data.get("members") if isinstance(data, dict) else None
    return members if isinstance(members, dict) else {}


def _vloop_statuses(cli, sids):
    out = {}
    deadline = time.monotonic() + STATUS_BUDGET_S
    for sid in sids:
        if time.monotonic() > deadline:
            break
        data = discover.run_json(cli, ["status", "--json", "--session", sid], timeout=10)
        if isinstance(data, dict):
            out[sid] = data
    return out


def _referenced_runs(statuses):
    runs = set()
    for st in statuses.values():
        repos = st.get("repos")
        if not isinstance(repos, dict):
            continue
        for repo in repos.values():
            loop = repo.get("loop") if isinstance(repo, dict) else None
            if isinstance(loop, dict):
                for key in ("run_id", "last_run_id"):
                    if isinstance(loop.get(key), str):
                        runs.add(loop[key])
                for r in loop.get("runs") or []:
                    if isinstance(r, str):
                        runs.add(r)
    return runs


def _runs_for_sessions(sids):
    runs_dir = vloop_state_dir() / "runs"
    found = set()
    try:
        entries = list(runs_dir.iterdir())
    except OSError:
        return found
    for entry in entries:
        ctx = core.read_json(entry / "context.json", None)
        if isinstance(ctx, dict) and ctx.get("session_id") in sids:
            found.add(entry.name)
    return found


def _copy_run(copier, run):
    src = vloop_state_dir() / "runs" / run
    if not src.is_dir():
        return False
    base = f"vloop/{run}"
    for name in RUN_FILES:
        copier.copy(src / name, f"{base}/{name}")
    try:
        children = sorted(src.iterdir())
    except OSError:
        children = []
    for child in children:
        if child.is_dir() and child.name.startswith("attempt-"):
            _copy_attempt(copier, child, f"{base}/{child.name}")
        elif child.is_dir() and child.name == "retro":
            for f in sorted(child.iterdir()):
                copier.copy(f, f"{base}/retro/{f.name}")
    return True


def _copy_attempt(copier, src, base):
    for name in ATTEMPT_FILES:
        copier.copy(src / name, f"{base}/{name}")
    art = src / "qa-artifacts"
    if art.is_dir():
        for f in sorted(art.iterdir()):
            if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                copier.copy(f, f"{base}/qa-artifacts/{f.name}")
    logs = src / "qa-logs"
    if logs.is_dir():
        for f in sorted(logs.iterdir()):
            copier.copy(f, f"{base}/qa-logs/{f.name}", tail=LOG_TAIL_BYTES)


def _herdr_dirs(members):
    base = herdr_agents_dir()
    if not base.is_dir():
        return []
    ids = {m.get("herdr") for m in members.values() if isinstance(m, dict) and m.get("herdr")}
    sids = set(members)
    out = []
    for d in sorted(base.iterdir()):
        if not d.is_dir():
            continue
        if d.name in ids:
            out.append(d)
            continue
        meta = core.read_json(d / "meta.json", None)
        if isinstance(meta, dict) and meta.get("session_id") in sids:
            out.append(d)
    return out


def sweep(root, sid=None):
    cfg = core.load_config()
    max_mb = (cfg.get("snapshot") or {}).get("max_file_mb", 5)
    copier = Copier(root, int(float(max_mb) * 1024 * 1024))
    members = _members(root)
    sids = [root] + [s for s in members if s != root]
    if sid and sid not in sids:
        sids.append(sid)
    runs = set()
    cli = discover.find_cli("vloop")
    if cli:
        statuses = _vloop_statuses(cli, sids)
        if statuses:
            status_path = snap_dir(root) / "vloop" / "status.json"
            if core.read_json(status_path, None) != statuses:
                core.write_json(status_path, statuses)
        runs |= _referenced_runs(statuses)
    runs |= _runs_for_sessions(set(sids))
    runs = {run for run in sorted(runs) if _copy_run(copier, run)}
    for d in _herdr_dirs(members):
        for name in HERDR_FILES:
            copier.copy(d / name, f"herdr/{d.name}/{name}")
    copier.save()
    return {"runs": sorted(runs), "copied": copier.copied, "skipped": len(copier.skipped)}


def _cmd_sweep(args) -> int:
    root = core.root_session_id(core.session_id())
    if not root:
        core.eprint("no session id: set CLAUDE_CODE_SESSION_ID or HERDR_ROOT_SESSION_ID")
        return core.EXIT_USAGE
    result = sweep(root)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(f"swept {len(result['runs'])} run(s), copied {result['copied']} file(s), skipped {result['skipped']}")
    return core.EXIT_OK


def register(subparsers):
    p = subparsers.add_parser("sweep", help="copy vloop and herdr artifacts of this session into the report state")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_sweep)
