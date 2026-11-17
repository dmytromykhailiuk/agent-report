import atexit
import json
import os
import shutil
import subprocess
import struct
import sys
import tempfile
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "skills" / "agent-report"
CLI = SKILL / "bin" / "agent-report"
LIB = SKILL / "lib"

ROOT = Path(tempfile.mkdtemp(prefix="agent-report-tests-"))
atexit.register(shutil.rmtree, ROOT, True)

HOME = ROOT / "home"
STATE = ROOT / "state"
HOME.mkdir()
STATE.mkdir()

os.environ["HOME"] = str(HOME)
os.environ["XDG_STATE_HOME"] = str(STATE)
os.environ["AGENT_REPORT_STATE_DIR"] = str(STATE / "agent-report")
os.environ["AGENT_REPORT_CONFIG"] = str(HOME / "config.json")
for var in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "HERDR_ROOT_SESSION_ID"):
    os.environ.pop(var, None)

if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))


def run_cli(*args, env=None, input=None):
    full = dict(os.environ)
    if env:
        full.update(env)
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        env=full,
        input=input,
        timeout=60,
    )


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def write_png(path):
    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    raw = b"\x00\xff\x00\x00"
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    return path
