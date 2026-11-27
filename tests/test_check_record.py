"""The check record (check.json): every route the runs took, and where each one left the approved route."""

from __future__ import annotations

import json

from test_compare import rec
from test_gate import flaky, setup_cases

from trajectory_gate.cli import main
from trajectory_gate.gate import CaseVerdict, run_suite
from trajectory_gate.report import case_record, load_check, runs_label
from trajectory_gate.rules import Rules, judge
from trajectory_gate.viewer import render

APPROVED = rec([("lookup_order", {"order_id": 1})], [("check_policy", {"order_id": 1})], [("request_approval", {"order_id": 1})])


def verdict(*runs, rules=None):
    rules = rules or Rules()
    judged = [judge(APPROVED, r, rules) for r in runs]
    return CaseVerdict("c", "fail", len(judged), sum(not j.matches for j in judged), [], 0.0, None, judged)


def test_where_a_run_left_the_route_for_each_kind_of_drift():
    skipped = rec([("lookup_order", {"order_id": 1})], [("request_approval", {"order_id": 1})])
    where = case_record(verdict(skipped))["divergence"]
    assert where["step"] == 2 and where["text"] == "Run 1 left the approved route at step 2: check_policy was skipped."

    changed = rec([("lookup_order", {"order_id": 1})], [("check_policy", {"order_id": 2})], [("request_approval", {"order_id": 1})])
    assert "step 2: check_policy was called with different arguments (check_policy.order_id: expected 1, got 2)" in case_record(verdict(changed))["divergence"]["text"]

    # Under superset an extra call is allowed, so the failure is the forbidden tool the rules name.
    forbidden = rec([("lookup_order", {"order_id": 1})], [("check_policy", {"order_id": 1})], [("issue_refund", {"order_id": 1})], [("request_approval", {"order_id": 1})])
    text = case_record(verdict(forbidden, rules=Rules(must_not_call=["issue_refund"])))["divergence"]["text"]
    assert text == "Run 1 left the approved route after step 2: called issue_refund, which the rules forbid."

    reordered = rec([("lookup_order", {"order_id": 1})], [("request_approval", {"order_id": 1})], [("check_policy", {"order_id": 1})])
    record = case_record(verdict(reordered, rules=Rules(compare="strict")))
    assert record["divergence"]["step"] == 2 and "out of order" in record["divergence"]["text"]


def test_runs_that_took_the_same_route_are_one_line():
    skipped = rec([("lookup_order", {"order_id": 1})], [("request_approval", {"order_id": 1})])
    record = case_record(verdict(APPROVED, skipped, APPROVED, skipped, skipped))
    assert [(r["label"], r["matches"]) for r in record["routes"]] == [("runs 1 and 3", True), ("runs 2, 4 and 5", False)]
    assert record["divergence"]["route"] == 2 and record["divergence"]["run"] == 2
    assert [r["route"] for r in record["runs"]] == [1, 2, 1, 2, 2]
    assert runs_label([1, 2, 3]) == "runs 1–3" and runs_label([7]) == "run 7" and runs_label([1, 3, 5, 7, 9]) == "5 runs"


def test_check_writes_a_record_the_viewer_can_draw_again(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    setup_cases(tmp_path / "cases", ["refund-over-limit", "status-shipped"])
    out = tmp_path / "report"
    assert main(["check", "--agent", "trajectory_gate.sample.drifted", "--cases", str(tmp_path / "cases"), "--report-dir", str(out)]) == 1
    record = load_check(out)
    assert record["format"] == "trajectory-check/v1" and record["passed"] is False
    assert record["counts"] == {"cases": 2, "failed": 1, "inconclusive": 0, "replays": 10}
    assert record["model"] == {"provider": "scripted", "model": "policy-bot", "stand_in": True, "label": "policy-bot, a rule-based stand-in for a model"}
    assert "rule 2" in record["agent_description"] and record["agent"] == "trajectory_gate.sample.drifted"
    case = next(c for c in record["cases"] if c["case"] == "refund-over-limit")
    assert case["rule"] == "no baseline" and case["repeats"] == 5  # no baseline: one deviation decides, no escalation
    assert case["divergence"]["text"] == "Runs 1–5 left the approved route at step 2: check_policy was skipped."
    page = (out / "report.html").read_text(encoding="utf-8")
    assert 'id="diverge-refund-over-limit"' in page and 'class="aspect"' in page  # the signal over the station
    assert "fonts.googleapis" not in page and "data:font/woff2;base64," in page  # opens offline
    assert render(record).count("<svg") == page.count("<svg")  # the record alone redraws the same page
    assert json.loads((out / "summary.json").read_text())["passed"] is False


def test_render_takes_a_suite_result_too(tmp_path):
    setup_cases(tmp_path, ["cancel-placed"])
    page = render(run_suite(tmp_path, flaky(None)))
    assert "Trajectory check passed: 1 of 1 cases follow their approved routes" in page
