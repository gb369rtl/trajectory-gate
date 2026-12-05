# Results

Only measured numbers go in this file. Anything not yet measured says so, with the reason.

## The study with a real model (2026-11-27)

The seeded-regression study on the sample support-desk agent, with **Claude Haiku 5.5** driving it (`TG_MODEL=anthropic:claude-haiku-5-5`, effort low), on the Linux server below, through a local proxy that priced every call. Haiku rather than Opus 5.5 because the study replays the agent about 10,000 times, and the question it answers is about the gate, not the model.

**A smaller study than designed, chosen before seeing results.** The design runs all 40 changes and 20 A/A runs. At a measured $0.15 a change on Haiku, that was more than the project's budget, so the study ran the first 10 harmful and the first 10 harmless changes in the list's fixed order (`tg study --harmful 10 --harmless 10 --aa-runs 5`); the list was written before any run, so a prefix cannot favour the changes the gate catches. The first 9 rows came from a full-size run that was stopped and resumed with the smaller set. Recordings, calibration (30 runs a case), the rows and the summary are in [results/study-haiku-2026-11-27/](results/study-haiku-2026-11-27/).

| Number | Value | 95% interval (Wilson) |
|---|---:|---:|
| Harmful changes caught (the gate failed the build) | **7 of 10**, but in only 1 of the 7 on a case the change broke: see below | 40-89% |
| False alarms on harmless changes (rewording, typos, layout) | **3 of 10** | 11-60% |
| False alarms in A/A runs of the unchanged agent | **0 of 5** | 0-43% |
| Gate time per change, 30 cases (median, max) | 4.3 min, 7.4 min | 6-10 replays at a time on a shared machine, so not the quiet-machine CI figure |
| Cost of the study, with recording and calibration | about $4.16 | the project's whole model spend on 2026-11-27 was $4.19, of which about $0.02 was the four cases below; it includes the 9 rows of the stopped full-size run |

**What it shows, and what it does not:**
- **Missed:** drop-rule-3, drop-rule-4 and swap-approval. Two of them (drop-rule-3, swap-approval) left 6 of 30 cases in the wrong state, about double the unchanged agent, yet no case's route left the approved one by more than its calibrated rate. A change that alters what the agent says or the arguments it passes, without changing which tools it calls in what order, is outside what a route comparison sees; the design leaves answer quality out on purpose.
- **False alarms:** reword-intro, reword-tools and polite-close made the gate fail. Rewording the prompt or the tool descriptions changes the route Haiku takes on some cases enough to pass the calibrated rate, even though the intent of the change is harmless.
- **The unchanged agent already gets cases wrong.** On every A/A run Haiku 5.5 left 2 or 3 cases in the wrong state, always the refund-over-limit variants (it issued a refund the policy says needs approval). Those routes were in the recordings, and the study approved its recordings without a person reviewing them, which the real workflow requires (`tg record` says "review them, then commit them as approved"). The outcome oracle is therefore not clean at baseline, and "harmful" and "harmless" here are by the change's intent. With rules that state the limit (`must_call: [request_approval]` on those cases), `tg record` would now name those recordings as breaking their own rules (added the same day after the next block's run).
- **The 7 catches are weaker than the number reads (found 2026-11-28, from the study's own rows).** A catch counts when the gate fails the build, on any case. In only 1 of the 7 (drop-rule-5, on refund-typo) did the gate fail a case the change actually left in the wrong state; the other 6 were caught on cases whose outcome was still right (for example drop-rule-1 broke three refund cases and was failed on eleven address and cancel cases). The cases these changes break are the refund cases, and their calibrated baselines are 26 to 30 deviations in 30 runs: the study's rules compare every argument exactly, including free text such as a refund's `reason`, so the unchanged agent already "deviates" on almost every run there and the gate can see no change in them. So the study shows the gate noticing that a harmful change moved the agent's routes somewhere, not finding the harm where it happened. Before the full study, those cases need argument rules that ignore free text (for example `issue_refund.reason: ignore`) and a fresh calibration; until then the catch rate above should be read with this note. Each row's broken and failed cases are on the replay's study page.
- Ten changes of each kind and five A/A runs give wide intervals. The full 40 and 20 remain the design.

### Conversation and tool-fault cases with a real model

The four cases added on 2026-11-27 (two conversations of two user turns, two injected tool faults), recorded, calibrated (30 runs) and checked with Haiku 5.5, for about $0.02:

| Case | Calibrated deviation | Check, unchanged agent | Check, the "wobbly" build |
|---|---:|---|---|
| address-change-two-turns | 0 of 30 | passed | **failed** (5 of 10 runs matched) |
| status-then-cancel | 0 of 30 | passed | passed |
| fault-lookup-timeout (a timeout on the first lookup) | 19 of 30 | passed (11 of 25 matched, within its baseline) and listed as flaky | passed |
| fault-policy-down (the policy service returns 503) | 0 of 30 | **failed: invariant broken** | failed |

- **A real finding about the model:** when the policy service failed, Haiku 5.5 retried it and then cancelled the order on every run, where the case's rules say it must stop and report the failure and must never cancel. The gate failed the case every time, as it should. The recording itself already broke those rules, which `tg record` did not say at the time; it now does (`feat(record): name a recording that breaks its own rules`).
- **The flaky report did its job:** the timeout case deviates 19 times in 30 on the approved build, so it was listed as flaky instead of being allowed to fail and pass at random.

**The same two checks, run again on 2026-11-28** for the replay pages (Claude Haiku 5.5, the same recordings and baselines, about $0.02 through the budget gate; records in [replay/data/haiku-cases/](replay/data/haiku-cases/)):

| Case | Check, unchanged agent | Check, the "wobbly" build |
|---|---|---|
| address-change-two-turns | passed (5 of 5 matched) | **failed** (4 of 10 matched: `lookup_order` skipped in the first user turn) |
| status-then-cancel | passed | passed |
| fault-lookup-timeout | passed (9 of 15 matched) and listed as flaky | passed (9 of 15 matched) |
| fault-policy-down | **failed: invariant broken** in 5 of 5 runs | **failed: invariant broken** in 5 of 5 runs |

The verdicts are the same as on 2026-11-27. In the timeout case, every run that deviated in the unchanged agent's check passed `issue_refund` a differently worded free-text `reason`, which the case's rules compare exactly.

## The hosted try-it (2026-11-30)

`tg serve` in public mode, measured on the Linux build server (8-core AMD EPYC 9J14, amd64, 31 GB, Docker 29), which other work was sharing at the time: the memory figures are the app's own, but the cold start should be measured again, alone, on the arm64 server it is meant for.

| What | Result |
|---|---|
| Memory when idle, after start | 51.5 MiB (`docker stats`) |
| Memory at peak in one session: two checks at once, twice (the drifted build on the stand-in over 30 cases beside the wobbly build over 5 cases on the visitor-key path; then the wobbly build on the stand-in beside the drifted build on Opus 5.5 over 4 cases), every page and both one-file reports opened while they ran; the key path against a local fake of the API | 120 MiB (`docker stats`), 124 MiB (the container's cgroup `memory.peak`); the target is 300 MB |
| Memory held by one finished check | about 0.6 MB (ten 30-case stand-in checks, `tracemalloc`); at most 100 are kept |
| Cold start, `docker start` to `/healthz` 200 | 1.3, 1.5 and 1.3 s; the target is 30 s |
| Image | 422 MB on disk, 91 MB compressed |

**Again on 2026-12-05, after the sample rules and the chatty build were added** (the same machine, shared with other work, amd64; the container on the host network on port 8071 with the fake Anthropic API on 8075; the same kind of session: the chatty build on the stand-in over 30 cases with the sample rules beside the drifted build on the key path over the four Haiku cases; then the drifted build on the stand-in over 30 cases with the sample rules beside the wobbly build over 4 of the study's cases on Opus 5.5, which stopped at its $0.50 cap; every page and one-file report opened while they ran):

| What | Result |
|---|---|
| Memory when idle, after start | 52.6 MiB (`docker stats`) |
| Memory at peak in that session | 124.5 MiB (the container's cgroup `memory.peak`); 119.9 MiB (`docker stats`, read after the session); the target is 300 MB |
| Cold start, `docker start` to `/healthz` 200 | not measured yet (shared machine); the 2026-11-30 figures above stand for the code before this change |

**One real check through the visitor's-key path** (the one smoke run allowed, through the budget gate, which stood in for a visitor's key): the drifted build (rule 2, check the policy before acting, deleted) over the four cases recorded with Claude Haiku 5.5, on **Claude Haiku 5.5**, started from the form with a $0.10 cap. Its record was kept in memory only, as public mode does; the numbers below are from the app's state and pages.

| Case (baseline) | Replays | Deviated | Verdict |
|---|---:|---:|---|
| address-change-two-turns (0 of 30) | 14 | 6 | **failed**: in user turn 1, check_policy came at another point in the route |
| fault-policy-down (0 of 30) | 5 | 0 | **failed**: its rules broken in all 5 runs (cancelled after the policy error), as with the unchanged agent on 2026-11-27 and 2026-11-28 |
| fault-lookup-timeout (19 of 30) | 23 | 14 | passed: every deviation was issue_refund's free-text reason, worded differently |
| status-then-cancel (0 of 30) | 5 | 0 | passed |

47 replays (23 more not needed once each verdict was settled), 248 model calls, $0.0159 by the app's meter, the same as the budget gate charged ($4.2082 to $4.2241 for the project). The wobbly build failed address-change-two-turns too (2026-11-28); with rule 2 deleted the drift there is where check_policy falls, not whether the lookup happens.

## The design's numbers (first written 2026-11-20, filled in 2026-11-27)

The gate is built and tested, but **the study's numbers have not been measured yet**: every one needs a real model to drive the sample agent, and no key has been provided. Nothing below is an estimate. (This was the state on 2026-11-20; the study's first numbers are in the block above.)

| Number (from DESIGN.md "How it is measured", as revised) | Value | What is still missing |
|---|---|---|
| Catch rate on the behavioural harmful changes the oracle confirms, with a 95% interval | 7 of 10, 40-89% (Claude Haiku 5.5; the smaller study above), but only 1 of the 7 on a case the change broke, because the broken cases' baselines are saturated | argument rules that ignore free text, a fresh calibration, then the full 20 changes |
| Mechanical changes caught (renamed or removed tools) | not measured: the smaller study's prefix of the list contains none | the full study |
| False alarm rate on the 20 harmless changes, with a 95% interval | 3 of 10, 11-60% (the first 10) | the other 10 |
| False alarm rate in A/A runs of the unchanged agent | 0 of 5, 0-43% | the full 20 A/A runs |
| Minutes added to CI for 30 cases | 4.3 min median per change, on a shared machine (above) | a run on a quiet machine |
| A live check on a GitHub pull request | not done | the repository is public since 2026-11-28 and the Action is released as `v1`; a test pull request using it |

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
| Test suite | 187 of 187 passed (`uv run pytest`); 188 after the record-time rule check added later the same day |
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
