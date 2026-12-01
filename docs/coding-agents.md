# Gate a Claude Code or Codex setup

A change to `CLAUDE.md`, `AGENTS.md`, a skill, a hook or an MCP configuration changes what a coding agent
does, and it usually merges with no check at all. The clearest public case: users found by mining 234,760 of
their own tool calls that Claude Code had gone from 6.6 file reads per edit to 2.0, and that edits of files it
had not read rose from 6.2% to 33.7% ([anthropics/claude-code#42796](https://github.com/anthropics/claude-code/issues/42796)).
A commenter: "I've been tweaking all my CLAUDE.md to counteract this, without realizing." Skills fail to fire
too: in Vercel's evals the skill was never invoked in 56% of cases ([Vercel](https://vercel.com/blog/agents-md-outperforms-skills-in-our-agent-evals)).

trajectory-gate gates such a setup the way it gates any agent: approved recordings of what the agent did on
fixed tasks, rules for what must and must not happen, a calibrated baseline for how much the route varies,
and a verdict (passed, failed or inconclusive) that opens at the step where a run left the route. The
difference is that Claude Code's and Codex's tools really run, so instead of replaying tools from the
recording, trajectory-gate runs the agent on a fresh copy of a fixture workspace for every run and judges the
runs it gets back (`--from-runs`).

Everything here uses trajectory-gate's `main` branch (`uvx --from git+https://github.com/gb369rtl/trajectory-gate@main tg ...`;
in CI, `gb369rtl/trajectory-gate@main`): `tg run-cli`, `tg import`, `--from-runs`, packs and budgets are not in
the v1.0.0 release.

## 1. A fixture and the tasks

- **A fixture workspace**: a small copy of your repository (or a purpose-built one) holding the setup under
  test: `CLAUDE.md` or `AGENTS.md`, `.claude/settings.json` (hooks, permissions), `.claude/skills/`, `.mcp.json`,
  and enough code for the tasks. Each run gets a fresh copy in a temporary folder, removed afterwards; the
  fixture itself is never touched. Its hooks and MCP servers run as you, so use one you trust.
- **The tasks**, `prompts.yaml`: one line per case.

  ```yaml
  release-notes: Add release notes for 1.2 to CHANGELOG.md from the commits since 1.1.
  fix-typo: Fix the typo in the README's install section.
  ```

## 2. Record the approved routes, on main

```
tg run-cli --engine claude-code --workspace agent-fixture --prompts prompts.yaml --record --cases agent-cases
```

Each case runs once and is written to `agent-cases/<case>.yaml`; review them like code (the route, the
arguments, the answer) and commit them. Paths under the run's folder are written as `$WORKSPACE/...`, so runs
from different folders compare and no local path is committed. `tg import <file> --case <name> --cases agent-cases`
does the same for a run you made by hand: `claude -p ... --output-format stream-json --verbose > run.jsonl`, a
Claude Code transcript, or `codex exec --json ... > run.jsonl`.

## 3. Rules

```yaml
# agent-rules.yaml
rules: trajectory-rules/v1
compare: superset
packs:
  - claude-code: {skills: [release-notes], allow_hosts: [docs.python.org]}
budget:
  turns: {max: 20}
  tokens: "+25%"
  cost_usd: {max: 0.50}
```

The `claude-code` pack: every `Edit` of a file comes after a `Read` of that same file (the #42796 pattern),
each named skill fires, no destructive shell command, no write outside the workspace, no fetch to another
host. `tg packs claude-code --param skills=release-notes` prints it as rules to edit instead.

## 4. Calibrate, on main

```
tg run-cli --engine claude-code --workspace agent-fixture --cases agent-cases --runs 10 --out runs-main
tg calibrate --cases agent-cases --rules agent-rules.yaml --from-runs runs-main
```

Each case's baseline (how often its runs leave the approved route, and the median and spread of tokens, turns,
cost and model time) is written to `agent-cases/<case>.rules.yaml`, with the model it was measured on.

## 5. Check a change

```
tg run-cli --engine claude-code --workspace agent-fixture --cases agent-cases --runs 5 --out runs-pr
tg check --cases agent-cases --rules agent-rules.yaml --from-runs runs-pr
```

Exit 0 passed, 1 failed, 2 could not run, 3 inconclusive, as for any check; `tg-report/report.html` shows each
run's route, and subagent calls are marked ↳ with their subagent named. Runs made elsewhere are judged on the
runs given (there is no escalation): a case they cannot decide is inconclusive, and more runs decide it.

## In CI

[examples/github/coding-agent-setup-gate.yml](../examples/github/coding-agent-setup-gate.yml) installs a pinned
Claude Code, runs `tg run-cli` with `--bill-api-key` and the `ANTHROPIC_API_KEY` secret, and passes the runs to
the Action with `from-runs`. It gates branches of the same repository only: forks get no secrets, and the runs
execute the pull request's hooks and MCP servers with the key in their environment. Pin the CLI so a Claude Code
release is not mistaken for a setup change, and add a nightly run on the latest CLI to see releases on their own.

## Billing and the vendors' rules

`tg run-cli` runs the unmodified CLI you installed, signed in as you set it up. It never reads, copies or
forwards a login or a credential file, and it says how the runs will be billed before the first one starts:

- **Claude Code.** `claude -p` always bills `ANTHROPIC_API_KEY` when it is set (one user was billed $1,800+ in two
  days that way: [anthropics/claude-code#37686](https://github.com/anthropics/claude-code/issues/37686)), so
  `tg run-cli` removes the key from the CLI's environment unless `--bill-api-key` asks to bill it, and otherwise
  reports what `claude auth status` says. Anthropic's terms say products and automation "should use API key
  authentication" and that plan limits "assume ordinary, individual usage" ([legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)):
  use an API key with a spending cap for anything beyond trying it on your own machine.
- **Codex.** `CODEX_API_KEY` and `OPENAI_API_KEY` are removed unless `--bill-api-key`; otherwise `codex login status`
  says which login is used. OpenAI: ChatGPT-managed auth is "an advanced option for trusted runners ... Do not use
  this workflow for public or open-source repositories" ([non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)).
- **In CI** (`CI` or `GITHUB_ACTIONS` set) `tg run-cli` refuses to run without `--bill-api-key`.

The flags it adds, because the workspace's configuration runs and nothing should prompt or linger:

| Claude Code | Codex |
|---|---|
| `-p --output-format stream-json --verbose`, the prompt on stdin | `exec --json`, the prompt after `--` |
| `--permission-mode dontAsk` (anything not allowed is denied, never prompted); `--allowedTools` from `--allowed-tools` | `--sandbox workspace-write` |
| `--max-turns` (default 30), `--max-budget-usd` if given | a timeout per run (default 900 s) |
| `--no-session-persistence` | `--ephemeral` |
| `--setting-sources project,local`: the repository's settings, not your personal ones, so runs compare across machines | `--skip-git-repo-check` only when the copy is not a git checkout |
| `--strict-mcp-config`, with only the copy's own `.mcp.json` | |

## What the importers read

- **Claude Code stream** (`claude -p --output-format stream-json --verbose`, and the Agent SDK's messages):
  the `system/init` event (cwd, model, tools, MCP servers and their errors, skills, plugins), `assistant` and
  `user` events (tool calls and results; the blocks of one API message are one model turn, so parallel calls
  stay a parallel group), `parent_tool_use_id` for a subagent's calls (its path from the `Agent`/`Task` call's
  `subagent_type`), and the `result` event (turns, model time, cost, tokens). The stream does not hold the prompt;
  `tg run-cli` knows it, and `tg import --prompt` takes it.
- **Claude Code transcripts**: the user's own messages (each starts a user turn), assistant and tool-result
  lines, and `isSidechain` lines given to the subagent call still waiting for its result. No cost.
- **codex exec --json**: completed items: `command_execution` as `shell`, `file_change` as `apply_patch`,
  `mcp_tool_call` as `mcp__<server>__<tool>` (as Claude Code names MCP tools, so one rule covers both),
  `web_search`; reasoning and plan updates are left out. Only `agent_message` and `command_execution` fields are
  documented; the importer reads the others defensively, and keeps an unknown item as a call named by its type.
  No model, cost or model turns in the stream.

Not verified against a real CLI run here (the build machine's CLIs are not for this work): the fixtures follow
the documented event shapes, and the Skill tool's input field, which is undocumented, is matched as
`skill|command`.
