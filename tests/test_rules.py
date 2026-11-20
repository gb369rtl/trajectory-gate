"""Stage 4: the rules file and argument rules. One field can be exact while another is ignored."""

from __future__ import annotations

import pytest
from test_compare import rec

from trajectory_gate.harness import record_case
from trajectory_gate.replay import replay
from trajectory_gate.rules import Rules, RulesError, judge
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import Shop, make_agent

APPROVED = rec([("lookup_order", {"order_id": 4471})], [("request_approval", {"order_id": 4471, "note": "arrived broken"})])


def test_one_field_exact_while_another_is_ignored():
    rules = Rules.from_dict({"arguments": {"request_approval.order_id": "exact", "request_approval.note": "ignore"}})
    reworded = rec([("lookup_order", {"order_id": 4471})], [("request_approval", {"order_id": 4471, "note": "the parcel was damaged"})])
    wrong_order = rec([("lookup_order", {"order_id": 4471})], [("request_approval", {"order_id": 4472, "note": "arrived broken"})])
    assert judge(APPROVED, reworded, rules).matches
    result = judge(APPROVED, wrong_order, rules)
    assert not result.matches
    assert result.comparison.arg_mismatches[0][2] == ["request_approval.order_id: expected 4471, got 4472"]


def test_ignored_fields_also_leave_the_replay_lookup():
    rules = Rules.from_dict({"arguments": {"request_approval.note": "ignore", "*.created_at": {"type": "datetime"}}})
    assert rules.ignored_in_lookup() == {"request_approval": {"note"}, "*": {"created_at"}}


def test_matchers():
    rules = Rules.from_dict({"arguments": {
        "t.code": {"regex": "[A-Z]{3}-\\d+"}, "t.when": {"type": "datetime"}, "t.amount": {"approx": 0.5},
        "t.tags": "unordered_list", "t.order_id": {"ref": "lookup_order.arguments.order_id"},
    }})
    m = rules.matcher()
    history = rec([("lookup_order", {"order_id": 4471})]).calls
    good = {"code": "ABC-12", "when": "2026-11-20T10:00:00Z", "amount": 180.2, "tags": ["b", "a"], "order_id": 4471}
    expected = {"code": "XYZ-1", "when": "2026-01-01T00:00:00Z", "amount": 180.0, "tags": ["a", "b"], "order_id": 1}
    assert m("t", expected, good, history) == []
    bad = {"code": "abc", "when": "yesterday", "amount": 181, "tags": ["a"], "order_id": 9}
    problems = m("t", expected, bad, history)
    assert len(problems) == 5 and any("does not equal lookup_order.arguments.order_id (4471)" in p for p in problems)


def test_invariants():
    rules = Rules.from_dict({"must_call": ["check_policy"], "must_not_call": ["issue_refund"], "order": [["check_policy", "request_approval"]]})
    run = rec([("lookup_order", {})], [("request_approval", {})], [("check_policy", {})], [("issue_refund", {})])
    assert rules.violations(run) == ["must not call issue_refund, but it was called", "check_policy must come before request_approval"]


def test_unknown_keys_and_rules_are_errors():
    for bad in ({"compare": "loose"}, {"arguments": {"t.x": "fuzzy"}}, {"arguments": {"t.x": {"type": "date"}}},
                {"extra_key": 1}, {"arguments": {"nodot": "exact"}}):
        with pytest.raises(RulesError):
            Rules.from_dict(bad)


def test_rules_file_next_to_recording(tmp_path):
    shop = Shop()
    r = record_case(make_agent(policy_bot()), "refund-over-limit", "Refund order 4471, it arrived broken.", shop.tools())
    path = r.save(tmp_path / "refund-over-limit.yaml")
    (tmp_path / "refund-over-limit.rules.yaml").write_text(
        "rules: trajectory-rules/v1\ncompare: superset\nmust_not_call: [issue_refund]\narguments:\n  request_approval.note: ignore\n", encoding="utf-8")
    rules = Rules.for_recording(path)
    assert rules.must_not_call == ["issue_refund"]
    # A build that words the approval note differently still matches; one that refunds directly does not.
    replayed, _, _ = replay(make_agent(policy_bot()), r, ignored=rules.ignored_in_lookup())
    assert judge(r, replayed, rules).matches
    bad, _, _ = replay(make_agent(policy_bot(ignore_approval=True)), r, ignored=rules.ignored_in_lookup())
    assert judge(r, bad, rules).violations == ["must not call issue_refund, but it was called"]
