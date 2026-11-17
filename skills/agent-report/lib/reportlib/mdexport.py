from . import i18n

CRIT_KEYS = {
    "met": ("crit_met", "✓"),
    "not-met": ("crit_not_met", "✗"),
    "manual": ("crit_manual", "◐"),
    "unknown": ("crit_unknown", "?"),
}
WHO_KEYS = {
    "user": "who_user",
    "agent": "who_agent",
    "sub-agent": "who_subagent",
    "assumption": "who_assumption",
    "orchestrator": "who_orchestrator",
}


def _cell(text):
    return " ".join(str(text if text is not None else "").split()).replace("|", "\\|")


def _text(item):
    if isinstance(item, dict):
        return str(item.get("text") or "").strip()
    return str(item or "").strip()


def _bullets(items):
    return [f"- {t}" for t in (_text(i) for i in items or []) if t]


def _duration(seconds, L):
    try:
        s = int(round(float(seconds)))
    except (TypeError, ValueError):
        return None
    if s >= 3600:
        return f"{s // 3600} {L['unit_h']} {(s % 3600) // 60} {L['unit_min']}"
    if s >= 60:
        return f"{s // 60} {L['unit_min']} {s % 60} {L['unit_s']}"
    return f"{s} {L['unit_s']}"


def _section(lines, title, body):
    if not body:
        return
    lines.append(f"## {title}")
    lines.append("")
    lines.extend(body)
    lines.append("")


def _file_index(facts):
    out = {}
    for repo in facts.get("repos") or []:
        for f in repo.get("files") or []:
            out[f.get("id")] = (repo, f)
    return out


def _status_line(facts, narrative, L):
    parts = []
    outcome = ((narrative.get("summary") or {}).get("outcome")) or {}
    status = outcome.get("status")
    if status:
        parts.append(L.get(f"status_{status}", status))
    for repo in facts.get("repos") or []:
        state = (repo.get("verify") or {}).get("state") or "none"
        label = L.get(f"verify_{state}", state)
        name = repo.get("rk") or repo.get("path") or ""
        branch = repo.get("branch")
        where = f"{name}@{branch}" if name and branch else name
        parts.append(f"{where}: {label}" if where else label)
    return " · ".join(parts)


def _tldr(narrative):
    summary = narrative.get("summary") or {}
    lines = _bullets(summary.get("tldr"))
    outcome = summary.get("outcome") or {}
    if outcome.get("text"):
        lines.append("")
        lines.append(str(outcome["text"]).strip())
    return lines


def _task(facts, narrative, L):
    task = narrative.get("task") or {}
    lines = []
    reqs = _bullets(task.get("requirements"))
    if reqs:
        lines.append(f"**{L['task_requirements']}**")
        lines.append("")
        lines.extend(reqs)
        lines.append("")
    crits = task.get("criteria") or []
    if crits:
        lines.append(f"**{L['task_criteria']}**")
        lines.append("")
        lines.append(f"| {L['col_criterion']} | {L['col_status']} |")
        lines.append("|---|---|")
        for c in crits:
            key, mark = CRIT_KEYS.get(c.get("status"), CRIT_KEYS["unknown"])
            note = f" — {_cell(c['note'])}" if c.get("note") else ""
            lines.append(f"| {_cell(c.get('text'))}{note} | {mark} {L.get(key, c.get('status') or '')} |")
        lines.append("")
    oos = _bullets(task.get("out_of_scope"))
    if oos:
        lines.append(f"**{L['task_out_of_scope']}**")
        lines.append("")
        lines.extend(oos)
        lines.append("")
    while lines and not lines[-1]:
        lines.pop()
    return lines


def _decisions(narrative, L):
    lines = []
    for d in narrative.get("decisions") or []:
        who = L.get(WHO_KEYS.get(d.get("who"), ""), d.get("who") or "")
        lines.append(f"- **{who}:** {str(d.get('chosen') or '').strip()}")
        if d.get("why"):
            lines.append(f"  - {L['dec_why']} {str(d['why']).strip()}")
        for alt in d.get("alternatives") or []:
            opt = alt.get("option") if isinstance(alt, dict) else alt
            why_not = alt.get("why_not") if isinstance(alt, dict) else None
            lines.append(f"  - ~~{opt}~~" + (f" — {why_not}" if why_not else ""))
    return lines


def _changes(facts, narrative, L):
    changes = narrative.get("changes") or {}
    idx = _file_index(facts)
    by_ref = {f.get("ref"): f for f in changes.get("files") or [] if isinstance(f, dict)}
    order = [r for r in changes.get("reading_order") or [] if r in by_ref]
    order += [r for r in by_ref if r not in order]
    lines = []
    for ref in order:
        entry = by_ref[ref]
        repo, fact = idx.get(ref, (None, None))
        path = fact.get("path") if fact else ref.split("/", 1)[-1]
        prefix = f"{repo.get('rk')}/" if repo and len(facts.get("repos") or []) > 1 else ""
        stat = f" (+{fact.get('added', 0)}/−{fact.get('removed', 0)})" if fact else ""
        why = _text(entry.get("why")) or L["file_no_explanation"]
        role = f" _{entry['role']}_" if entry.get("role") else ""
        lines.append(f"- `{prefix}{path}`{stat}{role} — {why}")
    for g in changes.get("groups") or []:
        files = ", ".join(f"`{r.split('/', 1)[-1]}`" for r in g.get("files") or [])
        note = f" — {g['note']}" if g.get("note") else ""
        lines.append(f"- {g.get('title') or L['other_untitled']}: {files}{note}")
    return lines


def _verification(facts, narrative, L):
    ver = narrative.get("verification") or {}
    lines = _bullets(ver.get("summary"))
    gaps = _bullets(ver.get("gaps"))
    if gaps:
        lines.append("")
        lines.append(f"**{L['ver_gaps']}**")
        lines.append("")
        lines.extend(gaps)
    return lines


def _investigation(narrative, L):
    inv = narrative.get("investigation") or {}
    lines = []
    if inv.get("question"):
        lines.append(f"**{L['inv_question']}:** {_text(inv['question'])}")
    if inv.get("root_cause"):
        lines.append(f"**{L['inv_root_cause']}:** {_text(inv['root_cause'])}")
    steps = _bullets(inv.get("evidence_steps"))
    if steps:
        lines.append("")
        lines.append(f"**{L['inv_steps']}**")
        lines.append("")
        lines.extend(steps)
    return lines


def _result(narrative, L):
    res = narrative.get("result") or {}
    lines = []
    for key, label in (("works_now", "res_works"), ("not_done", "res_not_done"), ("followups", "res_followups")):
        items = _bullets(res.get(key))
        if items:
            lines += [f"**{L[label]}**", ""] + items + [""]
    tries = res.get("how_to_try") or []
    if tries:
        lines += [f"**{L['res_try']}**", ""]
        for t in tries:
            lines.append(f"- {_text(t)}")
            if isinstance(t, dict) and t.get("command"):
                lines.append(f"  ```\n  {t['command']}\n  ```")
        lines.append("")
    while lines and not lines[-1]:
        lines.pop()
    return lines


def _risks(narrative, L):
    lines = []
    for r in narrative.get("risks") or []:
        sev = L.get(f"sev_{r.get('severity')}", r.get("severity") or "")
        head = f"- **{sev}:** " if sev else "- "
        lines.append(head + _text(r))
        if r.get("check"):
            lines.append(f"  - {L['risk_check']}: {r['check']}")
    return lines


def _cost(facts, L):
    cost = facts.get("cost") or {}
    if not cost:
        return []
    lines = []
    if cost.get("total_usd") is not None:
        approx = f" ({L['cost_approx']})" if cost.get("approximate") else ""
        lines.append(f"- {L['cost_total']}: ${float(cost['total_usd']):.2f}{approx}")
    t = cost.get("time") or {}
    for key, label in (("wall_s", "cost_wall"), ("active_s", "cost_active")):
        d = _duration(t.get(key), L)
        if d:
            lines.append(f"- {L[label]}: {d}")
    return lines


def _retro(narrative, L):
    retro = narrative.get("retro") or {}
    lines = []
    for key, label in (("went_well", "retro_well"), ("went_badly", "retro_badly")):
        items = _bullets(retro.get(key))
        if items:
            lines += [f"**{L[label]}**", ""] + items + [""]
    while lines and not lines[-1]:
        lines.pop()
    return lines


def to_markdown(facts, narrative, lang=None):
    L = i18n.labels(lang or facts.get("language"))
    narrative = narrative or {}
    summary = narrative.get("summary") or {}
    title = facts.get("title") or summary.get("headline") or L["untitled"]
    lines = [f"# {title}", ""]
    status = _status_line(facts, narrative, L)
    if status:
        lines += [f"**{status}**", ""]
    if summary.get("headline") and summary.get("headline") != title:
        lines += [f"_{summary['headline']}_", ""]
    _section(lines, L["sec_tldr"], _tldr(narrative))
    _section(lines, L["sec_task"], _task(facts, narrative, L))
    _section(lines, L["sec_decisions"], _decisions(narrative, L))
    _section(lines, L["sec_investigation"], _investigation(narrative, L))
    _section(lines, L["sec_changes"], _changes(facts, narrative, L))
    _section(lines, L["sec_verification"], _verification(facts, narrative, L))
    _section(lines, L["sec_result"], _result(narrative, L))
    _section(lines, L["sec_risks"], _risks(narrative, L))
    _section(lines, L["sec_retro"], _retro(narrative, L))
    _section(lines, L["sec_cost"], _cost(facts, L))
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines) + "\n"


def register(subparsers):
    pass
