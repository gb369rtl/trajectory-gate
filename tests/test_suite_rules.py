"""One rules file for every case (`tg check --rules`), under each case's own rules."""

from __future__ import annotations

import pytest
import yaml
from test_gate import flaky, setup_cases

from trajectory_gate.gate import calibrate, run_suite
from trajectory_gate.rules import Rules, RulesError, load_suite, merge


def test_a_case_adds_to_the_suite_and_wins_on_the_same_field():
    suite = {"rules": "trajectory-rules/v1", "compare": "superset", "must_call": ["lookup_order"],
             "order": [["check_policy", "request_approval"]], "arguments": {"*.note": "ignore", "lookup_order.order_id": "exact"}}
    case = {"compare": "strict", "must_call": ["check_policy", "lookup_order"], "arguments": {"lookup_order.order_id": {"type": "int"}}}
    rules = Rules.from_dict(merge(suite, case))
    assert rules.compare == "strict"
    assert rules.must_call == ["lookup_order", "check_policy"]  # joined, no repeats
    assert rules.order == [("check_policy", "request_approval")]
    assert rules.arguments == {"*.note": "ignore", "lookup_order.order_id": {"type": "int"}}
    # Without a case file the suite applies as it is.
    assert Rules.from_dict(merge(suite, None)).compare == "superset"


def test_a_suite_file_is_checked_and_may_not_carry_a_baseline(tmp_path):
    good = tmp_path / "trajectory-rules.yaml"
    good.write_text("rules: trajectory-rules/v1\nmust_not_call: [issue_refund]\n", encoding="utf-8")
    assert load_suite(good)["must_not_call"] == ["issue_refund"]
    typo = tmp_path / "typo.yaml"
    typo.write_text("rules: trajectory-rules/v1\nmust_cal: [x]\n", encoding="utf-8")
    with pytest.raises(RulesError, match="typo.yaml: unknown rule keys: must_cal"):
        load_suite(typo)
    base = tmp_path / "base.yaml"
    base.write_text("rules: trajectory-rules/v1\nbaseline: {runs: 30, deviations: 0}\n", encoding="utf-8")
    with pytest.raises(RulesError, match="belongs to one case"):
        load_suite(base)
    with pytest.raises(RulesError, match="no rules file"):
        load_suite(tmp_path / "missing.yaml")


def test_suite_invariants_hold_for_every_case(tmp_path):
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit", "cancel-placed"])
    suite = {"rules": "trajectory-rules/v1", "must_not_call": ["issue_refund"]}
    # A build that refunds without approval breaks the suite's invariant on the refund case only.
    result = run_suite(cases, flaky(1, ignore_approval=True), suite=suite)
    status = {v.case: v.status for v in result.verdicts}
    assert status == {"cancel-placed": "pass", "refund-over-limit": "fail"}
    assert "must not call issue_refund" in next(v.reason for v in result.verdicts if v.case == "refund-over-limit")


def test_calibrate_writes_only_the_baseline_into_the_case_file(tmp_path):
    cases = setup_cases(tmp_path, ["cancel-placed"])
    calibrate(cases, flaky(None), runs=3, suite={"rules": "trajectory-rules/v1", "must_call": ["lookup_order"]})
    written = yaml.safe_load((cases / "cancel-placed.rules.yaml").read_text(encoding="utf-8"))
    assert "must_call" not in written and written["baseline"]["runs"] == 3
