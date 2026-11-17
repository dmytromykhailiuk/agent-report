# Changelog

## Unreleased

## 0.1.0 — 2026-11-17

- `/report`: turns a finished Claude Code session into one self-contained `report.html` (plus `report.md`).
- Hooks (SessionStart, PostToolUse, Stop, SessionEnd) that register sessions and snapshot files, plans, questions and verify-loop runs.
- `agent-report note` to record decisions, assumptions, risks, follow-ups and deviations while working.
- Readiness check that refuses a report while verification is pending, failed, escalated or running.
- `collect` → `report-writer` agent → `put` / `validate` → `render` pipeline with evidence-id validation of every claim.
- Integration with agent-cost, agent-verify-loop and herdr-agents; `en` and `uk` report languages.
- `setup`, `doctor`, `list`, `open`, `gc` commands.
