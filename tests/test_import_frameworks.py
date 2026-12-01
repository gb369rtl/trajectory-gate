"""Framework and interchange importers, on fixtures written by the frameworks' own code (fixtures/frameworks/make_fixtures.py)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from trajectory_gate import budget, importers
from trajectory_gate.adapters import claude_agent_sdk
from trajectory_gate.cli import main
from trajectory_gate.recording import Recording, validate
from trajectory_gate.rules import Rules

FIX = Path(__file__).parent / "fixtures" / "frameworks"


def load(name: str, **kw) -> Recording:
    rec = importers.load(FIX / name, "c", **kw)
    validate(rec.to_dict())
    return rec


def test_each_format_is_detected():
    assert importers.detect(FIX / "atif-subagent.json") == "atif"
    assert importers.detect(FIX / "openinference-trace.json") == "openinference"
    assert importers.detect(FIX / "openai-agents-handoff.jsonl") == "openai-agents"
    assert importers.detect(FIX / "langgraph-messages.json") == "langchain"
    assert importers.detect(FIX / "claude-agent-sdk.jsonl") == "claude-code-stream"


def test_atif_with_an_embedded_subagent():
    rec = load("atif-subagent.json")
    assert rec.source["format"] == "atif" and rec.agent == {"name": "openhands", "build": "1.4.0", "prompt_sha256": None}
    assert rec.model["provider"] == "openai" and rec.model["request_model"] == "gpt-5.6"
    assert rec.input_text == "Fix the failing test in tests/test_app.py." and rec.output_text == "Fixed: the test expected the old name."
    assert [[(c.tool, c.agent) for c in t.calls] for t in rec.turns] == [
        [("run_shell", None)], [("delegate", None)], [("read_file", "investigator")], [("edit_file", None), ("run_shell", None)]]
    sub = rec.turns[2].calls[0]
    assert sub.parent_call_id == "call-2" and sub.result == "assert name == 'old'"
    assert rec.turns[0].calls[0].result == "1 failed"
    # final_metrics win; cached tokens are kept apart, as agentllm keeps them
    assert rec.usage == {"input_tokens": 1000, "output_tokens": 130, "cache_read_input_tokens": 3500, "cost_usd": 0.012, "model_turns": 3,
                         "model_latency_ms": None}
    assert budget.value(rec, "tokens") == 4500 + 130


def test_openinference_spans():
    rec = load("openinference-trace.json")
    assert rec.source["format"] == "openinference"
    assert rec.model["provider"] == "anthropic" and rec.model["request_model"] == "claude-sonnet-5-5"
    assert rec.input_text == "Refund order 4471" and rec.output_text == "Asked for approval."
    assert [[(c.tool, c.agent) for c in t.calls] for t in rec.turns] == [
        [("lookup_order", None)], [("check_policy", "policy-checker")], [("request_approval", None)]]
    assert rec.calls[0].arguments == {"order_id": 4471} and rec.calls[0].result == {"total": 180.0}
    failed = rec.calls[1]
    assert failed.status == "error" and failed.error["message"] == "policy service 503"
    assert rec.usage["input_tokens"] == 2000 and rec.usage["output_tokens"] == 90 and rec.usage["model_turns"] == 3


def test_openai_agents_sdk_traces_with_a_handoff():
    rec = load("openai-agents-handoff.jsonl", prompt="Refund order 4471", model="gpt-5.6")
    assert rec.source["format"] == "openai-agents" and rec.agent["name"] == "triage"
    assert rec.environment["workflow"] == "support-desk" and rec.model["request_model"] == "gpt-5.6"
    assert [[(c.tool, c.agent) for c in t.calls] for t in rec.turns] == [
        [("lookup_order", None), ("lookup_customer", None)], [("handoff", None)], [("check_policy", "refunds")], [("request_approval", "refunds")]]
    assert rec.turns[1].calls[0].arguments == {"from": "triage", "to": "refunds"}
    assert rec.calls[0].arguments == {"order_id": 4471} and rec.calls[0].result["total"] == 180.0
    approval = rec.calls[-1]
    assert approval.status == "error" and approval.error["message"] == "approval queue unavailable"
    assert rec.usage["model_turns"] == 4 and rec.usage["cache_read_input_tokens"] == 3700
    assert rec.usage["input_tokens"] == 900 + 1000 + 1200 + 1300 - 3700 and rec.usage["output_tokens"] == 115
    # Rules see the nested route: approval must come before a refund, whichever agent made the calls.
    assert Rules.from_dict({"must_call": ["check_policy"]}).violations(rec) == []


def test_langgraph_messages_from_a_supervisor_and_a_sub_agent():
    rec = load("langgraph-messages.json")
    assert rec.source["format"] == "langchain" and rec.agent["name"] == "supervisor"
    assert rec.model["request_model"] == "claude-sonnet-5-5"
    assert rec.input_text == "Refund order 4471, it arrived broken."
    assert rec.output_text == "I have asked a colleague to approve the refund."
    assert [[(c.tool, c.agent) for c in t.calls] for t in rec.turns] == [
        [("lookup_order", None)], [("check_policy", "refunds_agent"), ("request_approval", "refunds_agent")]]
    assert rec.calls[0].result == {"order_id": 4471, "total": 180.0}
    assert rec.calls[2].status == "error" and rec.calls[2].error["message"] == "approval queue unavailable"
    assert rec.usage["model_turns"] == 3 and rec.usage["output_tokens"] == 90 and rec.usage["cache_read_input_tokens"] == 600


def test_the_claude_agent_sdks_messages_written_out_by_the_adapter():
    rec = load("claude-agent-sdk.jsonl", prompt="Refund order 4471")
    assert rec.model["request_model"] == "claude-haiku-5-5" and rec.agent["build"] == "2.1.333"
    assert [c.tool for c in rec.calls] == ["mcp__orders__lookup_order", "Read"]
    assert rec.calls[1].arguments == {"file_path": "$WORKSPACE/POLICY.md"}
    assert rec.output_text == "This refund needs approval; I have not issued it." and rec.usage["cost_usd"] == 0.003


@dataclass
class TextBlock:
    text: str


@dataclass
class ToolUseBlock:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class ToolResultBlock:
    tool_use_id: str
    content: Any = None
    is_error: bool | None = None


@dataclass
class AssistantMessage:
    content: list[Any]
    model: str
    parent_tool_use_id: str | None = None
    message_id: str | None = None
    usage: dict[str, Any] | None = None


@dataclass
class UserMessage:
    content: Any
    parent_tool_use_id: str | None = None


@dataclass
class ResultMessage:
    subtype: str
    duration_ms: int
    duration_api_ms: int
    is_error: bool
    num_turns: int
    session_id: str
    total_cost_usd: float | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    result: str | None = None


def test_the_adapter_reads_sdk_messages_by_class_name_and_fields(tmp_path):
    """Stand-ins with the SDK's class names and fields (checked against claude-agent-sdk), in process: no SDK needed."""
    messages = [
        AssistantMessage([TextBlock("Looking it up."), ToolUseBlock("t1", "Agent", {"subagent_type": "researcher", "prompt": "find"})], "claude-opus-5-5",
                         message_id="m1"),
        AssistantMessage([ToolUseBlock("t2", "WebFetch", {"url": "https://docs.python.org/3/"})], "claude-opus-5-5", parent_tool_use_id="t1",
                         message_id="m2"),
        UserMessage([ToolResultBlock("t2", [{"type": "text", "text": "the page"}])], parent_tool_use_id="t1"),
        UserMessage([ToolResultBlock("t1", "found it")]),
        AssistantMessage([TextBlock("Done.")], "claude-opus-5-5", message_id="m3"),
        ResultMessage("success", 100, 80, False, 3, "s", 0.01, {"input_tokens": 3, "output_tokens": 4}, "Done."),
    ]
    rec = claude_agent_sdk.recording(messages, "x", prompt="Find it")
    assert [(c.tool, c.agent) for c in rec.calls] == [("Agent", None), ("WebFetch", "researcher")]
    assert rec.calls[1].result == "the page" and rec.output_text == "Done." and rec.usage["model_turns"] == 3
    path = claude_agent_sdk.save(messages, tmp_path / "run-1.jsonl")
    assert main(["import", str(path), "--case", "x", "--cases", str(tmp_path / "cases"), "--prompt", "Find it"]) == 0
    assert Recording.load(tmp_path / "cases" / "x.yaml").tool_sequence == ["Agent", "WebFetch"]


def test_tg_import_takes_each_format(tmp_path):
    for name in ("atif-subagent.json", "openinference-trace.json", "openai-agents-handoff.jsonl", "langgraph-messages.json"):
        assert main(["import", str(FIX / name), "--case", name.split(".")[0], "--cases", str(tmp_path)]) == 0, name
    assert len(list(tmp_path.glob("*.yaml"))) == 4
