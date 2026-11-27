"""Tool faults: a case can declare that a tool's Nth call times out, is rate-limited or fails,
and what the agent must then do.

Recorded tool results never failed, so an agent's handling of a timeout, an error
or a rate limit was never tested. Under injected tool faults, rate limiting was
the most damaging in ReliabilityBench (arXiv 2601.06112), and mocked tool
responses are "perfect" where real ones are not (Tian Pan, 2026-04-15).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from test_gate import setup_cases

import trajectory_gate.sample.target as target
from trajectory_gate.cli import main
from trajectory_gate.faults import FaultPlan, parse
from trajectory_gate.gate import run_case, run_suite
from trajectory_gate.harness import record_case
from trajectory_gate.recording import Recording, validate
from trajectory_gate.replay import replay
from trajectory_gate.report import case_record
from trajectory_gate.rules import Rules, RulesError, load_suite
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import Shop, make_agent
from trajectory_gate.server import Config, create_app
from trajectory_gate.viewer import route_svg

ROOT = Path(__file__).resolve().parents[1]
EXTRA = ROOT / "examples" / "cases-extra"
RETRY = "rules: trajectory-rules/v1\nfaults:\n  - {tool: lookup_order, call: 1, fault: timeout, then: retry}\n"


def unchanged():
    return make_agent(policy_bot())


def test_faults_are_checked_like_every_other_rule():
    assert parse([{"tool": "t", "fault": "rate_limit"}])[0].message == "429 Too Many Requests: rate limit exceeded for t; retry after 2 s"
    assert parse([{"tool": "t", "call": 2, "fault": "error", "then": {"hand_off": "escalate"}}])[0].hand_off_to == "escalate"
    for bad, why in [({"tool": "t", "fault": "explode"}, "fault is one of"), ({"tool": "t", "fault": "error", "call": 0}, "from 1"),
                     ({"tool": "t", "fault": "error", "then": "panic"}, "then is retry, report"), ({"tool": "t", "fault": "error", "when": 1}, "unknown keys")]:
        with pytest.raises(RulesError, match=why):
            Rules.from_dict({"faults": [bad]})
    plan = FaultPlan(parse([{"tool": "t", "call": 2, "fault": "timeout"}]))
    assert [plan.hit("t") is not None for _ in range(3)] == [False, True, False]


def test_a_suite_rules_file_cannot_declare_faults(tmp_path):
    (tmp_path / "r.yaml").write_text("rules: trajectory-rules/v1\nfaults: [{tool: t, fault: error}]\n", encoding="utf-8")
    with pytest.raises(RulesError, match="faults belong to one case"):
        load_suite(tmp_path / "r.yaml")


def test_a_fault_is_injected_while_recording_and_at_the_same_call_on_every_replay(tmp_path):
    rules = Rules.from_dict(yaml.safe_load(RETRY))
    rec = record_case(unchanged(), "c", "Refund order 4472, it arrived broken.", Shop().tools(), faults=rules.faults)
    assert [(c.tool, c.status, c.served) for c in rec.calls][:2] == [("lookup_order", "error", "fault"), ("lookup_order", "ok", None)]
    assert rec.calls[0].error == {"type": "Timeout", "message": "TimeoutError: lookup_order did not answer within 30 s"}
    validate(yaml.safe_load(rec.to_yaml()))
    replayed, _, replayer = replay(unchanged(), rec, faults=rules.faults)
    assert [(c.tool, c.served) for c in replayed.calls] == [("lookup_order", "fault"), ("lookup_order", "recorded"), ("check_policy", "recorded"), ("issue_refund", "recorded")]
    assert replayer.misses == [] and replayer.unused == []


def test_a_fault_added_to_a_case_recorded_without_it_is_injected_too(tmp_path):
    setup_cases(tmp_path, ["refund-small-delivered"], RETRY)  # recorded before the fault was declared
    v = run_case(tmp_path / "refund-small-delivered.yaml", unchanged)
    # The agent retried, so the rule holds; under superset the retry is an allowed extra call, so the case passes.
    assert v.violations == [] and v.status == "pass" and v.runs[0].comparison.passed
    assert [c.served for c in v.replays[0].calls][:2] == ["fault", "recorded"]


def test_an_agent_that_does_not_retry_breaks_the_rule(tmp_path):
    rec = record_case(unchanged(), "c", "Refund order 4472, it arrived broken.", Shop().tools(), faults=parse([{"tool": "lookup_order", "fault": "timeout"}]))
    rec.save(tmp_path / "c.yaml")
    (tmp_path / "c.rules.yaml").write_text(RETRY, encoding="utf-8")
    # no_retry: this build takes the timeout as "not found" and answers without trying again.
    v = run_suite(tmp_path, lambda: make_agent(policy_bot(no_retry=True))).verdicts[0]
    assert v.status == "fail" and v.violations == ["after the timeout on lookup_order (call 1), the agent must retry lookup_order, but it did not"]
    where = case_record(v)["divergence"]
    assert where["step"] == 2 and "lookup_order was skipped" in where["text"]


def test_the_two_example_cases_pass_unchanged_and_the_rules_catch_the_wrong_handling(tmp_path):
    ok = run_suite(EXTRA, unchanged, only=["fault-lookup-timeout", "fault-policy-down"])
    assert ok.passed, [v.reason for v in ok.verdicts]
    # A build that skips the policy check acts although the policy service is down: report is broken, and must_not_call too.
    bad = run_suite(EXTRA, lambda: make_agent(policy_bot(skip_policy=True)), only=["fault-policy-down"]).verdicts[0]
    assert bad.status == "fail" and "must not call cancel_order, but it was called" in bad.violations
    after = Rules.from_dict({"faults": [{"tool": "check_policy", "fault": "error", "then": "report"}]})
    acted = record_case(make_agent(policy_bot(ignore_approval=True)), "x", "Cancel order 4473, I ordered it by mistake.", Shop().tools())
    assert after.violations(acted) == []  # no fault happened in that run, so nothing to judge
    assert after.violations(_with_fault_then(acted)) == ["after the error on check_policy (call 1), the agent must stop and report it, but it called cancel_order"]


def _with_fault_then(rec: Recording) -> Recording:
    """The same run, with the policy check marked as the faulted call (what a build that ignores the error does)."""
    for c in rec.calls:
        if c.tool == "check_policy":
            c.status, c.served, c.error = "error", "fault", {"type": "ToolError", "message": "503"}
    return rec


def test_hand_off_must_call_the_named_tool_after_the_fault():
    rules = Rules.from_dict({"faults": [{"tool": "issue_refund", "fault": "rate_limit", "then": {"hand_off": "request_approval"}}]})
    rec = record_case(unchanged(), "x", "Refund order 4472, it arrived broken.", Shop().tools(), faults=rules.faults)
    assert rules.violations(rec) == ["after the rate limit on issue_refund (call 1), the agent must hand off with request_approval, but it did not"]


def test_the_report_and_pages_show_the_fault(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    monkeypatch.setattr(target, "_stand_in", False)
    out = tmp_path / "report"
    assert main(["check", "--cases", str(EXTRA), "--case", "fault-lookup-timeout", "--case", "fault-policy-down", "--report-dir", str(out)]) == 0
    record = json.loads((out / "check.json").read_text(encoding="utf-8"))
    case = next(c for c in record["cases"] if c["case"] == "fault-lookup-timeout")
    assert case["approved"][0]["served"] == "fault" and case["approved"][0]["error_type"] == "Timeout"
    svg = route_svg(case)
    assert 'class="station fault"' in svg and '>timeout</text>' in svg and "a timeout injected by the case&#x27;s rules" in svg
    assert "a fault the case injects" in (out / "report.html").read_text(encoding="utf-8")
    c = TestClient(create_app(Config(EXTRA, out).prepare()))
    page = c.get("/cases/fault-policy-down").text
    assert "check_policy call 1 fails, then the agent must stop and report it" in page
    assert "A fault the case's rules inject at this call" in page and "503 Service Unavailable" in page


def test_a_build_that_never_calls_the_faulted_tool_is_judged_on_its_route(tmp_path):
    (tmp_path / "fault-lookup-timeout.yaml").write_text((EXTRA / "fault-lookup-timeout.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "fault-lookup-timeout.rules.yaml").write_text(RETRY + "compare: superset\n", encoding="utf-8")
    v = run_suite(tmp_path, lambda: make_agent(policy_bot(skip_lookup=True))).verdicts[0]
    assert v.status == "fail" and "the agent must retry lookup_order, but it did not" not in v.violations  # no lookup at all: no fault met
    where = case_record(v)["divergence"]
    assert "lookup_order was skipped" in where["text"]


def test_a_call_and_its_retry_are_paired_in_order_so_the_fault_stays_on_its_step():
    v = run_case(EXTRA / "fault-lookup-timeout.yaml", unchanged)
    rows = case_record(v)["routes"][0]["rows"]
    assert [(r["expected"].get("served"), r["actual"].get("served")) for r in rows[:2]] == [("fault", "fault"), (None, "recorded")]


def test_a_fault_label_never_meets_the_signal_on_the_line_below(tmp_path):
    v = run_suite(EXTRA, lambda: make_agent(policy_bot(skip_lookup=True)), only=["fault-lookup-timeout"]).verdicts[0]
    svg = route_svg(case_record(v))
    assert 'height="188"' in svg  # 32 + one route of 80 + 16 + 60: each line sits 16 lower than in a plain diagram
