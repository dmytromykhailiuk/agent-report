# Changelog

## Unreleased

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
