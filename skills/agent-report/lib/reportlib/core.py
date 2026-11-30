import fcntl
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import CONTRACT, NAME, VERSION

SKILL_DIR = Path(__file__).resolve().parent.parent.parent

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_INVALID = 3
EXIT_NOT_READY = 10
EXIT_MISSING_DEP = 11

DEFAULT_CONFIG = {
    "language": "en",
    "writer": {
        "model": "opus",
        "effort": "medium",
        "timeout_s": 1500,
        "max_rounds": 3,
        "files_per_batch": 15,
    },
    "inject_instruction": True,
    "retention_days": 20,
    "orphan_session_days": 10,
    "snapshot": {"max_file_mb": 5},
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def state_dir() -> Path:
    env = os.environ.get("AGENT_REPORT_STATE_DIR")
    if env:
        return Path(env)
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / NAME


def config_path() -> Path:
    env = os.environ.get("AGENT_REPORT_CONFIG")
    if env:
        return Path(env)
    return Path.home() / ".config" / NAME / "config.json"


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict:
    data = read_json(config_path(), {})
    if not isinstance(data, dict):
        data = {}
    return _merge(DEFAULT_CONFIG, data)


def sessions_dir() -> Path:
    return state_dir() / "sessions"


def session_dir(root: str) -> Path:
    return sessions_dir() / root


def reports_dir(root: str) -> Path:
    return state_dir() / "reports" / root


def session_id(explicit=None):
    return explicit or os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDE_SESSION_ID") or None


def root_session_id(sid=None, explicit=False):
    pinned = bool(explicit and sid)
    sid = session_id(sid)
    if not pinned:
        env_root = os.environ.get("HERDR_ROOT_SESSION_ID")
        if env_root:
            return env_root
    if not sid:
        return None
    base = sessions_dir()
    if base.is_dir():
        for entry in sorted(base.iterdir()):
            data = read_json(entry / "session.json", None)
            if isinstance(data, dict) and sid in (data.get("members") or {}):
                return entry.name
    return sid


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def append_jsonl(path, record) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write(line)
            f.flush()
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def read_jsonl(path) -> list:
    out = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def cli_path() -> str:
    return str(SKILL_DIR / "bin" / NAME)


def version_info() -> dict:
    return {
        "name": NAME,
        "version": VERSION,
        "contract": CONTRACT,
        "skill_dir": str(SKILL_DIR),
        "cli": cli_path(),
    }


def eprint(*args) -> None:
    print(*args, file=sys.stderr)
