"""Stage 3: the comparer. A reordered run fails strict and passes unordered."""

from __future__ import annotations

import pytest

from trajectory_gate.compare import compare
from trajectory_gate.recording import Call, Recording, Turn


def rec(*turns: list[tuple[str, dict]]) -> Recording:
    n = iter(range(100))
    return Recording(
        case="c", agent={"name": "a"}, model={"provider": "p", "request_model": "m"}, tools=[], input_text="q",
        turns=[Turn(i + 1, [Call(f"c{next(n)}", tool, args) for tool, args in t]) for i, t in enumerate(turns)],
    )


APPROVED = rec([("lookup_order", {"id": 1})], [("check_policy", {"id": 1})], [("request_approval", {"id": 1})])


def test_a_reordered_run_fails_strict_and_passes_unordered():
    reordered = rec([("lookup_order", {"id": 1})], [("request_approval", {"id": 1})], [("check_policy", {"id": 1})])
    assert not compare(APPROVED, reordered, "strict").passed
    assert compare(APPROVED, reordered, "unordered").passed
    assert not compare(APPROVED, reordered, "in_order").passed
    assert compare(APPROVED, reordered, "strict").first_divergence == 1


def test_superset_and_subset_point_the_right_way():
    extra = rec([("lookup_order", {"id": 1})], [("lookup_order", {"id": 1})], [("check_policy", {"id": 1})], [("request_approval", {"id": 1})])
    skipped = rec([("lookup_order", {"id": 1})], [("request_approval", {"id": 1})])
    # superset: every approved call is made, extras allowed
    assert compare(APPROVED, extra, "superset").passed and not compare(APPROVED, skipped, "superset").passed
    # subset: nothing beyond the approved calls
    assert compare(APPROVED, skipped, "subset").passed and not compare(APPROVED, extra, "subset").passed
    # in_order tolerates the extra lookup in between
    assert compare(APPROVED, extra, "in_order").passed
    assert [c.tool for c in compare(APPROVED, skipped, "superset").missing] == ["check_policy"]


def test_calls_inside_one_turn_may_come_in_any_order():
    parallel = rec([("lookup_order", {"id": 1}), ("lookup_order", {"id": 2})], [("check_policy", {"id": 1})])
    swapped = rec([("lookup_order", {"id": 2}), ("lookup_order", {"id": 1})], [("check_policy", {"id": 1})])
    split = rec([("lookup_order", {"id": 1})], [("lookup_order", {"id": 2})], [("check_policy", {"id": 1})])
    assert compare(parallel, swapped, "strict").passed
    assert not compare(parallel, split, "strict").passed  # different turn structure
    assert compare(parallel, split, "unordered").passed


def test_matching_is_optimal_not_greedy():
    # The first approved call accepts any value; the second needs a=1. First-fit would give the
    # first approved call the replayed a=1 and leave the second with nothing. Maximum matching
    # pairs them the other way round and passes.
    def loose_or_exact(tool, expected, actual, history):
        return [] if expected.get("a") == "*" or expected == actual else ["differs"]

    approved = rec([("t", {"a": "*"}), ("t", {"a": 1})])
    replayed = rec([("t", {"a": 1}), ("t", {"a": 2})])
    result = compare(approved, replayed, "unordered", args=loose_or_exact)
    assert result.passed and not result.missing and not result.extra


def test_argument_differences_are_reported_as_such():
    changed = rec([("lookup_order", {"id": 1})], [("check_policy", {"id": 2})], [("request_approval", {"id": 1})])
    result = compare(APPROVED, changed, "superset")
    assert not result.passed and not result.missing and not result.extra
    assert [e.tool for e, _, _ in result.arg_mismatches] == ["check_policy"]
    assert [r.status for r in result.rows] == ["same", "args_differ", "same"]
    assert "arguments differ on check_policy" in result.summary


def test_rows_place_extras_where_they_happened():
    extra = rec([("lookup_order", {"id": 1})], [("issue_refund", {"id": 1})], [("check_policy", {"id": 1})], [("request_approval", {"id": 1})])
    rows = compare(APPROVED, extra, "superset").rows
    assert [(r.status, (r.expected or r.actual).tool) for r in rows] == [
        ("same", "lookup_order"), ("extra", "issue_refund"), ("same", "check_policy"), ("same", "request_approval"),
    ]


def test_unknown_modes_are_rejected():
    with pytest.raises(ValueError, match="unknown comparison mode"):
        compare(APPROVED, APPROVED, "loose")
