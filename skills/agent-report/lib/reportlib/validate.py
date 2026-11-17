import argparse
import copy
import difflib
import json
import re
import sys
from pathlib import Path

from . import core

SECTIONS = (
    "summary",
    "context",
    "task",
    "flow",
    "decisions",
    "changes",
    "verification",
    "investigation",
    "result",
    "risks",
    "retro",
)
REQUIRED = ("summary", "context", "task", "decisions", "changes", "verification", "result", "risks", "retro")

EXEMPT_CLASSES = frozenset({"generated", "lock", "vendored", "binary"})
WHY_CLASSES = frozenset({"source", "test", "config"})
OUTCOME_STATUS = ("done", "partial", "failed", "investigated")
CRITERION_STATUS = ("met", "not-met", "manual", "unknown")
NODE_STATE = ("new", "changed", "unchanged")
DECISION_WHO = ("user", "agent", "sub-agent", "assumption")
COMMENT_KIND = ("what", "why", "note", "risk")
GROUP_CLASS = ("generated", "lock", "vendored", "binary")
HYPOTHESIS_STATUS = ("confirmed", "rejected", "open")
SEVERITY = ("low", "medium", "high")
RETRO_SOURCE = ("vloop-retro", "generated")
MET_PREFIXES = ("qa:", "line:", "f:", "run:")
USER_PREFIXES = ("p:", "q:", "plan:")
INVESTIGATION_TYPES = ("investigation", "debug")

HEADLINE_MAX = 140
GLOSSARY_MAX = 8
FLOW_NODES_MAX = 14
RETRO_MAX = 5
TLDR_MAX = 6

HUNK_RE = re.compile(r"^hunk:(.+)#H(\d+)$")
LINE_RE = re.compile(r"^line:(.+)#([RL])(\d+)(?:-([RL])?(\d+))?$")
PATH_TOKEN_RE = re.compile(r"[A-Za-z_]\w*|\[\d+\]")


def _short(value, limit=100):
    try:
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _nonempty(v):
    return isinstance(v, str) and v.strip() != ""


def _has_prefix(refs, prefixes):
    return any(isinstance(r, str) and r.startswith(prefixes) for r in refs)


def hunk_span(h, side):
    idx = 2 if side == "R" else 1
    nums = [x[idx] for x in h.get("lines") or []
            if isinstance(x, (list, tuple)) and len(x) >= 4 and isinstance(x[idx], int)]
    if nums:
        return min(nums), max(nums)
    if side == "R":
        start, count = h.get("new_start", 0), h.get("new_lines", 0)
    else:
        start, count = h.get("old_start", 0), h.get("old_lines", 0)
    return start, start + count - 1


class Checker:
    def __init__(self, facts, evidence, complete=False, ignore_files=()):
        self.facts = facts if isinstance(facts, dict) else {}
        self.evidence = evidence if isinstance(evidence, dict) else {}
        self.complete = complete
        self.ignore_files = set(ignore_files or ())
        self.section = ""
        self.errors = []
        self.soft = []
        self.stripped = []
        self.files = {}
        self.file_hunks = {}
        self.hunks = {}
        self.total_hunks = set()
        self.commented = set()
        self.trivial = set()
        for repo in self.facts.get("repos") or []:
            for f in repo.get("files") or []:
                fid = f.get("id")
                if not fid:
                    continue
                self.files[fid] = f
                hs = [h for h in (f.get("hunks") or []) if isinstance(h, dict) and h.get("id")]
                self.file_hunks[fid] = hs
                for h in hs:
                    self.hunks[h["id"]] = (fid, h)

    def err(self, path, code, message, value=None, hint=None, drop=None):
        rec = {"section": self.section, "path": path, "code": code, "message": message}
        if value is not None:
            rec["value"] = _short(value)
        if hint:
            rec["hint"] = hint
        if drop:
            self.soft.append(rec)
            if drop not in self.stripped:
                self.stripped.append(drop)
        else:
            self.errors.append(rec)

    def obj(self, path, v, drop=None):
        if not isinstance(v, dict):
            self.err(path, "schema", "must be an object", v, drop=drop)
            return None
        return v

    def str_(self, path, d, key, *, null=False, empty=False, max=None, drop=None):
        p = f"{path}.{key}"
        v = d.get(key)
        if v is None:
            if not null:
                self.err(p, "schema", "required string is missing", hint=f"add a non-empty string for '{key}'", drop=drop)
            return None
        if not isinstance(v, str):
            self.err(p, "schema", "must be a string", v, drop=drop)
            return None
        if not empty and not v.strip():
            self.err(p, "schema", "must not be empty", v, drop=drop)
            return None
        if max is not None and len(v) > max:
            self.err(p, "limit", f"longer than {max} characters", f"{len(v)} chars", f"shorten '{key}' to <= {max} characters", drop=drop)
        return v

    def enum(self, path, d, key, values, drop=None):
        v = d.get(key)
        if v not in values:
            self.err(f"{path}.{key}", "schema", f"must be one of {', '.join(values)}", v, drop=drop)
            return None
        return v

    def list_(self, path, d, key, *, min=0, max=None, required=True, drop=None):
        p = f"{path}.{key}"
        v = d.get(key)
        if v is None:
            if required:
                self.err(p, "schema", "required list is missing", hint=f"add '{key}' (an empty list is fine where allowed)", drop=drop)
            return []
        if not isinstance(v, list):
            self.err(p, "schema", "must be a list", v, drop=drop)
            return []
        if len(v) < min:
            self.err(p, "limit", f"needs at least {min} item(s)", f"{len(v)} item(s)", drop=drop)
        if max is not None and len(v) > max:
            self.err(p, "limit", f"allows at most {max} item(s)", f"{len(v)} item(s)", f"drop items beyond {max}", drop=drop)
        return v

    def check_ref(self, path, ref, drop=None):
        if not isinstance(ref, str) or not ref:
            self.err(path, "bad-ref", "evidence id must be a non-empty string", ref, drop=drop)
            return False
        if ref in self.evidence:
            return True
        if ref.startswith("line:"):
            try:
                self.resolve_anchor(ref)
                return True
            except ValueError as e:
                self.err(path, "bad-ref", str(e), ref, "line ranges must lie inside one hunk of the file (see facts.json hunks)", drop=drop)
                return False
        prefix = ref.split(":", 1)[0] + ":"
        pool = [k for k in self.evidence if k.startswith(prefix)] or list(self.evidence)
        close = difflib.get_close_matches(ref, pool, n=3)
        hint = "ids must be keys of evidence.json" + (f"; did you mean {', '.join(close)}?" if close else "")
        self.err(path, "bad-ref", "not a key of evidence.json", ref, hint, drop=drop)
        return False

    def refs(self, path, d, key="refs", *, required=True, drop=None):
        p = f"{path}.{key}"
        v = d.get(key)
        if v is None:
            v = []
        if not isinstance(v, list):
            self.err(p, "schema", "must be a list of evidence ids", v, drop=drop)
            return []
        if required and not v:
            self.err(p, "claim-no-refs", "needs at least one evidence id", hint="point at p:/q:/plan:/d:/file:/hunk:/line:/run:/qa:/f: ids from evidence.json", drop=drop)
        for i, r in enumerate(v):
            self.check_ref(f"{p}[{i}]", r, drop)
        return [r for r in v if isinstance(r, str)]

    def claim(self, path, v, *, refs_required=True, drop=None, enum=None):
        d = self.obj(path, v, drop)
        if d is None:
            return None
        self.str_(path, d, "text", drop=drop)
        if enum:
            self.enum(path, d, enum[0], enum[1], drop)
        return self.refs(path, d, required=refs_required, drop=drop)

    def claims(self, path, d, key, *, min=0, max=None, drop_items=False):
        items = self.list_(path, d, key, min=min, max=max)
        for i, c in enumerate(items):
            p = f"{path}.{key}[{i}]"
            self.claim(p, c, drop=p if drop_items else None)

    def resolve_anchor(self, a):
        m = HUNK_RE.match(a)
        if m:
            if a not in self.hunks:
                raise ValueError("no such hunk in facts.json")
            return self.hunks[a][0], a
        m = LINE_RE.match(a)
        if m:
            fid = "file:" + m.group(1)
            side = m.group(2)
            lo = int(m.group(3))
            hi = int(m.group(5)) if m.group(5) else lo
            if m.group(4) and m.group(4) != side:
                raise ValueError("range mixes R and L sides")
            if hi < lo:
                raise ValueError("range end is before its start")
            if fid not in self.files:
                raise ValueError("file is not in facts.json")
            for h in self.file_hunks[fid]:
                start, end = hunk_span(h, side)
                if start <= lo and hi <= end:
                    return fid, h["id"]
            ranges = ", ".join(
                f"{h['id'].rsplit('#', 1)[1]}={'-'.join(str(x) for x in hunk_span(h, side))}" for h in self.file_hunks[fid]
            )
            raise ValueError(f"range is outside every hunk or crosses a hunk boundary (hunks {side}: {ranges})")
        raise ValueError("must be a hunk:… or line:… id")

    def run(self, name, data):
        self.section = name
        getattr(self, "s_" + name)(data)

    def s_summary(self, v):
        p = "summary"
        d = self.obj(p, v)
        if d is None:
            return
        self.str_(p, d, "headline", max=HEADLINE_MAX)
        self.claims(p, d, "tldr", min=1, max=TLDR_MAX)
        o = d.get("outcome")
        self.claim(f"{p}.outcome", o, enum=("status", OUTCOME_STATUS))

    def s_context(self, v):
        p = "context"
        d = self.obj(p, v)
        if d is None:
            return
        self.claim(f"{p}.project", d.get("project"))
        w = d.get("where")
        self.claim(f"{p}.where", w)
        if isinstance(w, dict):
            bc = w.get("breadcrumb")
            if not isinstance(bc, list) or not all(_nonempty(x) for x in bc):
                self.err(f"{p}.where.breadcrumb", "schema", "must be a list of non-empty strings", bc)
        gl = self.list_(p, d, "glossary", required=False)
        for i, g in enumerate(gl):
            gp = f"{p}.glossary[{i}]"
            if i >= GLOSSARY_MAX:
                self.err(gp, "limit", f"glossary allows at most {GLOSSARY_MAX} items", g, "keep the most useful terms", drop=gp)
                continue
            gd = self.obj(gp, g)
            if gd:
                self.str_(gp, gd, "term")
                self.str_(gp, gd, "definition")

    def s_task(self, v):
        p = "task"
        d = self.obj(p, v)
        if d is None:
            return
        self.claims(p, d, "requirements")
        self.claims(p, d, "out_of_scope")
        for i, c in enumerate(self.list_(p, d, "criteria")):
            cp = f"{p}.criteria[{i}]"
            cd = self.obj(cp, c)
            if cd is None:
                continue
            ref = cd.get("ref")
            if ref is not None:
                if not isinstance(ref, str) or not ref.startswith("ac:"):
                    self.err(f"{cp}.ref", "schema", "must be an ac:N id or null", ref)
                else:
                    self.check_ref(f"{cp}.ref", ref)
            self.str_(cp, cd, "text")
            status = self.enum(cp, cd, "status", CRITERION_STATUS)
            note = cd.get("note")
            if note is not None and not isinstance(note, str):
                self.err(f"{cp}.note", "schema", "must be a string or null", note)
            refs = self.refs(cp, cd, required=False)
            if status == "met" and not _has_prefix(refs, MET_PREFIXES):
                self.err(
                    f"{cp}.refs",
                    "criterion-unproven",
                    "a 'met' criterion needs a qa:, line:, f: or run: ref",
                    refs,
                    "add the QA check / code lines / finding / verify run that proves it, or set status manual/unknown",
                )

    def s_flow(self, v):
        p = "flow"
        if v is None:
            return
        d = self.obj(p, v)
        if d is None:
            return
        nodes = self.list_(p, d, "nodes", max=FLOW_NODES_MAX, required=False)
        ids = set()
        for i, n in enumerate(nodes):
            np_ = f"{p}.nodes[{i}]"
            nd = self.obj(np_, n)
            if nd is None:
                continue
            nid = self.str_(np_, nd, "id")
            if nid is not None:
                if nid in ids:
                    self.err(f"{np_}.id", "schema", "duplicate node id", nid)
                ids.add(nid)
            self.str_(np_, nd, "label")
            state = self.enum(np_, nd, "state", NODE_STATE)
            note = nd.get("note")
            if note is not None and not isinstance(note, str):
                self.err(f"{np_}.note", "schema", "must be a string or null", note)
            ref = nd.get("ref")
            if state in ("new", "changed"):
                if not isinstance(ref, str) or not ref.startswith(("file:", "hunk:")):
                    self.err(
                        f"{np_}.ref",
                        "flow-ref",
                        "new/changed node needs a file: or hunk: ref",
                        ref,
                        "point the node at the changed file or hunk, or mark it unchanged",
                    )
                    continue
            if ref is not None:
                self.check_ref(f"{np_}.ref", ref)
        for i, e in enumerate(self.list_(p, d, "edges", required=False)):
            ep = f"{p}.edges[{i}]"
            ed = self.obj(ep, e)
            if ed is None:
                continue
            for end in ("from", "to"):
                val = ed.get(end)
                if val not in ids:
                    self.err(f"{ep}.{end}", "flow-edge", "edge names a node that does not exist", val, f"use one of: {', '.join(sorted(ids)) or '(no nodes)'}")
            lab = ed.get("label")
            if lab is not None and not isinstance(lab, str):
                self.err(f"{ep}.label", "schema", "must be a string or null", lab)

    def s_decisions(self, v):
        p = "decisions"
        if not isinstance(v, list):
            self.err(p, "schema", "must be a list", v)
            return
        for i, dec in enumerate(v):
            dp = f"{p}[{i}]"
            d = self.obj(dp, dec)
            if d is None:
                continue
            who = self.enum(dp, d, "who", DECISION_WHO)
            self.str_(dp, d, "chosen")
            self.str_(dp, d, "why")
            for j, a in enumerate(self.list_(dp, d, "alternatives", required=False)):
                ap = f"{dp}.alternatives[{j}]"
                ad = self.obj(ap, a)
                if ad:
                    self.str_(ap, ad, "option")
                    self.str_(ap, ad, "why_not")
            refs = self.refs(dp, d, required=True)
            if who == "user" and not _has_prefix(refs, USER_PREFIXES):
                self.err(
                    f"{dp}.refs",
                    "user-decision-ref",
                    "a user decision needs a p:, q: or plan: ref",
                    refs,
                    "cite the prompt, question or plan where the user decided; otherwise attribute it to the agent",
                )
            for j, f in enumerate(self.list_(dp, d, "files", required=False)):
                fp = f"{dp}.files[{j}]"
                if not isinstance(f, str) or not f.startswith("file:"):
                    self.err(fp, "schema", "must be a file: id", f)
                else:
                    self.check_ref(fp, f)

    def s_changes(self, v):
        p = "changes"
        d = self.obj(p, v)
        if d is None:
            return
        for i, fid in enumerate(self.list_(p, d, "reading_order", required=False)):
            if not isinstance(fid, str) or not fid.startswith("file:"):
                self.err(f"{p}.reading_order[{i}]", "schema", "must be a file: id", fid)
            else:
                self.check_ref(f"{p}.reading_order[{i}]", fid)
        listed = set()
        for i, f in enumerate(self.list_(p, d, "files")):
            self.change_file(f"{p}.files[{i}]", f, listed)
        for i, g in enumerate(self.list_(p, d, "groups", required=False)):
            gp = f"{p}.groups[{i}]"
            gd = self.obj(gp, g)
            if gd is None:
                continue
            self.str_(gp, gd, "title")
            self.enum(gp, gd, "class", GROUP_CLASS)
            self.str_(gp, gd, "note", empty=True, null=True)
            for j, fid in enumerate(self.list_(gp, gd, "files")):
                if not isinstance(fid, str) or not fid.startswith("file:"):
                    self.err(f"{gp}.files[{j}]", "schema", "must be a file: id", fid)
                else:
                    self.check_ref(f"{gp}.files[{j}]", fid)
                    listed.add(fid)
        if self.complete:
            for fid, f in self.files.items():
                if fid in listed or f.get("class") in EXEMPT_CLASSES or fid in self.ignore_files:
                    continue
                for h in self.file_hunks[fid]:
                    self.total_hunks.add(h["id"])
                self.err(
                    f"{p}.files",
                    "file-missing",
                    f"changed {f.get('class')} file is missing from changes.files ({len(self.file_hunks[fid])} hunk(s))",
                    fid,
                    "add an entry with why, role and a comment or trivial_hunks entry for every hunk",
                )

    def change_file(self, path, v, listed):
        d = self.obj(path, v)
        if d is None:
            return
        ref = d.get("ref")
        f = self.files.get(ref) if isinstance(ref, str) else None
        if f is None:
            close = difflib.get_close_matches(str(ref), list(self.files), n=3)
            self.err(
                f"{path}.ref",
                "bad-ref",
                "not a changed file in facts.json",
                ref,
                "use a file: id from facts.json" + (f"; did you mean {', '.join(close)}?" if close else ""),
            )
            return
        listed.add(ref)
        cls = f.get("class")
        if d.get("why") is None:
            if cls in WHY_CLASSES:
                self.err(
                    f"{path}.why",
                    "missing-why",
                    f"{cls} files need a 'why' claim",
                    ref,
                    "add why: {text, refs} explaining why this file changed",
                )
        else:
            self.claim(f"{path}.why", d["why"])
        self.str_(path, d, "role")
        hunk_ids = [h["id"] for h in self.file_hunks[ref]]
        exempt = cls in EXEMPT_CLASSES
        commented, trivial, seen = set(), set(), set()
        for j, c in enumerate(self.list_(path, d, "comments", required=False)):
            cp = f"{path}.comments[{j}]"
            cd = self.obj(cp, c)
            if cd is None:
                continue
            self.enum(cp, cd, "kind", COMMENT_KIND)
            self.str_(cp, cd, "text")
            self.refs(cp, cd, required=False)
            anchor = cd.get("anchor")
            if not isinstance(anchor, str):
                self.err(f"{cp}.anchor", "schema", "must be a hunk:… or line:… id", anchor)
                continue
            try:
                fid, hid = self.resolve_anchor(anchor)
            except ValueError as e:
                self.err(f"{cp}.anchor", "anchor-outside-hunk", str(e), anchor, "anchor inside a hunk of this file, e.g. " + (hunk_ids[0] if hunk_ids else "hunk:…"))
                continue
            if fid != ref:
                self.err(f"{cp}.anchor", "anchor-wrong-file", f"anchor belongs to {fid}, not this file", anchor, f"move the comment under {fid}")
                continue
            if anchor in seen:
                self.err(cp, "duplicate-anchor", "another comment already uses this anchor", anchor, "merge the comments", drop=cp)
                continue
            seen.add(anchor)
            commented.add(hid)
        for j, t in enumerate(self.list_(path, d, "trivial_hunks", required=False)):
            tp = f"{path}.trivial_hunks[{j}]"
            td = self.obj(tp, t)
            if td is None:
                continue
            reason = self.str_(tp, td, "reason")
            tref = td.get("ref")
            if tref not in hunk_ids:
                self.err(f"{tp}.ref", "bad-ref", "not a hunk of this file", tref, f"use one of: {', '.join(hunk_ids) or '(file has no hunks)'}")
                continue
            if reason is not None:
                trivial.add(tref)
        if exempt:
            return
        for h in self.file_hunks[ref]:
            hid = h["id"]
            self.total_hunks.add(hid)
            if hid in commented:
                self.commented.add(hid)
            elif hid in trivial:
                self.trivial.add(hid)
            else:
                self.err(
                    f"{path}",
                    "uncovered-hunk",
                    f"hunk {hid.rsplit('#', 1)[1]} ({h.get('header', '')}) has no comment and is not listed as trivial",
                    hid,
                    f"add a comment anchored at {hid} (or a line: range inside new lines "
                    f"{'-'.join(str(x) for x in hunk_span(h, 'R'))}) "
                    "or list it in trivial_hunks with a reason (imports, rename, formatting, trivial types)",
                )

    def s_verification(self, v):
        p = "verification"
        d = self.obj(p, v)
        if d is None:
            return
        self.claims(p, d, "summary")
        self.claims(p, d, "gaps")

    def s_investigation(self, v):
        p = "investigation"
        if v is None:
            return
        d = self.obj(p, v)
        if d is None:
            return
        self.claim(f"{p}.question", d.get("question"))
        for i, h in enumerate(self.list_(p, d, "hypotheses")):
            hp = f"{p}.hypotheses[{i}]"
            self.claim(hp, h, enum=("status", HYPOTHESIS_STATUS))
        if d.get("root_cause") is not None:
            self.claim(f"{p}.root_cause", d["root_cause"])
        self.claims(p, d, "evidence_steps")

    def s_result(self, v):
        p = "result"
        d = self.obj(p, v)
        if d is None:
            return
        self.claims(p, d, "works_now")
        self.claims(p, d, "not_done")
        self.claims(p, d, "followups", drop_items=True)
        for i, h in enumerate(self.list_(p, d, "how_to_try")):
            hp = f"{p}.how_to_try[{i}]"
            hd = self.obj(hp, h)
            if hd is None:
                continue
            self.str_(hp, hd, "text")
            cmd = hd.get("command")
            if cmd is not None and not isinstance(cmd, str):
                self.err(f"{hp}.command", "schema", "must be a string or null", cmd)
            self.refs(hp, hd, required=False)

    def s_risks(self, v):
        p = "risks"
        if not isinstance(v, list):
            self.err(p, "schema", "must be a list", v)
            return
        for i, r in enumerate(v):
            rp = f"{p}[{i}]"
            d = self.obj(rp, r)
            if d is None:
                continue
            self.str_(rp, d, "text")
            self.enum(rp, d, "severity", SEVERITY)
            chk = d.get("check")
            if chk is not None and not isinstance(chk, str):
                self.err(f"{rp}.check", "schema", "must be a string or null", chk)
            self.refs(rp, d, required=True, drop=rp)

    def s_retro(self, v):
        p = "retro"
        d = self.obj(p, v)
        if d is None:
            return
        for key in ("went_well", "went_badly"):
            self.list_(p, d, key, max=RETRO_MAX)
            for i, c in enumerate(d.get(key) or []):
                cp = f"{p}.{key}[{i}]"
                self.claim(cp, c, drop=cp)
        self.enum(p, d, "source", RETRO_SOURCE)


def _result(ck):
    return {"errors": ck.errors, "soft": ck.soft, "stripped": ck.stripped}


def validate_section(name, data, facts, evidence, complete=False):
    if name not in SECTIONS:
        raise ValueError(f"unknown section '{name}'")
    ck = Checker(facts, evidence, complete=complete)
    ck.run(name, data)
    out = _result(ck)
    out["coverage"] = _coverage(ck)
    return out


def _coverage(ck):
    return {
        "hunks_total": len(ck.total_hunks),
        "hunks_commented": len(ck.commented),
        "hunks_trivial": len(ck.trivial),
    }


def batch_ignored(rdir, scope):
    if scope in (None, "all"):
        return set()
    plan = core.read_json(Path(rdir) / "batches.json", None)
    if not isinstance(plan, dict):
        return set()
    want = 1 if scope == "main" else int(scope)
    out = set()
    for b in plan.get("batches") or []:
        if isinstance(b, dict) and b.get("n") != want:
            out.update(x for x in b.get("files") or [] if isinstance(x, str))
    return out


def validate_all(narrative, facts, evidence, ignore_files=()):
    ck = Checker(facts, evidence, complete=True, ignore_files=ignore_files)
    if not isinstance(narrative, dict):
        ck.section = "narrative"
        ck.err("narrative", "schema", "narrative must be an object", narrative)
        narrative = {}
    ck.section = "narrative"
    if narrative.get("schema") != 1:
        ck.err("schema", "schema", "must be 1", narrative.get("schema"))
    want = (facts or {}).get("language")
    if want and narrative.get("language") != want:
        ck.err("language", "language", f"must equal facts.language '{want}'", narrative.get("language"), "write all prose in the report language")
    for name in SECTIONS:
        if name not in narrative:
            if name in REQUIRED:
                ck.section = name
                ck.err(name, "missing-section", "required section is missing", hint=f"write it with: put --section {name}")
            continue
        ck.run(name, narrative[name])
    if (facts or {}).get("task_type") in INVESTIGATION_TYPES and not narrative.get("investigation"):
        ck.section = "investigation"
        ck.err("investigation", "missing-section", "investigation is required for investigation/debug tasks", hint="write it with: put --section investigation")
    if "changes" not in narrative:
        for fid, f in ck.files.items():
            if f.get("class") not in EXEMPT_CLASSES and fid not in ck.ignore_files:
                for h in ck.file_hunks[fid]:
                    ck.total_hunks.add(h["id"])
    out = _result(ck)
    out["invalid_sections"] = sorted({e["section"] for e in ck.errors})
    out["coverage"] = _coverage(ck)
    return {"ok": not ck.errors, **out}


def strip_soft(narrative, validation):
    out = json.loads(json.dumps(narrative))
    targets = {}
    for path in (validation or {}).get("stripped") or []:
        tokens = PATH_TOKEN_RE.findall(path)
        if not tokens or not tokens[-1].startswith("["):
            continue
        cur = out
        try:
            for tok in tokens[:-1]:
                cur = cur[int(tok[1:-1])] if tok.startswith("[") else cur[tok]
        except (KeyError, IndexError, TypeError):
            continue
        if not isinstance(cur, list):
            continue
        targets.setdefault(id(cur), (cur, set()))[1].add(int(tokens[-1][1:-1]))
    for lst, idxs in targets.values():
        for i in sorted(idxs, reverse=True):
            if i < len(lst):
                del lst[i]
    return out


def merge_changes(parts):
    files = {}
    order = []
    groups = []
    reading = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        for f in part.get("files") or []:
            if not isinstance(f, dict):
                continue
            ref = f.get("ref")
            if ref in files:
                cur = files[ref]
                cur.setdefault("comments", []).extend(f.get("comments") or [])
                cur.setdefault("trivial_hunks", []).extend(f.get("trivial_hunks") or [])
                if cur.get("why") is None and f.get("why") is not None:
                    cur["why"] = f["why"]
            else:
                files[ref] = copy.deepcopy(f)
                order.append(ref)
        groups.extend(part.get("groups") or [])
        for r in part.get("reading_order") or []:
            if r not in reading:
                reading.append(r)
    return {"reading_order": reading or order, "files": [files[r] for r in order], "groups": groups}


def merge_parts(parts_dir, facts):
    nar = {"schema": 1, "language": (facts or {}).get("language")}
    changes = []
    for p in sorted(Path(parts_dir).glob("*.json")):
        name, _, batch = p.stem.partition(".")
        data = core.read_json(p)
        if name == "changes":
            changes.append((int(batch) if batch.isdigit() else 0, data))
        elif name in SECTIONS:
            nar[name] = data
    if changes:
        nar["changes"] = merge_changes([d for _, d in sorted(changes, key=lambda x: x[0])])
    return nar


def resolve_report_dir(report, session=None):
    root = session or core.root_session_id()
    base = core.reports_dir(root) if root else None
    if base and base.is_dir():
        if report == "latest":
            dirs = sorted(d for d in base.iterdir() if d.is_dir())
            if dirs:
                return dirs[-1]
        elif (base / report).is_dir():
            return base / report
    reports_root = core.state_dir() / "reports"
    if not reports_root.is_dir():
        return None
    cands = [r / report for r in reports_root.iterdir() if (r / report).is_dir()] if report != "latest" else [
        d for r in reports_root.iterdir() if r.is_dir() for d in r.iterdir() if d.is_dir()
    ]
    if not cands:
        return None
    return max(cands, key=lambda d: d.stat().st_mtime)


def _load_report(args):
    rdir = resolve_report_dir(args.report, args.session)
    if rdir is None:
        core.eprint(f"report '{args.report}' not found")
        return None, None, None
    facts = core.read_json(rdir / "facts.json")
    evidence = core.read_json(rdir / "evidence.json")
    if not isinstance(facts, dict) or not isinstance(evidence, dict):
        core.eprint(f"facts.json / evidence.json missing or unreadable in {rdir}")
        return None, None, None
    return rdir, facts, evidence


def format_errors(errors):
    lines = []
    for i, e in enumerate(errors, 1):
        line = f"{i}. {e['path']} [{e['code']}]: {e['message']}"
        if "value" in e:
            line += f" (got: {e['value']})"
        if e.get("hint"):
            line += f"\n   hint: {e['hint']}"
        lines.append(line)
    return "\n".join(lines)


def cmd_put(args) -> int:
    if args.section not in SECTIONS:
        core.eprint(f"unknown section '{args.section}'; use one of: {', '.join(SECTIONS)}")
        return core.EXIT_USAGE
    rdir, facts, evidence = _load_report(args)
    if rdir is None:
        return core.EXIT_USAGE
    try:
        data = json.loads(sys.stdin.read())
    except ValueError as e:
        err = {"section": args.section, "path": "$", "code": "json", "message": f"stdin is not valid JSON: {e}"}
        print(json.dumps({"errors": [err]}, ensure_ascii=False) if args.json else format_errors([err]))
        return core.EXIT_INVALID
    res = validate_section(args.section, data, facts, evidence)
    if res["errors"]:
        print(json.dumps({"errors": res["errors"], "soft": res["soft"]}, ensure_ascii=False) if args.json else format_errors(res["errors"]))
        return core.EXIT_INVALID
    name = args.section if args.batch is None else f"{args.section}.{args.batch}"
    core.write_json(rdir / "narrative.parts" / f"{name}.json", data)
    if args.json:
        print(json.dumps({"ok": True, "soft": res["soft"]}, ensure_ascii=False))
    else:
        print("ok")
        if res["soft"]:
            print(f"{len(res['soft'])} soft issue(s), those items will be dropped at render:")
            print(format_errors(res["soft"]))
    return core.EXIT_OK


def cmd_validate(args) -> int:
    rdir, facts, evidence = _load_report(args)
    if rdir is None:
        return core.EXIT_USAGE
    parts = rdir / "narrative.parts"
    if parts.is_dir() and any(parts.glob("*.json")):
        narrative = merge_parts(parts, facts)
        core.write_json(rdir / "narrative.json", narrative)
    else:
        narrative = core.read_json(rdir / "narrative.json")
        if narrative is None:
            core.eprint(f"no narrative.parts or narrative.json in {rdir}")
            return core.EXIT_USAGE
    ignored = batch_ignored(rdir, args.scope)
    res = validate_all(narrative, facts, evidence, ignore_files=ignored)
    if ignored:
        res["scope"] = args.scope
        res["ignored_files"] = sorted(ignored)
    else:
        core.write_json(rdir / "validation.json", res)
    if args.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        cov = res["coverage"]
        print("ok" if res["ok"] else f"{len(res['errors'])} error(s):")
        if res["errors"]:
            print(format_errors(res["errors"]))
        if res["soft"]:
            print(f"{len(res['soft'])} soft issue(s) (dropped at render)")
        print(f"coverage: {cov['hunks_commented']} commented, {cov['hunks_trivial']} trivial of {cov['hunks_total']} hunks")
    return core.EXIT_OK if res["ok"] else core.EXIT_INVALID


def _scope(value):
    if value in ("all", "main") or (value.isdigit() and int(value) >= 1):
        return value
    raise argparse.ArgumentTypeError("must be all, main or a batch number")


def register(subparsers):
    p = subparsers.add_parser("put", help="validate and store one narrative section from stdin")
    p.add_argument("--report", default="latest")
    p.add_argument("--section", required=True)
    p.add_argument("--batch", type=int, default=None)
    p.add_argument("--session", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_put)
    p = subparsers.add_parser("validate", help="merge parts and run every validation rule")
    p.add_argument("--report", default="latest")
    p.add_argument("--scope", default="all", type=_scope,
                   help="all (default), main, or a batch number: ignore coverage of files assigned to other batches")
    p.add_argument("--session", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_validate)
