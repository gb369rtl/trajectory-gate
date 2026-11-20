"""A trace in OTLP JSON becomes a recording; a trace without captured content is refused."""

from __future__ import annotations

import json

import pytest

from trajectory_gate.otel_import import NotReplayable, read_otlp, to_recording
from trajectory_gate.recording import validate


def attr(key, value):
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value if isinstance(value, str) else json.dumps(value)}}


def span(span_id, start, end, **attrs):
    return {"traceId": "t1", "spanId": span_id, "parentSpanId": "root", "name": span_id, "startTimeUnixNano": str(start), "endTimeUnixNano": str(end),
            "attributes": [attr(k.replace("__", "."), v) for k, v in attrs.items()]}


def trace(with_content=True):
    tool_args = (lambda a: {"gen_ai__tool__call__arguments": a}) if with_content else (lambda a: {})
    tool_res = (lambda r: {"gen_ai__tool__call__result": r}) if with_content else (lambda r: {})
    spans = [
        span("root", 0, 100, gen_ai__operation__name="invoke_agent", gen_ai__agent__name="support-desk"),
        span("m1", 1, 10, gen_ai__operation__name="chat", gen_ai__provider__name="anthropic", gen_ai__request__model="claude-sonnet-5-5",
             gen_ai__input__messages=[{"role": "user", "parts": [{"type": "text", "content": "Refund order 4471, it arrived broken."}]}],
             gen_ai__tool__definitions=[{"type": "function", "name": "lookup_order", "description": "Look up", "parameters": {"type": "object"}}]),
        span("t1", 11, 12, gen_ai__operation__name="execute_tool", gen_ai__tool__name="lookup_order", gen_ai__tool__call__id="c1",
             **tool_args({"order_id": 4471}), **tool_res({"total": 180})),
        span("m2", 13, 20, gen_ai__operation__name="chat"),
        span("t2", 21, 22, gen_ai__operation__name="execute_tool", gen_ai__tool__name="check_policy", gen_ai__tool__call__id="c2",
             **tool_args({"order_id": 4471, "action": "refund"}), **tool_res({"needs_approval": True})),
        span("t3", 21, 23, gen_ai__operation__name="execute_tool", gen_ai__tool__name="lookup_order", gen_ai__tool__call__id="c3",
             **tool_args({"order_id": 4472}), **tool_res({"total": 45})),
        span("m3", 24, 30, gen_ai__operation__name="chat",
             gen_ai__output__messages=[{"role": "assistant", "parts": [{"type": "text", "content": "Sent for approval."}]}]),
    ]
    return {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}


def test_a_trace_becomes_a_recording(tmp_path):
    path = tmp_path / "trace.jsonl"
    path.write_text(json.dumps(trace()) + "\n", encoding="utf-8")
    rec = to_recording(read_otlp(path), "imported-refund")
    validate(rec.to_dict())
    assert [[c.tool for c in t.calls] for t in rec.turns] == [["lookup_order"], ["check_policy", "lookup_order"]]
    assert rec.calls[1].arguments == {"order_id": 4471, "action": "refund"} and rec.calls[1].result == {"needs_approval": True}
    assert rec.agent["name"] == "support-desk" and rec.model == {"provider": "anthropic", "route": None, "request_model": "claude-sonnet-5-5", "response_model": None, "effort": None}
    assert rec.input_text == "Refund order 4471, it arrived broken." and rec.output_text == "Sent for approval."
    assert rec.source["kind"] == "otel-import" and rec.tools[0]["name"] == "lookup_order"


def test_a_trace_without_content_is_refused(tmp_path):
    path = tmp_path / "trace.json"
    path.write_text(json.dumps(trace(with_content=False)), encoding="utf-8")
    with pytest.raises(NotReplayable, match="content capture"):
        to_recording(read_otlp(path), "x")
