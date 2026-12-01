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

**Still open.** Budgets do not trigger the escalation to more runs that route deviations do; a rise that is
inconclusive stays so until it is recalibrated or allowed more. Model time measured on a shared CI runner is
noisy; its numbers here are not measured yet (shared machine).
