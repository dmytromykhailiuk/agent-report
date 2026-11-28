# agent-report data contract (contract 1)

This file is the single contract between `collect` (writes `facts.json`, `evidence.json`), the `report-writer` agent
(writes `narrative.json` through `put`), `validate`, `render` and `mdexport`. All JSON is UTF-8. Every file lives in
`reports/<root_sid>/<ts>/`.

## 1. Files

| File | Written by | Content |
|---|---|---|
| `facts.json` | `collect` | Everything observed (section 3). |
| `evidence.json` | `collect` | Map `evidence id -> evidence record` (section 2.2). |
| `diff/<rk>.patch` | `collect` | Unified diff (`git diff-tree -p -M`) per repo key `rk`. |
| `batches.json` | `prepare` | Batch assignment of the explained files (section 3.1). |
| `writer-task*.md`, `narrative.parts/`, `validation.json` | `prepare`, `put`, `validate` | Intermediate; removed after a successful `render`. |
| `narrative.json` | `put` (merged parts) | The writer's output (section 4). |
| `report.html`, `report.md` | `render` | Final artifacts. |

`rk` is the repo key: a short slug of the repo directory name, unique inside one report (`boom`, `boom-2` on clash).

Session registry (`sessions/<root_sid>/session.json`, written by the hooks): `{"root": sid, "members": {sid: {"sid",
"parent", "depth", "herdr", "transcript_path", "cwd", "model", "effort", "started_at", "ended_at"}}}`. `herdr` is the
Herdr agent id (`HERDR_AGENT_ID`) or null; `ended_at` is set by SessionEnd. Readers also accept the legacy key `herdr_id`.

## 2. Evidence ids

An id is **valid only if it is a key of `evidence.json`**. Every claim in the narrative points at ids; `put` and
`validate` reject ids that are not keys.

### 2.1 Grammar

| Id | Points at |
|---|---|
| `p:N` | User prompt number N (1-based, in order). |
| `q:<id>` | An AskUserQuestion call (`<id>` is the tool_use id). `q:<id>.k` is its k-th question (0-based) when a call asks several. |
| `plan:N` | ExitPlanMode plan number N (1-based). |
| `d:N` | `agent-report note` record number N (1-based, in order of `notes.jsonl`). |
| `ag:<id>` | A sub-agent (built-in or Herdr) in the agent tree. |
| `run:<run>` | A verify-loop (vloop) run. `run:<run>/aN` is its attempt N (1-based). |
| `f:<run>/aN/<id>` | A reviewer finding of attempt N of that run. |
| `qa:<run>/aN/<id>` | A QA check of attempt N of that run (`qa:` ids may also be `qa:<run>/aN/shot<k>` for screenshots). |
| `ac:N` | Acceptance criterion number N (1-based) from the vloop brief. |
| `file:<rk>/<path>` | A changed file (`<path>` repo-relative, forward slashes; for renames the new path). |
| `hunk:<rk>/<path>#Hk` | The k-th hunk (1-based) of that file's diff. |
| `line:<rk>/<path>#Rn` or `#Rn-Rm` | New-version lines n..m (inclusive, 1-based). |
| `line:<rk>/<path>#Ln` or `#Ln-Lm` | Old-version lines n..m. |
| `cost:<key>` | A cost fact: `cost:total`, `cost:agent/<id>`, `cost:model/<model>`, `cost:time`. |

`line:` ids are valid when the range lies inside one hunk of that file (new side for `R`, old side for `L`); `collect`
registers every hunk, and `validate` checks ranges against the hunk's line numbers rather than requiring one
`evidence.json` key per line range. All other ids must be literal keys.

### 2.2 `evidence.json` record

```json
{
  "p:1": {"kind": "prompt", "label": "short tooltip text", "excerpt": "first 400 chars", "ts": "2026-11-17T10:00:00+00:00", "target": "task.prompts.0"},
  "file:boom/src/a.ts": {"kind": "file", "label": "src/a.ts (modified, +12/-3)", "target": "changes.file:boom/src/a.ts"}
}
```

Required keys: `kind` (one of `prompt question plan note agent run attempt finding qa criterion file hunk line cost`),
`label` (tooltip text, non-empty). Optional: `excerpt`, `ts`, `target` (DOM anchor used by chip click), `source` (path of
the snapshot the fact came from).

## 3. `facts.json`

```
{
  "schema": 1,
  "generated": ISO-8601,
  "root_session": str,
  "title": str,                      # from ai-title or first prompt, <= 120 chars
  "task_type": "code"|"docs"|"plan"|"investigation"|"debug",
  "language": "en"|"uk"|...,         # report language (config / --lang)
  "period": {"start": ISO, "end": ISO},
  "prompts": [{"id": "p:1", "ts": ISO, "text": str, "source": "user"|"orchestrator"}],
  "questions": [{"id": "q:<id>", "ts": ISO, "rejected": bool, "questions": [{
      "id": "q:<id>.k", "header": str, "question": str,
      "options": [{"label": str, "description": str, "recommended": bool}],
      "multi": bool, "answer": [str]|null, "notes": str|null, "answered_by": "user"
  }]}],
  "plans": [{"id": "plan:1", "ts": ISO, "text": str, "path": str|null, "approved": bool|null}],
  "notes": [{"id": "d:1", "ts": ISO, "kind": "decision"|"user-decision"|"assumption"|"risk"|"followup"|"deviation",
             "text": str, "why": str|null, "alternatives": [str], "files": [str], "by": str, "sid": str}],
  "agents": [{"id": "ag:<id>", "parent": str|null, "role": str, "kind": "main"|"builtin"|"herdr"|"headless",
              "purpose": str|null, "model": str|null, "effort": str|null, "usd": number|null,
              "wall_s": number|null, "active_s": number|null, "start": ISO|null, "end": ISO|null,
              "running": bool, "verifier": bool, "prompt_excerpt": str, "result_excerpt": str,
              "done_status": str|null, "artifacts": [{"name": str, "path": str|null, "saved": bool}]}],
                                     # the main session is "ag:main"; verifier = a verify-loop agent
                                     # done_status / artifacts: from an interactive herdr agent's done.json
                                     # ("result" = its result_file, other names = its --path entries;
                                     # saved = copied into the report state, path = that copy or the live file)
  "repos": [{
      "rk": str, "path": str, "branch": str|null, "base": str|null, "git": bool,
      "diff_source": "git"|"vloop-attempt"|"transcript"|"none",
      "patch": "diff/<rk>.patch",     # relative to the report dir; always the full diff
      "truncated": bool, "lines_embedded": int,
      "verify": {"state": "passed"|"skipped"|"failed"|"escalated"|"pending"|"none",
                 "badge": "passed"|"skipped"|"not-verified",
                 "runs": [run ids], "skip_reason": str|null},
      "summary": {"files": int, "added": int, "removed": int},
      "files": [{
          "id": "file:<rk>/<path>", "path": str, "old_path": str|null,
          "status": "added"|"modified"|"deleted"|"renamed"|"binary",
          "added": int, "removed": int, "lang": str|null,
          "class": "source"|"test"|"docs"|"config"|"generated"|"lock"|"binary"|"vendored",
          "priority": int,           # importance 0..100, higher = more important
          "rank": int,               # reading order inside the repo, 1 = read first
          "flags": [str],            # new deleted renamed binary mode via_bash risky security ui ...
          "diff_source": "git"|"vloop-attempt"|"transcript"|"bash-unknown",
          "truncated": bool,         # true: hunk lines dropped by the line budget, see the repo patch
          "hunks": [{"id": "hunk:<rk>/<path>#H1", "old_start": int, "old_lines": int,
                     "new_start": int, "new_lines": int, "header": str,
                     "lines": [[tag, old_no, new_no, text]]}]
      }]
  }],
  "verification": {"runs": [{
      "id": "run:<run>", "repo": rk|null, "state": str, "brief_excerpt": str,
      "criteria": [{"id": "ac:N", "text": str, "run": "run:<run>"}],   # N is numbered across all runs
      "attempts": [{"id": "run:<run>/aN", "n": int, "triage": object|null, "begin_at": ISO|null,
                    "elapsed_s": number|null,
                    "findings": [{"id": "f:<run>/aN/<id>", "role": str, "severity": str, "text": str,
                                  "problem": str|null, "suggestion": str|null, "file": str|null,
                                  "line": int|null, "blocking": bool, "state": "resolved"|"open"}],
                    "qa": [{"id": "qa:<run>/aN/<id>", "name": str, "status": "pass"|"fail"|"skip", "detail": str,
                            "method": str|null, "screenshots": [{"id": "qa:<run>/aN/shot<k>", "path": str}]}],
                    "verdict": str}],
      "retro": {"source": "vloop-retro", "went_well": [str], "went_badly": [str], "text": str}|null}]},
  "cost": {"total_usd": number|null, "approximate": bool, "source": "agent-cost"|"transcript",
           "time": {"wall_s": n, "active_s": n, "waiting_s": n|null, "idle_s": n|null},
           "models": [{"model": str, "usd": n, "tokens": object}],
           "agents": [{"id": "ag:<id>", "usd": n, "purpose": str|null, "run_id": str|null}]},
  "timeline": [{"ts": ISO, "kind": "prompt"|"question"|"plan"|"note"|"agent"|"verify", "ref": evidence id, "text": str}],
  "final_answer": str,               # last assistant text before /report
  "warnings": [str]
}
```

Hunk `lines` are tuples `[tag, old_no, new_no, text]`: `tag` is `" "` (context), `"+"`, `"-"` or `"\\"` (a
"No newline at end of file" marker); `old_no` / `new_no` are the 1-based line numbers on each side, `null` on the
side where the line does not exist (`+` has no `old_no`, `-` has no `new_no`, `\\` has neither); `text` is the line
without the marker. A `line:…#Rn` range is checked against the `new_no` values of one hunk, `#Ln` against its `old_no`
values; when `lines` is empty (truncated file) the hunk header ranges are used.

Files are sorted by `priority` (desc) then path; `rank` is that position inside the repo. The repos share one line
budget (20k lines): files beyond it keep their hunk headers with `lines: []` and `truncated: true`; the full diff is in
`patch`. `class` `generated|lock|binary|vendored` files have no required comments (section 5, rule 6).

### 3.1 `batches.json`

`prepare` splits the explained files (every class except `generated|lock|vendored|binary`) in priority order into
batches of `writer.files_per_batch`:

```
{"files_per_batch": 15, "grouped": [file ids of generated/lock/vendored/binary files],
 "batches": [{"n": 1, "kind": "main", "files": [file ids]}, {"n": 2, "kind": "batch", "files": [...]}]}
```

Batch 1 goes to the main writer together with every other section (and `changes.groups`); each further batch is a
separate writer that only stores `put --section changes --batch N` with `{"files": [...]}`.

## 4. `narrative.json`

Top level:

```
{
  "schema": 1,
  "language": "en"|"uk"|...,        # MUST equal facts.language; all prose below is written in this language
  "summary": {...}, "context": {...}, "task": {...}, "flow": {...}, "decisions": [...],
  "changes": {...}, "verification": {...}, "investigation": {...}|null, "result": {...},
  "risks": [...], "retro": {...}
}
```

`language` controls the language of every free-text field. Code, file paths, identifiers, commands and quoted prompts
stay verbatim and are never translated.

### 4.1 Claim

A **claim** is `{"text": str, "refs": [evidence id]}`. `text` is non-empty. `refs` must be non-empty except where a
section says otherwise (headline, glossary items, `how_to_try`). Every id in `refs` must be valid (section 2).

### 4.2 Sections

**summary**
```
{"headline": str,                         # plain string, <= 140 chars, no refs
 "tldr": [claim],                         # 1..6
 "outcome": {"status": "done"|"partial"|"failed"|"investigated", "text": str, "refs": [id]}}
```

**context**
```
{"project": claim, "where": {"text": str, "refs": [id], "breadcrumb": [str]},
 "glossary": [{"term": str, "definition": str}]}      # <= 8 items, no refs needed
```

**task**
```
{"requirements": [claim],
 "criteria": [{"ref": "ac:N"|null, "text": str, "status": "met"|"not-met"|"manual"|"unknown",
               "refs": [id], "note": str|null}],
 "out_of_scope": [claim]}
```
A criterion with status `met` needs at least one ref whose type is `qa:`, `line:`, `f:` or `run:`. If the brief has no
acceptance criteria, `criteria` may be derived from the prompts and then `ref` is `null`.

**flow** (omitted/empty when fewer than 3 nodes are meaningful)
```
{"nodes": [{"id": str, "label": str, "state": "new"|"changed"|"unchanged", "ref": "file:…"|"hunk:…"|null, "note": str|null}],
 "edges": [{"from": node id, "to": node id, "label": str|null}]}      # <= 14 nodes
```
A node with `state` `new` or `changed` MUST have `ref` pointing at a `file:` or `hunk:` id. `unchanged` nodes may have
`ref: null`. Edges must connect existing node ids.

**decisions**: list of
```
{"who": "user"|"agent"|"sub-agent"|"assumption",
 "chosen": str,
 "alternatives": [{"option": str, "why_not": str}],
 "why": str,                            # if the reason was not recorded: "rationale not recorded" (in the report language)
 "refs": [id],                          # >= 1
 "files": [file ids]}
```
`who: "user"` requires at least one ref of type `p:`, `q:` or `plan:`. Never attribute a user's choice to the agent or
vice versa. Do not invent reasons: either quote/derive them with a ref or state that the rationale was not recorded.

**changes**
```
{"reading_order": [file ids],
 "files": [{
     "ref": "file:<rk>/<path>",
     "why": claim,                       # why this file changed; required for source|test|config files
     "role": str,                        # one line: the file's role in the change
     "comments": [{
         "anchor": "line:…"|"hunk:…",   # must lie inside a hunk of this file
         "kind": "what"|"why"|"note"|"risk",
         "text": str, "refs": [id]}],    # refs may be empty only if anchor is the sole evidence; recommended >= 1
     "trivial_hunks": [{"ref": "hunk:…", "reason": str}]
 }],
 "groups": [{"title": str, "class": "generated"|"lock"|"vendored"|"binary", "files": [file ids], "note": str}]}
```
- `reading_order` lists each non-grouped changed file once.
- `kind`: `what` = what the code does; `why` = why it was changed this way; `note` = context for the reader;
  `risk` = something to double-check.
- **`trivial_hunks`**: a hunk that is obvious without any context may be listed here instead of being commented.
  Allowed only for imports, renames, formatting/whitespace, trivial type annotations and similar. Each entry needs a
  `reason` naming the category (non-empty). When in doubt, comment instead. The render groups these under one note per
  file ("obvious changes: <reason>").
- Hunks of files in `groups` need neither comments nor trivial entries.

**verification**
```
{"summary": [claim], "gaps": [claim]}         # gaps: what was NOT verified (skipped, pending, no QA); refs >= 1 (use the repo's file: ids when no run exists)
```

**investigation** (task_type `investigation|debug`; otherwise `null`)
```
{"question": claim, "hypotheses": [{"text": str, "status": "confirmed"|"rejected"|"open", "refs": [id]}],
 "root_cause": claim|null, "evidence_steps": [claim]}
```

**result**
```
{"works_now": [claim], "how_to_try": [{"text": str, "command": str|null, "refs": [id]}],   # refs optional here
 "not_done": [claim], "followups": [claim]}
```

**risks**: `[{"text": str, "severity": "low"|"medium"|"high", "check": str|null, "refs": [id]}]` (refs >= 1).

**retro**
```
{"went_well": [claim], "went_badly": [claim],      # <= 5 each
 "source": "vloop-retro"|"generated"}
```
Prefer the vloop retro (`facts.verification.runs[].retro`); otherwise build from failed attempts, findings, skips,
escalations and anomalous cost, each with refs.

## 5. Validation rules (`validate`, and `put` per section)

`put --report R --section S [--batch N]` reads the section JSON from **stdin**, validates it alone (no completeness
checks) and stores it as `narrative.parts/S.json` (or `changes.N.json`). `validate --report R [--scope all|main|N]`
merges the parts into `narrative.json` and runs every rule. Merge rules for `changes` parts (unbatched part first, then
by batch number): `files` entries with the same `ref` are merged (comments and trivial_hunks concatenated, first
non-null `why` kept), `groups` are concatenated, `reading_order` is the union in first-seen order (or the order of
`files` when no part gives one). `--scope main` (or `N`) ignores rule-5 "missing file" and rule-6 coverage errors for
files that `batches.json` assigns to other batches; the default `--scope all` (used before render) checks everything
and is the only scope that writes `validation.json`.

Exit code `3` on any hard error. Each error is `{"section", "path", "code", "message"}`.

**Hard errors**
1. Schema violation: missing/mistyped fields, unknown enum values, size limits (`glossary` ≤ 8, `flow.nodes` ≤ 14,
   `retro.*` ≤ 5), `language` differs from `facts.language`.
2. A claim with empty `refs` (exceptions: `summary.headline`, `context.glossary`, `result.how_to_try`).
3. A ref (or anchor, `ref`, `files`, `reading_order` entry) that is not a valid evidence id.
4. A comment `anchor` that is not inside a hunk of the commented file (`line:` range crossing a hunk boundary is an error).
5. A `source`, `test` or `config` file in `changes.files` without `why`; a changed file of those classes missing from
   `changes.files`.
6. **Every hunk of every non-generated file (class not in `generated|lock|vendored|binary`) must be covered**: it either
   contains the anchor of at least one comment (a `hunk:` anchor equal to it, or a `line:` anchor inside it) or appears in
   `trivial_hunks` with a non-empty `reason`. Uncovered hunk = hard error.
7. A criterion `met` without a ref of type `qa:`, `line:`, `f:` or `run:`.
8. A decision with `who: "user"` without a ref of type `p:`, `q:` or `plan:`; a decision without any ref.
9. A `flow` node with state `new|changed` whose `ref` is missing or not a `file:`/`hunk:` id; an edge naming a missing node.

**Soft errors** (the offending item is dropped at render time and counted in the footer): a claim of an optional list
section failing rule 2/3 inside `glossary`, `flow` edges, `retro`, `risks`, `followups`; excess items over the size
limits; duplicate comments on the same anchor.

After `writer.max_rounds` rounds `render` shows the valid parts with the banner "Explanation incomplete".

## 6. Exit codes

`0` ok · `2` usage error · `3` validation failed (details on stdout as JSON `{"errors": [...]}`) · `10` not ready for a
report (blockers listed on stdout) · `11` missing dependency.
