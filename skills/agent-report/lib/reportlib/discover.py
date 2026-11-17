import json
import os
import re
import shutil
import subprocess
from pathlib import Path

PROBE_TIMEOUT_S = 10

KNOWN = {
    "vloop": {"plugin": "agent-verify-loop", "skill": "verify-loop", "env": "VLOOP_CLI"},
    "agent-cost": {"plugin": "agent-cost", "skill": "agent-cost", "env": "AGENT_COST_CLI"},
}


def claude_home() -> Path:
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def _version_key(name: str):
    return tuple(int(p) for p in re.findall(r"\d+", name)) or (0,)


def _executable(p: Path) -> bool:
    return p.is_file() and os.access(p, os.X_OK)


def _cache_candidates(plugin: str, skill: str, cli: str) -> list:
    base = claude_home() / "plugins" / "cache" / plugin / plugin
    if not base.is_dir():
        return []
    versions = sorted((d for d in base.iterdir() if d.is_dir()), key=lambda d: _version_key(d.name), reverse=True)
    return [d / "skills" / skill / "bin" / cli for d in versions]


def candidates(cli: str, env_var=None) -> list:
    meta = KNOWN.get(cli, {})
    plugin = meta.get("plugin", cli)
    skill = meta.get("skill", cli)
    env_var = env_var or meta.get("env")
    out = []
    if env_var and os.environ.get(env_var):
        out.append(Path(os.environ[env_var]).expanduser())
    on_path = shutil.which(cli)
    if on_path:
        out.append(Path(on_path))
    out += _cache_candidates(plugin, skill, cli)
    return out


def probe(path, expected_names):
    try:
        proc = subprocess.run(
            [str(path), "version", "--json"], capture_output=True, text=True, timeout=PROBE_TIMEOUT_S
        )
        data = json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not isinstance(data, dict) or data.get("name") not in expected_names:
        return None
    try:
        if int(data.get("contract")) != 1:
            return None
    except (TypeError, ValueError):
        return None
    return data


def find_cli(cli, env_var=None):
    meta = KNOWN.get(cli, {})
    names = {cli, meta.get("plugin", cli)}
    seen = set()
    for cand in candidates(cli, env_var):
        key = str(cand)
        if key in seen or not _executable(cand):
            continue
        seen.add(key)
        if probe(cand, names):
            return str(cand)
    return None


def run_json(cli, args, timeout=30):
    try:
        proc = subprocess.run([str(cli), *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        return json.loads(proc.stdout)
    except ValueError:
        return None
