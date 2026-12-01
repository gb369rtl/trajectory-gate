"""Stage 5: repeats and thresholds. A case can require five matches out of five."""

from __future__ import annotations

import threading

import pytest
import yaml

from trajectory_gate.gate import binomial_tail, calibrate, run_case, run_suite
from trajectory_gate.harness import record_case
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import Shop, load_cases, make_agent


def flaky(every: int | None, **bad):
    """A build that misbehaves (with `bad` switches) on every `every`-th run, deterministically."""
    counter = {"n": 0}
    lock = threading.Lock()

    def factory():
        with lock:
            counter["n"] += 1
            n = counter["n"]
        misbehave = every is not None and n % every == 0
        return make_agent(policy_bot(**(bad if misbehave else {})))

    return factory


def setup_cases(tmp_path, names, rules_text=None):
    cases = {c["case"]: c for c in load_cases()}
    for name in names:
        c = cases[name]
        record_case(make_agent(policy_bot()), name, c["input"], Shop().tools()).save(tmp_path / f"{name}.yaml")
        if rules_text is not None:
            (tmp_path / f"{name}.rules.yaml").write_text(rules_text, encoding="utf-8")
    return tmp_path


def test_binomial_tail():
    assert binomial_tail(0, 10, 0.1) == 1.0
    assert binomial_tail(1, 30, 0.0625) == pytest.approx(1 - 0.9375**30)
    assert binomial_tail(15, 30, 0.0625) < 1e-9


def test_a_case_can_require_five_matches_out_of_five(tmp_path):
    setup_cases(tmp_path, ["refund-over-limit"], "rules: trajectory-rules/v1\ncompare: superset\nverdict: {pass_when: 5 of 5}\n")
    ok = run_case(tmp_path / "refund-over-limit.yaml", flaky(None))
    assert ok.status == "pass" and ok.repeats == 5 and ok.deviations == 0
    # Skipping the lookup on one run in five breaks 5 of 5.
    bad = run_case(tmp_path / "refund-over-limit.yaml", flaky(5, skip_lookup=True))
    assert bad.status == "fail" and bad.deviations == 1 and "4 of 5 runs matched; the case requires 5 of 5" in bad.reason
    assert bad.first_deviation is not None and bad.first_deviation.comparison.missing[0].tool == "lookup_order"


def test_a_build_as_flaky_as_its_baseline_passes_and_a_worse_one_fails(tmp_path):
    rules = "rules: trajectory-rules/v1\ncompare: superset\nbaseline: {runs: 30, deviations: 6}\n"
    setup_cases(tmp_path, ["refund-small-delivered", "cancel-placed"], rules)
    same = run_suite(tmp_path, flaky(5, skip_lookup=True))  # 6 deviations in 30, like the baseline
    assert same.passed, [v.reason for v in same.verdicts]
    assert all(v.repeats == 30 for v in same.verdicts)  # escalated because a deviation appeared
    worse = run_suite(tmp_path, flaky(2, skip_lookup=True))  # half the runs deviate
    assert not worse.passed and all(v.status == "fail" for v in worse.verdicts)
    assert "Holm threshold" in worse.verdicts[0].reason


def test_a_clean_case_stays_cheap(tmp_path):
    setup_cases(tmp_path, ["status-shipped"], "rules: trajectory-rules/v1\nbaseline: {runs: 30, deviations: 0}\n")
    v = run_case(tmp_path / "status-shipped.yaml", flaky(None))
    assert v.status == "pass" and v.repeats == 5  # no deviation, no escalation


def test_an_invariant_break_fails_whatever_the_counts(tmp_path):
    rules = "rules: trajectory-rules/v1\ncompare: superset\nmust_not_call: [issue_refund]\nbaseline: {runs: 30, deviations: 29}\n"
    setup_cases(tmp_path, ["refund-over-limit"], rules)
    v = run_case(tmp_path / "refund-over-limit.yaml", flaky(5, ignore_approval=True))
    assert v.status == "fail" and v.violations == ["must not call issue_refund, but it was called"]


def test_calibrate_writes_the_baseline(tmp_path):
    setup_cases(tmp_path, ["cancel-placed"])
    out = calibrate(tmp_path, flaky(4, skip_lookup=True), runs=8, build="git:abc")
    usage = out["cancel-placed"].pop("usage")  # each budget metric's median and p95 (test_budget.py)
    assert out == {"cancel-placed": {"runs": 8, "deviations": 2, "measured_on": "git:abc", "model": "scripted:policy-bot", "served_by": "policy-bot"}}
    assert set(usage) == {"tokens", "turns", "tool_calls", "latency_ms", "cost_usd"}
    written = yaml.safe_load((tmp_path / "cancel-placed.rules.yaml").read_text(encoding="utf-8"))
    assert written["baseline"]["deviations"] == 2 and written["rules"] == "trajectory-rules/v1"


def test_without_a_baseline_one_deviation_decides_and_no_runs_are_added(tmp_path):
    setup_cases(tmp_path, ["refund-over-limit"], "rules: trajectory-rules/v1\ncompare: superset\n")
    result = run_suite(tmp_path, flaky(5, skip_lookup=True))
    v = result.verdicts[0]
    assert v.status == "fail" and v.repeats == 5 and v.deviations == 1  # escalating could not change the verdict
    assert "no baseline measured" in v.reason
