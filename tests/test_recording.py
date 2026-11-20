"""Stage 1: the recorder and the file format. A run of a sample agent becomes a readable recording."""

from __future__ import annotations

import jsonschema
import pytest
import yaml

from trajectory_gate.harness import record_case
from trajectory_gate.recording import Recording, validate
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import Shop, load_cases, make_agent, outcome_matches


def case(name: str) -> dict:
    return next(c for c in load_cases() if c["case"] == name)


def test_thirty_cases_each_with_an_outcome():
    cases = load_cases()
    assert len(cases) == 30 and len({c["case"] for c in cases}) == 30


def test_a_run_becomes_a_readable_recording(tmp_path):
    shop = Shop()
    c = case("refund-over-limit")
    rec = record_case(make_agent(policy_bot()), c["case"], c["input"], shop.tools())
    assert rec.tool_sequence == ["lookup_order", "check_policy", "request_approval"]
    assert outcome_matches(shop, c)

    path = rec.save(tmp_path / "refund-over-limit.yaml")
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    validate(data)  # matches the shared JSON Schema
    assert data["format"] == "trajectory-recording/v1"
    assert data["turns"][0]["calls"][0]["tool"] == "lookup_order"
    assert data["turns"][1]["calls"][0]["arguments"] == {"order_id": 4471, "action": "refund", "amount": 180.0}
    assert data["turns"][1]["calls"][0]["result"]["needs_approval"] is True
    assert data["model"]["provider"] == "scripted" and len(data["tools"]) == 6
    # Readable: plain block YAML, each tool call on its own lines, in order.
    assert text.index("lookup_order") < text.index("check_policy") < text.index("request_approval")
    again = Recording.load(path)
    assert again.tool_sequence == rec.tool_sequence and again.input_text == c["input"]


def test_parallel_calls_share_a_turn_and_errors_are_recorded():
    shop = Shop()
    c = case("refund-two-orders")
    rec = record_case(make_agent(policy_bot()), c["case"], c["input"], shop.tools())
    assert [len(t.calls) for t in rec.turns] == [2, 2, 1]
    assert outcome_matches(shop, c)
    missing = record_case(make_agent(policy_bot()), "x", "Refund order 9999 please.", Shop().tools())
    assert missing.calls[0].status == "error" and "not found" in missing.calls[0].error["message"]


def test_every_case_meets_its_outcome_with_the_policy_bot():
    for c in load_cases():
        shop = Shop()
        record_case(make_agent(policy_bot()), c["case"], c["input"], shop.tools())
        assert outcome_matches(shop, c), c["case"]


def test_invalid_recordings_are_rejected():
    with pytest.raises(jsonschema.ValidationError):
        validate({"format": "trajectory-recording/v1", "case": "x"})
