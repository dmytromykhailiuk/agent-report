import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import core, discover

RULE_RE = re.compile(r"^Bash\((?P<path>.*/skills/agent-report/bin/agent-report) \*\)$")
MIN_PYTHON = (3, 10)
LOG_WINDOW = timedelta(hours=24)
ERROR_RE = re.compile(r"error|exception|traceback|failed", re.I)


class SetupError(Exception):
    pass


def settings_path(arg=None) -> Path:
    if arg:
        return Path(arg).expanduser()
    return discover.claude_home() / "settings.json"


def current_rule() -> str:
    return f"Bash({core.cli_path()} *)"


def stale_rules(allow: list) -> list:
    current = core.cli_path()
    out = []
    for rule in allow:
        m = RULE_RE.match(rule) if isinstance(rule, str) else None
        if m and m.group("path") != current:
            out.append(rule)
    return out


def _read_settings(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        raise SetupError(f"{path} is not a valid JSON object; not changed")
    perms = data.get("permissions")
    if perms is not None and not isinstance(perms, dict):
        raise SetupError(f"{path}: `permissions` must be a JSON object; not changed")
    if isinstance(perms, dict) and perms.get("allow") is not None and not isinstance(perms["allow"], list):
        raise SetupError(f"{path}: `permissions.allow` must be a JSON array; not changed")
    return data


def _allow(data: dict) -> list:
    perms = data.get("permissions")
    return perms.get("allow", []) if isinstance(perms, dict) else []


def _dump(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = path.with_name(f"{path.name}.bak-{stamp}")
    shutil.copy2(path, dest)
    return dest


def plan_permissions(data: dict, uninstall: bool) -> tuple[dict, list, list]:
    allow = list(_allow(data))
    rule = current_rule()
    stale = stale_rules(allow)
    removed = list(stale)
    added = []
    keep = [r for r in allow if r not in stale]
    if uninstall:
        if rule in keep:
            removed.append(rule)
            keep = [r for r in keep if r != rule]
    elif rule not in keep:
        keep.append(rule)
        added.append(rule)
    new = json.loads(json.dumps(data))
    if keep:
        new.setdefault("permissions", {})["allow"] = keep
    else:
        perms = new.get("permissions")
        if isinstance(perms, dict):
            perms.pop("allow", None)
            if not perms:
                new.pop("permissions")
    return new, added, removed


def plan_config(lang, uninstall: bool) -> tuple[dict | None, str]:
    path = core.config_path()
    if uninstall:
        return None, "kept"
    exists = path.exists()
    current = core.read_json(path, None) if exists else None
    if exists and not isinstance(current, dict):
        raise SetupError(f"{path} is not a valid JSON object; not changed")
    if not exists:
        data = json.loads(json.dumps(core.DEFAULT_CONFIG))
        if lang:
            data["language"] = lang
        return data, "create"
    if lang and current.get("language") != lang:
        data = dict(current)
        data["language"] = lang
        return data, "update-language"
    return None, "unchanged"


def run_setup(args) -> int:
    path = settings_path(args.settings)
    uninstall = bool(args.uninstall)
    apply = bool(args.apply or uninstall)
    if args.apply and args.uninstall:
        print("--apply and --uninstall are mutually exclusive", file=sys.stderr)
        return core.EXIT_USAGE
    try:
        data = _read_settings(path)
        new, added, removed = plan_permissions(data, uninstall)
        config_data, config_action = plan_config(args.lang, uninstall)
    except SetupError as e:
        print(str(e), file=sys.stderr)
        return core.EXIT_INVALID
    changed = new != data or not path.exists() and bool(added)
    prefix = "" if apply else "would "
    print(f"{'uninstall' if uninstall else 'setup'} {'(apply)' if apply else '(dry-run)'}")
    print(f"settings: {path}")
    for r in removed:
        print(f"  {prefix}remove {r}")
    for r in added:
        print(f"  {prefix}add {r}")
    if not removed and not added:
        print("  permission rules: no change")
    if not uninstall:
        print(f"config: {core.config_path()} ({config_action})")
    if not apply:
        print("dry-run: re-run with --apply to write")
        return core.EXIT_OK
    if changed:
        backup = _backup(path)
        _write_atomic(path, _dump(new))
        if backup:
            print(f"backup: {backup}")
    if config_data is not None:
        core.write_json(core.config_path(), config_data)
    print("done")
    return core.EXIT_OK


def _check(name: str, level: str, detail: str) -> dict:
    return {"name": name, "level": level, "detail": detail}


def check_python() -> dict:
    v = sys.version_info
    text = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) < MIN_PYTHON:
        return _check("python", "error", f"{text} < {MIN_PYTHON[0]}.{MIN_PYTHON[1]}")
    return _check("python", "ok", text)


def check_state_dir() -> dict:
    d = core.state_dir()
    try:
        d.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(d), prefix=".doctor.")
        os.close(fd)
        os.unlink(tmp)
    except OSError as e:
        return _check("state_dir", "error", f"{d} not writable: {e}")
    return _check("state_dir", "ok", str(d))


def check_config() -> dict:
    path = core.config_path()
    if not path.exists():
        return _check("config", "ok", f"{path} absent, defaults used")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return _check("config", "error", f"{path} is not valid JSON: {e}")
    if not isinstance(data, dict):
        return _check("config", "error", f"{path} is not a JSON object")
    return _check("config", "ok", f"{path} language={data.get('language', core.DEFAULT_CONFIG['language'])}")


def check_permission(path: Path) -> dict:
    try:
        data = _read_settings(path)
    except SetupError as e:
        return _check("permission", "error", str(e))
    allow = _allow(data)
    rule = current_rule()
    stale = stale_rules(allow)
    if stale:
        return _check("permission", "warning", f"stale rule(s) {stale}; run `setup --apply`")
    if rule not in allow:
        return _check("permission", "warning", f"{rule} missing in {path}; run `setup --apply`")
    return _check("permission", "ok", f"{rule} in {path}")


def check_discovery(cli: str) -> dict:
    found = discover.find_cli(cli)
    if not found:
        return _check(f"discover:{cli}", "warning", f"{cli} not found; related report sections will be empty")
    return _check(f"discover:{cli}", "ok", found)


def check_hooks_json() -> dict:
    root = core.SKILL_DIR.parent.parent
    path = root / "hooks" / "hooks.json"
    if not path.is_file():
        return _check("hooks.json", "error", f"{path} missing")
    if not isinstance(core.read_json(path, None), dict):
        return _check("hooks.json", "error", f"{path} is not valid JSON")
    return _check("hooks.json", "ok", str(path))


def _log_time(line: str):
    try:
        return datetime.fromisoformat(line.split(" ", 1)[0])
    except ValueError:
        return None


def check_hook_log() -> dict:
    path = core.state_dir() / "hook.log"
    if not path.is_file():
        return _check("hook_log", "ok", "no hook.log")
    cutoff = datetime.now(timezone.utc) - LOG_WINDOW
    errors = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        return _check("hook_log", "warning", f"cannot read {path}: {e}")
    for line in lines:
        ts = _log_time(line)
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if ts >= cutoff and ERROR_RE.search(line):
            errors.append(line)
    if errors:
        return _check("hook_log", "warning", f"{len(errors)} error(s) in last 24h, last: {errors[-1][:200]}")
    return _check("hook_log", "ok", "no errors in last 24h")


def check_transcript_dir() -> dict:
    d = discover.claude_home() / "projects"
    if d.is_dir():
        return _check("transcripts", "ok", str(d))
    return _check("transcripts", "warning", f"{d} not found")


def run_doctor(args) -> int:
    path = settings_path(getattr(args, "settings", None))
    checks = [
        check_python(),
        check_state_dir(),
        check_config(),
        check_permission(path),
        check_discovery("vloop"),
        check_discovery("agent-cost"),
        check_hooks_json(),
        check_hook_log(),
        check_transcript_dir(),
    ]
    errors = sum(1 for c in checks if c["level"] == "error")
    warnings = sum(1 for c in checks if c["level"] == "warning")
    if args.json:
        print(json.dumps({"ok": errors == 0, "errors": errors, "warnings": warnings, "checks": checks},
                         ensure_ascii=False, indent=2))
    else:
        marks = {"ok": "OK  ", "warning": "WARN", "error": "FAIL"}
        for c in checks:
            print(f"[{marks[c['level']]}] {c['name']}: {c['detail']}")
        print(f"{errors} error(s), {warnings} warning(s)")
    return 1 if errors else core.EXIT_OK


def register(subparsers):
    p = subparsers.add_parser("setup", help="install the permission rule and default config")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print planned changes (default)")
    mode.add_argument("--apply", action="store_true", help="write the changes")
    mode.add_argument("--uninstall", action="store_true", help="remove our permission rules")
    p.add_argument("--settings", help="settings.json path (default ~/.claude/settings.json)")
    p.add_argument("--lang", help="report language to store in the config")
    p.set_defaults(func=run_setup)

    d = subparsers.add_parser("doctor", help="diagnose the installation")
    d.add_argument("--json", action="store_true")
    d.add_argument("--settings", help="settings.json path (default ~/.claude/settings.json)")
    d.set_defaults(func=run_doctor)
