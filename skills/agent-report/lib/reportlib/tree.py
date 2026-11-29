import os
from pathlib import Path

from . import core, snapshot, transcript

PROMPT_LIMIT = 1500
RESULT_LIMIT = 3000
MAIN_ID = "main"
ENDED_STATUSES = ("dead", "done", "finished", "completed", "exited", "closed", "failed", "error")


def _cut(text, limit):
    if not isinstance(text, str):
        return ""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def herdr_launches_dir():
    return snapshot.herdr_state_dir() / "launches"


def _arg_value(args, *names):
    if not isinstance(args, list):
        return None
    for i, a in enumerate(args):
        if a in names and i + 1 < len(args):
            return args[i + 1]
    return None


def _first(d, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return v
    return None


def is_verifier(role=None, purpose=None, agent_id=None, agent_type=None):
    if isinstance(purpose, str) and purpose.startswith("verify:"):
        return True
    for value in (role, agent_type):
        if not isinstance(value, str):
            continue
        tail = value.split(":")[-1]
        if tail.startswith("verify-") or tail == "verify":
            return True
    if isinstance(agent_id, str) and agent_id.startswith("verify-"):
        return True
    return False


def _launch_record(path):
    data = core.read_json(path, None)
    if not isinstance(data, dict):
        return None
    env = data.get("env") if isinstance(data.get("env"), dict) else {}
    args = data.get("args") if isinstance(data.get("args"), list) else []
    agent_dir = data.get("agent_dir")
    return {
        "id": env.get("HERDR_AGENT_ID") or data.get("name") or data.get("label"),
        "sid": data.get("session_id"),
        "parent_sid": env.get("HERDR_PARENT_SESSION_ID"),
        "root_sid": env.get("HERDR_ROOT_SESSION_ID"),
        "depth": _to_int(env.get("HERDR_AGENT_DEPTH")),
        "model": _arg_value(args, "--model"),
        "effort": _arg_value(args, "--effort"),
        "agent": _arg_value(args, "--agent"),
        "headless": "-p" in args or "--print" in args,
        "cwd": data.get("cwd"),
        "config_dir": data.get("claude_config_dir") or env.get("CLAUDE_CONFIG_DIR"),
        "agent_dir": agent_dir,
        "started_at": transcript.epoch_to_iso(data.get("created_at")),
        "updated_at": transcript.epoch_to_iso(data.get("updated_at")),
    }


def _to_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _snapshot_meta(snap_dir):
    data = core.read_json(Path(snap_dir) / "meta.json", None)
    return data if isinstance(data, dict) else None


def _result_from_dir(d):
    d = Path(d)
    path = d / "result.md"
    text = _read_text(path)
    if text is None:
        data = core.read_json(d / "result.json", None)
        if isinstance(data, dict):
            for k in ("text", "result", "message", "content"):
                if isinstance(data.get(k), str):
                    return data[k], str(d / "result.json")
        return None, None
    return text, str(path)


def _done_from_dirs(dirs):
    for d in dirs:
        if not d:
            continue
        doc = core.read_json(Path(d) / snapshot.DONE_FILE, None)
        if isinstance(doc, dict):
            return doc
    return None


def _done_artifacts(doc, snap_dir, max_bytes):
    out = []
    for art in snapshot.done_artifacts(doc):
        copy = Path(snap_dir) / art["rel"] if snap_dir else None
        saved = copy is not None and copy.is_file()
        if saved:
            path = str(copy)
        elif snapshot.source_problem(art["source"], max_bytes) is None:
            path = art["source"]
        else:
            path = None
        out.append({"name": art["name"], "path": path, "source": art["source"], "saved": saved})
    return out


def _read_artifact(art, max_bytes):
    if art["saved"]:
        return _read_text(art["path"])
    data = snapshot.read_untrusted(art["path"], max_bytes)
    return data.decode("utf-8", errors="replace") if data is not None else None


def _apply_done(agent, done):
    _fill(
        agent,
        sid=done.get("session_id") if isinstance(done.get("session_id"), str) else None,
        role=done.get("role") if isinstance(done.get("role"), str) else None,
        model=done.get("model") if isinstance(done.get("model"), str) else None,
        effort=done.get("effort") if isinstance(done.get("effort"), str) else None,
        depth=_to_int(done.get("depth")),
        cwd=done.get("cwd") if isinstance(done.get("cwd"), str) else None,
        ended_at=transcript.epoch_to_iso(done["at_ns"] / 1e9) if isinstance(done.get("at_ns"), int) else None,
    )
    if not agent.get("_parent_sid") and isinstance(done.get("parent_session_id"), str):
        agent["_parent_sid"] = done["parent_session_id"]
    if not agent.get("_agent_type") and isinstance(done.get("agent"), str):
        agent["_agent_type"] = done["agent"]


def _prompt_from_dir(d):
    return _read_text(Path(d) / "prompt.md")


def _new_agent(agent_id, kind):
    return {
        "id": agent_id,
        "sid": None,
        "parent": None,
        "depth": None,
        "kind": kind,
        "role": None,
        "purpose": None,
        "model": None,
        "effort": None,
        "started_at": None,
        "ended_at": None,
        "transcript_path": None,
        "prompt_excerpt": "",
        "result_excerpt": "",
        "result_path": None,
        "done_status": None,
        "artifacts": [],
        "verifier": False,
        "usd": None,
        "wall_s": None,
        "active_s": None,
        "cwd": None,
        "status": None,
    }


def _fill(agent, **values):
    for k, v in values.items():
        if v is None or v == "":
            continue
        if agent.get(k) is None or agent.get(k) == "":
            agent[k] = v


def _cost_key_matches(entry, agent):
    ids = {str(x) for x in (_first(entry, "id", "agent_id"), entry.get("session_id"), entry.get("sid")) if x}
    if not ids:
        return False
    mine = {str(x) for x in (agent.get("id"), agent.get("sid")) if x}
    if ids & mine:
        return True
    if agent["kind"] == "builtin":
        bare = str(agent["id"]).replace("agent-", "", 1)
        return any(i.replace("agent-", "", 1) == bare for i in ids)
    return False


def _apply_cost(agent, entry):
    _fill(
        agent,
        usd=_first(entry, "usd", "cost_usd", "cost", "total_usd"),
        wall_s=_first(entry, "wall_s", "wall"),
        active_s=_first(entry, "active_s", "active"),
        model=_first(entry, "model"),
        role=_first(entry, "role", "agent_type"),
        started_at=_first(entry, "start", "started_at"),
        ended_at=_first(entry, "end", "ended_at"),
    )


def _main_agent(root, members, root_transcript):
    agent = _new_agent(MAIN_ID, "main")
    agent["sid"] = root
    agent["depth"] = 0
    agent["role"] = "main"
    member = members.get(root) if isinstance(members.get(root), dict) else {}
    agent["cwd"] = _first(member, "cwd")
    agent["model"] = _first(member, "model")
    if root_transcript:
        agent["transcript_path"] = root_transcript
    return agent


def _registry_members(root):
    reg = core.read_json(core.session_dir(root) / "session.json", {})
    members = reg.get("members") if isinstance(reg, dict) else None
    return members if isinstance(members, dict) else {}


def _apply_member(agent, member):
    kind = member.get("kind")
    if kind in ("herdr", "builtin", "headless", "main") and agent["kind"] != "main":
        agent["kind"] = kind
    _fill(
        agent,
        role=_first(member, "role", "agent_type"),
        purpose=_first(member, "purpose"),
        model=_first(member, "model"),
        effort=_first(member, "effort"),
        started_at=_first(member, "started_at", "start", "first_seen"),
        ended_at=_first(member, "ended_at", "end", "session_end"),
        transcript_path=_first(member, "transcript_path", "transcript"),
        cwd=_first(member, "cwd"),
        depth=_to_int(member.get("depth")),
    )
    hid = _first(member, "herdr", "herdr_id")
    if isinstance(hid, str):
        agent["_herdr_id"] = hid
    if isinstance(member.get("parent"), str):
        agent["_parent_sid"] = member["parent"]
    elif isinstance(member.get("parent_session_id"), str):
        agent["_parent_sid"] = member["parent_session_id"]


def build_tree(root, cost_agents=None, launches_dir=None, state_session_dir=None):
    root_transcript = transcript.find_transcript(root)
    members = _registry_members(root)
    snap_root = Path(state_session_dir) if state_session_dir else core.session_dir(root)
    launches = Path(launches_dir) if launches_dir else herdr_launches_dir()

    agents = {}
    by_sid = {}

    main = _main_agent(root, members, root_transcript)
    agents[MAIN_ID] = main
    by_sid[root] = main

    launch_by_id = {}
    if launches.is_dir():
        for f in sorted(launches.glob("*.json")):
            rec = _launch_record(f)
            if not rec or not rec["id"]:
                continue
            if rec["root_sid"] and rec["root_sid"] != root:
                continue
            if not rec["root_sid"] and rec["sid"] not in members:
                continue
            launch_by_id[rec["id"]] = rec

    snap_meta = {}
    snap_herdr = snap_root / "snap" / "herdr"
    if snap_herdr.is_dir():
        for d in sorted(snap_herdr.iterdir()):
            if not d.is_dir():
                continue
            meta = _snapshot_meta(d)
            if meta is not None:
                snap_meta[meta.get("id") or d.name] = (meta, d)
            elif isinstance(core.read_json(d / snapshot.DONE_FILE, None), dict):
                snap_meta[d.name] = (None, d)

    index = snapshot.done_index_records(root)
    herdr_ids = set(launch_by_id) | set(snap_meta) | set(index)
    for hid in sorted(herdr_ids):
        agent = _new_agent(hid, "herdr")
        launch = launch_by_id.get(hid)
        meta, snap_dir = snap_meta.get(hid, (None, None))
        if meta:
            _fill(
                agent,
                sid=meta.get("session_id"),
                role=meta.get("role"),
                model=meta.get("model"),
                effort=meta.get("effort"),
                depth=_to_int(meta.get("depth")),
                started_at=transcript.epoch_to_iso(meta.get("created_at")),
                cwd=meta.get("cwd"),
                status=meta.get("status"),
            )
            agent["_parent_sid"] = meta.get("parent_session_id")
            if meta.get("status") in ENDED_STATUSES:
                _fill(agent, ended_at=transcript.epoch_to_iso(meta.get("updated_at")))
            if meta.get("agent"):
                agent["_agent_type"] = meta.get("agent")
            if meta.get("purpose"):
                agent["purpose"] = meta["purpose"]
        if launch:
            _fill(
                agent,
                sid=launch["sid"],
                model=launch["model"],
                effort=launch["effort"],
                depth=launch["depth"],
                started_at=launch["started_at"],
                cwd=launch["cwd"],
            )
            if not agent.get("_parent_sid"):
                agent["_parent_sid"] = launch["parent_sid"]
            if launch["agent"] and not agent.get("_agent_type"):
                agent["_agent_type"] = launch["agent"]
            if launch["headless"]:
                agent["kind"] = "headless"
        agent["_config_dir"] = launch["config_dir"] if launch else None
        prompt = result = result_path = None
        dirs = (snap_dir, launch["agent_dir"] if launch else None)
        done = _done_from_dirs(dirs)
        if done is None and hid in index:
            done = index[hid][1]
        if done is not None:
            _apply_done(agent, done)
            agent["done_status"] = done.get("status") if isinstance(done.get("status"), str) else None
            max_bytes = snapshot.max_file_bytes()
            agent["artifacts"] = _done_artifacts(done, snap_dir, max_bytes)
            for art in agent["artifacts"]:
                if art["name"] == snapshot.RESULT_KEY and art["path"]:
                    result = _read_artifact(art, max_bytes)
                    result_path = art["path"] if result is not None else None
        for d in dirs:
            if not d:
                continue
            prompt = prompt or _prompt_from_dir(d)
            if result is None:
                result, result_path = _result_from_dir(d)
        agent["prompt_excerpt"] = _cut(prompt or "", PROMPT_LIMIT)
        agent["result_excerpt"] = _cut(result or "", RESULT_LIMIT)
        agent["result_path"] = result_path
        agents[hid] = agent
        if agent["sid"]:
            by_sid[agent["sid"]] = agent

    for sid, member in members.items():
        if not isinstance(member, dict) or sid == root:
            if sid == root and isinstance(member, dict):
                _apply_member(main, member)
            continue
        hid = _first(member, "herdr", "herdr_id", "agent_id")
        agent = by_sid.get(sid) or (agents.get(hid) if hid else None)
        if agent is None:
            agent = _new_agent(str(hid or sid), "herdr")
            agent["sid"] = sid
            agents[agent["id"]] = agent
            by_sid[sid] = agent
            if not member.get("kind") and not hid:
                agent["kind"] = "headless" if member.get("headless") else "herdr"
        _apply_member(agent, member)

    for agent in list(agents.values()):
        if agent["kind"] == "main":
            continue
        if not agent["transcript_path"] and agent["sid"]:
            extra = [agent.get("_config_dir")] if agent.get("_config_dir") else []
            agent["transcript_path"] = transcript.find_transcript(agent["sid"], extra)

    builtin_sources = [(a, a["transcript_path"]) for a in list(agents.values()) if a["transcript_path"]]
    for owner, tpath in builtin_sources:
        owner_depth = owner["depth"] if owner["depth"] is not None else 0
        for sub in transcript.list_subagents(tpath):
            aid = sub["id"]
            agent = agents.get(aid) or _new_agent(aid, "builtin")
            agent["kind"] = "builtin"
            agent["parent"] = owner["id"]
            _fill(
                agent,
                role=sub["agent_type"],
                purpose=sub["description"],
                model=(sub["models"] or [None])[-1],
                started_at=sub["first_ts"],
                ended_at=sub["last_ts"],
                transcript_path=sub["transcript_path"],
                depth=owner_depth + (_to_int(sub["spawn_depth"]) or 1),
            )
            agent["prompt_excerpt"] = _cut(agent["prompt_excerpt"] or sub["first_prompt"] or "", PROMPT_LIMIT)
            agent["result_excerpt"] = _cut(agent["result_excerpt"] or sub["last_text"] or "", RESULT_LIMIT)
            agent["status"] = "finished" if sub.get("finished") else agent["status"]
            agents[aid] = agent

    for agent in agents.values():
        if agent["kind"] == "main":
            continue
        parent_sid = agent.pop("_parent_sid", None)
        if agent["parent"] is None:
            if parent_sid and parent_sid in by_sid and by_sid[parent_sid] is not agent:
                agent["parent"] = by_sid[parent_sid]["id"]
            else:
                agent["parent"] = MAIN_ID
        if agent["depth"] is None:
            parent = agents.get(agent["parent"])
            agent["depth"] = ((parent or {}).get("depth") or 0) + 1

    _fill_from_transcripts(agents)

    for entry in cost_agents or []:
        if not isinstance(entry, dict):
            continue
        for agent in agents.values():
            if _cost_key_matches(entry, agent):
                _apply_cost(agent, entry)
                break

    for agent in agents.values():
        agent["verifier"] = is_verifier(
            agent.get("role"), agent.get("purpose"), agent.get("id"), agent.pop("_agent_type", None)
        )
        for k in [k for k in agent if k.startswith("_")]:
            agent.pop(k)
        agent["prompt_excerpt"] = _cut(agent["prompt_excerpt"], PROMPT_LIMIT)
        agent["result_excerpt"] = _cut(agent["result_excerpt"], RESULT_LIMIT)

    return sorted(agents.values(), key=lambda a: (a["depth"] or 0, a["started_at"] or "", a["id"]))


def _fill_from_transcripts(agents):
    for agent in agents.values():
        path = agent.get("transcript_path")
        if not path or agent["kind"] == "builtin":
            continue
        parsed = transcript.parse_transcript(path)
        if agent["kind"] == "main" or not agent["prompt_excerpt"]:
            if parsed["prompts"]:
                agent["prompt_excerpt"] = agent["prompt_excerpt"] or _cut(parsed["prompts"][0]["text"], PROMPT_LIMIT)
        if not agent["result_excerpt"] and parsed["last_assistant"]["text"]:
            agent["result_excerpt"] = _cut(parsed["last_assistant"]["text"], RESULT_LIMIT)
        _fill(
            agent,
            model=(parsed["models"] or [None])[-1],
            started_at=parsed["first_ts"],
            cwd=parsed["cwd"],
        )
        _fill(agent, ended_at=parsed["last_ts"])
