import json
import os
import re
import shutil
import stat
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
HERDR_FILES = ("meta.json", "prompt.md", "result.md", "result.json", "done.json")
DONE_FILE = "done.json"
ARTIFACTS_DIR = "artifacts"
RESULT_KEY = "result"
DONE_INDEX = "done"
RECORD_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
RECORD_MAX_BYTES = 256 * 1024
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


def herdr_state_dir() -> Path:
    env = os.environ.get("HERDR_AGENTS_STATE_DIR")
    if env:
        return Path(env).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    return (Path(xdg) if xdg else Path.home() / ".local" / "state") / "herdr-agents"


def done_index_records(root):
    if not isinstance(root, str) or not RECORD_ID_RE.match(root):
        return {}
    base = herdr_state_dir() / DONE_INDEX / root
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return {}
    out = {}
    for f in entries:
        aid = f.name[:-5] if f.name.endswith(".json") else None
        if not aid or not RECORD_ID_RE.match(aid):
            continue
        data = read_untrusted(str(f), RECORD_MAX_BYTES)
        try:
            doc = json.loads(data) if data is not None else None
        except ValueError:
            continue
        if not isinstance(doc, dict) or doc.get("agent_id") != aid:
            continue
        if doc.get("root_session_id") not in (None, root):
            continue
        out[aid] = (f, doc)
    return out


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

    def skip(self, rel, src, reason):
        entry = {"path": rel, "source": str(src), "reason": reason}
        if entry not in self.skipped:
            self.skipped.append(entry)
            self.dirty = True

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
            entry = {"path": rel, "source": str(src), "size": st.st_size, "reason": "too-large"}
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

    def copy_untrusted(self, src: str, rel: str):
        reason = source_problem(src, self.max_bytes)
        if reason == "missing":
            return
        if reason:
            self.skip(rel, src, reason)
            return
        st = os.lstat(src)
        sig = [st.st_mtime_ns, st.st_size]
        if self.files.get(rel) == sig:
            return
        data = read_untrusted(src, self.max_bytes)
        if data is None:
            self.skip(rel, src, "unreadable")
            return
        dest = self.snap / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            dest.write_bytes(data)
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


def _safe_name(text):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(text)).strip("._") or "file"


def _unique(name, used):
    if name not in used:
        return name
    stem, ext = os.path.splitext(name)
    n = 2
    while f"{stem}-{n}{ext}" in used:
        n += 1
    return f"{stem}-{n}{ext}"


def done_artifacts(doc):
    if not isinstance(doc, dict):
        return []
    entries = []
    if isinstance(doc.get("result_file"), str) and doc["result_file"]:
        entries.append((RESULT_KEY, doc["result_file"]))
    paths = doc.get("paths")
    if isinstance(paths, dict):
        for key in sorted(paths, key=str):
            if isinstance(paths[key], str) and paths[key] and str(key) != RESULT_KEY:
                entries.append((str(key), paths[key]))
    out = []
    used = set()
    for key, src in entries:
        name = _unique(f"{_safe_name(key)}-{_safe_name(os.path.basename(src))}", used)
        used.add(name)
        out.append({"name": key, "source": src, "rel": f"{ARTIFACTS_DIR}/{name}"})
    return out


def max_file_bytes(cfg=None):
    cfg = core.load_config() if cfg is None else cfg
    max_mb = (cfg.get("snapshot") or {}).get("max_file_mb", 5)
    return int(float(max_mb) * 1024 * 1024)


def _user_symlink_in(path):
    parts = path.split(os.sep)
    for i in range(2, len(parts) + 1):
        prefix = os.sep.join(parts[:i])
        try:
            st = os.lstat(prefix)
        except OSError:
            return False
        if stat.S_ISLNK(st.st_mode) and st.st_uid != 0:
            return True
    return False


def source_problem(path, max_bytes):
    """System symlinks such as macOS /var and /tmp are root-owned, so only symlinks a user could plant are refused."""
    if not isinstance(path, str) or not path or "\0" in path:
        return "invalid"
    if not os.path.isabs(path):
        return "not-absolute"
    if ".." in path.split(os.sep):
        return "not-normalized"
    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return "missing"
    if stat.S_ISLNK(st.st_mode):
        return "symlink"
    if not stat.S_ISREG(st.st_mode):
        return "not-regular"
    if _user_symlink_in(os.path.dirname(path)):
        return "symlinked-parent"
    if st.st_size > max_bytes:
        return "too-large"
    return None


def read_untrusted(path, max_bytes):
    if source_problem(path, max_bytes):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb") as f:
            fd = None
            data = f.read(max_bytes + 1)
    except OSError:
        return None
    finally:
        if fd is not None:
            os.close(fd)
    return data if len(data) <= max_bytes else None


def _copy_done_artifacts(copier, name, doc):
    for art in done_artifacts(doc):
        copier.copy_untrusted(art["source"], f"herdr/{name}/{art['rel']}")


def sweep(root, sid=None):
    copier = Copier(root, max_file_bytes())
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
    with_done = set()
    for d in _herdr_dirs(members):
        for name in HERDR_FILES:
            copier.copy(d / name, f"herdr/{d.name}/{name}")
        doc = core.read_json(d / DONE_FILE, None)
        if isinstance(doc, dict):
            with_done.add(d.name)
        _copy_done_artifacts(copier, d.name, doc)
    for aid, (path, doc) in done_index_records(root).items():
        if aid in with_done:
            continue
        copier.copy_untrusted(str(path), f"herdr/{aid}/{DONE_FILE}")
        _copy_done_artifacts(copier, aid, doc)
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
