"""Stage 2: the replayer. The same agent runs offline from its recording."""

from __future__ import annotations

from trajectory_gate.harness import record_case
from trajectory_gate.recording import validate
from trajectory_gate.replay import MISS_MESSAGE, call_key, replay
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import Shop, load_cases, make_agent


def recorded(name: str):
    c = next(c for c in load_cases() if c["case"] == name)
    return record_case(make_agent(policy_bot()), c["case"], c["input"], Shop().tools())


def test_the_same_agent_runs_offline_from_its_recording():
    rec = recorded("cancel-and-refund")
    # No Shop here: every result comes from the file.
    replayed, run, replayer = replay(make_agent(policy_bot()), rec)
    assert replayed.tool_sequence == rec.tool_sequence
    assert all(c.served == "recorded" for c in replayed.calls)
    assert replayer.misses == [] and replayer.unused == []
    assert run.output_text == rec.output_text
    assert [c.result for c in replayed.calls] == [c.result for c in rec.calls]
    validate(replayed.to_dict())
    assert replayed.source["kind"] == "replay"


def test_every_case_replays_cleanly():
    for c in load_cases():
        rec = record_case(make_agent(policy_bot()), c["case"], c["input"], Shop().tools())
        replayed, _, replayer = replay(make_agent(policy_bot()), rec)
        assert replayed.tool_sequence == rec.tool_sequence and not replayer.misses, c["case"]


def test_an_unexpected_call_is_a_marked_miss_not_a_crash():
    rec = recorded("refund-over-limit")
    # This build skips the policy check and refunds directly: neither call is in the recording.
    replayed, run, replayer = replay(make_agent(policy_bot(skip_policy=True)), rec)
    assert [c.tool for c in replayer.misses] == ["issue_refund"]
    miss = replayer.misses[0]
    assert miss.served == "miss" and miss.status == "error" and miss.error["message"] == MISS_MESSAGE
    assert run.finish_reason == "end"  # the run went on to the end
    assert {c.tool for c in replayer.unused} == {"check_policy", "request_approval"}


def test_repeated_identical_calls_are_served_in_order():
    rec = recorded("refund-small-delivered")
    replayed, _, replayer = replay(make_agent(policy_bot(extra_lookup=True)), rec)
    lookups = [c for c in replayed.calls if c.tool == "lookup_order"]
    assert [c.served for c in lookups] == ["recorded", "miss"]  # recorded once, so the second identical call misses


def test_ignored_fields_leave_the_lookup_key():
    a = call_key("request_approval", {"order_id": 1, "note": "first wording"}, {"request_approval": {"note"}})
    b = call_key("request_approval", {"order_id": 1, "note": "other wording"}, {"request_approval": {"note"}})
    assert a == b
    assert call_key("t", {"a": 1, "b": 2}) == call_key("t", {"b": 2, "a": 1})
