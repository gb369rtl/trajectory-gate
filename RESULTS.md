# Results

Only measured numbers go in this file. Anything not yet measured says so, with the reason.

## Where things stand (2026-11-20)

The gate is built and tested, but **the study's numbers have not been measured yet**: every one needs a real model to drive the sample agent, and no key has been provided. Nothing below is an estimate.

| Number (from DESIGN.md "How it is measured", as revised) | Value | Why it is not measured yet |
|---|---|---|
| Catch rate on the behavioural harmful changes the oracle confirms, with a 95% interval | not measured | needs a model key |
| Mechanical changes caught (renamed or removed tools) | not measured | needs a model key |
| False alarm rate on the 20 harmless changes, with a 95% interval | not measured | needs a model key |
| False alarm rate in A/A runs of the unchanged agent | not measured | needs a model key |
| Minutes added to CI for 30 cases | not measured | needs a model key, and a quiet machine; offline runs below are not comparable |
| A live check on a GitHub pull request | not done | needs approval to create a GitHub repository |

## Offline re-run on the Linux server (2026-11-27)

Deterministic, offline properties of the build with the rule-based stand-in (`policy-bot`) instead of a model, re-run after the product work (`tg init`, the Action, `tg serve`, Docker). They are not the study's results, and no timing is reported: other jobs shared the machine.

| What | Result |
|---|---|
| Test suite | 71 of 71 passed (`uv run pytest`) |
| Offline check of the sample agent | 30 of 30 cases passed, 150 replays (`TG_MODEL=policy-bot uv run tg check --cases examples/cases-offline`) |
| Offline check of the drifted build (rule 2, "check the policy before acting", deleted) | 24 of 30 cases failed, 150 replays; every failing case left the approved route at the skipped `check_policy` step; the 6 that passed never call `check_policy` in their approved route (`TG_MODEL=policy-bot uv run tg check --agent trajectory_gate.sample.drifted --cases examples/cases-offline`) |
| The GitHub Action's check step, run with bash and the real uv 0.13.10 in a `tg init` repository | the approved build gave verdict passed (exit-code 0); the drifted build gave verdict failed (exit-code 1). GitHub itself was not used |
| Docker image `trajectory-gate:dev` | built; 421 MB on disk (90.9 MB compressed); `docker compose up --build` became healthy and `/healthz` answered from the host with the stand-in model reported |

Machine: AMD EPYC 9J14 96-Core Processor (8 cores available), 31 GB memory, Ubuntu 24.04.5 LTS (kernel 7.0.0-1013-oracle), Python 3.15.2, Docker 29.10.1.

## Offline re-run after the problem-fit work (2026-11-27)

Deterministic, offline properties of the build with the rule-based stand-in (`policy-bot`), after adding the inconclusive verdict, the flaky-case report, baseline models, conversations, tool faults and early stopping. They are not the study's results, and no timing is reported: other jobs shared the machine.

| What | Result |
|---|---|
| Test suite | 187 of 187 passed (`uv run pytest`) |
| Offline check of the sample agent | 30 of 30 cases passed, 150 replays, unchanged (`TG_MODEL=policy-bot uv run tg check --cases examples/cases-offline`) |
| Offline check of the drifted build | 24 of 30 cases failed, 150 replays, unchanged; these cases have no baseline, so each failing case stops at 5 runs as before (`--agent trajectory_gate.sample.drifted`) |
| Early stopping, on a copy of the 30 cases calibrated with the stand-in (`tg calibrate --runs 30`: 0 deviations in 30 for every case) | the drifted build: 24 of 30 failed with 270 replays and 480 not run; with `early_stop: false`, the same 24 failed with 750 replays. The same case-by-case verdicts both ways |
| The cases in `examples/cases-extra` (two conversations, two tool faults), unchanged sample | 4 of 4 passed, 20 replays |
| The wobbly build (rule 1 softened; the stand-in skips the lookup on every seventh replay) on `examples/cases-extra`, three checks in one process | first check 2 failed and 2 passed; second 2 failed, 1 inconclusive, 1 passed; third 1 failed, 2 inconclusive, 1 passed. All four cases are in the flaky-case report. The third is the bundled [examples/reports/wobbly-build](examples/reports/wobbly-build) |

Commands: `TG_MODEL=policy-bot uv run tg calibrate --cases <copy of examples/cases-offline> --runs 30`, then `tg check --agent trajectory_gate.sample.drifted --cases <copy>` with and without `--rules` pointing at a file holding `verdict: {sequence: {early_stop: false}}`.

Machine: as above (AMD EPYC 9J14, 8 cores available, 31 GB, Ubuntu 24.04.5 LTS, Python 3.15.2).

## What has been measured (2026-11-20)

These are properties of the build on the machine below, with the rule-based stand-in instead of a model. They are not the study's results.

| What | Result |
|---|---|
| Test suite | 39 of 39 passed in 1.5 s (`uv run pytest`, 2026-11-20, Python 3.15.2) |
| Offline check of the sample agent | 30 of 30 cases passed, 150 replays (`TG_MODEL=policy-bot uv run tg check --cases examples/cases-offline`) |
| Sample cases meeting their expected outcome with the stand-in | 30 of 30 |

## Machine

- CPU: 13th Gen Intel Core i5-13450HX, 10 cores, 16 threads
- Memory: 16 GB
- OS: Windows 11 Home
- Python 3.15.2

## Model

None yet. The study's sample agent runs on `TG_MODEL` (default `anthropic:claude-opus-5-5`, effort low); the "weaker model" mutation moves it to `anthropic:claude-haiku-5-5`. The model, effort and provider are recorded in every recording and replay.
