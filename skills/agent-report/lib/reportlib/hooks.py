import json
import os
import select
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

import fcntl

from . import core, snapshot

LOG_MAX_BYTES = 256 * 1024
GC_INTERVAL_S = 24 * 3600


def _log(message: str) -> None:
    try:
        path = core.state_dir() / "hook.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.stat().st_size > LOG_MAX_BYTES:
                os.replace(path, path.with_name("hook.log.1"))
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{core.now_iso()} {message}\n")
    except Exception:
        pass


FIRST_BYTE_WAIT_S = 0.3
CHUNK_WAIT_S = 1.0


def _read_stdin_text() -> str:
    stream = sys.stdin
    if stream is None:
        return ""
    try:
        if stream.isatty():
            return ""
        fd = stream.fileno()
    except (OSError, ValueError, AttributeError):
        try:
            return stream.read()
        except Exception:
            return ""
    chunks = []
    wait = FIRST_BYTE_WAIT_S
    while True:
        try:
            ready, _, _ = select.select([fd], [], [], wait)
            if not ready:
                break
            chunk = os.read(fd, 65536)
        except (OSError, ValueError):
            break
        if not chunk:
            break
        chunks.append(chunk)
        wait = CHUNK_WAIT_S
    return b"".join(chunks).decode("utf-8", errors="replace")


def _read_input() -> dict:
    raw = _read_stdin_text()
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _update_registry(root, mutate) -> None:
    sdir = core.session_dir(root)
    sdir.mkdir(parents=True, exist_ok=True)
    with open(sdir / ".registry.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = core.read_json(sdir / "session.json", None)
            if not isinstance(data, dict):
                data = {}
            data["root"] = root
            if not isinstance(data.get("members"), dict):
                data["members"] = {}
            mutate(data["members"])
            core.write_json(sdir / "session.json", data)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _resolve_root(sid):
    return core.root_session_id(sid)


def _instruction_text():
    path = core.SKILL_DIR / "prompts" / "note-instruction.md"
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text.replace("{cli}", core.cli_path()) or None


def _maybe_gc() -> None:
    marker = core.state_dir() / "last_gc"
    try:
        if time.time() - marker.stat().st_mtime < GC_INTERVAL_S:
            return
    except OSError:
        pass
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        subprocess.Popen(
            [core.cli_path(), "gc"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        _log(f"gc spawn failed: {e}")


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def on_session_start(data) -> None:
    sid = data.get("session_id") or core.session_id()
    if not sid:
        return
    root = _resolve_root(sid)
    now = core.now_iso()
    record = {
        "sid": sid,
        "parent": os.environ.get("HERDR_PARENT_SESSION_ID") or None,
        "depth": _int_or_none(os.environ.get("HERDR_AGENT_DEPTH")) or 0,
        "herdr": os.environ.get("HERDR_AGENT_ID") or None,
        "transcript_path": data.get("transcript_path"),
        "cwd": data.get("cwd") or os.getcwd(),
        "model": data.get("model") or os.environ.get("ANTHROPIC_MODEL") or None,
        "effort": data.get("effort") or os.environ.get("CLAUDE_CODE_EFFORT_LEVEL") or None,
    }

    def mutate(members):
        prev = members.get(sid) if isinstance(members.get(sid), dict) else {}
        merged = {**prev, **{k: v for k, v in record.items() if v is not None or k not in prev}}
        merged["started_at"] = prev.get("started_at") or now
        merged.pop("ended_at", None)
        members[sid] = merged

    _update_registry(root, mutate)
    _maybe_gc()
    if core.load_config().get("inject_instruction"):
        text = _instruction_text()
        if text:
            print(
                json.dumps(
                    {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}},
                    ensure_ascii=False,
                )
            )


def _dict(value):
    return value if isinstance(value, dict) else {}


def _count_events(path, event):
    return sum(1 for r in core.read_jsonl(path) if r.get("event") == event)


def on_post_tool(data) -> None:
    sid = data.get("session_id") or core.session_id()
    if not sid:
        return
    root = _resolve_root(sid)
    tool = data.get("tool_name")
    tin = _dict(data.get("tool_input"))
    tout = data.get("tool_response")
    events = core.session_dir(root) / "events.jsonl"
    base = {"ts": core.now_iso(), "sid": sid, "tool_use_id": data.get("tool_use_id")}
    if tool == "AskUserQuestion":
        resp = _dict(tout)
        core.append_jsonl(
            events,
            {
                **base,
                "event": "ask",
                "questions": tin.get("questions") or resp.get("questions") or [],
                "answers": resp.get("answers") if resp.get("answers") is not None else {},
                "annotations": resp.get("annotations") if resp.get("annotations") is not None else {},
            },
        )
    elif tool == "ExitPlanMode":
        resp = _dict(tout)
        plan = tin.get("plan") or resp.get("plan") or ""
        plan_file = resp.get("filePath") or tin.get("planFilePath") or tin.get("plan_file")
        state = "rejected" if resp.get("approved") is False else "approved"
        saved = None
        if plan_file and Path(plan_file).is_file():
            n = _count_events(events, "plan") + 1
            dest_dir = snapshot.snap_dir(root) / "plans"
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / f"{n}-{Path(plan_file).name}"
            try:
                shutil.copyfile(plan_file, dest)
                saved = str(dest)
            except OSError as e:
                _log(f"plan copy failed: {e}")
        core.append_jsonl(
            events,
            {**base, "event": "plan", "plan": plan, "plan_file": plan_file, "snapshot": saved, "state": state},
        )


def on_stop(data) -> None:
    sid = data.get("session_id") or core.session_id()
    if not sid:
        return
    snapshot.sweep(_resolve_root(sid), sid)


def on_session_end(data) -> None:
    sid = data.get("session_id") or core.session_id()
    if not sid:
        return
    root = _resolve_root(sid)
    try:
        snapshot.sweep(root, sid)
    finally:

        def mutate(members):
            m = members.get(sid)
            if isinstance(m, dict):
                m["ended_at"] = core.now_iso()

        _update_registry(root, mutate)


HANDLERS = {
    "session-start": on_session_start,
    "post-tool": on_post_tool,
    "stop": on_stop,
    "session-end": on_session_end,
}


def main(event, rest) -> None:
    handler = HANDLERS.get(event)
    if handler is None:
        return None
    try:
        handler(_read_input())
    except BaseException:
        _log(f"{event} failed: {traceback.format_exc().strip().splitlines()[-1]}")
    return None


def register(subparsers):
    p = subparsers.add_parser("hook", help="hook entry point")
    p.add_argument("event", nargs="?")
    p.add_argument("rest", nargs="*")
    p.set_defaults(func=lambda a: 0)
