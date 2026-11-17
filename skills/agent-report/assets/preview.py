#!/usr/bin/env python3
import argparse
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))

from reportlib.render import build_payload, inject  # noqa: E402

TEMPLATE = HERE / "report.html"


def _load(path, default=None):
    p = Path(path)
    if not p.is_file():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Render a report preview from facts.json and narrative.json")
    ap.add_argument("facts")
    ap.add_argument("narrative")
    ap.add_argument("--evidence", help="default: evidence.json next to facts")
    ap.add_argument("--validation", help="default: validation.json next to facts")
    ap.add_argument("--markdown", help="report.md to embed for Copy Markdown")
    ap.add_argument("--lang")
    ap.add_argument("--out", help="default: agent-report-preview.html in the temp dir")
    a = ap.parse_args(argv)

    facts_path = Path(a.facts).resolve()
    rdir = facts_path.parent
    facts = _load(facts_path)
    narrative = _load(a.narrative)
    if facts is None or narrative is None:
        print("preview: facts or narrative file not found", file=sys.stderr)
        return 2
    evidence = _load(a.evidence or rdir / "evidence.json", {})
    validation = _load(a.validation or rdir / "validation.json")
    md_path = Path(a.markdown) if a.markdown else rdir / "report.md"
    markdown = md_path.read_text(encoding="utf-8") if md_path.is_file() else None
    patches = {r["rk"]: str(rdir / "diff" / (r["rk"] + ".patch")) for r in facts.get("repos", []) if r.get("rk")}
    meta = {"writer_model": "opus (preview)", "report_md_path": str(md_path.resolve()), "report_dir": str(rdir), "patch_paths": patches}
    payload = build_payload(facts, narrative, evidence, validation, a.lang, markdown, meta)
    if markdown is None:
        payload["markdown"] = "# " + str(facts.get("title") or "Report") + "\n\n(preview: no report.md)\n"

    out = Path(a.out) if a.out else Path(tempfile.gettempdir()) / "agent-report-preview.html"
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(inject(TEMPLATE.read_text(encoding="utf-8"), payload), encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
