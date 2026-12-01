"""Write the framework fixtures with the frameworks' own code, so their shapes are the real ones.

Run from the repository root (the packages are installed for this run only, not added to the project):

    uv run --no-project --python 3.13 --with openai-agents --with langchain-core --with claude-agent-sdk \\
        --with harbor --with openinference-semantic-conventions python tests/fixtures/frameworks/make_fixtures.py

- openai-agents-handoff.jsonl: the OpenAI Agents SDK's tracing API, with a processor writing each
  trace's and span's export() as a line, as a TracingProcessor would. The run is staged with the
  SDK's span functions; no model is called.
- langgraph-messages.json: langchain_core messages, dumped with messages_to_dict.
- atif-subagent.json: an ATIF v1.8 trajectory with an embedded subagent, checked with Harbor's own
  validator (harbor.utils.trajectory_validator).
- openinference-trace.json: OTLP JSON whose attribute names come from openinference-semantic-conventions.
- claude-agent-sdk.jsonl: claude_agent_sdk message objects, written out with
  trajectory_gate.adapters.claude_agent_sdk.save (this repository's src on the path).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parents[2] / "src"))


def openai_agents() -> None:
    from agents.tracing import agent_span, function_span, handoff_span, response_span, set_trace_processors, trace
    from agents.tracing.processor_interface import TracingProcessor

    lines: list[dict] = []

    class Keep(TracingProcessor):
        def on_trace_start(self, t):
            pass

        def on_trace_end(self, t):
            lines.append(t.export())

        def on_span_start(self, s):
            pass

        def on_span_end(self, s):
            lines.append(s.export())

        def shutdown(self):
            pass

        def force_flush(self):
            pass

    set_trace_processors([Keep()])
    with trace("support-desk"):
        with agent_span(name="triage", handoffs=["refunds"], tools=["lookup_order"]):
            with response_span() as r:
                r.span_data._response_id = "resp_1"
                r.span_data.usage = {"input_tokens": 900, "output_tokens": 40, "input_tokens_details": {"cached_tokens": 600}}
            with function_span(name="lookup_order", input='{"order_id": 4471}') as f:
                f.span_data.output = '{"order_id": 4471, "total": 180.0, "status": "delivered"}'
            with function_span(name="lookup_customer", input='{"order_id": 4471}') as f:
                f.span_data.output = '{"name": "Ana Ruiz"}'
            with response_span() as r:
                r.span_data._response_id = "resp_2"
                r.span_data.usage = {"input_tokens": 1000, "output_tokens": 20, "input_tokens_details": {"cached_tokens": 900}}
            with handoff_span(from_agent="triage", to_agent="refunds"):
                pass
        with agent_span(name="refunds", handoffs=[], tools=["check_policy", "request_approval"]):
            with response_span() as r:
                r.span_data._response_id = "resp_3"
                r.span_data.usage = {"input_tokens": 1200, "output_tokens": 30, "input_tokens_details": {"cached_tokens": 1000}}
            with function_span(name="check_policy", input='{"order_id": 4471, "action": "refund"}') as f:
                f.span_data.output = '{"allowed": true, "needs_approval": true}'
            with response_span() as r:
                r.span_data._response_id = "resp_4"
                r.span_data.usage = {"input_tokens": 1300, "output_tokens": 25, "input_tokens_details": {"cached_tokens": 1200}}
            with function_span(name="request_approval", input='{"order_id": 4471, "amount": 180.0}') as f:
                f.set_error({"message": "approval queue unavailable", "data": None})
    (HERE / "openai-agents-handoff.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")


def langgraph() -> None:
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_to_dict

    usage = {"input_tokens": 500, "output_tokens": 30, "total_tokens": 530, "input_token_details": {"cache_read": 200}}
    meta = {"model_name": "claude-sonnet-5-5"}
    messages = [
        HumanMessage("Refund order 4471, it arrived broken."),
        AIMessage("", name="supervisor", tool_calls=[{"name": "lookup_order", "args": {"order_id": 4471}, "id": "call_1"}],
                  usage_metadata=usage, response_metadata=meta),
        ToolMessage('{"order_id": 4471, "total": 180.0}', tool_call_id="call_1", name="lookup_order"),
        AIMessage("", name="refunds_agent", tool_calls=[{"name": "check_policy", "args": {"order_id": 4471, "action": "refund"}, "id": "call_2"},
                                                         {"name": "request_approval", "args": {"order_id": 4471}, "id": "call_3"}],
                  usage_metadata=usage, response_metadata=meta),
        ToolMessage('{"allowed": true}', tool_call_id="call_2", name="check_policy"),
        ToolMessage("approval queue unavailable", tool_call_id="call_3", name="request_approval", status="error"),
        AIMessage("I have asked a colleague to approve the refund.", name="supervisor", usage_metadata=usage, response_metadata=meta),
    ]
    (HERE / "langgraph-messages.json").write_text(json.dumps(messages_to_dict(messages), indent=1), encoding="utf-8")


def atif() -> None:
    doc = {
        "schema_version": "ATIF-v1.8", "session_id": "session-123",
        "agent": {"name": "openhands", "version": "1.4.0", "model_name": "openai/gpt-5.6"},
        "steps": [
            {"step_id": 1, "source": "user", "message": "Fix the failing test in tests/test_app.py."},
            {"step_id": 2, "source": "agent", "message": "Running the tests first.",
             "tool_calls": [{"tool_call_id": "call-1", "function_name": "run_shell", "arguments": {"command": "pytest -q"}}],
             "observation": {"results": [{"source_call_id": "call-1", "content": "1 failed"}]},
             "metrics": {"prompt_tokens": 1200, "completion_tokens": 40, "cached_tokens": 800, "cost_usd": 0.004}},
            {"step_id": 3, "source": "agent", "message": "Asking a subagent to find the cause.",
             "tool_calls": [{"tool_call_id": "call-2", "function_name": "delegate", "arguments": {"task": "find the cause"}}],
             "observation": {"results": [{"source_call_id": "call-2", "subagent_trajectory_ref": [{"trajectory_id": "sub-1"}]}]},
             "metrics": {"prompt_tokens": 1500, "completion_tokens": 30, "cached_tokens": 1200, "cost_usd": 0.003}},
            {"step_id": 4, "source": "agent", "message": "Fixed: the test expected the old name.",
             "tool_calls": [{"tool_call_id": "call-3", "function_name": "edit_file", "arguments": {"path": "tests/test_app.py", "old": "a", "new": "b"}},
                            {"tool_call_id": "call-4", "function_name": "run_shell", "arguments": {"command": "pytest -q"}}],
             "observation": {"results": [{"source_call_id": "call-3", "content": "edited"}, {"source_call_id": "call-4", "content": "3 passed"}]},
             "metrics": {"prompt_tokens": 1800, "completion_tokens": 60, "cached_tokens": 1500, "cost_usd": 0.005}},
        ],
        "subagent_trajectories": [{
            "schema_version": "ATIF-v1.8", "trajectory_id": "sub-1", "agent": {"name": "investigator", "version": "1.4.0"},
            "steps": [
                {"step_id": 1, "source": "user", "message": "find the cause"},
                {"step_id": 2, "source": "agent", "message": "",
                 "tool_calls": [{"tool_call_id": "sub-call-1", "function_name": "read_file", "arguments": {"path": "tests/test_app.py"}}],
                 "observation": {"results": [{"source_call_id": "sub-call-1", "content": "assert name == 'old'"}]}},
                {"step_id": 3, "source": "agent", "message": "The test still expects the old name."},
            ],
        }],
        "final_metrics": {"total_prompt_tokens": 4500, "total_completion_tokens": 130, "total_cached_tokens": 3500, "total_cost_usd": 0.012,
                          "total_steps": 3},
    }
    path = HERE / "atif-subagent.json"
    path.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    done = subprocess.run([sys.executable, "-m", "harbor.utils.trajectory_validator", str(path)], capture_output=True, text=True)
    print("harbor validator:", done.returncode, (done.stdout + done.stderr).strip()[-300:])
    if done.returncode != 0:
        raise SystemExit("the ATIF fixture does not validate")


def openinference() -> None:
    from openinference.semconv.trace import MessageAttributes as M
    from openinference.semconv.trace import SpanAttributes as A

    def attrs(d: dict) -> list[dict]:
        out = []
        for k, v in d.items():
            value = {"intValue": str(v)} if isinstance(v, int) else {"stringValue": str(v)}
            out.append({"key": k, "value": value})
        return out

    def span(sid, parent, name, start, end, a, status=0, events=()):
        return {"traceId": "t1", "spanId": sid, "parentSpanId": parent, "name": name, "startTimeUnixNano": str(start * 10**6),
                "endTimeUnixNano": str(end * 10**6), "attributes": attrs(a), "status": {"code": status}, "events": list(events)}

    inp = f"{A.LLM_INPUT_MESSAGES}.0.{M.MESSAGE_ROLE}"
    spans = [
        span("a1", "", "support-desk", 0, 1000, {A.OPENINFERENCE_SPAN_KIND: "AGENT", A.INPUT_VALUE: "Refund order 4471", A.OUTPUT_VALUE: "Asked for approval."}),
        span("l1", "a1", "ChatAnthropic", 10, 200, {A.OPENINFERENCE_SPAN_KIND: "LLM", A.LLM_MODEL_NAME: "claude-sonnet-5-5", A.LLM_PROVIDER: "anthropic",
                                                     A.LLM_TOKEN_COUNT_PROMPT: 800, A.LLM_TOKEN_COUNT_COMPLETION: 40,
                                                     inp: "user", f"{A.LLM_INPUT_MESSAGES}.0.{M.MESSAGE_CONTENT}": "Refund order 4471"}),
        span("t1", "a1", "lookup_order", 210, 220, {A.OPENINFERENCE_SPAN_KIND: "TOOL", A.TOOL_NAME: "lookup_order", A.INPUT_VALUE: '{"order_id": 4471}',
                                                    A.OUTPUT_VALUE: '{"total": 180.0}'}),
        span("a2", "a1", "policy-checker", 230, 600, {A.OPENINFERENCE_SPAN_KIND: "AGENT", "agent.name": "policy-checker"}),
        span("l2", "a2", "ChatAnthropic", 240, 400, {A.OPENINFERENCE_SPAN_KIND: "LLM", A.LLM_MODEL_NAME: "claude-sonnet-5-5",
                                                      A.LLM_TOKEN_COUNT_PROMPT: 300, A.LLM_TOKEN_COUNT_COMPLETION: 20}),
        span("t2", "a2", "check_policy", 410, 420, {A.OPENINFERENCE_SPAN_KIND: "TOOL", A.TOOL_NAME: "check_policy",
                                                    A.INPUT_VALUE: '{"order_id": 4471, "action": "refund"}'}, status=2,
             events=[{"name": "exception", "attributes": [{"key": "exception.message", "value": {"stringValue": "policy service 503"}}]}]),
        span("l3", "a1", "ChatAnthropic", 610, 800, {A.OPENINFERENCE_SPAN_KIND: "LLM", A.LLM_MODEL_NAME: "claude-sonnet-5-5",
                                                      A.LLM_TOKEN_COUNT_PROMPT: 900, A.LLM_TOKEN_COUNT_COMPLETION: 30,
                                                      f"{A.LLM_OUTPUT_MESSAGES}.0.{M.MESSAGE_ROLE}": "assistant",
                                                      f"{A.LLM_OUTPUT_MESSAGES}.0.{M.MESSAGE_CONTENT}": "Asked for approval."}),
        span("t3", "a1", "request_approval", 810, 820, {A.OPENINFERENCE_SPAN_KIND: "TOOL", A.TOOL_NAME: "request_approval",
                                                        A.INPUT_VALUE: '{"order_id": 4471}', A.OUTPUT_VALUE: "queued"}),
    ]
    doc = {"resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [{"scope": {"name": "openinference"}, "spans": spans}]}]}
    (HERE / "openinference-trace.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")


def claude_agent_sdk() -> None:
    from claude_agent_sdk.types import AssistantMessage, ResultMessage, SystemMessage, TextBlock, ToolResultBlock, ToolUseBlock, UserMessage

    from trajectory_gate.adapters.claude_agent_sdk import save

    def assistant(mid, blocks, parent=None):
        return AssistantMessage(content=blocks, model="claude-haiku-5-5", parent_tool_use_id=parent, message_id=mid,
                                usage={"input_tokens": 20, "output_tokens": 15, "cache_read_input_tokens": 900})

    messages = [
        SystemMessage(subtype="init", data={"type": "system", "subtype": "init", "cwd": "/work/app", "model": "claude-haiku-5-5",
                                            "tools": ["Read", "Edit", "mcp__orders__lookup_order"], "claude_code_version": "2.1.333"}),
        assistant("msg_1", [ToolUseBlock(id="toolu_1", name="mcp__orders__lookup_order", input={"order_id": 4471})]),
        UserMessage(content=[ToolResultBlock(tool_use_id="toolu_1", content='{"total": 180.0}', is_error=False)], parent_tool_use_id=None),
        assistant("msg_2", [ToolUseBlock(id="toolu_2", name="Read", input={"file_path": "/work/app/POLICY.md"})]),
        UserMessage(content=[ToolResultBlock(tool_use_id="toolu_2", content="Refunds over 100 need approval.", is_error=False)],
                    parent_tool_use_id=None),
        assistant("msg_3", [TextBlock(text="This refund needs approval; I have not issued it.")]),
        ResultMessage(subtype="success", duration_ms=8000, duration_api_ms=6000, is_error=False, num_turns=3, session_id="s-1",
                      total_cost_usd=0.003, usage={"input_tokens": 60, "output_tokens": 45, "cache_read_input_tokens": 2700},
                      result="This refund needs approval; I have not issued it."),
    ]
    save(messages, HERE / "claude-agent-sdk.jsonl")


if __name__ == "__main__":
    openai_agents()
    langgraph()
    atif()
    openinference()
    claude_agent_sdk()
    print("fixtures written to", HERE)
