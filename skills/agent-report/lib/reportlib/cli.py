import argparse
import importlib
import json
import sys

from . import core

MODULES = (
    "hooks",
    "notes",
    "snapshot",
    "readiness",
    "collect",
    "validate",
    "render",
    "mdexport",
    "admin",
    "setup",
)


def _cmd_version(args) -> int:
    info = core.version_info()
    if args.json:
        print(json.dumps(info, ensure_ascii=False))
    else:
        print(f"{info['name']} {info['version']} (contract {info['contract']})")
    return core.EXIT_OK


def _load(name: str):
    full = f"{__package__}.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as e:
        if e.name == full:
            return None
        raise


def _hook_main(argv) -> int:
    try:
        hooks = _load("hooks")
        if hooks is None:
            return 0
        event = argv[1] if len(argv) > 1 else ""
        hooks.main(event, argv[2:])
    except BaseException:
        pass
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-report", description="Implementation reports for Claude Code sessions.")
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    p = sub.add_parser("version", help="print version info")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_version)
    for name in MODULES:
        mod = _load(name)
        register = getattr(mod, "register", None) if mod else None
        if register:
            register(sub)
    return parser


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "hook":
        return _hook_main(argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return core.EXIT_USAGE
    rc = func(args)
    return core.EXIT_OK if rc is None else rc
