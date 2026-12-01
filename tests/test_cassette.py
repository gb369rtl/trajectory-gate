"""The zero-model tier: the model's answers come from the recording too, valid only while prompt, tools and model are unchanged."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from trajectory_gate import cassette
from trajectory_gate.cli import main
from trajectory_gate.gate import run_suite
from trajectory_gate.recording import Recording
from trajectory_gate.report import load_check
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import make_agent

ROOT = Path(__file__).resolve().parents[1]
OFFLINE, EXTRA = ROOT / "examples" / "cases-offline", ROOT / "examples" / "cases-extra"
HAIKU = ROOT / "replay" / "data" / "haiku-cases" / "cases"


def never_called():
    agent = make_agent(policy_bot())

    def boom(**kw):
        raise AssertionError("the cassette tier called the model")

    agent.llm.complete = boom
    return agent


def test_the_unchanged_agent_plays_every_case_from_the_recording_with_no_model_call():
    result = run_suite(OFFLINE, never_called, tier="cassette")
    assert result.verdict == "passed" and len(result.verdicts) == 30
    assert all(v.repeats == 1 and v.cost_usd == 0 for v in result.verdicts)
    assert result.source == "cassette replays"


def test_conversations_and_faults_play_too():
    result = run_suite(EXTRA, never_called, tier="cassette")
    assert result.verdict == "passed", [v.reason for v in result.verdicts]


def test_a_changed_prompt_model_or_tool_needs_a_live_run_never_a_pass():
    from trajectory_gate.sample import drifted

    prompt = run_suite(OFFLINE, drifted.stand_in_agent, tier="cassette", only=["refund-over-limit"]).verdicts[0]
    assert prompt.status == "inconclusive" and prompt.reason.startswith("needs a live run: the system prompt changed")

    def other_model():
        agent = make_agent(policy_bot())
        agent.llm.model = "policy-bot-2"
        return agent

    model = run_suite(OFFLINE, other_model, tier="cassette", only=["refund-over-limit"]).verdicts[0]
    assert model.status == "inconclusive" and "the model changed: recorded with scripted:policy-bot, this build uses scripted:policy-bot-2" in model.reason

    def other_tools():
        agent = make_agent(policy_bot())
        agent.tool_specs = agent.tool_specs[:-1]
        return agent

    tools = run_suite(OFFLINE, other_tools, tier="cassette", only=["refund-over-limit"]).verdicts[0]
    assert tools.status == "inconclusive" and "the tool definitions changed (update_address)" in tools.reason


def test_a_code_change_that_moves_the_route_fails():
    def cut_short():
        agent = make_agent(policy_bot())
        agent.max_turns = 2  # a harness change: the loop stops before the agent finishes
        return agent

    v = run_suite(OFFLINE, cut_short, tier="cassette", only=["refund-over-limit"]).verdicts[0]
    assert v.status == "fail" and "request_approval" in v.runs[0].comparison.summary


def test_the_cassette_answers_by_user_turn_and_model_turn():
    rec = Recording.load(EXTRA / "address-change-two-turns.yaml")
    script = cassette.script(rec)
    assert len(script) == 2 and all(isinstance(turn[-1], str) for turn in script)  # each user turn ends in its reply


def test_tg_check_needs_no_key_for_the_cassette_tier(tmp_path, monkeypatch):
    """Real recordings made with Claude Haiku 5.5, checked with no key at all: what a fork's pull request can run."""
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TG_MODEL", "anthropic:claude-haiku-5-5")
    out = tmp_path / "r"
    # The approved recording of the policy outage already breaks its own rules (Haiku retried and cancelled),
    # so the cassette fails it, as the recorded live check of the unchanged agent did, at no cost.
    assert main(["check", "--cases", str(HAIKU), "--tier", "cassette", "--report-dir", str(out)]) == 1
    record = load_check(out)
    assert record["counts"] == {"cases": 4, "failed": 1, "inconclusive": 0, "replays": 4} and record["source"] == "cassette replays"
    failed = {c["case"] for c in record["cases"] if c["status"] == "fail"}
    live = json.loads((ROOT / "replay" / "data" / "haiku-cases" / "check-unchanged" / "check.json").read_text(encoding="utf-8"))
    assert failed == {"fault-policy-down"} and {c["case"]: c["status"] for c in live["cases"]}["fault-policy-down"] == "fail"
    comment = (out / "comment.md").read_text(encoding="utf-8")
    assert "4 cassette replays across 4 cases" in comment and "$0.00" in comment
    assert main(["check", "--cases", str(HAIKU), "--report-dir", str(tmp_path / "live")]) == 2  # the live tier still needs the key


def test_the_action_takes_a_tier_and_the_fork_example_uses_it():
    import yaml

    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    assert action["inputs"]["tier"]["default"] == ""
    wf = yaml.safe_load((ROOT / "examples" / "github" / "trajectory-gate-forks.yml").read_text(encoding="utf-8"))
    job = wf["jobs"]["cassette"]
    assert "head.repo.full_name != github.repository" in job["if"]
    gate = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("gb369rtl/trajectory-gate"))
    assert gate["with"]["tier"] == "cassette" and "env" not in gate  # no secret: forks get none, and it needs none
    assert wf["permissions"] == {"contents": "read"}


@pytest.mark.parametrize("name", ["refund-over-limit", "cancel-and-refund"])
def test_recorded_call_ids_and_arguments_are_what_the_cassette_returns(name):
    rec = Recording.load(OFFLINE / f"{name}.yaml")
    first = cassette.script(rec)[0][0]
    assert [(c.name, json.dumps(c.arguments, sort_keys=True)) for c in first] == [
        (c.tool, json.dumps(c.arguments, sort_keys=True)) for c in rec.turns[0].calls]
