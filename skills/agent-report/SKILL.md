---
name: agent-report
description: Implementation report for a finished Claude Code session as one offline HTML page (task, user and agent decisions with reasons, every changed file explained like a PR review, verification, result, risks, time and cost). The narrative is written by separate report-writer agents, dispatched by a report-orchestrator agent inside Herdr; this skill only dispatches. Also records decisions during work (`agent-report note`). Use only when the user asks for it - "/report", "implementation report", "report on the session", "звіт по сесії", "звіт про імплементацію", "згенеруй звіт" - never on your own initiative.
argument-hint: "[--lang en|uk] [--no-open] | list | open | status | notes | doctor | setup"
allowed-tools: Bash(${CLAUDE_SKILL_DIR}/bin/agent-report *)
---

# agent-report (dispatcher)

`$AR` is `${CLAUDE_SKILL_DIR}/bin/agent-report` written as an absolute path (needs `python3` ≥ 3.10). Always type it
the same way so the permission rule matches. In this session you **never** read `facts.json`, `evidence.json`,
`narrative.json` or the patches, and you never print report data: you run the steps and relay status lines. Inside
Herdr the only file you read is the report orchestrator's result file.

A report is generated only when the user asks. Never suggest or start one yourself.

## /report

### 1. Collect

Run `$AR collect --json` (add `--lang <code>` when the user asked for a language).
- Exit `0`: the JSON holds `report_id`; continue.
- Exit `10`: the work is not finished. Relay the printed blockers **verbatim** and stop. There is no option to force
  a report; tell the user to resolve the listed items (e.g. run `/verify-loop`, wait for a sub-agent) and run `/report`
  again.
- Exit `11`: a dependency is missing. Relay the message and stop.
- Any other code: show the error and stop.

### 2. Inside Herdr: start the report orchestrator

When `HERDR_ENV=1` and the herdr-agent CLI is found (`$HERDR_AGENT`, else `herdr-agent` on `PATH`), you do not
launch the writers and you do not run `prepare`, `validate` or `render`. One interactive agent,
`agent-report:report-orchestrator`, does all of that in its own tab (and asks the user about writer dialogs there).

Make one background Bash call (`run_in_background: true`) with exactly one command:

```
"$HERDR_AGENT" run report-orchestrator --agent agent-report:report-orchestrator --delegate --interactive --task agent-report --model sonnet --effort low --prompt "Report id: <report_id>. CLI: <absolute path of $AR>. Render options: <e.g. --lang uk --no-open, or none>. Follow your agent instructions."
```

When `HERDR_AGENT` is unset, write the resolved absolute path of `herdr-agent` instead; no `;`, `&&` or variable
prefix. Render options are the `--lang` / `--no-open` flags the user asked for, or `none`. If
`agent-report:report-orchestrator` is not among your available agents, drop `--agent agent-report:report-orchestrator`
and start the prompt with
`Read ${CLAUDE_SKILL_DIR}/agents/report-orchestrator.md and follow it as your instructions. ` (the skill dir written as
an absolute path), and tell the user once that `$AR doctor` shows what is missing.

Wait for the notification; don't poll. Exit codes:
- `0`: the JSON output holds `result_file`. Read only that file. It has two lines, `report: <path>|none` and
  `status: ...`. Relay:
  - the absolute path of `report.html` (from `report:`) on its own line, never shortened;
  - one status line in the user's language (from `status:`): complete, or explanation incomplete with the named
    writers.
  - On `report: none`, say the report was not created and give the reason from `status:`.
- `2` (refused): show the message and stop.
- `5` (dead) or `7` (api error): tell the user and offer to restart it with the same command and the same report id
  (no new `collect`).
- `4` (timeout) is not expected: there is no timeout.

### 3. Elsewhere: dispatch the writers in this session

#### 3.1 Prepare

Run `$AR prepare --report <report_id> --json`. It prints the writer tasks:
`[{"task_file", "model", "effort", "agent", "kind": "main"|"batch"}]`. There is one `main` task and one `batch` task
per further group of changed files.

#### 3.2 Dispatch the writers

Start every task at once, in parallel. The agent sees nothing of this conversation; the task file is self-contained.

Use the Agent tool, one call per task, all in one message, with `subagent_type` `agent-report:report-writer`
(or `report-writer` when listed so), the task's `model`, `run_in_background: true` and
`prompt: "Follow the task in <task_file>."`. If the agent is not listed, use a general-purpose agent whose prompt
starts with `Read ${CLAUDE_SKILL_DIR}/agents/report-writer.md and follow it as your instructions.`, and tell the user
once that `$AR doctor` shows what is missing.

Wait until every writer has finished (you are notified; don't poll). Each one ends with
`done <report_id> sections=<n> errors=<n>`.

#### 3.3 Validate and render

1. `$AR validate --report <report_id>`. Exit `3` (errors left) is not fatal: continue.
2. `$AR render --report <report_id>` (pass `--lang` / `--no-open` when the user asked). It writes `report.html` and
   `report.md`, opens the HTML in the browser and prints the absolute path of `report.html` as its last line.

Relay only:
- the absolute path of `report.html` on its own line, never shortened;
- one status line: complete or "explanation incomplete" (name failed or timed-out writers, if any).

Never paste report content, facts or validation errors into the conversation.

## Other subcommands

| Request | Run | Show |
|---|---|---|
| `/report list` | `$AR list` | the list |
| `/report open [id]` | `$AR open [--report <id>]` | the path it prints, on its own line |
| `/report status` | `$AR status` | the readiness verdict and blockers, verbatim |
| `/report notes` | `$AR notes` | the recorded decisions |
| `/report doctor` | `$AR doctor` | the output |
| `/report setup` | `$AR setup`, show it, and only after the user agrees `$AR setup --apply` | the output |
| `/report gc` | `$AR gc --dry-run`, show it, and only after the user agrees `$AR gc` | the output |

## Recording decisions during work

The session-start hook asks every agent to record key decisions while working, so the report can attribute them:

```
$AR note decision "Use a temporary git index for the diff" --why "vloop resets its baseline after a pass" --alt "git stash: touches the work tree" --files lib/diffs.py
$AR note user-decision "Default report language is English" --by user
```

Kinds: `decision`, `user-decision`, `assumption`, `risk`, `followup`, `deviation` (a change against the approved plan).
`--alt` repeats, one per rejected alternative ("option: why not"). Record a decision when it is made, in one line;
don't record routine steps. Sub-agents record their own and end their final report with a `## Decisions` section.
