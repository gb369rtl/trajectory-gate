# Trajectory Gate

A check that runs on every pull request to an agent. It replays recorded runs of the agent against the new build, with every tool answered from the recording, and blocks the merge when the sequence of tool calls drifts from the approved one beyond what the agent's normal variation explains. The pull request gets a comment that shows which step moved, in how many runs.

The design this was built from is in [DESIGN.md](DESIGN.md). Where the build departs from it, the reason is under [Departures from the design](#departures-from-the-design). Measured numbers are in [RESULTS.md](RESULTS.md).

## How it works

1. **Record.** `tg record` runs the agent once per case with its real tools and writes what it did to `cases/<case>.yaml`: the input, every tool call with its arguments and result, grouped into model turns, and the answer. The format, `trajectory-recording/v1`, is shared with agent-tracer and follows the OpenTelemetry GenAI conventions; a trace can be imported with `tg import-otel`.
2. **Approve.** A person reads the recording. If the steps are right, it is committed like code. A rules file beside it, `cases/<case>.rules.yaml`, says what must hold.
3. **Calibrate.** `tg calibrate` replays the approved build many times and stores each case's natural deviation rate, because a model does not take the same path every time.
4. **Replay on a pull request.** The new build gets each recorded input; its model runs for real, but every tool call is answered from the recording, so nothing reaches the network or a database. A call the recording lacks gets a marked error and the run goes on.
5. **Judge.** Each case is replayed several times. Invariants (`must_call`, `must_not_call`, before/after order) fail on any violation. Other deviations are tested against the case's baseline with a binomial test, with Holm's correction across cases; a case that deviates is re-run up to 30 times before the decision.
6. **Report.** The check passes or fails, the PR comment shows the approved route against the runs that drifted, and the full route diagrams are uploaded as an HTML artifact. If the change is intended, the author re-records and a reviewer approves the new file.

## A rules file

```yaml
rules: trajectory-rules/v1
compare: superset                 # strict | unordered | superset | subset | in_order
order: [[check_policy, request_approval]]
must_call: [lookup_order]
must_not_call: [issue_refund]
arguments:
  lookup_order.order_id: exact
  request_approval.note: ignore
  request_approval.order_id: {ref: lookup_order.arguments.order_id}   # the value must come from the lookup
  "*.created_at": {type: datetime}
baseline: {runs: 30, deviations: 1, measured_on: git:3f2c1ab}         # written by tg calibrate
```

| Mode | Passes when |
|---|---|
| `strict` | the same turns in the same order; calls within one turn may come in any order |
| `unordered` | the same calls, in any order |
| `superset` | every approved call is made; extra calls are allowed (the default) |
| `subset` | no call beyond the approved ones |
| `in_order` | the approved calls appear in order, with extras allowed between |

Argument rules: `exact` (default), `ignore`, `regex`, `type`, `approx`, `unordered_list`, and `ref` (data flow from an earlier call). Unknown keys and rule kinds are errors, so a typo never switches a check off.

## Requirements

- Python 3.15 and [uv](https://docs.astral.sh/uv/)
- A key for one model provider for real replays: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY` or `OPENROUTER_API_KEY`, with `TG_MODEL=provider:model` (default `anthropic:claude-opus-5-5`)

```
uv sync
```

## Try it without a key

`TG_MODEL=policy-bot` runs the sample support-desk agent with a rule-based stand-in for the model, and `examples/cases-offline` holds its approved recordings:

```
TG_MODEL=policy-bot uv run tg check --cases examples/cases-offline
```

All 30 cases pass, and `tg-report/` gets `comment.md`, `summary.json` and `report.html`.

## Gate your own agent

Write a module with `agent()` returning a `ToolAgent` (or anything with the same `run(input, tools)` shape), plus `live_tools()` and `cases()` for recording, then:

```
uv run tg record    --agent my_package.gate_target --cases cases
uv run tg calibrate --agent my_package.gate_target --cases cases --runs 30
uv run tg check     --agent my_package.gate_target --cases cases
uv run tg preflight --agent my_package.gate_target --cases cases   # tool definitions vs. tools.lock.json
```

For GitHub Actions, copy `examples/github/trajectory-gate.yml`. It runs on `pull_request` only (never `pull_request_target`), gives fork pull requests a "maintainer run needed" summary instead of a failure, decides in a step rather than with a `paths:` filter (a skipped required check blocks merges), and asks for no more than read access and pull-request comments.

## The study

`tg study` measures the gate on the sample agent: 20 harmful and 20 harmless changes, fixed in `src/trajectory_gate/study/mutations.py` before any run, plus A/A runs of the unchanged agent.

```
uv run tg record --cases cases           # the approved recordings, with the study's model
uv run tg calibrate --cases cases --runs 30
uv run tg study --cases cases --out study --aa-runs 20
```

A change counts as harmful only if the mutated agent, run with live tools, leaves some case in the wrong state (the outcome oracle); renamed and removed tools are reported apart because replay catches them by construction.

## Tests

```
uv run pytest
```

They cover the format and its schema, recording and OTel import, replay with misses, the five comparison modes and optimal matching, every argument rule, the binomial verdict with escalation and Holm's correction, the PR comment and viewer, tool pre-flight, the example workflow's safety properties, and the study's counting.

## Layout

```
src/trajectory_gate/
  recording.py     trajectory-recording/v1 (schema in schemas/)
  harness.py       the tool seam, the recorder and a plain tool-using agent
  otel_import.py   OpenTelemetry trace to recording
  replay.py        tools answered from a recording
  compare.py       the comparison modes
  rules.py         invariants and argument rules
  gate.py          repeats, the baseline test, Holm's correction, calibration
  report.py        the PR comment;  viewer.py  the route diagrams (Interlocking theme)
  preflight.py     tool-definition changes;  github.py  the comment upsert
  sample/          the support-desk agent, its 30 cases and the rule-based stand-in
  study/           the fixed mutations and the study runner
  llm/             one interface over Anthropic, OpenAI, Gemini and OpenRouter (vendored)
```

## Departures from the design

The design was reviewed against the state of the field in November 2026 before the build. These are the changes.

| Design | Build | Why |
|---|---|---|
| `pass_when: 5 of 5` | Invariants fail on any violation; other deviations are tested against a measured baseline (binomial, Holm-corrected), with adaptive repeats. `5 of 5` stays available | Over 30 cases, requiring every run to match fails about half of harmless pull requests even at 99.5% per-run consistency. |
| `compare: strict` as the example | `superset` plus invariants by default; `strict` opt-in | Rigid step checks are brittle; what usually matters is that required steps happen and forbidden ones do not. |
| "Same tools in the same order" for strict | Turn-aware: calls in one model turn are a parallel group in any order | Matches agentevals' strict mode and parallel tool use. |
| Comparison method not specified | Maximum bipartite matching | Greedy first-fit can fail runs that should pass. |
| Replay "looks up that call" | Lookup by tool and normalised arguments, ignoring fields the rules ignore; repeated identical calls served in recorded order | The design left the key undefined. |
| "A tool's schema changed: fail every case" | Pre-flight against `tools.lock.json`, classed as breaking, additive or description, grouped by tool | Additive changes should not fail the gate. |
| Recording format not shared yet; traces "after the first version" | `trajectory-recording/v1`, aligned to OpenTelemetry GenAI names, with a JSON Schema and an OTel importer now | agent-tracer produces it; production traces can become cases. |
| Workflow skipped when nothing relevant changed | A step decides and reports success | A path-filtered required check stays pending and blocks merges. |
| Fork pull requests not discussed | No `pull_request_target`; forks get a maintainer-run notice | Forks get no secrets, and `pull_request_target` runs PR code with base-repository privileges. |
| 20 harmful and 20 harmless changes | Same counts, fixed in code before running, with an outcome oracle, mechanical changes reported apart, A/A runs and Wilson intervals | Self-written plants without ground truth do not estimate a real catch rate. |
| One model | Anthropic, OpenAI, Gemini or OpenRouter, recorded in every file | Requested for this build; the model is part of what is under test. |
| — | An HTML route diagram per check (Interlocking theme) | The PR comment has to stay short. |

## Status

| Stage | What | State |
|---|---|---|
| 1 | The recorder and the file format | done, with the OTel import |
| 2 | The replayer | done |
| 3 | The comparer, with the four modes | done, plus `in_order` |
| 4 | The rules file and argument rules | done |
| 5 | Repeats and thresholds | done, with the baseline test |
| 6 | The GitHub Action and the comment | done and tested offline; a live pull request needs a GitHub repository |
| 7 | The seeded-regression study | machinery done; the measured study needs a model key |
