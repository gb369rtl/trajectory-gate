"""The third verdict: a case whose deviation rate cannot be told apart from its baseline is inconclusive.

A gate that forces such a case to pass or fail flaps on unchanged code, and a gate
that flaps gets ignored (a public DeepEval gate "fails about half the time, which
trains people to ignore it", MIRA #4375). These tests pin down when a deviating
case passes, fails or is left undecided, and how each surface shows it.
"""

from __future__ import annotations

import json
import threading

from test_gate import setup_cases

import trajectory_gate.sample.target as target
from trajectory_gate.cli import main
from trajectory_gate.gate import binomial_cdf, run_case, run_suite
from trajectory_gate.report import comment
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import make_agent
from trajectory_gate.viewer import render

CLEAN_BASELINE = "rules: trajectory-rules/v1\ncompare: superset\nbaseline: {runs: 30, deviations: 0}\n"


def pattern(bad: set[int]):
    """A build that skips the order lookup on exactly the replays numbered in `bad` (counted from 1)."""
    counter = {"n": 0}
    lock = threading.Lock()

    def factory():
        with lock:
            counter["n"] += 1
            n = counter["n"]
        return make_agent(policy_bot(skip_lookup=n in bad))

    return factory


def test_binomial_cdf():
    assert binomial_cdf(30, 30, 0.4) == 1.0 and binomial_cdf(-1, 30, 0.4) == 0.0
    assert abs(binomial_cdf(0, 5, 0.2) - 0.8**5) < 1e-12


def test_a_rate_between_the_baseline_and_a_clear_regression_is_inconclusive(tmp_path):
    setup_cases(tmp_path, ["refund-over-limit"], CLEAN_BASELINE)
    # 4 of 30 runs deviate against a baseline of 0 in 30: more than the baseline, too few to call a regression.
    v = run_suite(tmp_path, pattern({3, 10, 17, 24})).verdicts[0]
    assert v.status == "inconclusive" and v.repeats == 30 and v.deviations == 4
    assert v.p_value > 0.01 and v.p_pass > 0.1
    assert "too few deviations to call it a regression" in v.reason and "a rise of 0.2" in v.reason


def test_a_few_deviations_within_the_baseline_still_pass_and_many_still_fail(tmp_path):
    setup_cases(tmp_path, ["refund-over-limit"], CLEAN_BASELINE)
    ok = run_suite(tmp_path, pattern({3, 20})).verdicts[0]  # 2 of 30: a rise of 0.2 is unlikely
    assert ok.status == "pass" and ok.deviations == 2 and ok.p_pass <= 0.1 and "within the baseline" in ok.reason
    bad = run_suite(tmp_path, pattern({3, 8, 12, 16, 20, 24, 28})).verdicts[0]  # 7 of 30
    assert bad.status == "fail" and "Holm threshold" in bad.reason


def test_the_margin_and_beta_are_per_case_settings(tmp_path):
    rules = "rules: trajectory-rules/v1\nbaseline: {runs: 30, deviations: 0}\nverdict: {sequence: {margin: 0.3}}\n"
    setup_cases(tmp_path, ["refund-over-limit"], rules)
    v = run_case(tmp_path / "refund-over-limit.yaml", pattern({3, 10, 17, 24}))
    assert v.margin == 0.3 and v.beta == 0.1 and v.p_pass < 0.1  # a wider margin is ruled out by 4 of 30


def test_the_check_exits_3_and_every_surface_names_the_third_state(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit", "status-shipped"], CLEAN_BASELINE)
    monkeypatch.setattr(target, "agent", pattern({4, 11, 18, 25}))  # build 1 is tg check making sure the agent can run
    out = tmp_path / "report"
    assert main(["check", "--cases", str(cases), "--report-dir", str(out)]) == 3
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"] == "inconclusive" and summary["passed"] is False
    body = (out / "comment.md").read_text(encoding="utf-8")
    assert "> [!WARNING]" in body and "Trajectory check inconclusive: no case drifted, but 1 of 2" in body
    assert "| refund-over-limit | 26 of 30 | baseline test | ◧ inconclusive |" in body
    assert "This does not block the merge by itself." in body
    record = json.loads((out / "check.json").read_text(encoding="utf-8"))
    assert record["verdict"] == "inconclusive" and record["counts"]["inconclusive"] == 1
    page = (out / "report.html").read_text(encoding="utf-8")
    assert "Trajectory check inconclusive: 1 of 2 cases could not be told apart from their baselines" in page
    assert '<span class="state inconclusive">inconclusive</span>' in page


def test_a_failure_still_wins_over_an_inconclusive_case(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit"], CLEAN_BASELINE)
    setup_cases(tmp_path / "cases", ["cancel-placed"])  # no baseline: one deviation fails it
    # tg check builds the agent once to see it can run, then cases run in name order:
    # cancel-placed takes builds 2-6 and refund-over-limit builds 7-36.
    monkeypatch.setattr(target, "agent", pattern({2, 9, 16, 23, 30}))
    out = tmp_path / "report"
    assert main(["check", "--cases", str(cases), "--report-dir", str(out)]) == 1
    body = (out / "comment.md").read_text(encoding="utf-8")
    assert "Trajectory check failed: 1 of 2 cases drifted. 1 more could not be told apart from their baselines." in body
    assert json.loads((out / "summary.json").read_text(encoding="utf-8"))["verdict"] == "failed"
    assert "failed: 1 of 2 cases drifted, 1 inconclusive" in render(json.loads((out / "check.json").read_text(encoding="utf-8")))


def test_records_from_before_the_third_verdict_still_draw():
    old = {"format": "trajectory-check/v1", "passed": False, "alpha": 0.01, "counts": {"cases": 1, "failed": 1, "replays": 5},
           "cases": [{"case": "c", "status": "fail", "repeats": 5, "deviations": 5, "violations": [], "explain": [], "reason": "x",
                      "approved": [], "routes": [], "runs": [], "divergence": None}]}
    assert "Trajectory check failed: 1 of 1 cases drifted" in render(old)


def test_comment_lists_the_inconclusive_case_before_the_passes(tmp_path):
    setup_cases(tmp_path, ["status-shipped"], CLEAN_BASELINE)
    setup_cases(tmp_path, ["cancel-placed"])
    result = run_suite(tmp_path, pattern({8, 15, 22, 29}))  # cancel-placed runs first, on replays 1-5
    assert [v.status for v in result.verdicts] == ["pass", "inconclusive"] and result.verdict == "inconclusive"
    rows = [line for line in comment(result).splitlines() if line.startswith("| ") and "Case" not in line and "---" not in line]
    assert [r.split(" | ")[0][2:] for r in rows] == ["status-shipped", "cancel-placed"]
    assert "**status-shipped**:" in comment(result) and "tg calibrate" in comment(result)
