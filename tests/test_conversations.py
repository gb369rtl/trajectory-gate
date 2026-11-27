"""Multi-turn conversations: a recording can hold several user messages, replayed in order.

An agent that holds a conversation could not be gated while a recording held one
user input. Now each user message is replayed after the conversation so far, the
rules and the comparison cover every turn, a call matches only within its own user
turn, and the route diagram marks where the user spoke again. Single-input
recordings read and write exactly as before.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from trajectory_gate.compare import compare
from trajectory_gate.gate import run_case, run_suite
from trajectory_gate.harness import NotConversational, record_case
from trajectory_gate.recording import Call, Recording, Turn, validate
from trajectory_gate.report import case_record, comment
from trajectory_gate.rules import Rules, judge
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import Shop, load_cases, make_agent, outcome_matches
from trajectory_gate.viewer import route_svg

ROOT = Path(__file__).resolve().parents[1]
MORE = {c["case"]: c for c in load_cases("more_cases.yaml")}


def record(tmp_path, name, **switches) -> Path:
    c = MORE[name]
    rec = record_case(make_agent(policy_bot(**switches)), name, c["input"], Shop().tools())
    return rec.save(tmp_path / f"{name}.yaml")


def test_a_conversation_is_recorded_turn_by_turn(tmp_path):
    shop = Shop()
    c = MORE["address-change-two-turns"]
    rec = record_case(make_agent(policy_bot()), c["case"], c["input"], shop.tools())
    assert outcome_matches(shop, c)  # the address is changed only once the customer has given it
    assert [(t.user_turn, [x.tool for x in t.calls]) for t in rec.turns] == [(1, ["lookup_order"]), (1, ["check_policy"]), (2, ["update_address"])]
    assert rec.replies == ["I can change that address. What is the new delivery address?", "Done. I have taken care of that for you."]
    data = yaml.safe_load(rec.save(tmp_path / "c.yaml").read_text(encoding="utf-8"))
    validate(data)
    assert data["input"]["user_turns"] == 2 and [m["parts"][0]["content"] for m in data["input"]["messages"]] == c["input"]
    assert [t["user_turn"] for t in data["turns"]] == [1, 1, 2] and len(data["output"]["messages"]) == 2
    again = Recording.load(tmp_path / "c.yaml")
    assert again.inputs == c["input"] and again.replies == rec.replies and [t.user_turn for t in again.turns] == [1, 1, 2]
    assert [x.user_turn for x in again.calls] == [1, 1, 2]


def test_every_more_case_meets_its_outcome_with_the_policy_bot():
    for c in MORE.values():
        shop = Shop()
        faults = Rules.for_recording(ROOT / "examples" / "cases-extra" / f"{c['case']}.yaml").faults  # the fault cases' faults
        record_case(make_agent(policy_bot()), c["case"], c["input"], shop.tools(), faults=faults)
        assert outcome_matches(shop, c), c["case"]


def test_single_input_recordings_read_and_write_exactly_as_before():
    for path in sorted((ROOT / "examples" / "cases-offline").glob("*.yaml")):
        rec = Recording.load(path)
        assert not rec.is_conversation and rec.inputs == [rec.input_text]
        assert rec.to_yaml() == path.read_text(encoding="utf-8"), path.name


def test_a_conversation_replays_and_passes_unchanged_and_fails_where_a_later_turn_drifts(tmp_path):
    path = record(tmp_path, "status-then-cancel")
    (tmp_path / "status-then-cancel.rules.yaml").write_text("rules: trajectory-rules/v1\norder: [[check_policy, cancel_order]]\n", encoding="utf-8")
    assert run_case(path, lambda: make_agent(policy_bot())).status == "pass"
    # A build that skips the policy check: in this conversation that step is in the second user turn.
    v = run_suite(tmp_path, lambda: make_agent(policy_bot(skip_policy=True))).verdicts[0]
    assert v.status == "fail" and v.violations == ["check_policy must come before cancel_order"]
    where = case_record(v)["divergence"]
    assert where["text"] == "Runs 1–5 left the approved route at step 2, in user turn 2: check_policy was skipped."
    body = comment(run_suite(tmp_path, lambda: make_agent(policy_bot(skip_policy=True))))
    assert "approved  lookup_order ── │ ── check_policy ── cancel_order" in body
    assert "`│` marks where the user spoke again: this case is a conversation of 2 user turns" in body


def test_a_call_made_in_the_wrong_user_turn_does_not_match():
    def rec(*turns):
        n = iter(range(100))
        return Recording(case="c", agent={"name": "a"}, model={"provider": "p", "request_model": "m"}, tools=[], input_text="q",
                         followups=["q2"], turns=[Turn(i + 1, [Call(f"c{next(n)}", tool, args, user_turn=ut) for tool, args in calls], ut)
                                                  for i, (ut, calls) in enumerate(turns)])

    approved = rec((1, [("lookup_order", {"id": 1})]), (2, [("update_address", {"id": 1})]))
    early = rec((1, [("lookup_order", {"id": 1})]), (1, [("update_address", {"id": 1})]))  # acted before the user answered
    result = compare(approved, early, "superset")
    assert not result.passed and [c.tool for c in result.missing] == ["update_address"] and [c.tool for c in result.extra] == ["update_address"]
    assert not compare(approved, early, "strict").passed and compare(approved, approved, "strict").passed
    assert judge(approved, early, Rules(must_call=["update_address"])).violations == []  # the rules cover the whole conversation


def test_the_route_diagram_marks_each_user_turn(tmp_path):
    path = record(tmp_path, "address-change-two-turns")
    v = run_case(path, lambda: make_agent(policy_bot()))
    record_ = case_record(v)
    assert record_["inputs"] == MORE["address-change-two-turns"]["input"]
    assert [s.get("user_turn", 1) for s in record_["approved"]] == [1, 1, 2]
    svg = route_svg(record_)
    assert svg.count('class="user-turn"') == 1 and ">user 1</text>" in svg and ">user 2</text>" in svg
    assert "in 2 user turns" in svg and "step 3, user turn 2: update_address" in svg


def test_an_agent_that_cannot_continue_a_conversation_is_told_why(tmp_path):
    path = record(tmp_path, "status-then-cancel")

    class OneShot:
        def __init__(self):
            self.inner = make_agent(policy_bot())

        def run(self, text, tools):
            return self.inner.run(text, tools)

        def describe(self):
            return self.inner.describe()

    with pytest.raises(NotConversational, match="must accept history="):
        run_case(path, OneShot)
    v = run_suite(tmp_path, OneShot).verdicts[0]
    assert v.status == "error" and "this case has 2 user turns" in v.reason


def test_the_case_page_shows_the_conversation(tmp_path):
    from fastapi.testclient import TestClient

    from trajectory_gate.server import Config, create_app

    record(tmp_path / "cases", "address-change-two-turns")
    c = TestClient(create_app(Config(tmp_path / "cases", tmp_path / "report", agent="trajectory_gate.sample.more").prepare()))
    page = c.get("/cases/address-change-two-turns").text
    assert "a conversation of 2 user turns" in page and "User, turn 2" in page and "Send it to 40 Quay Street." in page
    assert "What is the new delivery address?" in page and "<ol class='steps' start='3'>" in page
    assert "lookup_order ─ check_policy │ update_address" in c.get("/recordings").text
