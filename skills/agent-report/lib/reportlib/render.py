import base64
import json
import mimetypes
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import VERSION, core, i18n, mdexport, validate

PLACEHOLDER = "/*__DATA__*/null"
TEMPLATE = core.SKILL_DIR / "assets" / "report.html"
SHOT_MAX_BYTES = 300 * 1024
SHOTS_TOTAL_BYTES = 3 * 1024 * 1024
FILE_ERR_RE = re.compile(r"^changes\.files\[(\d+)\]")


def inject(template, payload):
    if PLACEHOLDER not in template:
        raise ValueError("template has no %s placeholder" % PLACEHOLDER)
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace(PLACEHOLDER, data, 1)


def build_payload(facts, narrative, evidence=None, validation=None, lang=None, markdown=None, meta=None):
    lang = lang or (narrative or {}).get("language") or facts.get("language") or i18n.DEFAULT_LANG
    payload = {
        "facts": facts,
        "evidence": evidence or {},
        "narrative": narrative or {},
        "validation": validation,
        "meta": {
            "version": VERSION,
            "writer_model": None,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "report_md_path": None,
            "report_dir": None,
            "patch_paths": {},
            **(meta or {}),
        },
        "lang": lang,
        "labels": i18n.labels(lang),
    }
    if markdown is not None:
        payload["markdown"] = markdown
    return payload


def open_path(path) -> None:
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        subprocess.Popen(
            [opener, str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


def _parts_newer(rdir):
    parts = rdir / "narrative.parts"
    if not parts.is_dir():
        return False
    files = list(parts.glob("*.json"))
    if not files:
        return False
    nar = rdir / "narrative.json"
    if not nar.is_file():
        return True
    mtime = nar.stat().st_mtime
    return any(f.stat().st_mtime > mtime for f in files)


def _load_narrative(rdir, facts):
    if _parts_newer(rdir):
        narrative = validate.merge_parts(rdir / "narrative.parts", facts)
        core.write_json(rdir / "narrative.json", narrative)
        return narrative
    return core.read_json(rdir / "narrative.json")


def _count_refs(node):
    if isinstance(node, dict):
        return sum(len(v) if k == "refs" and isinstance(v, list) else _count_refs(v) for k, v in node.items())
    if isinstance(node, list):
        return sum(_count_refs(x) for x in node)
    return 0


def drop_invalid(narrative, result):
    errors = result.get("errors") or []
    if not errors:
        return narrative, []
    out = json.loads(json.dumps(narrative))
    sections = set()
    bad_files = set()
    by_section = {}
    for e in errors:
        by_section.setdefault(e.get("section"), []).append(e)
    for section, errs in by_section.items():
        if section == "changes" and isinstance(out.get("changes"), dict):
            idx = set()
            for e in errs:
                m = FILE_ERR_RE.match(e.get("path") or "")
                if m:
                    idx.add(int(m.group(1)))
                else:
                    idx = None
                    break
            if idx is not None:
                files = out["changes"].get("files") or []
                bad_files.update(files[i].get("ref") for i in idx if i < len(files) and isinstance(files[i], dict))
                sections.add("changes")
                continue
        if section in validate.SECTIONS:
            out.pop(section, None)
        sections.add(section)
    changes = out.get("changes")
    if bad_files and isinstance(changes, dict):
        changes["files"] = [f for f in changes.get("files") or [] if not (isinstance(f, dict) and f.get("ref") in bad_files)]
        changes["reading_order"] = [r for r in changes.get("reading_order") or [] if r not in bad_files]
    return out, sorted(s for s in sections if s)


def _shot_mime(path):
    mime = mimetypes.guess_type(str(path))[0]
    return mime if mime and mime.startswith("image/") else "image/png"


def embed_screenshots(facts, rdir):
    out = {}
    total = 0
    for run in (facts.get("verification") or {}).get("runs") or []:
        for att in run.get("attempts") or []:
            for qa in att.get("qa") or []:
                for shot in qa.get("screenshots") or []:
                    if not isinstance(shot, dict) or not shot.get("id") or not shot.get("path"):
                        continue
                    path = Path(shot["path"])
                    if not path.is_absolute():
                        path = rdir / path
                    try:
                        size = path.stat().st_size
                        if size > SHOT_MAX_BYTES or total + size > SHOTS_TOTAL_BYTES:
                            continue
                        raw = path.read_bytes()
                    except OSError:
                        continue
                    total += len(raw)
                    out[shot["id"]] = f"data:{_shot_mime(path)};base64,{base64.b64encode(raw).decode('ascii')}"
    return out


def _writer_model(cfg):
    return (cfg.get("writer") or {}).get("model")


def render_report(rdir, lang=None, open_browser=True):
    rdir = Path(rdir)
    facts = core.read_json(rdir / "facts.json")
    evidence = core.read_json(rdir / "evidence.json")
    if not isinstance(facts, dict) or not isinstance(evidence, dict):
        core.eprint(f"facts.json / evidence.json missing or unreadable in {rdir}")
        return None, core.EXIT_USAGE
    narrative = _load_narrative(rdir, facts)
    if not isinstance(narrative, dict):
        core.eprint(f"no narrative.parts or narrative.json in {rdir}")
        return None, core.EXIT_USAGE

    result = validate.validate_all(narrative, facts, evidence)
    core.write_json(rdir / "validation.json", result)
    narrative, sections = drop_invalid(narrative, result)
    incomplete = bool(result.get("errors"))
    narrative = validate.strip_soft(narrative, result)

    validation = {
        "ok": result["ok"],
        "incomplete": incomplete,
        "sections": sections,
        "errors": result.get("errors") or [],
        "soft": result.get("soft") or [],
        "refs_checked": _count_refs(narrative) + len(result.get("stripped") or []),
        "refs_dropped": len(result.get("stripped") or []),
        "coverage": result.get("coverage"),
    }

    ui_lang = lang or facts.get("language") or i18n.DEFAULT_LANG
    markdown = mdexport.to_markdown(facts, narrative, ui_lang)
    md_path = rdir / "report.md"
    md_path.write_text(markdown, encoding="utf-8")

    cfg = core.load_config()
    patches = {r["rk"]: str(rdir / "diff" / (r["rk"] + ".patch")) for r in facts.get("repos") or [] if r.get("rk")}
    meta = {
        "writer_model": _writer_model(cfg),
        "report_md_path": str(md_path.resolve()),
        "report_dir": str(rdir.resolve()),
        "patch_paths": patches,
    }
    shots = embed_screenshots(facts, rdir)
    if shots:
        meta["screenshots"] = shots
    payload = build_payload(facts, narrative, evidence, validation, ui_lang, markdown, meta)

    html_path = (rdir / "report.html").resolve()
    html_path.write_text(inject(TEMPLATE.read_text(encoding="utf-8"), payload), encoding="utf-8")

    if not incomplete:
        for p in rdir.glob("writer-task*.md"):
            p.unlink(missing_ok=True)
        shutil.rmtree(rdir / "narrative.parts", ignore_errors=True)
        (rdir / "validation.json").unlink(missing_ok=True)
        (rdir / "batches.json").unlink(missing_ok=True)

    if open_browser:
        open_path(html_path)
    return (html_path, validation), core.EXIT_OK


def cmd_render(args) -> int:
    rdir = validate.resolve_report_dir(args.report, args.session)
    if rdir is None:
        core.eprint(f"report '{args.report}' not found")
        return core.EXIT_USAGE
    res, rc = render_report(rdir, args.lang, not args.no_open)
    if res is None:
        return rc
    html_path, validation = res
    if validation["incomplete"]:
        print(f"incomplete: {len(validation['errors'])} error(s) in sections: {', '.join(validation['sections']) or '-'}")
    else:
        print(f"rendered: {validation['refs_dropped']} soft item(s) dropped")
    print(html_path)
    return core.EXIT_OK


def register(subparsers):
    p = subparsers.add_parser("render", help="render report.html and report.md")
    p.add_argument("--report", default="latest")
    p.add_argument("--session")
    p.add_argument("--lang")
    p.add_argument("--no-open", action="store_true")
    p.set_defaults(func=cmd_render)
