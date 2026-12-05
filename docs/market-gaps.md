# Market gaps closed, and what is still open

On 2026-12-01 the brief was to close the gaps users report that no product serves well, and to let people gate
the AI tools they already run. The evidence is in the research notes (Market gaps for the seven agents,
trajectory_gate.md, 2026-12-01); the sources are linked here. Each gap says what was built, where it is tested,
and what is still open. Features that need the Action are on `@main` until the `v1` tag moves (Geetam's call).

## 1. Budget gates: tokens, turns, tool calls, model time and cost per case

**The gap.** A change can keep the route and still loop longer, bloat tokens or slow down. Users ask for
"max turns / max tool calls / timeout ceilings per run" after "an agent loop triggered thousands of API calls
unexpectedly" ([openai-agents-python #2848](https://github.com/openai/openai-agents-python/issues/2848)); "token
bloat" is a named Claude Code regression gated with `--max-token-regression`
([dev.to](https://dev.to/bennialencar/cicd-evals-for-claude-code-benchmarking-claudemd-mcp-tools-and-subagent-regressions-before-4agp));
skill-eval users want "token count ... token used per run, time" ([HN](https://news.ycombinator.com/item?id=48050285));
a Sonnet 5 to 5.5 migration raised one route's latency 47% ([EvalShift](https://www.evalshift.dev/blog/llm-regression-testing-model-upgrade)).
`claude plugin eval --max-cost-usd` is a spend ceiling for the eval run, not a gate on the agent's own use
([docs](https://code.claude.com/docs/en/plugin-evals)).

**Built.** `budget:` in a rules file ([README, Budgets](../README.md#budgets)): ceilings per run and per tool,
and allowed rises judged on the median of a case's runs against the median `tg calibrate` measured, with an
inconclusive verdict while the median is inside the approved build's own 95th percentile (false-alarm chance
0.12% per budget with 5 runs). Rows in the PR comment, the report, `tg serve`, `summary.json` and `check.json`.
Tests: [tests/test_budget.py](../tests/test_budget.py).

**Hosted.** The hosted try-it offers them on the stand-in: a "chatty" build (a rule added, so every case keeps its route and
uses one tool call more) passes the route comparison 30 of 30 and fails 30 of 30 with the sample rules' tool-call budget
([examples/hosted-rules](../examples/hosted-rules), [tests/test_public_rules.py](../tests/test_public_rules.py)). Not on a
visitor's key: the Haiku recordings were calibrated before budgets existed, so a rise over one recording's own value would
be a guess about a real model's spread; only the argument rule is offered there.

**Still open.** Budgets do not trigger the escalation to more runs that route deviations do; a rise that is
inconclusive stays so until it is recalibrated or allowed more. Model time measured on a shared CI runner is
noisy; its numbers here are not measured yet (shared machine).

## 2. Rules keyed on arguments, and rule packs

**The gap.** `must_not_call` was by tool name only, so "Bash, but not `rm -rf`" or "a refund, but not over 100
without approval" could not be said. Destructive coding-agent incidents ([Docker](https://www.docker.com/blog/coding-agent-horror-stories-the-rm-rf-incident/))
are met with runtime hooks that block a call once ([dcg](https://raw.githubusercontent.com/Dicklesworthstone/destructive_command_guard/main/README.md));
nothing regression-tests that a change does not make the agent *try* them more often. Teams want a "tool allowlist
per workflow" and "max tool calls" as release gates ([openai-agents-python #2848](https://github.com/openai/openai-agents-python/issues/2848));
probes found 23 restricted-call violations in 248 ([arXiv 2605.26521](https://arxiv.org/abs/2605.26521)); and rule
checks beat judges on forbidden writes ([arXiv 2611.14581](https://arxiv.org/abs/2611.14581)).

**Built.** Call patterns (tool names, globs and lists; argument matchers: value, regex, numeric bounds, one_of,
paths outside the workspace, hosts not allowed; dotted, alternative and list paths) in `must_call`,
`must_not_call` and `order`; keyed order on the same resource (read before edit of the same file); three packs
(`coding-agent`, `claude-code`, `mcp-writes`) and `tg packs`. The report opens at the call that broke a rule.
Tests: [tests/test_policy.py](../tests/test_policy.py), including 15 destructive and 8 ordinary commands.

**Hosted.** The try-it's "sample rules" include `issue_refund` with `amount > 100` as a call pattern, on the stand-in and on a
visitor's key; the drifted build's report opens at the refund call that broke it. Visitors choose between bundled rules files
and cannot send their own. Hosted migration was not built: it replays every case on two models, which doubles a visitor's
spend against the $0.50 cap and the five-case limit, and the stand-in has no second model to compare; `tg migrate` and its
example workflow cover it for people who run it themselves.

**Still open.** Text matching cannot see shell expansion (`$DIR` that turns out to be `/`); packs say so and are a
regression check, not a sandbox. Invariants fail on one violation; a *rate* of a pattern (edits without a read
rising from 6% to 34%, as in [#42796](https://github.com/anthropics/claude-code/issues/42796)) over many real
sessions is a log audit, not built.

## 3. Gate Claude Code and Codex setups

**The gap.** Users found Claude Code's edits without a prior read rising from 6.2% to 33.7% only by mining
234,760 of their own tool calls ([anthropics/claude-code#42796](https://github.com/anthropics/claude-code/issues/42796));
a skill was never invoked in 56% of Vercel's cases ([Vercel](https://vercel.com/blog/agents-md-outperforms-skills-in-our-agent-evals));
files that steer Claude Code "usually merge without automated checks"
([dev.to](https://dev.to/bennialencar/cicd-evals-for-claude-code-benchmarking-claudemd-mcp-tools-and-subagent-regressions-before-4agp)).
`claude plugin eval` measures a plugin's lift (with against without) with mean scores, not regression against an
approved route ([docs](https://code.claude.com/docs/en/plugin-evals)); repeats must not share a working folder
([promptfoo #11057](https://github.com/promptfoo/promptfoo/issues/11057)).

**Built.** Importers for `claude -p --output-format stream-json --verbose` (and the Agent SDK's messages), Claude
Code transcripts and `codex exec --json`, with subagents as nested routes and workspace paths as `$WORKSPACE`;
`tg run-cli`, which runs the user's own unmodified CLI on a fresh copy of a fixture per run, says how it will be
billed first, never passes an API key on unasked, refuses plan logins in CI, and adds the hardening flags; `tg
check --from-runs` and `tg calibrate --from-runs`; the Action's `from-runs` input (on `@main`); the `claude-code`
pack (read before edit of the same file, skills fired, forbidden shell); the recipe in
[docs/coding-agents.md](coding-agents.md) and a CI example. Tests: [test_import_cli.py](../tests/test_import_cli.py),
[test_engines.py](../tests/test_engines.py), with stand-in CLIs only.

**Still open.** Not run against a real Claude Code or Codex here (this machine's CLIs are not for this work); the
fixtures follow the documented shapes, and Codex documents only some item fields. The Skill tool's input field is
undocumented (matched as `skill|command`). Runs made elsewhere are not escalated: an undecided case needs more
runs by hand. Replaying Claude Code's own tools from a recording (a PostToolUse hook) is not built; the MCP proxy
(next) covers MCP tools.

## 4. An MCP record/replay proxy, and a gate on changed tool definitions

**The gap.** MCP flows are the hardest to test without spending tokens: "the HTTP calls may not even originate
from your code" ([Ask HN](https://news.ycombinator.com/item?id=46497490)). A renamed parameter or a reworded
description breaks agents with every test green, and "the MCP spec doesn't have tool versioning"
([mcp-recorder](https://news.ycombinator.com/item?id=47274100)); tool descriptions change behaviour
([Anthropic](https://www.anthropic.com/engineering/writing-tools-for-agents)). Protocol cassettes exist
(mcp-recorder, regrip); none feeds a route gate.

**Built.** `tg mcp-proxy --record` (a transparent stdio relay that writes the session as a case, with the server's
tool definitions), `--replay` (answers from the recording with no server, misses marked, `--trace` for
`tg check --from-runs`), `tg mcp-tools` and `--record --against` (breaking, additive and description changes,
and the cases that use a changed tool). Config snippets for Claude Code, Codex and Antigravity on the front door
and in the README. Tests: [tests/test_mcp_proxy.py](../tests/test_mcp_proxy.py), with the official MCP Python
SDK's client and server (a dev dependency only).

**Still open.** Streamable HTTP is not proxied (stdio only). Cursor's snippet is not given (its docs redirect).
Server-initiated requests (elicitation, sampling) pass through when recording but are not replayed. A replay
answers what was recorded; a server whose answers depend on time or state needs ignored fields in a rules file.

## 5. Model migration

**The gap.** Retirements are dated: Claude Sonnet 4.5 on 2026-11-30, OpenAI `o3`/`gpt-5` on 2026-12-11,
GPT-4o/4.1 on 2027-01-14, Claude Opus 4.5 on 2027-01-22 ([Anthropic](https://platform.claude.com/docs/en/about-claude/model-deprecations),
[OpenAI](https://developers.openai.com/api/docs/deprecations.md)). Aggregate gains of up to 7.3 points held up to 8.3%
of items that reliably regressed ([arXiv 2608.17719](https://arxiv.org/abs/2608.17719)); a Sonnet 5 to 5.5 move showed
route and argument regressions a judge and embeddings missed ([EvalShift](https://www.evalshift.dev/blog/llm-regression-testing-model-upgrade));
users ask to compare "two real execution traces against each other ... across model upgrades"
([deepeval #3019](https://github.com/confident-ai/deepeval/issues/3019)). Platforms compare scores; EvalShift (17 stars)
is the one tool with paired tool-call diffs.

**Built.** `tg migrate`: every case on both models (or two folders of runs made elsewhere), a per-case report
(runs matching each side, moved as regressed/improved/changed/same by a one-sided Fisher exact test with Holm's
correction, where the new model left the route, new and dropped tools, changed argument values, runs with no tool
call, token and cost change), markdown, JSON and HTML with route diagrams, and explicit bulk approval
(`--approve`, `--approve-moved`) and recalibration (`--calibrate-new`). An example Actions workflow runs it by hand.
Tests: [tests/test_migrate.py](../tests/test_migrate.py).

**Still open.** Not run on a real model pair here (the remaining budget is kept for one smoke run at most); the
deltas compare medians without a test of their own; more than two models in one report is not supported.

## 6. Framework adapters and interchange formats

**The gap.** Extracting tool calls from agent frameworks is "the bug source": Promptfoo's OpenAI Agents provider
makes tool assertions "depend on OTLP tracing or on an application-maintained provider wrapper"
([#12192](https://github.com/promptfoo/promptfoo/issues/12192)), its claude-agent-sdk provider does not export
traces ([#7333](https://github.com/promptfoo/promptfoo/issues/7333)), parallel and sequential calls are flattened
([#9455](https://github.com/promptfoo/promptfoo/issues/9455)). NVIDIA NeMo asks for ATIF so "each evaluator" needs
no adapter, keeping "step order, tool-call IDs, parallel tool calls, and observation linkage"
([agentevals #97](https://github.com/langchain-ai/agentevals/issues/97)); Phoenix users ask for OpenInference and
ATIF import ([phoenix #17467](https://github.com/Arize-ai/phoenix/issues/17467)); LangGraph users for graph
trajectories ([agentevals #49](https://github.com/langchain-ai/agentevals/issues/49)).

**Built.** Importers for ATIF (v1.0 to v1.8, embedded subagents), OpenInference spans, OpenAI Agents SDK trace
exports (handoffs and agents-as-tools as nested routes), LangChain/LangGraph message lists (multi-agent names as
nested routes) and a Claude Agent SDK adapter, all keeping parallel calls and call ids. The fixtures were written
by each framework's own code, and Harbor's validator accepts the ATIF one. Tests:
[tests/test_import_frameworks.py](../tests/test_import_frameworks.py).

**Still open.** Importing records runs; it does not route a framework's tool calls through the replayer, so these
agents are judged on runs made elsewhere (`--from-runs`), not replayed with stubbed tools: an in-process tool hook
per framework (the notes' `wrap(agent)` idea) is not built. CrewAI is not covered. LangGraph's streamed `updates`
chunks are not read, only the message list.

## 7. Approve from the pull request, JUnit XML, and a zero-model tier

**The gap.** Approving a new baseline is ad hoc everywhere: delete and re-record
([LangChain](https://docs.langchain.com/oss/langchain/test/integration-testing)), an approve prompt in a CLI
([AgentSnap](https://github.com/iamfaham/AgentSnap)), or a branch-latest default (Braintrust); snapshot conventions
rewrite goldens only on purpose ([Daatan/retro #1103](https://github.com/Daatan/retro/pull/1103),
[agent-profile-kit #421](https://github.com/kenneth-liao/agent-profile-kit/pull/421)). JUnit output is what GitLab,
Jenkins and Buildkite show, and other gates read it ([ARCI](https://github.com/ajaysurya1221/agent-reliability-ci)).
Fork pull requests get no secrets, and every rerun "adds token cost" ([Ask HN](https://news.ycombinator.com/item?id=46497490));
eight or more "llm-cassette" projects appeared in 2026, none inside a gate.

**Built.** `tg approve` (named or failing cases, re-recorded or promoted from runs made elsewhere, with a commit
message of each route change) and a `/tg approve` comment or `tg-approve` label workflow (write access checked by
the API, same-repository branches only, the commit that was asked about, case names only, no force push, a
comment back); `tg check --junit` and the Action's `junit` input; `tg check --tier cassette` and the Action's `tier`
input, with a forks workflow, valid only while prompt, tools and model hashes match. Tests:
[test_approve.py](../tests/test_approve.py), [test_junit.py](../tests/test_junit.py), [test_cassette.py](../tests/test_cassette.py).

**Still open.** The approve workflow is tested by its parts (the comment parser under bash, its structure), not run
on GitHub here: it needs a repository with a gated agent and a secret. Pushes made with the workflow's token do not
start the check again (GitHub's rule), so the comment asks for a re-run. The cassette tier needs a `ToolAgent`; an
agent that calls its model some other way gets "needs a live run".

## 8. A local or compatible model as the agent under test

**The gap.** Every replay on a hosted model "adds token cost, nondeterminism, and slows iteration"
([Ask HN](https://news.ycombinator.com/item?id=46497490)). The evidence for running the *agent under test* on a local
model is thin: local models are wanted mainly as cheap judges ([EvalView](https://news.ycombinator.com/item?id=46305235)),
which this gate does not use, and the search found no verified recipe for an Ollama-backed agent under test in GitHub
Actions. Demand for no model at all (section 7's cassette tier) is clearer, so this was built last and small. The practical
snags are known: a context window that is too small, and local models that loop or call the wrong tool
([Ollama on context length](https://docs.ollama.com/context-length), which says agents need at least 64k;
[its OpenAI compatibility page](https://docs.ollama.com/api/openai-compatibility): no `tool_choice`, context not
settable through that API).

**Built.** `TG_MODEL=local:<model>` (`LOCAL_LLM_BASE_URL`, Ollama's address by default, optional
`LOCAL_LLM_API_KEY`) and `compat:<model>` (`COMPAT_LLM_BASE_URL`, `COMPAT_LLM_API_KEY`), from agentllm 244e241. Before a
record, check, calibration or migration the gate asks the server for its models and stops with one sentence (no server
at that address, the model not pulled, the key refused) before replaying anything; a local run is marked
`billing: local` at a cost of 0 in the recording, the check record and the comment ("local model, no API cost"), a mix
reads "$x for the API calls; local-model calls are free"; the front door and the README have a section with the 64k
context note. Public mode removes the two addresses from its environment, and never offers either provider. Tests:
[tests/test_local_models.py](../tests/test_local_models.py) (against a fake OpenAI-compatible server) and
[tests/test_local.py](../tests/test_local.py) (agentllm's own).

**Still open.** Not run against a real Ollama, LM Studio or vLLM here (installing a model server on the shared machine
was out of bounds), only against the fake server with their documented quirks. Whether a given small model follows
the sample agent's route reliably is unmeasured; the deviation rate on a local model is what `tg calibrate` is for.
The 64k advice is the documentation's, and the gate does not read the server's context length, because the
OpenAI-style API does not report it.
