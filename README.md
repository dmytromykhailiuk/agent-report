# agent-report

Implementation report for Claude Code sessions. `/report` turns a finished session into one self-contained HTML page
that explains the work to an engineer who does not know the project: the task, the decisions and why, every changed
file as a PR review with per-hunk comments, verification, risks, time and cost. A Markdown copy is written next to it.

Requirements: `python3` ≥ 3.10 on `PATH`. No dependencies.

> **Full documentation:** open [Docs](https://dmytromykhailiuk.github.io/agent-report/) in a browser — what it is for, how it
> works and every command, with examples.

## Install

```
/plugin marketplace add dmytromykhailiuk/agent-report
/plugin install agent-report@agent-report
agent-report setup --apply --lang uk
```

`setup` adds the permission rule for the CLI and writes the default config; `--lang` sets the report language (`en` or
`uk`). `setup` without `--apply` only prints the planned changes, `--uninstall` removes the rule, `agent-report doctor`
diagnoses the installation.

Local checkout (development): `/plugin marketplace add /path/to/agent-report`.

## Usage

- `/report` in a finished session builds the report and opens it. Options: `--lang <code>`, `--type <code|docs|plan|investigation|debug>`.
- Readiness: `/report` refuses (exit 10) and lists the blockers while a repo has unverified changes, a failed or
  escalated verify-loop, or a run still in flight. Run `/verify-loop`, or skip it explicitly, then retry. `agent-report
  status` shows the same verdict without collecting anything.
- Notes: while working, record what the transcript cannot show: `agent-report note decision "Use an f-string" --why
  "simplest" --alt "str.format" --files src/app.py`. Kinds: `decision`, `user-decision`, `assumption`, `risk`,
  `followup`, `deviation`. `agent-report notes` lists them. They appear in the report as `d:N` evidence.
- Worktrees: a repo that is a linked git worktree (e.g. created by agent-worktree) is labelled `<main basename> (worktree <dir>)`.
- Other commands: `agent-report list`, `agent-report open [report]`, `agent-report gc [--dry-run]`.

## How it works

1. **Hooks** register every session (and sub-agents under their root session), log AskUserQuestion and ExitPlanMode
   events, and snapshot touched files and verify-loop runs on Stop / SessionEnd. They never block and always exit 0.
2. **collect** reads the transcript, the snapshots, git diffs (or transcript edits outside git), verify-loop state and
   cost, and writes `facts.json` and `evidence.json`; every observable fact gets an evidence id.
3. Inside Herdr, `/report` in the main session runs only `collect` and starts one `report-orchestrator` agent in its own
   tab; it does steps 4–7 and returns the path of `report.html` and a status line through `report-result.md`. Outside
   Herdr the session runs steps 4–7 itself and launches the writers directly.
4. **prepare** writes task files for the `report-writer` agent; large changes are split into batches of files.
5. **report-writer** stores each narrative section with `put`.
6. **validate** rejects refs that are not evidence ids, uncovered hunks, unsupported "met" criteria and user decisions
   without a user source.
7. **render** embeds everything in `report.html` and writes `report.md`. After the configured number of failed rounds the
   valid parts are rendered with an "Explanation incomplete" banner.

## Data and retention

State lives in `${XDG_STATE_HOME:-~/.local/state}/agent-report` (override: `$AGENT_REPORT_STATE_DIR`):
`sessions/<root>/` (registry, events, notes, snapshots) and `reports/<root>/<timestamp>/` (`report.html`, `report.md`,
`facts.json`, `evidence.json`, `diff/`). Reports and sessions are deleted after 20 days; orphan sessions (never reported)
after 10. Writer intermediates (`writer-task*.md`, `narrative.parts/`, `batches.json`, `validation.json`) are deleted
after a successful render. Cleanup runs at most once a day from the SessionStart hook, or manually with `agent-report gc`.

## Configuration

`~/.config/agent-report/config.json` (override: `$AGENT_REPORT_CONFIG`):

| Key | Default | Meaning |
|---|---|---|
| `language` | `en` | report language (`en`, `uk`) |
| `writer.model` | `opus` | model of the report-writer agents |
| `writer.effort` | `medium` | writer effort |
| `writer.timeout_s` | `1500` | writer timeout |
| `writer.max_rounds` | `3` | fix rounds before an incomplete report is rendered |
| `writer.files_per_batch` | `15` | files explained per writer |
| `inject_instruction` | `true` | add the note instruction to session context at start |
| `retention_days` | `20` | report and session retention |
| `orphan_session_days` | `10` | retention of sessions without a report |
| `snapshot.max_file_mb` | `5` | largest file snapshotted |

## Integrations

All optional; the report degrades gracefully and says what is missing.

- **agent-verify-loop** (`$VLOOP_CLI`): verification state, criteria, attempts, findings, QA results and retro.
- **agent-cost** (`$AGENT_COST_CLI`): cost and time per agent and model; otherwise approximated from the transcript.
- **herdr-agents**: sub-agent tree, roles and results of Herdr agents; for interactive agents (0.2.0+) the `done` status
  and the files named in `done.json` (or, from 0.2.1, the durable done record in herdr-agents' state dir, which outlives the
  agent's directory), copied into the snapshot.

## Privacy

Reports contain your prompts, plans, answers and code diffs. Everything stays on your machine; nothing is uploaded.
Do not share `report.html` or the state directory unless you are happy to share that content.

## Development

```
python3 -m unittest discover -s tests
python3 scripts/sync_agents.py --check
```

## License

MIT
