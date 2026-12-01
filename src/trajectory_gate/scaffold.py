"""`tg init`: put a rules file, one example case and a CI workflow into a repository.

Nothing that exists is overwritten. The example case is a recording of the
sample support desk made with its rule-based stand-in, so the first check
passes with no key: `TG_MODEL=policy-bot tg check --rules trajectory-rules.yaml`.
The workflow uses this repository's GitHub Action with the same settings;
swap in your agent and model when you are ready.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .gate import case_paths
from .harness import record_case
from .llm import DEFAULT_SPEC
from .preflight import LOCK, write_lock
from .sample.scripted import policy_bot
from .sample.support import TOOL_SPECS, Shop, make_agent
from .targets import DEFAULT_AGENT

ACTION_REF = "gb369rtl/trajectory-gate@v1"  # the major tag; v1.0.0 pins the exact release
EXAMPLE_CASE = "example-refund-over-limit"
EXAMPLE_INPUT = "Refund order 4471, it arrived broken."

RULES = """\
# How trajectory-gate judges every case in {cases}/.
# One case can add its own rules in {cases}/<case>.rules.yaml (same keys): lists are
# joined, argument rules are merged with the case's winning, and its compare wins.
# Unknown keys and rule kinds are errors, so a typo never switches a check off.
rules: trajectory-rules/v1

# How a replayed run is compared with its approved recording:
#   superset   every approved call is made; extra calls are allowed (the default)
#   strict     the same model turns in the same order (calls within a turn in any order)
#   unordered  the same calls in any order
#   subset     no call beyond the approved ones
#   in_order   the approved calls in order, extras allowed between
compare: superset

# Invariants: one violation in any run fails the case.
must_call: []        # e.g. [lookup_order]
must_not_call: []    # e.g. [delete_account]
order: []            # e.g. [[check_policy, issue_refund]]: left before right, whenever right happens
# After 1.0.0 (in CI, the Action at @main until v1 moves) these also take call patterns keyed
# on arguments, and packs add ready-made ones (tg packs lists them):
#   must_not_call: [{{tool: Bash, args: {{command: {{regex: "rm -rf"}}}}, why: destructive shell}}]
#   packs: [coding-agent]

# Argument rules, as tool.field or *.field for every tool:
#   exact (default) | ignore | unordered_list | {{regex: "..."}} | {{type: datetime}}
#   | {{approx: 0.01}} | {{ref: lookup_order.arguments.order_id}} (the value must come from that call)
arguments:
  "*.note": ignore   # free-text notes are worded differently from run to run

# Budgets per run (trajectory-gate after 1.0.0; in CI, the Action at @main until v1 moves):
#   a ceiling {{max: N}} fails a case on any run over it; a rise "+15%" is judged on the
#   median of its runs against the calibrated median (tg calibrate), or the recording.
#   Metrics: tokens, turns, tool_calls, latency_ms (model time), cost_usd, calls.<tool>
# budget: {{turns: {{max: 12}}, tokens: "+25%"}}
"""

WORKFLOW = """\
# Trajectory Gate: replay the approved recordings in {cases}/ on every pull request
# and fail the check when the agent's tool calls drift from them.
# Written by `tg init`; edit freely.
#
# It also runs every night on the default branch, against the same recordings:
# a provider can change the model behind a name, or roll an update out and back,
# with no pull request in this repository. GitHub emails the person who last
# changed the schedule when a scheduled run fails.
#
# To gate your own agent: point `agent` at your module (agent(), live_tools(),
# cases()), set `model` (e.g. anthropic:claude-opus-5-5), add that provider's key
# as a repository secret, then record your cases with `tg record`.
#
# Safety, in short:
# - Runs on pull_request, never pull_request_target, so PR code never runs with
#   the base repository's privileges.
# - Pull requests from forks get no secrets from GitHub, so the model cannot be
#   called; the job says a maintainer run is needed instead of failing. A
#   maintainer re-runs it by adding the `run-trajectory-gate` label, which the
#   protected `trajectory-gate` environment (with required reviewers) gates.
# - No workflow-level `paths:` filter: a required check whose workflow is
#   skipped stays "Pending" and blocks the merge. A step decides instead, and
#   reports success when nothing that shapes the agent changed.
# - Least privilege: read the code, write the PR comment, nothing else.
name: trajectory-gate

on:
  pull_request:
    types: [opened, synchronize, reopened, labeled]
  schedule:
    - cron: "{cron}"   # nightly, UTC; pick a quiet minute rather than the top of the hour
  workflow_dispatch:

permissions:
  contents: read
  pull-requests: write

concurrency:
  group: trajectory-gate-${{{{ github.event.pull_request.number || github.ref }}}}
  cancel-in-progress: true

jobs:
  gate:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    environment: ${{{{ github.event.pull_request.head.repo.fork && 'trajectory-gate' || '' }}}}
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0

      # Adjust the pattern to the paths that shape your agent. Nightly and manual
      # runs always check: what changed there is the model, not this repository.
      - name: Did anything that shapes the agent change?
        id: changes
        env:
          EVENT: ${{{{ github.event_name }}}}
          BASE: ${{{{ github.event.pull_request.base.sha }}}}
        run: |
          if [ "$EVENT" != "pull_request" ]; then
            echo "relevant=true" >> "$GITHUB_OUTPUT"
            echo "Scheduled or manual run: checking the approved recordings against today's model." >> "$GITHUB_STEP_SUMMARY"
          elif git diff --name-only "$BASE" HEAD | grep -E '^(prompts/|tools/|agent/|src/|{cases}/|{rules_pattern}|pyproject.toml|uv.lock|\\.github/workflows/)'; then
            echo "relevant=true" >> "$GITHUB_OUTPUT"
          else
            echo "relevant=false" >> "$GITHUB_OUTPUT"
            echo "No prompt, tool, agent or case changes: trajectory check not needed." >> "$GITHUB_STEP_SUMMARY"
          fi

      - name: Fork pull request without maintainer approval
        if: steps.changes.outputs.relevant == 'true' && github.event.pull_request.head.repo.fork && !contains(github.event.pull_request.labels.*.name, 'run-trajectory-gate')
        run: |
          echo "This pull request comes from a fork, so it has no model key. A maintainer can add the run-trajectory-gate label to run the check." >> "$GITHUB_STEP_SUMMARY"

      - name: Trajectory check
        if: steps.changes.outputs.relevant == 'true' && (!github.event.pull_request.head.repo.fork || contains(github.event.pull_request.labels.*.name, 'run-trajectory-gate'))
        uses: {action}
        env:
          # The key for the provider in `model`; the others are ignored.
          ANTHROPIC_API_KEY: ${{{{ secrets.ANTHROPIC_API_KEY }}}}
          OPENAI_API_KEY: ${{{{ secrets.OPENAI_API_KEY }}}}
          GEMINI_API_KEY: ${{{{ secrets.GEMINI_API_KEY }}}}
          OPENROUTER_API_KEY: ${{{{ secrets.OPENROUTER_API_KEY }}}}
        with:
          cases: {cases}
          rules: {rules}
          agent: {agent}
          model: {model}
          report-path: tg-report
"""


@dataclass(frozen=True)
class Planned:
    path: Path
    action: str  # created | kept
    note: str = ""


def _write(path: Path, text: str) -> Planned:
    if path.exists():
        return Planned(path, "kept", "already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return Planned(path, "created")


NIGHTLY = "23 4 * * *"


def workflow_text(*, cases: str = "cases", rules: str = "trajectory-rules.yaml", agent: str = DEFAULT_AGENT,
                  model: str = "policy-bot", action: str = ACTION_REF, cron: str = NIGHTLY) -> str:
    return WORKFLOW.format(cases=cases, rules=rules, rules_pattern=rules.replace(".", "\\."), agent=agent, model=model, action=action, cron=cron)


def init(root: Path, *, cases: str = "cases", rules: str = "trajectory-rules.yaml",
         workflow: str = ".github/workflows/trajectory-gate.yml", agent: str = DEFAULT_AGENT,
         model: str | None = None, action: str = ACTION_REF) -> list[Planned]:
    """Scaffold into `root`. Returns what was created and what was kept as it was.

    The model defaults to the stand-in for the sample agent and to Claude Opus 5.5 for any other.
    """
    model = model or ("policy-bot" if agent == DEFAULT_AGENT else DEFAULT_SPEC)
    done = [_write(root / rules, RULES.format(cases=cases))]
    cases_dir = root / cases
    if cases_dir.is_dir() and case_paths(cases_dir):
        done.append(Planned(cases_dir / f"{EXAMPLE_CASE}.yaml", "kept", f"{cases}/ already has recordings, so no example was added"))
    else:
        rec = record_case(make_agent(policy_bot()), EXAMPLE_CASE, EXAMPLE_INPUT, Shop().tools())
        done.append(_write(cases_dir / f"{EXAMPLE_CASE}.yaml", rec.to_yaml()))
        # The example's tool definitions, for tg preflight; a folder that has its own lock keeps it.
        lock = cases_dir / LOCK
        done.append(Planned(lock, "kept", "already exists") if lock.exists() else Planned(write_lock(cases_dir, TOOL_SPECS), "created"))
    done.append(_write(root / workflow, workflow_text(cases=cases, rules=rules, agent=agent, model=model, action=action)))
    return done
