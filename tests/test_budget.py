"""Budget gates: tokens, turns, tool calls, model time and cost per case, against a ceiling or the calibrated baseline."""

from __future__ import annotations

import json
import statistics

import pytest
import yaml

from trajectory_gate import budget
from trajectory_gate.gate import calibrate, run_case, run_suite
from trajectory_gate.harness import record_case
from trajectory_gate.recording import Recording, validate
from trajectory_gate.replay import replay
from trajectory_gate.report import check_record, comment, summary, write_report
from trajectory_gate.rules import Rules, RulesError, load_suite, merge
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import Shop, load_cases, make_agent
from trajectory_gate.viewer import render

CASE = "refund-over-limit"


def setup(tmp_path, rules_text: str, name: str = CASE):
    cases = {c["case"]: c for c in load_cases()}
    record_case(make_agent(policy_bot()), name, cases[name]["input"], Shop().tools()).save(tmp_path / f"{name}.yaml")
    (tmp_path / f"{name}.rules.yaml").write_text(rules_text, encoding="utf-8")
    return tmp_path / f"{name}.yaml"


def build(**bad):
    return lambda: make_agent(policy_bot(**bad))


# ---- the rules file ----------------------------------------------------------

def test_budget_specs_parse_and_bad_ones_are_errors():
    limits = budget.parse({"tokens": "+15%", "turns": {"max": 8}, "tool_calls": {"max": 12, "rise": "+50%"}, "calls.issue_refund": {"max": 1}})
    kinds = sorted((x.metric, x.kind) for x in limits)
    assert kinds == [("calls.issue_refund", "max"), ("tokens", "rise"), ("tool_calls", "max"), ("tool_calls", "rise"), ("turns", "max")]
    assert next(x for x in limits if x.metric == "tokens").rise == pytest.approx(0.15)
    for bad in ({"tokenz": {"max": 1}}, {"tokens": "15%"}, {"tokens": {"max": -1}}, {"tokens": {"most": 3}}, {"tokens": 5},
                {"calls.": {"max": 1}}, {"calls.Bash": "+10%"}, "tokens"):
        with pytest.raises(budget.BudgetError):
            budget.parse(bad)


def test_rules_accept_a_budget_in_a_case_and_a_suite_file_and_merge_it_per_metric(tmp_path):
    r = Rules.from_dict({"budget": {"tokens": "+15%"}})
    assert [x.metric for x in r.budget] == ["tokens"] and r.to_dict()["budget"] == {"tokens": "+15%"}
    with pytest.raises(RulesError, match="budget"):
        Rules.from_dict({"budget": {"tokens": "lots"}})
    suite = tmp_path / "suite.yaml"
    suite.write_text("rules: trajectory-rules/v1\nbudget: {tokens: '+15%', turns: {max: 8}}\n", encoding="utf-8")
    merged = merge(load_suite(suite), {"budget": {"turns": {"max": 12}}})
    assert merged["budget"] == {"tokens": "+15%", "turns": {"max": 12}}


# ---- what a run measures -------------------------------------------------------

def test_replays_record_model_turns_and_model_time_and_stay_valid(tmp_path):
    path = setup(tmp_path, "rules: trajectory-rules/v1\n")
    rec = Recording.load(path)
    assert rec.usage["model_turns"] == 4 and rec.usage["model_latency_ms"] >= 0
    replayed, run, _ = replay(make_agent(policy_bot()), rec)
    validate(replayed.to_dict())
    m = budget.measure(replayed)
    assert m["turns"] == run.turns_used == 4
    assert m["tool_calls"] == len(replayed.calls) == 3
    assert m["tokens"] == replayed.usage["input_tokens"] + replayed.usage["output_tokens"] > 0
    assert m["cost_usd"] == 0.0 and m["latency_ms"] is not None
    assert budget.value(replayed, "calls.lookup_order") == 1 and budget.value(replayed, "calls.issue_refund") == 0


def test_an_older_recording_without_model_turns_counts_its_tool_turns_and_the_answer(tmp_path):
    path = setup(tmp_path, "rules: trajectory-rules/v1\n")
    rec = Recording.load(path)
    rec.usage = {k: v for k, v in rec.usage.items() if k not in ("model_turns", "model_latency_ms")}
    assert budget.value(rec, "turns") == len(rec.turns) + 1
    assert budget.value(rec, "latency_ms") is None


# ---- ceilings ------------------------------------------------------------------

def test_a_run_over_a_ceiling_fails_the_case_and_says_which_runs(tmp_path):
    path = setup(tmp_path, "rules: trajectory-rules/v1\ncompare: superset\nbudget: {tool_calls: {max: 3}}\n")
    ok = run_case(path, build())
    assert ok.status == "pass" and ok.budget[0]["status"] == "pass"
    assert "within the ceiling of 3" in ok.budget[0]["text"]
    over = run_case(path, build(extra_lookup=True))  # one more lookup_order: superset still matches the route
    assert over.deviations == 0
    assert over.status == "fail" and over.budget[0]["status"] == "fail"
    assert over.budget[0]["over_runs"] == [1, 2, 3, 4, 5]
    assert "over budget" in over.reason and "tool_calls: 4 in runs 1–5, over the ceiling of 3" in over.reason


def test_a_per_tool_ceiling(tmp_path):
    path = setup(tmp_path, "rules: trajectory-rules/v1\ncompare: superset\nbudget: {calls.lookup_order: {max: 1}}\n")
    assert run_case(path, build()).status == "pass"
    v = run_case(path, build(extra_lookup=True))
    assert v.status == "fail" and "calls.lookup_order: 2 in runs 1–5, over the ceiling of 1" in v.reason


# ---- rises over the reference --------------------------------------------------

def test_a_rise_over_the_approved_recording_fails_when_not_calibrated(tmp_path):
    path = setup(tmp_path, "rules: trajectory-rules/v1\ncompare: superset\nbudget: {tokens: '+5%'}\n")
    assert run_case(path, build()).status == "pass"
    v = run_case(path, build(extra_lookup=True))
    row = v.budget[0]
    approved = budget.value(Recording.load(path), "tokens")
    assert row["reference"] == {"kind": "recording", "median": approved, "p95": None}
    assert row["median"] > approved * 1.05
    assert v.status == "fail" and row["status"] == "fail"
    assert "on the approved recording's" in row["text"] and "not calibrated" in row["text"]


def _with_usage_baseline(path, stats):
    rules_file = path.with_name(path.name.replace(".yaml", ".rules.yaml"))
    d = yaml.safe_load(rules_file.read_text(encoding="utf-8"))
    d["baseline"] = {"runs": 30, "deviations": 0, "usage": stats}
    rules_file.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")


def test_a_rise_inside_the_approved_builds_own_spread_is_inconclusive_not_a_failure(tmp_path):
    path = setup(tmp_path, "rules: trajectory-rules/v1\ncompare: superset\nbudget: {tokens: '+5%'}\n")
    now = statistics.median(budget.value(r, "tokens") for r in run_case(path, build(extra_lookup=True)).replays)
    # The calibrated median is lower, so +5% is passed, but the approved build itself reached this far (p95).
    _with_usage_baseline(path, {"tokens": {"median": now * 0.9, "p95": now * 1.2}})
    v = run_case(path, build(extra_lookup=True))
    assert v.budget[0]["status"] == "inconclusive" and v.status == "pass"  # settled across the suite
    result = run_suite(path.parent, build(extra_lookup=True))
    assert result.verdicts[0].status == "inconclusive" and result.verdict == "inconclusive"
    assert "approved build's own spread" in result.verdicts[0].reason
    # Beyond the approved build's p95 as well: a failure.
    _with_usage_baseline(path, {"tokens": {"median": now * 0.9, "p95": now * 0.95}})
    assert run_suite(path.parent, build(extra_lookup=True)).verdicts[0].status == "fail"
    # Within the limit: a pass.
    _with_usage_baseline(path, {"tokens": {"median": now, "p95": now * 1.01}})
    assert run_suite(path.parent, build(extra_lookup=True)).verdicts[0].status == "pass"


def test_one_noisy_run_does_not_fail_a_rise(tmp_path):
    path = setup(tmp_path, "rules: trajectory-rules/v1\ncompare: superset\nbudget: {tool_calls: '+10%'}\n")
    counter = {"n": 0}

    def once_chatty():
        counter["n"] += 1
        return make_agent(policy_bot(extra_lookup=counter["n"] == 3))

    v = run_case(path, once_chatty, workers=1)
    assert v.budget[0]["values"] == [3, 3, 4, 3, 3] and v.budget[0]["status"] == "pass"


def test_unknown_values_are_reported_not_judged(tmp_path):
    path = setup(tmp_path, "rules: trajectory-rules/v1\nbudget: {cost_usd: {max: 0.01}}\n")

    def unpriced():
        agent = make_agent(policy_bot())
        real = agent.llm.complete

        def complete(**kw):
            r = real(**kw)
            object.__setattr__(r, "usage", type(r.usage)(r.usage.input_tokens, r.usage.output_tokens, cost_usd=None))
            return r

        agent.llm.complete = complete
        return agent

    v = run_case(path, unpriced)
    assert v.status == "pass" and v.budget[0]["status"] == "unknown"
    assert "not known" in v.budget[0]["text"]


def test_the_false_alarm_bound_of_the_median_against_the_p95():
    # An unchanged build's median of 5 runs lands above its own 95th percentile when 3 of 5 do.
    assert budget.false_alarm(5, 0.95) == pytest.approx(0.00116, abs=2e-5)
    assert budget.false_alarm(30, 0.95) < 1e-9


# ---- calibration ---------------------------------------------------------------

def test_calibrate_stores_each_metrics_median_and_p95(tmp_path):
    path = setup(tmp_path, "rules: trajectory-rules/v1\n")
    calibrate(tmp_path, build(), runs=8)
    stored = yaml.safe_load(path.with_name(f"{CASE}.rules.yaml").read_text(encoding="utf-8"))["baseline"]["usage"]
    assert set(stored) == {"tokens", "turns", "tool_calls", "latency_ms", "cost_usd"}
    assert stored["tool_calls"] == {"median": 3, "p95": 3} and stored["turns"] == {"median": 4, "p95": 4}
    assert Rules.for_recording(path).baseline["usage"]["tokens"]["median"] > 0


def test_quantile_is_nearest_rank():
    assert budget.quantile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.95) == 10
    assert budget.quantile(list(range(1, 31)), 0.95) == 29
    assert budget.quantile([5], 0.95) == 5


# ---- the report ---------------------------------------------------------------

def test_the_report_has_budget_rows_in_the_comment_the_record_and_the_html(tmp_path):
    path = setup(tmp_path, "rules: trajectory-rules/v1\ncompare: superset\nbudget: {tool_calls: {max: 3}, tokens: '+50%'}\n")
    result = run_suite(tmp_path, build(extra_lookup=True))
    body = comment(result)
    assert "**Budgets**" in body
    assert "| refund-over-limit | tool_calls | at most 3 | 4 in runs 1–5 | ceiling | □ over |" in body
    assert "| Case | Runs matching | Rule | Result |" in body and "| refund-over-limit | 5 of 5 | budget | □ failed |" in body
    record = check_record(result)
    rows = record["cases"][0]["budget"]
    assert {r["metric"] for r in rows} == {"tool_calls", "tokens"} and record["cases"][0]["rule"] == "budget"
    assert summary(result)["cases"][0]["budget"][0]["metric"] in {"tool_calls", "tokens"}
    html = render(record)
    assert "class='budget'" in html and "over the ceiling of 3" in html
    assert html.count("tool_calls: 4 in runs 1–5, over the ceiling of 3") == 1  # said once, in the case's reason
    write_report(result, tmp_path / "out", rerecord="tg record --case <case>")
    assert json.loads((tmp_path / "out" / "check.json").read_text(encoding="utf-8"))["cases"][0]["budget"]


def test_a_comment_with_every_budget_within_says_so_in_one_line(tmp_path):
    setup(tmp_path, "rules: trajectory-rules/v1\nbudget: {tool_calls: {max: 3}, tokens: '+50%'}\n")
    body = comment(run_suite(tmp_path, build()))
    assert "All 2 budget checks on 1 case are within their limits." in body and "| Budget |" not in body
