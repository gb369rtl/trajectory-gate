"""Turn an OpenTelemetry trace into a recording, so production runs can become gate cases.

Input is OTLP JSON (the ExportTraceServiceRequest shape, or JSON Lines of it, as
agent-tracer writes). The GenAI conventions give everything a recording needs:

- inference spans (gen_ai.operation.name = chat or generate_content) mark model
  turns; the tool calls executed between one inference span and the next form
  that turn's parallel group
- execute_tool spans give gen_ai.tool.name, gen_ai.tool.call.id and the opt-in
  gen_ai.tool.call.arguments and gen_ai.tool.call.result
- the first inference span's gen_ai.input.messages gives the input; the last
  one's gen_ai.output.messages gives the answer; gen_ai.provider.name and
  gen_ai.request.model give the model; gen_ai.tool.definitions gives the tools

A trace recorded without content capture has no arguments or results and
cannot be replayed, so conversion refuses it and names the spans that lack them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .recording import Call, Recording, Turn, now_iso, sha256_json

INFERENCE_OPS = {"chat", "generate_content", "text_completion"}


class NotReplayable(ValueError):
    pass


@dataclass
class Span:
    name: str
    trace_id: str
    span_id: str
    parent_id: str
    start: int
    end: int
    attrs: dict[str, Any]
    events: list[dict[str, Any]]
    status_code: int


def _value(v: dict[str, Any]) -> Any:
    for key in ("stringValue", "boolValue", "doubleValue"):
        if key in v:
            return v[key]
    if "intValue" in v:
        return int(v["intValue"])
    if "arrayValue" in v:
        return [_value(x) for x in v["arrayValue"].get("values", [])]
    if "kvlistValue" in v:
        return {kv["key"]: _value(kv["value"]) for kv in v["kvlistValue"].get("values", [])}
    return None


def _spans(payload: dict[str, Any]) -> list[Span]:
    out = []
    for rs in payload.get("resourceSpans", []):
        for ss in rs.get("scopeSpans", []):
            for s in ss.get("spans", []):
                out.append(
                    Span(
                        name=s.get("name", ""), trace_id=s.get("traceId", ""), span_id=s.get("spanId", ""),
                        parent_id=s.get("parentSpanId", ""), start=int(s.get("startTimeUnixNano", 0)), end=int(s.get("endTimeUnixNano", 0)),
                        attrs={a["key"]: _value(a["value"]) for a in s.get("attributes", [])},
                        events=s.get("events", []), status_code=int((s.get("status") or {}).get("code", 0) or 0),
                    )
                )
    return out


def read_otlp(path: Path) -> list[Span]:
    """Read an OTLP JSON file, or JSON Lines of OTLP payloads."""
    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("{") and "\n{" not in text:
        return _spans(json.loads(text))
    return [s for line in text.splitlines() if line.strip() for s in _spans(json.loads(line))]


def _maybe_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _text(messages: Any, role: str) -> str:
    messages = _maybe_json(messages) or []
    return " ".join(
        p.get("content", "") for m in messages if m.get("role") == role for p in m.get("parts", []) if p.get("type") == "text"
    ).strip()


def to_recording(spans: list[Span], case: str, trace_id: str | None = None) -> Recording:
    if trace_id:
        spans = [s for s in spans if s.trace_id == trace_id]
    if not spans:
        raise NotReplayable("no spans for that trace")
    op = lambda s: s.attrs.get("gen_ai.operation.name")  # noqa: E731
    inference = sorted((s for s in spans if op(s) in INFERENCE_OPS), key=lambda s: s.start)
    tools = sorted((s for s in spans if op(s) == "execute_tool"), key=lambda s: s.start)
    agent_span = next((s for s in spans if op(s) == "invoke_agent"), None)
    if not inference:
        raise NotReplayable("the trace has no model-call spans")

    missing = [s.span_id for s in tools if "gen_ai.tool.call.arguments" not in s.attrs or ("gen_ai.tool.call.result" not in s.attrs and s.status_code != 2)]
    if missing:
        raise NotReplayable(
            f"{len(missing)} tool span(s) have no captured arguments or results ({', '.join(missing[:5])}); "
            "record with content capture on to make the trace replayable"
        )

    turns: list[Turn] = []
    for tool in tools:
        index = sum(1 for inf in inference if inf.end <= tool.start)  # model calls finished before this tool ran
        while len(turns) < index:
            turns.append(Turn(len(turns) + 1))
        if not turns:
            turns.append(Turn(1))
        failed = tool.status_code == 2 or "error.type" in tool.attrs
        message = next(
            (str(_value(a["value"])) for e in tool.events if e.get("name") in ("gen_ai.execute_tool.exception", "exception")
             for a in e.get("attributes", []) if a["key"] == "exception.message"),
            tool.attrs.get("error.type", "error"),
        )
        turns[index - 1 if index else 0].calls.append(
            Call(
                call_id=str(tool.attrs.get("gen_ai.tool.call.id") or tool.span_id),
                tool=str(tool.attrs.get("gen_ai.tool.name")),
                arguments=_maybe_json(tool.attrs.get("gen_ai.tool.call.arguments")) or {},
                status="error" if failed else "ok",
                result=None if failed else _maybe_json(tool.attrs.get("gen_ai.tool.call.result")),
                error={"type": str(tool.attrs.get("error.type", "error")), "message": message} if failed else None,
                duration_ms=(tool.end - tool.start) / 1e6,
            )
        )
    turns = [t for t in turns if t.calls]
    for i, t in enumerate(turns, start=1):
        t.turn = i

    first, last = inference[0], inference[-1]
    definitions = _maybe_json(first.attrs.get("gen_ai.tool.definitions")) or []
    return Recording(
        case=case,
        agent={"name": (agent_span.attrs.get("gen_ai.agent.name") if agent_span else None) or "unknown", "build": None,
               "prompt_sha256": sha256_json(first.attrs["gen_ai.system_instructions"]) if "gen_ai.system_instructions" in first.attrs else None},
        model={"provider": str(first.attrs.get("gen_ai.provider.name", "unknown")), "route": None,
               "request_model": str(first.attrs.get("gen_ai.request.model", "unknown")),
               "response_model": first.attrs.get("gen_ai.response.model"), "effort": first.attrs.get("gen_ai.request.effort")},
        tools=[{"name": d.get("name"), "type": d.get("type", "function"), "schema_sha256": sha256_json({"description": d.get("description"), "input_schema": d.get("parameters") or d.get("input_schema")})} for d in definitions],
        input_text=_text(first.attrs.get("gen_ai.input.messages"), "user"),
        turns=turns,
        output_text=_text(last.attrs.get("gen_ai.output.messages"), "assistant"),
        finish_reason=(_maybe_json(last.attrs.get("gen_ai.response.finish_reasons")) or [None])[0] if last.attrs.get("gen_ai.response.finish_reasons") else None,
        source={"kind": "otel-import", "trace_id": first.trace_id, "recorded_at": now_iso(), "recorder": "trajectory-gate/0.1 otel-import"},
    )
