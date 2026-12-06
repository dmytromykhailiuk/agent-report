# Changelog

## Unreleased

## 0.1.5 — 2026-12-06

- A repo that is a linked git worktree (for example from agent-worktree) is labelled `<main basename> (worktree <dir>)`
  in readiness, facts and blockers. The label is applied after the verify-loop slug, using `main_root` from `vloop
  status` when present, otherwise the first `git worktree list --porcelain` entry.

## 0.1.4 — 2026-11-30

- New agent `agent-report:report-orchestrator`: inside Herdr it runs prepare, every report-writer, validate and render in
  its own tab instead of the main session.
- Inside Herdr `/report` in the main session now runs only `collect` and starts that one agent
  (`herdr-agent run --delegate --interactive`), keeping writer output out of the main context.
- Result contract: the agent writes `$HERDR_ARTIFACTS_DIR/report-result.md` with two lines (`report: <path of report.html>`
  or `report: none`, and `status: complete|incomplete — …|failed — …`) and finishes with `done --status done`; main
  relays only the path and the status.
- Outside Herdr nothing changes: the session dispatches the writers itself.

## 0.1.3 — 2026-11-30

- Edits under tool state dirs (agent-report, agent-verify-loop, herdr-agents) no longer show up as fake non-git repos:
  `status --json` and `facts.json` list them in a new top-level `tool_state` list, with one warning per item.
- `--session <id>` now wins over `HERDR_ROOT_SESSION_ID`: the id's root is resolved through the recorded session members
  and falls back to the id itself. Without `--session` a child tab still resolves to its root from the environment.
- Git-ignored paths are split off with `git check-ignore`: their changes come from transcript hunks
  (`diff_source: "transcript"`) or appear as `status: "ignored"` entries, so `collect` no longer warns
  "git diff unavailable" for them.

## 0.1.2 — 2026-11-29

- Reads the durable done records of herdr-agents 0.2.1+ (`<state_dir>/done/<root_session_id>/<agent_id>.json`,
  `state_dir` = `$HERDR_AGENTS_STATE_DIR` or `${XDG_STATE_HOME:-~/.local/state}/herdr-agents`). The snapshot used to miss
  `done.json` because `herdr-agent done` runs after the last snapshot and closing the agent removes its directory; now the
  sweep copies the index record (and its `result_file`/`paths` through the same safe copier) for every agent of the
  report's root session, so the report shows the real result and `done_status`. Records only in the agent directory
  (older herdr-agents) still work.
- The agent tree also builds an agent from a done record alone (no snapshotted `meta.json`) and fills its session,
  role, model, parent and end time from the record.

## 0.1.1 — 2026-11-28

- Interactive herdr-agents (0.2.0+) agents that finish with `herdr-agent done`: the snapshot now keeps `done.json` and
  copies its `result_file` and `paths` (regular files only, `snapshot.max_file_mb` cap) into
  `snap/herdr/<id>/artifacts/`, so they survive `herdr-agent gc --artifacts`.
- The agent tree takes such an agent's result from its result file instead of the `done` confirmation in `result.md`,
  and `facts.json` agents gain `done_status` and `artifacts`; the report-writer reads them.

## 0.1.0 — 2026-11-17

- `/report`: turns a finished Claude Code session into one self-contained `report.html` (plus `report.md`).
- Hooks (SessionStart, PostToolUse, Stop, SessionEnd) that register sessions and snapshot files, plans, questions and verify-loop runs.
- `agent-report note` to record decisions, assumptions, risks, follow-ups and deviations while working.
- Readiness check that refuses a report while verification is pending, failed, escalated or running.
- `collect` → `report-writer` agent → `put` / `validate` → `render` pipeline with evidence-id validation of every claim.
- Integration with agent-cost, agent-verify-loop and herdr-agents; `en` and `uk` report languages.
- `setup`, `doctor`, `list`, `open`, `gc` commands.
