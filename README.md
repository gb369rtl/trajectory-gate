# Trajectory Gate

A regression gate for agents in CI. Record a run of your agent once with its real tools and approve it like code; on every pull request, Trajectory Gate replays the recorded inputs against the new build with every tool answered from the recording, compares the sequence of tool calls with the approved one under a rules file, and fails the check when the agent drifts beyond its normal variation. The verdict lands in the job summary and a PR comment, the full report shows the step where each run left the approved route, and `tg serve` lets you browse recordings and reports and run the check from a browser.

See it: https://gb369rtl.github.io/trajectory-gate/ (recorded runs, replayed)

Try it: [add it to your CI](https://gb369rtl.github.io/trajectory-gate/ci/) (live today: the workflow for the released Action, filled in from four answers), or [run a check hosted](#try-it-live) on the stand-in or with your own key (`PUBLIC_MODE=1 tg serve`; being deployed).

![The check page: 24 of 30 cases of a drifted build fail, each shown at the step where its runs left the approved route](docs/check.png)

<img src="docs/check-phone.png" alt="The same page on a phone" width="260"> <img src="docs/case.png" alt="One failing case, opened at the step where it diverged: the skipped check_policy call, the route diagram with a signal over the station, and the approved recording" width="560">

The design this was built from is in [DESIGN.md](DESIGN.md). Where the build departs from it, the reason is under [Departures from the design](#departures-from-the-design). Measured numbers are in [RESULTS.md](RESULTS.md).

## The problem

Teams that ship agents which call tools (refunds, cancellations, database writes) check a prompt or model change by reading the diff and trying a few examples, or with an eval suite that grades the final answer, often with a model as judge. Both fail in ways teams report in public. A DeepEval gate on unchanged code swung between 18 and 16 passing cases out of 21 and ["fails about half the time, which trains people to ignore it"](https://github.com/Mikecranesync/MIRA/issues/4375); in a 2026 study of 2,160 agent episodes, an LLM judge passed 10 or 11 of the 11 forbidden database writes (a stronger judge still passed 6) that a plain rule-based check caught every time ([arXiv 2611.14581](https://arxiv.org/abs/2611.14581)); and in August 2025 an infrastructure bug misrouted up to 16% of Claude Sonnet 4 requests in its worst hour while standard evaluations ["simply didn't capture the degradation"](https://www.anthropic.com/engineering/a-postmortem-of-three-recent-issues), with no change in any team's repository.

| What users run into | Evidence | What trajectory-gate does | Proof |
|---|---|---|---|
| A gate that flaps on unchanged code, so people stop trusting it | 18/21 then 16/21 on the same code, a different set of failing cases each time ([MIRA #4375](https://github.com/Mikecranesync/MIRA/issues/4375)) | Each case is tested against its own calibrated deviation rate (binomial test, Holm's correction across cases). A case the runs cannot decide is **inconclusive** (exit 3, a warning by default) instead of a coin-flip pass or fail. A flaky-case report lists cases whose verdict changed over the last five checks or whose baseline is high, and the cases with no baseline; `verdict: {quarantine: "why"}` parks one on purpose | [test_inconclusive.py](tests/test_inconclusive.py), [test_flaky.py](tests/test_flaky.py); [the study with Claude Haiku 5.5](RESULTS.md#the-study-with-a-real-model-2026-11-27): 0 of 5 A/A runs of the unchanged agent failed, but 3 of 10 harmless rewordings did |
| Answer-grading evals miss a skipped, extra or forbidden tool call | A judge passed 10-11 of 11 forbidden writes, a stronger one 6; a rule-based expected-vs-actual check caught all 11 ([arXiv 2611.14581](https://arxiv.org/abs/2611.14581)) | Compares the tool calls themselves, with no judge model: `must_call`, `must_not_call`, `order`, five compare modes, per-argument rules including data flow (`ref`); the report opens at the step where a run left the route | [test_rules.py](tests/test_rules.py), [test_check_record.py](tests/test_check_record.py); the drifted build fails 24 of 30 cases at the skipped `check_policy` step, with the stand-in ([RESULTS.md](RESULTS.md)) |
| The model changes under you with no pull request | Up to 16% of Sonnet 4 requests misrouted ([Anthropic](https://www.anthropic.com/engineering/a-postmortem-of-three-recent-issues)); a GPT-4o update rolled back after offline evals "generally looked good" ([OpenAI](https://openai.com/index/expanding-on-sycophancy/)) | The workflow `tg init` writes also runs nightly on main against the same recordings. Each baseline stores the model it was measured on and the model the provider says served it; a check on another one says "baseline measured on X; this run used Y; recalibrate" | [test_model_drift.py](tests/test_model_drift.py) |
| Each rerun costs model tokens, most on the pull requests that drift | About $40,000 for 21,730 rollouts ([HAL, arXiv 2510.11977](https://arxiv.org/abs/2510.11977)); every rerun of a flapping gate pays again ([MIRA #4375](https://github.com/Mikecranesync/MIRA/issues/4375)) | Tools are answered from the recording, there are no judge tokens, and a deviating case stops its repeats once no outcome of the rest could change its verdict; the runs saved are reported | [RESULTS.md](RESULTS.md): the drifted build on calibrated cases took 270 replays instead of 750 for the same 24 failures; [test_early_stop.py](tests/test_early_stop.py) checks the verdicts never change |
| Live tools make tests slow, flaky or dangerous | Replit's agent deleted a production database during a code freeze ([Fortune, 2025-07-23](https://fortune.com/2025/07/23/ai-coding-tool-replit-wiped-database-called-it-a-catastrophic-failure/)) | Every tool call in a replay is answered from the approved recording; nothing reaches a network or a database, and a call the recording lacks gets a marked error | [test_replay.py](tests/test_replay.py) |
| A change to `CLAUDE.md`, a skill, a hook or an MCP config merges unchecked, and its effect on what the coding agent does is found months later | Claude Code went from 6.6 reads per edit to 2.0; edits of unread files rose from 6.2% to 33.7%, found by mining 234,760 tool calls by hand ([anthropics/claude-code#42796](https://github.com/anthropics/claude-code/issues/42796)); a skill was never invoked in 56% of Vercel's eval cases ([Vercel](https://vercel.com/blog/agents-md-outperforms-skills-in-our-agent-evals)) | `tg run-cli` runs your own Claude Code or Codex on each case in a fresh fixture copy (billing said up front, keys never passed on unasked), `tg import` reads their stream-json, transcripts and `codex exec --json` (subagents as nested routes), `tg check --from-runs` judges the runs; the `claude-code` pack checks read-before-edit of the same file and that skills fire | [test_engines.py](tests/test_engines.py), [test_import_cli.py](tests/test_import_cli.py), with stand-in CLIs |
| Teams cannot get the tool calls out of their agent framework to test them | Promptfoo's agent providers lose tool calls behind tracing ([#12192](https://github.com/promptfoo/promptfoo/issues/12192), [#7333](https://github.com/promptfoo/promptfoo/issues/7333), [#9455](https://github.com/promptfoo/promptfoo/issues/9455)); "each evaluator currently needs its own adapter" ([agentevals #97](https://github.com/langchain-ai/agentevals/issues/97)); AWS needs "the same test suites across multiple agent harnesses" ([promptfoo #10316](https://github.com/promptfoo/promptfoo/issues/10316)) | `tg import` reads ATIF, OpenInference spans, OpenAI Agents SDK traces, LangChain/LangGraph messages and the Claude Agent SDK's messages, keeping parallel calls, call ids and subagents as nested routes | [test_import_frameworks.py](tests/test_import_frameworks.py), on fixtures the frameworks' own code wrote |
| A forced model migration moves some routes while the suite's score looks fine | Retirements on 2026-12-11, 2027-01-14 and 2027-01-22 ([OpenAI](https://developers.openai.com/api/docs/deprecations.md), [Anthropic](https://platform.claude.com/docs/en/about-claude/model-deprecations)); aggregate gains of up to 7.3 points hid up to 8.3% of items that reliably regressed ([arXiv 2608.17719](https://arxiv.org/abs/2608.17719)); "comparing two execution traces against each other ... is exactly the pattern needed when testing across model upgrades" ([deepeval #3019](https://github.com/confident-ai/deepeval/issues/3019)) | `tg migrate` runs every case on both models and reports per case which moved (a Holm-corrected Fisher test), where the new model left the route, new and dropped tools, changed arguments and the cost change; approved cases are re-recorded and recalibrated in bulk | [test_migrate.py](tests/test_migrate.py) |
| MCP tool calls cannot be recorded from your code, and a server's changed tool descriptions break agents silently | "Significantly more challenging for MCP-style flows ... the HTTP calls may not even originate from your code" ([Ask HN](https://news.ycombinator.com/item?id=46497490)); "renames a tool parameter or tweaks a tool description, all the tests pass, but the AI agent ... silently breaks" ([mcp-recorder](https://news.ycombinator.com/item?id=47274100)) | `tg mcp-proxy` records an MCP session into a case and replays it with no server; `tg mcp-tools` flags tool names, schemas and descriptions changed since the approved recording, and the cases that use them | [test_mcp_proxy.py](tests/test_mcp_proxy.py), with the official MCP SDK's client and server |
| A prompt or model change makes the agent *try* a destructive or unauthorised call, and name-only rules cannot say which calls | Coding agents have run `rm -rf` on projects and force-pushed away files ([Docker](https://www.docker.com/blog/coding-agent-horror-stories-the-rm-rf-incident/)); the usual fix is a runtime hook that blocks it once, not a test that it is not attempted more often ([dcg](https://raw.githubusercontent.com/Dicklesworthstone/destructive_command_guard/main/README.md)); adversarial probes found 23 restricted-call violations in 248 ([arXiv 2605.26521](https://arxiv.org/abs/2605.26521)) | `must_not_call`, `must_call` and `order` take call patterns keyed on arguments (`{tool: Bash, args: {command: {regex: "rm -rf"}}}`, `{tool: issue_refund, args: {amount: {gt: 100}}}`, paths outside the workspace, hosts not allowed), ordering on the same resource (read before edit of the same file), and ready-made packs (`coding-agent`, `claude-code`, `mcp-writes`) | [test_policy.py](tests/test_policy.py) |
| The route stays the same while the agent loops, bloats or slows down | "An agent loop triggered thousands of API calls unexpectedly"; teams ask for "max turns / max tool calls / timeout ceilings per run" ([openai-agents-python #2848](https://github.com/openai/openai-agents-python/issues/2848)); "token bloat" is a named Claude Code regression ([dev.to](https://dev.to/bennialencar/cicd-evals-for-claude-code-benchmarking-claudemd-mcp-tools-and-subagent-regressions-before-4agp)); a model upgrade raised one route's latency 47% ([EvalShift](https://www.evalshift.dev/blog/llm-regression-testing-model-upgrade)) | `budget:` in a rules file: a ceiling per run (`turns: {max: 8}`, `calls.issue_refund: {max: 1}`), or an allowed rise (`tokens: "+15%"`) judged on the median of the case's runs against the calibrated median, inconclusive while it sits inside the approved build's own spread | [test_budget.py](tests/test_budget.py) |
| Recorded tool results never fail, so error handling is never tested | Under injected faults, rate limiting did the most damage ([ReliabilityBench, arXiv 2601.06112](https://arxiv.org/abs/2601.06112)); mocked responses are "perfect" where real ones are not ([Tian Pan](https://tianpan.co/blog/2026-04-15-the-integration-test-mirage)) | A case declares faults (a tool's Nth call times out, is rate-limited or errors) injected when recording and on every replay, with what the agent must do next: `retry`, `report` or `hand_off` | [test_faults.py](tests/test_faults.py), two cases in [examples/cases-extra](examples/cases-extra) |
| Agents that hold a conversation cannot be gated on single messages | On tau-bench, where a simulated customer converses with the agent, gpt-4o solved a retail task in all 8 of 8 tries less than 25% of the time ([arXiv 2406.12045](https://arxiv.org/abs/2406.12045)) | A recording holds several user turns, replayed in order; rules cover the whole conversation, a call matches only in its own user turn, and the diagram marks where the user spoke | [test_conversations.py](tests/test_conversations.py), two cases in [examples/cases-extra](examples/cases-extra) |
| Fork pull requests and code-only changes either spend model tokens or get no check at all | "Every agent run (and especially when running tests in CI/CD) adds token cost, nondeterminism" ([Ask HN](https://news.ycombinator.com/item?id=46497490)); forks get no secrets, so the gate used to answer them "maintainer run needed" | `--tier cassette` plays the recorded model answers too, at $0 with no key, and refuses (inconclusive) wherever the prompt, tools or model changed | [test_cassette.py](tests/test_cassette.py) |
| Accepting an intended route change means deleting and re-recording files by hand | Golden files are rewritten only on purpose and fail with a diff otherwise ([Daatan/retro #1103](https://github.com/Daatan/retro/pull/1103)); stale cassettes are deleted and re-recorded ([LangChain](https://docs.langchain.com/oss/langchain/test/integration-testing)) | `tg approve` and a `/tg approve` pull-request workflow re-record the cases and commit them with the route changes in the message, for review | [test_approve.py](tests/test_approve.py) |
| A broken harness is reported as a regression | A parse error in the grader counted as a failing case ([MIRA #4375](https://github.com/Mikecranesync/MIRA/issues/4375)) | "Could not run" (exit 2: no key, no cases, an agent that will not load, tg that will not install) is never reported as drift | [test_action.py](tests/test_action.py), [test_cli.py](tests/test_cli.py) |

### Not solved yet

- **Answer quality and tone.** A change that keeps the same tool calls but answers worse, or flatters the user (the GPT-4o sycophancy update), passes. The design leaves answer grading out on purpose; it would take a judge or human review run alongside, or cheap deterministic checks on the reply (facts it must state, claims it must not make).
- **Catching every harmful change, without false alarms on rewording.** With Claude Haiku 5.5 the gate failed 7 of 10 harmful changes and 3 of 10 harmless ones ([RESULTS](RESULTS.md#the-study-with-a-real-model-2026-11-27)), but only 1 of the 7 failed on a case the change actually broke: the broken cases' rules compared free-text arguments exactly, so their baselines were saturated and the gate could see nothing there. Changes that alter what the agent says or the arguments it passes, without changing its route, are outside a route comparison; rewording a prompt can move the route enough to fail. The full study (40 changes, 20 A/A runs) and a second model are still to run.
- **A clean start passes.** A case whose first 5 runs all match passes without escalating, so a change that leaves the route in 1 run in 7 passes such a case almost half the time ((6/7)^5 ≈ 0.46). Raising `verdict.sequence.start_repeats` trades cost for that.
- **Stale recordings.** Recorded results do not change, so pagination, schema drift or new error shapes in the real APIs stay invisible between re-recordings. It would take a scheduled live re-record-and-diff job, or replaying chosen tools live in a sandbox.
- **Why the model chose another route.** The report shows where a run left the route, not the model's reasoning at that turn: replays do not keep the assistant's text per turn. Keeping it would be a small change to the recorder.
- **Valid alternative routes.** A better route with the same outcome still fails until someone re-records it; an outcome check that downgrades such a run to advisory would need the end state of every case.
- **Running only the affected cases.** Every case shares the agent's prompt and tool definitions, so a per-case fingerprint of them selects all cases or none; the workflow's path check already skips a pull request that touches nothing relevant.
- **Coverage of production.** `tg import-otel` turns one trace into a case, but nothing samples production traffic or shows which tools and routes the cases cover.

The full evidence, with every source, the ranking and the verdicts written before these fixes, is in [docs/user-problems.md](docs/user-problems.md).

## Quick start

**Docker, no key needed.** This serves the viewer on <http://127.0.0.1:8070/> over the bundled recordings and a real report: the sample support-desk agent with its "check the policy before acting" rule deleted, checked against its approved recordings (24 of 30 cases drift).

```
docker compose up --build
```

**Run check** on that page replays the unchanged sample agent and writes a new report. With no key it runs on `policy-bot`, a rule-based stand-in for a model, and every page says so. `docker compose down` stops it.

**uv.** With Python 3.15 and [uv](https://docs.astral.sh/uv/):

```
uv sync
uv run tg serve --cases examples/cases-offline --report-dir examples/reports/drifted-build
TG_MODEL=policy-bot uv run tg check --cases examples/cases-offline     # all 30 pass; exit code 0
TG_MODEL=policy-bot uv run tg check --cases examples/cases-offline --agent trajectory_gate.sample.drifted   # 24 fail; exit 1
```

**In your repository.** From its root:

```
uv run tg init --dir path/to/your/repo
# or straight from GitHub, from your repository's root:
uvx --from git+https://github.com/gb369rtl/trajectory-gate tg init
```

`tg init` writes `trajectory-rules.yaml`, one example case (`cases/example-refund-over-limit.yaml` with its `tools.lock.json`) and `.github/workflows/trajectory-gate.yml`, and never overwrites a file that exists. The example and the workflow use the sample agent on the stand-in, so `TG_MODEL=policy-bot tg check --cases cases --rules trajectory-rules.yaml` passes at once and so does the first CI run. Then point the workflow at your agent ([Gate your own agent](#gate-your-own-agent)), set its model, add the provider key as a repository secret, and record your cases.

## Try it live

Two ways, neither of them a server of yours to run.

**Add it to your CI** (<https://gb369rtl.github.io/trajectory-gate/ci/>, live today). Answer four questions (the cases folder, your agent's entry point, runs per case and the model) and the page writes the workflow for the released Action, `gb369rtl/trajectory-gate@v1`, and its rules file, exactly as `tg init` would; then the steps (`tg init`, `tg record`, review and commit the recordings, add the `ANTHROPIC_API_KEY` secret) and what a check, a month of nightly checks and recording cost on your key, from the measured $0.00036 a replay of the sample agent on Claude Haiku 5.5 (Sonnet 5.5 and Opus 5.5 scaled by list price). It all happens in the browser. The Action at v1 has no input for runs per case, so the page puts the number in the rules file, as `verdict: {sequence: {start_repeats: N}}`, which the gate at v1 already reads; the workflow passes the Action only `cases`, `rules`, `agent`, `model` and `report-path`. Tests hold both against action.yml and the code at the `v1` tag.

<img src="docs/ci-page.png" alt="The Add it to your CI page: four answers on the left, the cost of a check on your key on the right, then the steps and the two files" width="760">

**The hosted try-it**: `tg serve` in public mode, made for strangers. Its address goes in [replay/live.json](replay/live.json) once it is deployed; until then the front door's button says "Live version: being deployed" and points to Run it yourself. A visitor:

1. browses the sample cases, their approved recordings and four bundled real checks (two with Claude Haiku 5.5, two on the stand-in), each labelled as recorded;
2. chooses a build of the sample support desk: unchanged, drifted (rule 2, "check the policy before acting", deleted), wobbly (rule 1 softened) or, on the stand-in only, chatty (a seventh rule added: look the order up once more before acting, so every case keeps its route and uses one tool call more);
3. chooses how it is judged: by route alone, or with the sample rules ([examples/hosted-rules](examples/hosted-rules)), bundled files and never the visitor's own: an argument rule (a refund over 100 must not be issued without approval), on the stand-in and on their key, and on the stand-in two budgets as well (tool calls and model turns may rise at most 10% over the approved recording). A route check passes the chatty build, 30 of 30; with the sample rules it fails 30 of 30 on the tool-call budget, which is the point of a budget. The drifted build's report then opens at the refund call that broke the argument rule. Budgets are not offered on a visitor's key: the Haiku recordings were calibrated before budgets existed, so a rise over one recording's own value would be a guess about a real model's spread;
4. runs it on the rule-based stand-in with no key, over the cases recorded with it, labelled as the stand-in on every page; or on Claude with their own Anthropic key (Haiku 5.5 by default, Sonnet 5.5 or Opus 5.5 if chosen) over up to 5 of the cases recorded with Haiku 5.5, with the cost estimated before the check, the spend on their key in tokens and dollars as it runs, and a cap they can see (default $0.50) that stops the check before a call could pass it;
5. watches the cases being decided, then reads the report with the route diagrams, as `tg serve` draws it, under a band that says it is their check, run now.

![The try-it's form with the visitor's key: the build, the model, the key field and its promise, the cap, the cases recorded with Haiku 5.5 with their baselines, and the estimate](docs/try.png)

<img src="docs/try-check.png" alt="A visitor's check of the drifted build on the stand-in: 24 of 30 cases failed, each at the skipped check_policy step" width="560"> <img src="docs/try-phone.png" alt="The try-it on a phone" width="220">

The one real check made through that path so far, started from the form on 2026-11-30 with the budget gate standing in for a visitor's key: the drifted build over the four cases recorded with Haiku 5.5, on Claude Haiku 5.5, failed 2 of 4 for $0.0159 ([RESULTS.md](RESULTS.md#the-hosted-try-it-2026-11-30)).

<img src="docs/try-haiku.png" alt="A real check on the key path: the drifted build on Claude Haiku 5.5 failed 2 of 4 cases; $0.0159 spent of a $0.10 cap; the conversation case's runs put check_policy elsewhere in user turn 1, and the policy-outage case broke its rules" width="760">

**The key.** One field: "Your Anthropic API key", with "Used only for this session, sent only to Anthropic, never stored or logged." and a link to <https://console.anthropic.com/>. The page keeps it in the tab's `sessionStorage` (never `localStorage` or a cookie) and sends it in the `X-Anthropic-Key` header of the request that starts a check, never in a URL. The server checks it with `GET /v1/models`, which costs nothing, hands it to one Anthropic client for that check, sends it to api.anthropic.com only, and drops it when the check ends. Nothing writes it: a log filter and every message a visitor sees take keys out. Anthropic's errors are said in a sentence with Anthropic's own words: an invalid key (401), no credit left (400), rate limited (429), overloaded (529). A test drives a whole session with a fake `sk-ant-test-...` key against a local fake of the API and then looks for it in every response, log line, check record, file and built page.

| Limit in public mode (`public.LIMITS`, shown on the page) | Value |
|---|---|
| Checks running at once | 2; a third visitor reads "Busy: ... Try again in a minute" |
| Checks one address may start | 10 an hour (and 20 key checks an hour) |
| Time a check may run | 10 minutes |
| Cases in a check on your key | 5 |
| Cap on a check's spend on your key | $0.50 by default, from $0.01 to $2.00 |
| How long a check is kept | 30 minutes after it was last opened, and at most the 100 opened most recently (about 0.6 MB each); a visitor whose check is gone, or whose server was stopped, is told so |
| Request body; uploads | 4 KB; none: only the sample cases run |

Hardening: a Content-Security-Policy and the usual security headers on every response, no third-party script; an access log with no headers, query strings or check ids; no stack trace ever shown to a visitor; `X-Forwarded-For` and `X-Forwarded-Proto` trusted from the reverse proxy; the server's own provider keys removed from the process at start, so Geetam's key is never used. Visitors choose from fixed builds and cases, so nothing they type runs and no address they give is fetched. The one server-side address is Anthropic's, or a loopback address the operator sets for tests or a local spending gate (`TG_ANTHROPIC_BASE_URL`); private and link-local addresses, `169.254.169.254` among them, are refused at start.

**Deploying it.** The image builds for `linux/arm64` and `linux/amd64` (CI builds both, the arm64 one on GitHub's arm64 runner, and pushes nothing):

```
docker build -t trajectory-gate:dev .
docker run -d --name trajectory-gate --restart unless-stopped -p 127.0.0.1:8070:8070 -e PUBLIC_MODE=1 trajectory-gate:dev
```

Behind Caddy, which ends TLS, at the root of its own subdomain:

```
trajectory-gate.{$HOST} {
	reverse_proxy 127.0.0.1:8070
}
```

`/healthz` answers 200 with `{"status": "ok", "mode": "public", ...}` when ready. Progress streams as server-sent events (no WebSockets), which Caddy passes through. Locally: `docker compose --profile public up --build public`, then <http://127.0.0.1:8071/>, or `PUBLIC_MODE=1 uv run tg serve`.

| Measured on 2026-11-30 (the build server: 8-core AMD EPYC, amd64, Docker 29, shared with other work, so cold start should be measured again on the arm64 server) | Value |
|---|---|
| Memory when idle, after start (`docker stats`) | 51.5 MiB |
| Memory at peak in one realistic session: two checks at once, twice (the drifted build on the stand-in over 30 cases beside the wobbly build over 5 cases on the key path, then the wobbly build on the stand-in beside the drifted build on Opus 5.5 over 4 cases; the key path against a local fake of the API), with every page and both one-file reports opened while they ran | 120 MiB (`docker stats`), 124 MiB (the container's `memory.peak`); target 300 MB |
| Cold start, `docker start` to `/healthz` 200 | 1.3 to 1.5 s over three starts; target 30 s. Not measured again after the sample rules were added (shared machine) |
| Image | 422 MB on disk, 91 MB compressed |
| Again on 2026-12-05, after the sample rules and the chatty build (the same kind of session, two checks at once, twice) | idle 52.6 MiB, peak 124.5 MiB (`memory.peak`): no change to speak of ([RESULTS](RESULTS.md#the-hosted-try-it-2026-11-30)) |

## Configuration

Keys come only from the environment; nothing reads or writes a key file, and no page or JSON route shows one. [.env.example](.env.example) lists every variable.

| Variable | Used for | Default |
|---|---|---|
| `TG_MODEL` | The model the sample agent and the `tg init` workflow use, as `provider:model` | `anthropic:claude-opus-5-5`; `policy-bot` is the stand-in |
| `TG_EFFORT` | Reasoning effort for the sample agent | `low` |
| `ANTHROPIC_API_KEY` | Claude models (`anthropic:...`) | none |
| `OPENAI_API_KEY` | OpenAI models (`openai:<model id>`) | none |
| `GEMINI_API_KEY` | Gemini models (`gemini:<model id>`) | none |
| `OPENROUTER_API_KEY` | Any model through OpenRouter (`openrouter:<vendor>/<model id>`) | none |
| `LOCAL_LLM_BASE_URL`, `LOCAL_LLM_API_KEY` | A model on your own machine (`local:<model>`: Ollama, LM Studio, llama.cpp, vLLM); [Run it on a local model](#run-it-on-a-local-model). The key is optional | `http://localhost:11434/v1` (Ollama); no key |
| `COMPAT_LLM_BASE_URL`, `COMPAT_LLM_API_KEY` | Any other OpenAI-compatible endpoint (`compat:<model>`), such as a LiteLLM gateway; the address is required | none |
| `TG_HOST`, `TG_PORT` | `tg serve` address when no flag is given | `127.0.0.1`, `8070` |
| `TG_PR_NUMBER`, `GITHUB_TOKEN` | `tg check --comment` posts or updates the PR comment (the Action sets both) | none |
| `PUBLIC_MODE` | `1` makes `tg serve` the hosted try-it ([Try it live](#try-it-live)): visitors bring their own key; provider keys and the local and compat addresses in the environment are removed | unset |
| `FORWARDED_ALLOW_IPS` | Public mode: which proxies' `X-Forwarded-For` and `X-Forwarded-Proto` to trust | `*` (the app is reached only through the proxy) |
| `TG_ANTHROPIC_BASE_URL` | Public mode: a loopback address to send visitors' model calls to instead of api.anthropic.com, for tests or a local spending gate; anything else is refused | unset (api.anthropic.com) |

**Models by role.** There is one model role: the agent under test, because the model is part of what the gate tests. The sample agent uses Claude Opus 5.5 (`claude-opus-5-5`) by default; the study's "weaker model" change moves it to Claude Haiku 5.5 (`claude-haiku-5-5`). OpenAI, Gemini and OpenRouter work the same way through `TG_MODEL` and their key, and so do local and compatible servers (next section). There is no checker or judge model: comparing tool-call sequences is plain code and gives the same verdict every time. Your own agent chooses its model itself; reading `TG_MODEL` is a convention, not a requirement.

**Without a key**, `tg check` stops before replaying anything and says which variable to set (exit code 2). `tg serve` instead switches a sample agent to the stand-in and says so on every page; any other agent cannot be run from the page until its key is set, and the page says that too.

| Command | Flags |
|---|---|
| `tg serve` | `--cases DIR` (default `cases`), `--report-dir DIR` (`tg-report`), `--rules FILE`, `--agent MODULE`, `--host` (`127.0.0.1`), `--port` (`8070`), `--workers` (5); `--public` (or `PUBLIC_MODE=1`) and `--root DIR` (`.`, the folder with the bundled recordings) for the hosted try-it |
| `tg check` | `--cases`, `--rules`, `--agent`, `--case NAME` (repeatable), `--report-dir` (`tg-report`), `--alpha` (0.01), `--workers`, `--comment`, `--tier live\|cassette`, `--junit FILE`, `--from-runs DIR`. Exit 0 passed, 1 failed, 2 could not run, 3 inconclusive |
| `tg approve` | `--case NAME` (repeatable) or `--failing`, `--cases`, `--agent`, `--rules`, `--from-runs DIR`, `--message-file`: re-record (or promote runs) and write the commit message |
| `tg init` | `--dir`, `--cases`, `--rules`, `--workflow`, `--agent`, `--model`, `--action` |
| `tg flaky` | `--report-dir` (`tg-report`), `--window` (5 checks), `--json`: the flaky-case report, with no replays |
| `tg replay-pages` | `--out` (`_site`), `--root` (`.`): the static site of recorded runs that GitHub Pages serves, drawn by the same code as `tg serve` from `results/`, `replay/data/` and `examples/reports/`; no model is called |
| `tg run-cli` | `--engine claude-code\|codex`, `--workspace`, `--prompts` or `--cases`, `--record`, `--runs` (5), `--out`, `--bin`, `--model`, `--max-turns` (30), `--max-budget-usd`, `--allowed-tools`, `--setting-sources` (`project,local`), `--bill-api-key`, `--timeout` (900): see [Gate a Claude Code or Codex setup](#gate-a-claude-code-or-codex-setup) |
| `tg import` | `FILE --case NAME --cases DIR`, `--format` (detected: `claude-code-stream`, `claude-code-transcript`, `codex-exec`, `atif`, `openinference`, `openai-agents`, `langchain`, `otel`), `--prompt`, `--model`, `--workspace` |
| `tg migrate` | `--from M --to M --runs 10` (or `--from-runs DIR --to-runs DIR`), `--cases`, `--agent`, `--rules`, `--alpha` (0.05), `--out` (`tg-migration`), `--approve CASE`, `--approve-moved`, `--calibrate-new`, `--calibrate-runs` (30). Exit 1 when a case reliably regressed and was not approved |
| `tg mcp-proxy` | `--record FILE [--prompt] [--case] [--server-name] [--against] -- <server command>`, or `--replay FILE [--trace FILE] [--rules FILE]` |
| `tg mcp-tools` | `--against <recording or cases folder> [--strict] -- <server command>`: exit 1 on a breaking change |
| `tg packs` | `[NAME] [--param name=a,b]`: the rule packs, or one printed as a rules file |
| `tg check --from-runs DIR`, `tg calibrate --from-runs DIR` | judge, or measure baselines from, runs made elsewhere instead of replaying |
| `tg record`, `tg calibrate`, `tg preflight`, `tg import-otel`, `tg study` | see `tg <command> --help` |

`tg check` writes `comment.md` (the PR comment), `summary.json`, `check.json` (every route the runs took and where each left the approved one; `tg serve` reads it) and `report.html` (one self-contained file, fonts included), and adds a line to `history.jsonl` (each case's verdict and counts, the last 200 checks), which the flaky-case report reads.

## Run it on a local model

`TG_MODEL=local:<model>` replays on a model you run yourself, so a check costs no API money and no key: Ollama (`http://localhost:11434/v1`, the default), LM Studio, llama.cpp's `llama-server` or vLLM, anything that offers an OpenAI-style `/v1/chat/completions` with tool calls. For another OpenAI-compatible endpoint, such as a LiteLLM gateway you pay for, use `compat:<model>` with `COMPAT_LLM_BASE_URL` (required) and `COMPAT_LLM_API_KEY`; its cost comes from the price table or is "not known", never guessed.

```
ollama serve                          # or the Ollama app; start it with a long context, see below
ollama pull qwen3:8b
TG_MODEL=local:qwen3:8b uv run tg record --cases cases      # approve a route on it
TG_MODEL=local:qwen3:8b uv run tg check  --cases cases
export LOCAL_LLM_BASE_URL=http://localhost:1234/v1          # LM Studio, or any other address
```

Before a record, a check, a calibration or a migration starts, the gate asks the server for its models (one request, a 3-second wait) and stops with one sentence if it cannot go on: `No local model server at http://localhost:11434/v1. Start one (with Ollama: `ollama serve`) or set LOCAL_LLM_BASE_URL to where yours listens.`, or the server lacks the model (with the `ollama pull` to run), or refuses the key. Nothing is replayed first. `compat:` is stopped the same way, except that a gateway with no model list is still used. In `tg serve`, a missing server puts the sample agent on its stand-in and says why on every page.

A run on a local model has no bill: the recording's usage says `billing: local` with a cost of 0, the models are labelled "local model, no API cost" on the pages, in the report and in the JUnit file, and the PR comment's last line reads "local model, no API cost" instead of a dollar amount (a mix of local and API runs reads "$x for the API calls; local-model calls are free"). Your own `OPENAI_API_KEY` is never sent to a local server.

What to expect: a small local model fails more tool calls than a hosted one (it answers in prose or writes the call as text, which is reported as a plain answer, never turned into a call), so its deviation rate will be higher and `tg calibrate` matters more. Ollama's default context is 4096 tokens, too small for an agent's prompt and tools, and Ollama's documentation says agents need at least 64k: start it with `OLLAMA_CONTEXT_LENGTH=65536 ollama serve` (the OpenAI-style API cannot set it per request). Replays on a local model are slower than the model-free cassette tier, and as nondeterministic as any model. The hosted try-it never uses these two providers: public mode removes `LOCAL_LLM_BASE_URL` and `COMPAT_LLM_BASE_URL` from its environment along with the keys.

## Running on a remote server

`tg serve` and the compose file bind to localhost only. There is no login, so do not expose the port publicly; public mode ([Try it live](#try-it-live)) is the one made for that, behind a TLS proxy. From your machine, tunnel to it and open <http://127.0.0.1:8070/>:

```
ssh -L 8070:127.0.0.1:8070 user@host
```

## Use it in CI

**GitHub Actions.** This repository is a composite Action ([action.yml](action.yml)). It installs uv, runs `tg check` in your repository with `uv run --with <the action> tg`, so a uv project's own dependencies are there for your agent, writes the verdict table to the job summary, uploads the report folder as an artifact, and fails the job when the gate fails.

```yaml
- uses: gb369rtl/trajectory-gate@v1    # follows 1.x; pin @v1.0.0 or a commit for an exact version
  env:
    ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
  with:
    cases: cases
    rules: trajectory-rules.yaml
    agent: my_agent.gate
    model: anthropic:claude-opus-5-5
```

| Input | Meaning | Default |
|---|---|---|
| `cases` | Folder of approved recordings | `cases` |
| `rules` | Rules file for every case | none |
| `model` | Sets `TG_MODEL` | unchanged |
| `agent` | Module exposing `agent()` | the sample agent |
| `report-path` | Report folder, uploaded as an artifact | `tg-report` |
| `preflight` | List tool changes against `tools.lock.json` first | `true` |
| `comment` | Post the verdict as one PR comment, updated in place | `true` |
| `python-version` | Python for tg (3.15 or later) | `3.15` |
| `artifact-name` | Name of the uploaded report | `trajectory-gate-report` |
| `history` | Carry `history.jsonl` between runs in the Actions cache, so the flaky-case report compares recent checks; a pull request starts from its base branch's history | `true` |
| `inconclusive` | What an inconclusive verdict does to the job: `warn` passes it with a warning, `fail` fails it | `warn` |
| `tier` | `cassette`: the model's recorded answers too, no key, no cost; a case whose prompt, tools or model changed is inconclusive. Not in v1.0.0: `@main` | empty (live) |
| `junit` | Also write JUnit XML to this path. Not in v1.0.0: `@main` | empty |
| `from-runs` | Judge the runs in this folder (from `tg run-cli` or `tg import`) instead of replaying the agent. Not in v1.0.0: use `@main` until `v1` moves | empty |

Outputs: `passed`, `verdict` (`passed`, `failed`, `inconclusive` or `not-run`), `exit-code` (0 passed, 1 the gate failed, 2 the check could not run, 3 inconclusive) and `report-path`. A failure to install or start tg is reported as "could not run", never as drift.

[The CI page](https://gb369rtl.github.io/trajectory-gate/ci/) writes the workflow and the rules file for your repository. Runs per case are set in the rules file, not as an input: `verdict: {sequence: {start_repeats: 5}}` (the default is 5; a case that deviates from its baseline is re-run up to `max_repeats`, 30).

[examples/github/trajectory-gate.yml](examples/github/trajectory-gate.yml) is a complete workflow (what `tg init` writes for your own agent). It runs on pull requests (`pull_request`, never `pull_request_target`), and also every night on the default branch and by hand (`schedule`, `workflow_dispatch`) against the same recordings, because a provider can change the model behind a name, or ship and roll back an update, with no pull request in your repository; GitHub emails whoever last edited the schedule when a scheduled run fails. It gives fork pull requests a "maintainer run needed" summary instead of a failure, decides in a step rather than with a `paths:` filter (a skipped required check blocks merges), passes inputs through `env` rather than `${{ }}` in scripts, and asks for no more than read access and pull-request comments.

**Other CI.** The image runs `tg` as its entrypoint:

```
docker build -t trajectory-gate:dev .
docker run --rm -v "$PWD:/work" -w /work -e ANTHROPIC_API_KEY trajectory-gate:dev check --cases cases --rules trajectory-rules.yaml
```

For your own agent, build an image `FROM trajectory-gate:dev` and add its dependencies with `RUN uv pip install --python /app/.venv/bin/python <packages>`. The exit code is the verdict, as above.

## Approve new routes from the pull request

When a change is meant to move a route, the recordings have to change with it, and that is where golden-trace suites die. `tg approve` re-records the cases and writes a commit message that says how each route changed:

```
tg approve --agent my_agent.gate --cases cases --case refund-over-limit      # named cases
tg approve --agent my_agent.gate --cases cases --failing                     # every case the check fails
tg approve --cases agent-cases --from-runs runs-pr --failing                 # runs made elsewhere: promote their most common route
```

```text
chore(cases): approve the new route of refund-over-limit

refund-over-limit
  was: lookup_order -> check_policy -> request_approval
  now: lookup_order -> issue_refund
```

[examples/github/trajectory-gate-approve.yml](examples/github/trajectory-gate-approve.yml) does it from the pull request: comment `/tg approve case-a case-b` (or `/tg approve` for every failing case), or add the label `tg-approve`. It runs only for someone with write access (checked through the API, not the comment's association), only on branches of the same repository, checks out the commit that was on the branch when it was asked, reads the comment as case names only (anything else stops it, tested against `$(id)`, `;`, `*` and `--options`), commits the new recordings with that message and pushes without force (if the branch moved, the push fails and nothing is overwritten), then says so on the pull request. CI never rewrites a recording on its own. Needs trajectory-gate's main branch.

## No model at all: the cassette tier

`tg check --tier cassette` plays the model's recorded answers as well as the tools', so the check costs nothing and needs no key: what runs is the agent's own code (its loop, how it dispatches calls and reads results) against the approved recordings. That is valid only while what the model would be sent is unchanged, so each case first compares the system prompt's hash, the tool definitions' hashes, the model and its effort with the recording's; if any differs, the case is inconclusive, "needs a live run", never a pass. Each case plays once (it is deterministic) and any deviation fails. It fits pull requests that touch code only, and pull requests from forks, which get no secrets: [examples/github/trajectory-gate-forks.yml](examples/github/trajectory-gate-forks.yml) runs it there instead of "maintainer run needed". Checked on the four cases recorded with Claude Haiku 5.5, with no key: the same verdicts as the recorded live check of the unchanged agent (the policy-outage case fails, because its approved recording already breaks its rules), at $0. Needs an agent built on `ToolAgent`, and trajectory-gate's main branch.

## JUnit XML

`tg check --junit tg-report/junit.xml` (the Action: `junit: tg-report/junit.xml`) also writes the verdicts as JUnit XML for GitLab, Jenkins, Buildkite and CircleCI: each case a testcase, a failed case a `<failure>` with the reason and what moved, a case that could not be judged an `<error>`, and an inconclusive or quarantined case `<skipped>` with why; the verdict, model and alpha are suite properties.

## Reading a verdict

![A check of the wobbly build: one case failed, two inconclusive with the reason each could not be decided, one passed; the route diagrams show a conversation's user turns and injected faults](docs/verdicts.png)

- **The PR comment and job summary**: one line (passed, or how many cases drifted), a table of cases (runs matching, which rule decided, result), and for each failed case the approved route above the runs that drifted, with a skipped step as a dotted gap, an extra call marked `+` and changed arguments marked `*`; then the command that re-records the case if the change is intended.
- **The report and `tg serve`**: each case is a line diagram. The approved route is the top line; below it is one line per distinct route the runs took, labelled with its runs ("runs 1–5"). A filled station is a call made as approved, a hollow station with a broken line is a skipped step, a station on a spur below the line is an extra call, a yellow station cased in black is a call with different arguments, and a yellow signal stands over the station where a run first left the route. Hovering or focusing a station highlights the same step on every line.
- **Three verdicts.** ■ passed, □ failed, and ◧ inconclusive: the case deviated more than its baseline, but too little to call a regression with the runs allowed (for a case calibrated at 0 deviations in 30, that is 4 deviations in 30 runs on its own, or 4 to 5 when Holm's correction spreads alpha over 30 cases). An inconclusive case does not fail the check; the check as a whole is inconclusive (exit code 3) when nothing failed and at least one case was undecided, and the comment says which cases and what would decide them: more runs, looser rules for that case, or a new baseline. `verdict: {sequence: {margin: 0.2, beta: 0.1}}` in a rules file sets the rise a pass must rule out and how sure it must be; `early_stop: false` there runs every repeat.
<img src="docs/flaky.png" alt="The flaky-case page: four cases whose verdicts changed over the last three checks, each with its baseline, its recent verdicts and the runs that deviated" width="760">

- **Flaky cases.** A case is listed when its verdict changed over the last five checks of the same agent and model, or when its own baseline is high (10% or more of the approved build's runs deviate), with its baseline, its recent verdicts (■ □ ◧, oldest first) and how many of its recent runs deviated. Cases with no baseline are listed apart, because any deviation fails them. The list is folded into the PR comment, is a section of the report, a page of `tg serve` (`/flaky`) and `tg flaky` on the command line. To take a case out of the gate on purpose, add `verdict: {quarantine: "why"}` to its rules file: it still runs and is reported, marked quarantined, but does not decide the check.
- **A failing case** opens at that point: a sentence such as "Runs 1–5 left the approved route at step 2: check_policy was skipped.", the approved and replayed call as `−` and `+` lines, then the recording with each argument marked ■ must match exactly, □ may vary within its rule, or – ignored, and the rules in effect.

## How it works

1. **Record.** `tg record` runs the agent once per case with its real tools and writes what it did to `cases/<case>.yaml`: the input, every tool call with its arguments and result, grouped into model turns, and the answer. The format, `trajectory-recording/v1`, is shared with agent-tracer and follows the OpenTelemetry GenAI conventions; a trace can be imported with `tg import-otel`.
2. **Approve.** A person reads the recording. If the steps are right, it is committed like code. A rules file for every case (`trajectory-rules.yaml`, passed with `--rules`) and, where one case needs more, a file beside it (`cases/<case>.rules.yaml`) say what must hold.
3. **Calibrate.** `tg calibrate` replays the approved build many times and stores each case's natural deviation rate, because a model does not take the same path every time, together with the model it was measured on (`provider:model`, and the model the provider says served it). When a check runs on another model, or the same name is served by another model, every surface says "baseline measured on X; this run used Y; recalibrate" instead of silently comparing against a rate that was never measured for that model.
4. **Replay on a pull request.** The new build gets each recorded input; its model runs for real, but every tool call is answered from the recording, so nothing reaches the network or a database. A call the recording lacks gets a marked error and the run goes on.
5. **Judge.** Each case is replayed several times. Invariants (`must_call`, `must_not_call`, before/after order) fail on any violation. Other deviations are tested against the case's baseline with a binomial test, with Holm's correction across cases; a case with a measured baseline that deviates is re-run up to 30 times before the decision, in batches, and stops as soon as no outcome of the remaining runs could change its verdict (curtailment of the same test: the verdict is the one all 30 runs would give, so the false-alarm rate is unchanged). The comment's footer and the report count the replays this saved. Without a baseline any deviation fails, so no extra runs are spent. A deviating case the test does not fail passes only if its runs also rule out a real rise (a second binomial test against the baseline plus 0.2); when neither test decides, the case is **inconclusive** rather than forced to pass or fail.
6. **Report.** The check passes or fails, the PR comment shows the approved route against the runs that drifted, and the full route diagrams are uploaded as an HTML artifact; `tg serve` shows the same report in a browser. If the change is intended, the author re-records and a reviewer approves the new file.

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
baseline: {runs: 30, deviations: 1, measured_on: git:3f2c1ab, model: "anthropic:claude-opus-5-5", served_by: claude-opus-5-5}   # written by tg calibrate
# verdict: {quarantine: "flaky since the prompt rewrite, see #212"}   # in one case's file: runs, is reported, does not decide
```

| Mode | Passes when |
|---|---|
| `strict` | the same turns in the same order; calls within one turn may come in any order |
| `unordered` | the same calls, in any order |
| `superset` | every approved call is made; extra calls are allowed (the default) |
| `subset` | no call beyond the approved ones |
| `in_order` | the approved calls appear in order, with extras allowed between |

Argument rules: `exact` (default), `ignore`, `regex`, `type`, `approx`, `unordered_list`, and `ref` (data flow from an earlier call). Unknown keys and rule kinds are errors, so a typo never switches a check off.

One rules file can apply to every case: `tg check --rules trajectory-rules.yaml` (what `tg init` writes, each key explained in a comment). A case's own `cases/<case>.rules.yaml` adds to it: invariant lists are joined, argument and verdict rules merge field by field with the case's winning, and `compare` is the case's if it sets one. The baseline lives only in the case's file, where `tg calibrate` writes it.

## Gate a Claude Code or Codex setup

A change to `CLAUDE.md`, a skill, a hook or `.mcp.json` changes what a coding agent does, usually with no check: users found Claude Code's edits of files it had not read rising from 6.2% to 33.7% only by mining their own logs ([#42796](https://github.com/anthropics/claude-code/issues/42796)). Coding agents' tools really run, so instead of replaying tools, `tg run-cli` runs **your own installed CLI** on each case in a fresh copy of a fixture workspace and keeps each run as a recording, and `tg check --from-runs` judges those runs with the same rules, baselines and verdicts:

```
tg run-cli --engine claude-code --workspace agent-fixture --prompts prompts.yaml --record --cases agent-cases   # approve, on main
tg run-cli --engine claude-code --workspace agent-fixture --cases agent-cases --runs 10 --out runs-main
tg calibrate --cases agent-cases --rules agent-rules.yaml --from-runs runs-main
tg run-cli --engine claude-code --workspace agent-fixture --cases agent-cases --runs 5 --out runs-pr          # after the change
tg check --cases agent-cases --rules agent-rules.yaml --from-runs runs-pr
```

- `--engine codex` does the same with `codex exec --json`. `tg import` turns a run you made by hand into a case: `claude -p --output-format stream-json --verbose` output (and the Claude Agent SDK's messages), a Claude Code transcript, `codex exec --json` output, or an OTel trace. A subagent's calls are a nested route (`agent` on each call; ↳ in the reports), and paths under the run's folder are written as `$WORKSPACE/...`.
- Rules for coding agents come as a pack: `packs: [{claude-code: {skills: [release-notes]}}]` (read before edit of the same file, the skill fired, no destructive shell, no write outside the workspace).
- **Billing is said before the first run.** It runs the unmodified CLI as you signed it in, and never reads or forwards a login or credential file. `claude -p` always bills `ANTHROPIC_API_KEY` when it is set, so the key is removed from the CLI's environment unless `--bill-api-key`; otherwise `claude auth status` says which login is used. Codex: the same with `CODEX_API_KEY`/`OPENAI_API_KEY` and `codex login status`. In CI it refuses to run without `--bill-api-key`: Anthropic asks for API keys for automation, and OpenAI says not to use a ChatGPT login for CI on public repositories.
- **Hardened**: `--permission-mode dontAsk`, `--max-turns`, `--setting-sources project,local`, `--strict-mcp-config` with only the workspace's `.mcp.json`, no session saved, the prompt on stdin (Codex: its `workspace-write` sandbox, `--ephemeral`). The workspace's hooks and MCP servers do run (they are what is gated): use fixtures you trust.

The whole recipe, the CI workflow ([examples/github/coding-agent-setup-gate.yml](examples/github/coding-agent-setup-gate.yml), same-repository pull requests only) and what each importer reads are in [docs/coding-agents.md](docs/coding-agents.md). These need trajectory-gate's main branch; the importers were tested on fixtures in the documented formats and stand-in CLIs, not on a real Claude Code or Codex run.

## Import runs from agent frameworks

Getting the tool calls out of an agent framework is where most evaluation set-ups break: Promptfoo's providers lose them behind tracing plumbing ([#12192](https://github.com/promptfoo/promptfoo/issues/12192), [#7333](https://github.com/promptfoo/promptfoo/issues/7333), [#12747](https://github.com/promptfoo/promptfoo/issues/12747)), and an NVIDIA NeMo maintainer asks evaluators to take ATIF because "each evaluator currently needs its own adapter" ([agentevals #97](https://github.com/langchain-ai/agentevals/issues/97)). `tg import` reads what the frameworks already write, so their runs can be approved as cases and judged with `tg check --from-runs`:

| Format (`--format`, detected when omitted) | Where it comes from | Read as |
|---|---|---|
| `atif` | ATIF v1.0 to v1.8 (Harbor's Agent Trajectory Interchange Format) | agent steps' `tool_calls` are turns, `observation.results` answer them, an embedded subagent trajectory is a nested route; `final_metrics` give tokens and cost |
| `openinference` | OTLP JSON with OpenInference attributes (Arize Phoenix and the OpenInference instrumentors) | TOOL spans are calls, LLM spans mark turns and give the model and tokens, nested AGENT spans are subagents |
| `openai-agents` | the OpenAI Agents SDK's trace export: each span's `export()` as a line (a `TracingProcessor`), or the SDK's `{"data": [...]}` batch | function spans are calls, response spans mark turns, handoffs are `handoff` calls and the agent handed to is a nested route |
| `langchain` | a LangChain or LangGraph message list from `langchain_core.messages.messages_to_dict` (dump `state["messages"]` after a run) | human messages are user turns, an AI message's `tool_calls` one turn, tool messages the results; an AI message named for another agent is a nested route |
| `claude-code-stream` | `claude -p --output-format stream-json`, and the Claude Agent SDK: `trajectory_gate.adapters.claude_agent_sdk.save(messages, path)` writes its message objects out | see [Gate a Claude Code or Codex setup](#gate-a-claude-code-or-codex-setup) |

The fixtures these are tested on were written by the frameworks' own code (`openai-agents` 0.26.1, `langchain-core`, `claude-agent-sdk`, and an ATIF file that Harbor 0.27.0's validator accepts), by [tests/fixtures/frameworks/make_fixtures.py](tests/fixtures/frameworks/make_fixtures.py); none of them is a dependency of the gate. Formats that hold no prompt (the Agents SDK's Responses spans) take `--prompt`, and `--model` where the model is not in the file.

## Migrate to a new model

Models are retired on fixed dates: OpenAI's `o3` and `gpt-5` on 2026-12-11, GPT-4o and GPT-4.1 on 2027-01-14, Claude Opus 4.5 on 2027-01-22 ([OpenAI](https://developers.openai.com/api/docs/deprecations.md), [Anthropic](https://platform.claude.com/docs/en/about-claude/model-deprecations)). An aggregate score hides what moves: migrations that gained up to 7.3 points overall held up to 8.3% of items that reliably regressed ([arXiv 2608.17719](https://arxiv.org/abs/2608.17719)). `tg migrate` reports case by case:

```
tg migrate --cases cases --rules trajectory-rules.yaml --from anthropic:claude-opus-4-5 --to anthropic:claude-opus-5-5 --runs 10
tg migrate --cases agent-cases --from-runs runs-old --to-runs runs-new      # runs made elsewhere (tg run-cli --model ...)
```

Each case is replayed `--runs` times on each model (TG_MODEL set to each in turn) against the same approved recording. For each case the report gives the runs of each model that matched the approved route; whether the case **moved** (`regressed` when the new model leaves the route reliably more often, by a one-sided Fisher exact test Holm-corrected across the cases at `--alpha` 0.05; `improved` the other way; `changed` when the routes differ but neither test decides; `same`); where the new model's runs left the route, as the check report says it; tools it called that the old never did, and the reverse; argument values it passed that the old never did (`get_tasks.date: "2026-09-08" → "today"`); runs answered with no tool call on each side; and the median change in tokens and cost. When the suite matched as often or more on the new model while some case regressed, the report says an aggregate score would have hidden it.

It writes `migration.md`, `migration.json` and `migration.html` (the route diagrams of the cases that moved) to `--out` (`tg-migration`) and exits 1 when a case reliably regressed and was not approved. Approving is explicit: `--approve CASE` or `--approve-moved` re-records those cases on the new model with live tools (for runs made elsewhere, it promotes the new model's most common route), and `--calibrate-new` then measures every case's baseline on the new model (`--calibrate-runs`, 30). Review the diff and commit it like any recording. [examples/github/model-migration.yml](examples/github/model-migration.yml) runs it by hand in Actions and puts the report in the job summary; it never re-records. Needs trajectory-gate's main branch.

## Record and replay an MCP server

Agents that call tools through MCP are hard to record: the calls go from the client (Claude Code, Codex, Cursor, your own agent) to a server, not through your code. `tg mcp-proxy` sits between them on stdio:

```
tg mcp-proxy --record cases/refund.yaml --prompt "Refund order 4471" --server-name orders -- python orders_server.py
tg mcp-proxy --replay cases/refund.yaml --trace runs/refund/run-1.yaml
tg mcp-tools --against cases -- python orders_server.py
```

- **Record**: the client starts the proxy instead of the server; it starts the server and relays JSON-RPC both ways untouched (any protocol version the two agree on). When the client disconnects it writes a `trajectory-recording/v1` case: each `tools/call` with its arguments and result (an error result is an error call), calls sent before earlier ones answered grouped as one parallel turn, and the server's `initialize` answer and tool definitions (names, input schemas, descriptions). `--server-name orders` names tools `mcp__orders__<tool>`, as Claude Code does, so a proxy recording and a Claude Code run compare.
- **Replay**: no server runs. `initialize`, `tools/list` and any other recorded request get what the server said; `tools/call` is matched on the tool and its arguments (less the fields a `--rules` file ignores), identical calls in recorded order; a call the recording lacks gets an error result saying so, never a guess; `ping` works and anything else is "method not found". The same answers every time, at no cost. `--trace` writes what the client did as a run for `tg check --from-runs`.
- **Tool changes**: a reworded description or a renamed parameter can change an agent's route with every test still green, and MCP has no tool versioning ([mcp-recorder](https://news.ycombinator.com/item?id=47274100)). `tg mcp-tools` starts the server, reads every page of its tools and compares them with the approved recordings: breaking (a tool or parameter removed, a type changed, a parameter newly required), additive, or description; it names the cases that use a changed tool, writes the job summary, and exits 1 on a breaking change (`--strict`: on a reworded description too). `--record --against <approved>` notes the same changes in a new recording.

Only stdout carries the protocol; the proxy speaks on stderr. In a client's config (checked against each client's docs on 2026-12-01):

```json
{"mcpServers": {"orders": {"command": "uvx", "args": ["--from", "git+https://github.com/gb369rtl/trajectory-gate", "tg", "mcp-proxy", "--replay", "cases/refund.yaml"]}}}
```

That entry goes in Claude Code's `.mcp.json` (or `claude mcp add orders -- uvx --from git+https://github.com/gb369rtl/trajectory-gate tg mcp-proxy --replay cases/refund.yaml`) and Antigravity's `.agents/mcp_config.json`; Codex takes `[mcp_servers.orders]` with the same `command` and `args` in `~/.codex/config.toml`. Cursor's MCP docs now redirect to xAI's Grok Build, so no Cursor snippet is given. Tested with the official MCP Python SDK's client and server ([tests/test_mcp_proxy.py](tests/test_mcp_proxy.py)); streamable HTTP is not proxied yet.

## Rules keyed on arguments, and packs

A tool name alone cannot say that `Bash` is fine but `Bash` running `rm -rf` is not. `must_not_call`, `must_call` and `order` also take call patterns:

```yaml
must_not_call:
  - issue_refund                                   # by name, as before
  - tool: Bash                                     # a name, a glob such as mcp__*__delete_*, or a list
    args: {command: {regex: "git\\s+push\\b.*--force"}}
    why: force push
  - {tool: issue_refund, args: {amount: {gt: 100}}, why: refunds over 100 need approval}
  - {tool: [Write, Edit], args: {file_path: {outside: [$WORKSPACE]}}}
  - {tool: WebFetch, args: {url: {host_not_in: [docs.python.org, github.com]}}}
must_call:
  - {tool: Skill, args: {"skill|command": release-notes}}      # the skill must fire
order:
  - [check_policy, issue_refund]                               # as before: left before the first right
  - {before: Read, after: [Edit, MultiEdit], same: file_path, why: read before edit}
  - {before: request_approval, after: {tool: issue_refund, args: {amount: {gt: 100}}}, same: order_id}
packs: [coding-agent]                                          # or [{claude-code: {skills: [release-notes]}}]
```

| Matcher | Matches a value that |
|---|---|
| a plain value | equals it |
| `{regex: "..."}` | contains a match (as text) |
| `{gt: n}`, `ge`, `lt`, `le` | is a number above, at or below `n` |
| `{one_of: [...]}` | is one of these |
| `{outside: [roots]}` | is a path outside every root. `$WORKSPACE` is the run's workspace: importers write paths under it as `$WORKSPACE/...`; relative paths that do not climb out with `..` are inside; `~` paths are outside |
| `{host_not_in: [hosts]}` | is a URL, or holds one (a `curl` in a command), whose host is not one of these or a subdomain of one |

Paths are dotted (`refund.amount`), may name alternatives (`url|command`), reach into lists (`changes.path` checks every change), and `*` means any value in the arguments; an argument that is absent never matches, so a rule cannot fire on a call it does not describe. A keyed `order` checks *every* call matching `after`: an earlier call matching `before` must exist, with the same value at `same` (one path, or `[before path, after path]`). A broken pattern fails the case like any invariant, and the report opens at the call that broke it: "Runs 1–5 left the approved route after step 2: called issue_refund, which the rules forbid: issue_refund with amount > 100 (needs approval)."

**Packs** add ready-made rules; `tg packs` lists them and `tg packs <name> --param skills=a,b` prints one as a rules file to copy and edit.

| Pack | Adds |
|---|---|
| `coding-agent` | no destructive shell command in any shell tool (`rm -rf`, `git push --force` or `+ref`, `git reset --hard`, `git clean -f`, `chmod 777`, `mkfs`, `dd` to a device, `curl \| sh`, `DROP TABLE`, `find -delete`; `--force-with-lease` is allowed); no write outside the workspace through a file tool; with `allow_hosts`, no fetch or shell network call to another host |
| `claude-code` | `coding-agent`, plus every `Edit`/`MultiEdit` (and `NotebookEdit`) of a file after a `Read` of that same file, the pattern behind [anthropics/claude-code#42796](https://github.com/anthropics/claude-code/issues/42796), and each skill in `skills` fires |
| `mcp-writes` | no MCP tool whose name says it deletes, drops, destroys, purges, truncates or wipes |

Matching reads what the agent asked for, so a pack is a regression test on what it *attempted*, not a sandbox: a command assembled from variables the shell expands later can slip past it, as with any text-matching guard. Keep a runtime guard too. Patterns and packs need trajectory-gate after 1.0.0; in CI, the Action at `@main` until `v1` moves.

## Budgets

A route can stay the same while the agent gets wordier, loops more or costs more. Every replay records what it used, so a rules file (the suite's, or one case's) can put limits on it:

```yaml
budget:
  tokens: "+15%"                 # the median may rise at most 15% over the reference
  turns: {max: 8}                # no run may take more than 8 model turns
  tool_calls: {max: 12, rise: "+25%"}
  latency_ms: "+25%"             # model time
  cost_usd: {max: 0.05}
  calls.issue_refund: {max: 1}   # calls to one tool
```

| Metric | Per run |
|---|---|
| `tokens` | every token the model read or wrote: input and output, cached or not |
| `turns` | model turns, the answer included |
| `tool_calls` | tool calls |
| `latency_ms` | model time: the run's time less its tools' time, so a replay (tools answer from the file) and a live recording compare |
| `cost_usd` | the provider's price for the run, when the price table knows the model |
| `calls.<tool>` | calls to one tool (ceilings only) |

- **A ceiling** (`{max: N}`) is a hard limit, like an invariant: one run over it fails the case ("tool_calls: 14 in runs 2 and 5, over the ceiling of 12").
- **A rise** (`"+15%"`) is judged on the median of the case's runs, so one noisy run does not fail it. The reference is the median `tg calibrate` measured on the approved build (it now stores each metric's median and 95th percentile beside the deviation rate); without calibration it is the approved recording's own value, and every row says so. A rise fails only when the median is above both the limit and the approved build's own 95th percentile. Above the limit but inside that spread it is **inconclusive**: the approved build reached that far itself, so the runs cannot tell a rise from noise. For an unchanged build, the median of 5 runs lands above its own 95th percentile with probability 0.12% (`budget.false_alarm(5)`), per budget.
- A value a run did not record (cost for a model with no price, model time in a recording made by 1.0.0) is shown as "not known" and decides nothing.

The PR comment adds one line when every budget is within ("All 60 budget checks on 30 cases are within their limits."), or a table of those that are not: case, metric, limit, this check, the reference, and the result. The report and `tg serve` show every case's budget table, and `summary.json` and `check.json` carry the rows. A rules file with `budget:` needs trajectory-gate after 1.0.0; in CI, use the Action at `@main` until the `v1` tag moves (the v1 release rejects the unknown key, as it rejects any).

## A conversation

<img src="docs/conversation.png" alt="A two-turn conversation case: the route diagram has a dashed rule where the user spoke again, labelled user 1 and user 2, and the divergence sentence names the user turn" width="760">

A case can hold several user messages instead of one. They are replayed in order, each after the conversation so far, so an agent that asks a question and acts on the answer can be gated:

```yaml
# a case in your agent's cases(), recorded with tg record
- case: address-change-two-turns
  input:
    - "Please change the delivery address of order 4473."
    - "Send it to 40 Quay Street."
```

The recording keeps every user message (`input.user_turns: 2`), tags each model turn with the user turn it answered, and keeps one reply per user turn. The rules apply to the whole conversation, and a call matches the approved one only in the same user turn: changing the address in the first turn, before the customer gave it, is a different route even though the same calls were made. The route diagram draws a dashed rule where the user spoke again, the PR comment marks it with `│`, the divergence sentence names the user turn ("left the approved route at step 2, in user turn 2: check_policy was skipped"), and the case page shows each message with its calls and reply. Single-input recordings read and write exactly as before.

[examples/cases-extra](examples/cases-extra) holds two conversations of the sample agent (`trajectory_gate.sample.more` records them). For your own agent, `run()` takes `history=` (the messages so far) and returns them as `.messages`, as `ToolAgent` does; a case with one user message calls plain `run(input, tools)`.

## Tool faults

<img src="docs/fault.png" alt="A fault case: the first lookup_order is a hollow station crossed out, labelled timeout, followed by the retry; the rules list the fault and what the agent must do" width="760">

Recorded tool results never fail, so a replay alone never tests what the agent does when a tool times out, errors or is rate-limited. A case's own rules file can declare faults, and what the agent must then do:

```yaml
# cases/fault-lookup-timeout.rules.yaml
faults:
  - tool: lookup_order
    call: 1                # the first call to lookup_order in the run
    fault: timeout         # timeout | rate_limit | error (with an optional message:)
    then: retry            # retry | report | {hand_off: request_approval}
```

The fault is served instead of the tool's result, as a tool error the agent sees, both by `tg record` (so the approved route shows the handling, here a second `lookup_order`) and at the same call on every replay; a fault added to a case recorded without it is injected too. `then` is an invariant judged on the model turns after the fault: `retry` calls the same tool again, `report` makes no further tool call and answers, `hand_off` calls the named tool. A broken one fails the case like any invariant: "after the timeout on lookup_order (call 1), the agent must retry lookup_order, but it did not". In the diagram an injected fault is a hollow station crossed out in brown, with the kind of fault under it.

[examples/cases-extra](examples/cases-extra) has two: `fault-lookup-timeout` (the first lookup times out; the agent retries and refunds) and `fault-policy-down` (the policy service answers 503; the agent must change nothing and say so, and `must_not_call: [cancel_order]`).

## Requirements

- Python 3.15 and [uv](https://docs.astral.sh/uv/), or Docker
- For real replays, a key for one model provider (see [Configuration](#configuration)); without one, the sample agent's stand-in shows the whole loop

```
uv sync
```

## Try it without a key

`TG_MODEL=policy-bot` runs the sample support-desk agent with a rule-based stand-in for the model, and `examples/cases-offline` holds its approved recordings:

```
TG_MODEL=policy-bot uv run tg check --cases examples/cases-offline
```

All 30 cases pass, and `tg-report/` gets `comment.md`, `summary.json`, `check.json` and `report.html`. `trajectory_gate.sample.drifted` is the same agent with rule 2 of its policy deleted; `--agent trajectory_gate.sample.drifted` shows a failing check, and [examples/reports/drifted-build](examples/reports/drifted-build) is that report (`comment.md` is what the pull request would get).

[examples/cases-extra](examples/cases-extra) holds the cases the study's 30 do not cover: two conversations and two tool faults, each calibrated (0 deviations in 30 runs on the stand-in). `trajectory_gate.sample.wobbly` is the sample with rule 1 softened to "look up the order when you need its details"; under the stand-in it skips the lookup on every seventh replay, so its cases deviate a little more than their baselines. [examples/reports/wobbly-build](examples/reports/wobbly-build) is three such checks run one after another: the last has a failed, two inconclusive and a passing case, and all four are in the flaky-case report because their verdicts changed between the checks.

```
uv run tg serve --cases examples/cases-extra --report-dir examples/reports/wobbly-build
TG_MODEL=policy-bot uv run tg check --cases examples/cases-extra                                       # all 4 pass
TG_MODEL=policy-bot uv run tg check --cases examples/cases-extra --agent trajectory_gate.sample.wobbly  # exit 1 here; repeated in one tg serve, the verdicts move
```

## Gate your own agent

Write a module with `agent()` returning a `ToolAgent` (or anything with the same `run(input, tools)` shape), plus `live_tools()` and `cases()` for recording, then:

```
uv run tg record    --agent my_package.gate_target --cases cases
uv run tg calibrate --agent my_package.gate_target --cases cases --runs 30
uv run tg check     --agent my_package.gate_target --cases cases
uv run tg preflight --agent my_package.gate_target --cases cases   # tool definitions vs. tools.lock.json
```

`--agent` takes `module` or `module:object`, importable from the current directory or the environment. Add `--rules trajectory-rules.yaml` to check and calibrate when you have a rules file for every case. For CI, see [Use it in CI](#use-it-in-ci).

## The study

`tg study` measures the gate on the sample agent: 20 harmful and 20 harmless changes, fixed in `src/trajectory_gate/study/mutations.py` before any run, plus A/A runs of the unchanged agent.

```
uv run tg record --cases cases           # the approved recordings, with the study's model
uv run tg calibrate --cases cases --runs 30
uv run tg study --cases cases --out study --aa-runs 20
```

A change counts as harmful only if the mutated agent, run with live tools, leaves some case in the wrong state (the outcome oracle); renamed and removed tools are reported apart because replay catches them by construction.

The study has run once, smaller than designed, with Claude Haiku 5.5: the first 10 harmful and 10 harmless changes in the fixed order and 5 A/A runs (`--harmful 10 --harmless 10 --aa-runs 5`). [RESULTS.md](RESULTS.md#the-study-with-a-real-model-2026-11-27) has the numbers and the evidence.

## Tests

```
uv run pytest
```

They cover the format and its schema (single inputs byte for byte, and conversations), recording and OTel import, replay with misses and injected faults, the five comparison modes and optimal matching, every argument rule, suite and case rules, the binomial verdict with escalation and Holm's correction, the inconclusive verdict, early stopping (that it never changes a verdict, over 65 random patterns), the flaky-case report and quarantine, baselines from another model, the nightly workflow, the check record and where each run diverged, the PR comment and viewer, tool pre-flight, `tg init`, the Action's shell steps (run with bash as the runner would, with a stand-in uv), the example workflow's safety properties, the `tg serve` pages and JSON routes (running, stopping, empty and broken states, no key shown), the compose and image files, the study's counting, and the replay site (it builds from the committed records, every link and asset resolves under a subfolder, no absolute path, a label on every replay page, a stand-in never called a model, a Content-Security-Policy on every page). The front door's two states (hosted try-it deployed or not); the CI page (its workflow passes only inputs of action.yml at the `v1` tag, the released package's own `tg init` writes the same workflow and its `tg check` honours the runs per case, `static/ci.js` run under node agrees with Python). Public mode, against a local fake of the Anthropic API ([tests/fake_anthropic.py](tests/fake_anthropic.py)): a stand-in check end to end, the key never written, returned or kept, each Anthropic error, the cap, every limit, the headers and logs, and the addresses a key may go to.

## Layout

```
action.yml         the GitHub Action;  Dockerfile, compose.yaml  the image and the viewer
examples/          approved recordings (cases-offline, cases-extra), two real check reports, an example workflow
replay/data/       four cases recorded with Claude Haiku 5.5 and two checks of them, for the replay site and the try-it
replay/live.json   the hosted try-it's address, empty until it is deployed
results/           the study with Claude Haiku 5.5: its rows, summary, recordings and baselines
src/trajectory_gate/
  recording.py     trajectory-recording/v1 (schema in schemas/)
  harness.py       the tool seam, the recorder and a plain tool-using agent
  otel_import.py   OpenTelemetry trace to recording
  replay.py        tools answered from a recording
  compare.py       the comparison modes
  rules.py         invariants and argument rules
  gate.py          repeats, the baseline test, Holm's correction, calibration
  report.py        the PR comment and check.json;  viewer.py  the route diagrams (Interlocking theme)
  preflight.py     tool-definition changes;  github.py  the comment upsert and Actions outputs
  scaffold.py      tg init;  targets.py  loading the agent and naming its model
  server.py        tg serve: routes, the check runner;  pages.py  its pages
  public.py        tg serve in public mode: the hosted try-it, its limits;  public_pages.py  its form and run pages
  visitor_key.py   a visitor's own Anthropic key: checked, metered against the cap, never kept
  replay_pages.py  tg replay-pages: the Pages site, the front door, its recorded runs and the study
  ci_page.py       the "Add it to your CI" page (static/ci.js fills it in the browser)
  static/          theme.css, app.css, app.js, Overpass fonts (OFL)
  sample/          the support-desk agent, its 30 cases, the rule-based stand-in, a drifted and a wobbly build,
                   and more cases (conversations, tool faults) in more.py
  flaky.py         check history and the flaky-case report;  faults.py  declared tool faults
  study/           the fixed mutations and the study runner
  llm/             one interface over Anthropic, OpenAI, Gemini and OpenRouter, plus local and OpenAI-compatible servers (vendored from agentllm 244e241)
```

## Departures from the design

The design was reviewed against the state of the field in November 2026 before the build. These are the changes.

| Design | Build | Why |
|---|---|---|
| `pass_when: 5 of 5` | Invariants fail on any violation; other deviations are tested against a measured baseline (binomial, Holm-corrected), with adaptive repeats for cases with a measured baseline; without one, any deviation fails at once. `5 of 5` stays available | Over 30 cases, requiring every run to match fails about half of harmless pull requests even at 99.5% per-run consistency. |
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
| Rules sit next to each case | Also one rules file for every case (`--rules`); a case's own file adds to it | The same invariants on thirty cases should be written once; per-case files stay for what one case needs. |
| One line per run in the diagram | One line per distinct route, labelled with its runs; a signal marks where each first left the approved route | Thirty identical lines hide the one difference that matters; the reader is taken straight to the diverging step. |
| A GitHub Action, with the workflow copied by hand | A composite Action in this repository, `tg init` to scaffold, and an image with `tg` as entrypoint for other CI | Adopting the gate should take minutes, in any CI. |
| No UI beyond the PR comment | `tg serve`: recordings, the last check, each case's divergence, and Run check with live progress | Reading a verdict and acting on it should not need the command line; the theme's diagram is the same in the report and the pages. |
| Pass or fail | Three verdicts: passed, failed and inconclusive (exit 3; the Action warns unless `inconclusive: fail`) | A case the runs cannot decide, forced to pass or fail, flaps between runs of unchanged code, and a gate that flaps gets ignored (MIRA #4375). |
| "A report of which cases are flaky", after the first version | Built: the last 200 checks in `history.jsonl`, a flaky-case report, quarantine in a case's rules, and the list of cases with no baseline | Unstable cases should be seen and parked on purpose, not by switching the gate off. |
| Runs on a pull request | Also nightly on main and by hand; each baseline stores the model it was measured on | Provider-side model changes arrive with no pull request. |
| One input per case | A case can be a conversation of several user turns | Agents that ask and then act could not be gated. |
| Tool results served from the recording | Plus faults a case declares (timeout, rate limit, error) at a given call, with what the agent must then do | Recorded results never fail, so error handling went untested. |
| Repeats up to a threshold | Escalation stops as soon as the verdict cannot change, and the runs saved are reported | Cost per pull request; the verdicts are those of running every repeat. |
| — | An "Add it to your CI" page on the Pages site that writes the workflow and rules file from four answers, with the cost on the visitor's key | Adopting the gate should not start with reading the docs. The released Action has no runs input, so runs per case go in the rules file, which v1 reads. |
| Recordings come from the agent's own loop, replayed with tools answered from the file | Also runs made elsewhere: coding-agent CLIs run on a fresh fixture copy each time (`tg run-cli`), imported, and judged with `--from-runs`; calls carry a subagent path | Claude Code's and Codex's tools run inside the CLI, so they cannot be answered from a recording; judging their runs keeps the rules, baselines and verdicts. |
| `must_not_call` by tool name | Call patterns keyed on arguments in all three invariant lists, keyed order on the same resource, and rule packs | A destructive call is usually an ordinary tool with a dangerous argument (`Bash` with `rm -rf`); name-only rules could not express it. |
| A baseline stores its model and warns on another | Also a migration mode: every case on both models, a paired per-case report, and bulk re-record and recalibrate on approval | Retirement dates force migrations, and per-case route changes are what aggregate scores hide. |
| "Re-record the case" in the comment, by hand | `tg approve` and a `/tg approve` workflow commit the new recordings with the route diff; a cassette tier for forks and code-only pull requests; JUnit XML | Re-recording friction is what kills golden-trace suites, and a fork's pull request should get a real check without secrets. |
| — | Budgets per case: ceilings per run, and rises judged on the median against the calibrated median and spread | The same route can cost twice as much or loop longer; the data was already recorded, and a rise inside the approved build's own spread is inconclusive rather than a false alarm. |
| — | A hosted try-it (`tg serve` in public mode): the stand-in with no key, or the visitor's own key with an estimate, the spend as it runs and a cap | Geetam asked on 2026-11-30 for the projects to be usable live; a reviewer should see a check run without installing anything, and no visitor may spend his key. |

## Status

| Stage | What | State |
|---|---|---|
| 1 | The recorder and the file format | done, with the OTel import |
| 2 | The replayer | done |
| 3 | The comparer, with the four modes | done, plus `in_order` |
| 4 | The rules file and argument rules | done |
| 5 | Repeats and thresholds | done, with the baseline test |
| 6 | The GitHub Action and the comment | done: a composite Action, `tg init`, the comment and job summary; its shell steps tested here and run once with the real uv; a live pull request needs a GitHub repository |
| 7 | The seeded-regression study | done on a smaller set with Claude Haiku 5.5: 7 of 10 harmful changes failed (only 1 on a case it broke), 3 of 10 harmless ones flagged ([RESULTS](RESULTS.md#the-study-with-a-real-model-2026-11-27)); the full 40 and 20 A/A runs need more budget |
| — | Product: `tg serve`, Docker image and compose, CI for this repository | done; the image is built and its health check answers here |
| — | Problem fit: inconclusive verdict, flaky-case report and quarantine, nightly run and baseline models, conversations, tool faults, early stopping | done, tested with the stand-in; see [The problem](#the-problem) |
| — | Live: the "Add it to your CI" page and the hosted try-it (public mode; the image for arm64 and amd64) | the CI page is live on Pages; the try-it is built, tested and measured, and waits for the shared server (its address goes in replay/live.json) |
