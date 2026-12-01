"""Trajectories from agent frameworks and interchange formats, as recordings.

- atif: ATIF, the Agent Trajectory Interchange Format (Harbor), v1.0 to v1.8
  (https://docs.harborframework.com/agents/atif). Agent steps' tool_calls are
  model turns, observation results answer them by source_call_id, and an
  embedded subagent trajectory (subagent_trajectory_ref) is a nested route.
- openinference: OTLP spans with OpenInference attributes (Arize Phoenix and
  the OpenInference instrumentors): TOOL spans are calls (tool.name,
  input.value, output.value), LLM spans mark model turns and carry the model
  and token counts, nested AGENT spans name subagents.
- openai-agents: the OpenAI Agents SDK's trace export (span.export() of each
  span, as a TracingProcessor writes them, or the {"data": [...]} batch the
  SDK uploads): function spans are calls, response or generation spans mark
  model turns, handoff spans are `handoff` calls, and an agent reached by a
  handoff or run as a tool is a nested route.
- langchain: a LangChain or LangGraph message list, as
  langchain_core.messages.messages_to_dict writes it (dump a graph's
  state["messages"] at the end of a run): human messages are user turns, an
  AI message's tool_calls are one model turn, tool messages answer them by
  tool_call_id; an AI message named for another agent (a supervisor or swarm)
  is a nested route.
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from ..recording import Call, Recording, Turn, now_iso
from . import maybe_json

RECORDER = "trajectory-gate import"


def _source(fmt: str, trace_id: str | None = None) -> dict[str, Any]:
    return {"kind": "import", "format": fmt, "trace_id": trace_id, "recorded_at": now_iso(), "recorder": RECORDER}


def _model(spec: str | None) -> dict[str, Any]:
    """'openai/gpt-5.6' or 'gpt-5.6' -> the recording's model section."""
    spec = spec or "unknown"
    provider, _, name = spec.partition("/") if "/" in spec else ("unknown", "", spec)
    return {"provider": provider, "route": None, "request_model": name, "response_model": None, "effort": None}


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") in ("text", None)).strip()
    return "" if content is None else str(content)


# ---- ATIF ------------------------------------------------------------------------

def from_atif(doc: dict[str, Any], case: str, *, prompt: str | None = None) -> Recording:
    embedded = {t.get("trajectory_id"): t for t in doc.get("subagent_trajectories") or [] if isinstance(t, dict)}
    turns: list[Turn] = []
    inputs: list[str] = []
    replies: list[str] = []
    last = ""
    tokens = {"prompt": 0, "completion": 0, "cached": 0}
    costs: list[float | None] = []
    agent_steps = 0

    def walk(traj: dict[str, Any], agent: str | None, parent: str | None, user_turn: int) -> int:
        nonlocal last, agent_steps
        for step in traj.get("steps") or []:
            source = step.get("source")
            if source == "user" and agent is None:
                said = _text(step.get("message"))
                if inputs:
                    replies.append(last)
                    user_turn += 1
                    last = ""
                inputs.append(said)
                continue
            if source != "agent" or step.get("is_copied_context"):
                continue
            if agent is None:
                agent_steps += 1
                metrics = step.get("metrics") or {}
                tokens["prompt"] += int(metrics.get("prompt_tokens") or 0)
                tokens["completion"] += int(metrics.get("completion_tokens") or 0)
                tokens["cached"] += int(metrics.get("cached_tokens") or 0)
                costs.append(metrics.get("cost_usd"))
                if _text(step.get("message")):
                    last = _text(step.get("message"))
            results = {r.get("source_call_id"): r for r in (step.get("observation") or {}).get("results") or [] if isinstance(r, dict)}
            calls = []
            for tc in step.get("tool_calls") or []:
                cid = str(tc.get("tool_call_id"))
                r = results.get(cid) or {}
                content = r.get("content")
                calls.append(Call(cid, str(tc.get("function_name")), dict(tc.get("arguments") or {}), "ok",
                                  maybe_json(_text(content)) if content is not None else None, None,
                                  user_turn=user_turn, agent=agent, parent_call_id=parent if agent else None))
            if calls:
                turns.append(Turn(len(turns) + 1, calls, user_turn))
            for c in calls:  # a subagent's own route follows the call that started it
                for ref in (results.get(c.call_id) or {}).get("subagent_trajectory_ref") or []:
                    sub = embedded.get(ref.get("trajectory_id"))
                    if sub is not None:
                        name = (sub.get("agent") or {}).get("name") or "subagent"
                        walk(sub, f"{agent}/{name}" if agent else name, c.call_id, user_turn)
        return user_turn

    walk(doc, None, None, 1)
    final = doc.get("final_metrics") or {}
    prompt_tokens = int(final.get("total_prompt_tokens", tokens["prompt"]) or 0)
    cached = int(final.get("total_cached_tokens", tokens["cached"]) or 0)
    cost = final.get("total_cost_usd", None if not costs or any(c is None for c in costs) else sum(costs))
    usage = {"input_tokens": max(prompt_tokens - cached, 0), "output_tokens": int(final.get("total_completion_tokens", tokens["completion"]) or 0),
             "cache_read_input_tokens": cached, "cost_usd": cost, "model_turns": final.get("total_steps") or agent_steps or None,
             "model_latency_ms": None}
    inputs = inputs or [prompt or ""]
    agent = doc.get("agent") or {}
    return Recording(
        case=case, agent={"name": str(agent.get("name") or "unknown"), "build": agent.get("version"), "prompt_sha256": None},
        model=_model(agent.get("model_name")), tools=[], input_text=inputs[0], followups=inputs[1:],
        replies=[*replies, last] if len(inputs) > 1 else [], turns=turns, output_text=last, finish_reason=None,
        source=_source("atif", doc.get("session_id")), environment={"harness": "atif", "schema_version": doc.get("schema_version")}, usage=usage,
    )


# ---- OpenInference -----------------------------------------------------------------

def _exception(span: Any) -> str:
    for e in span.events:
        for a in e.get("attributes", []) if e.get("name") == "exception" else []:
            if a.get("key") == "exception.message":
                return str(next(iter((a.get("value") or {}).values()), "error"))
    return "error"


def from_openinference(spans: list[Any], case: str, *, prompt: str | None = None) -> Recording:
    by_id = {s.span_id: s for s in spans}
    kind = lambda s: str(s.attrs.get("openinference.span.kind", "")).upper()  # noqa: E731
    agents = sorted((s for s in spans if kind(s) == "AGENT"), key=lambda s: s.start)
    root_agent = agents[0].span_id if agents else None

    def agent_of(s: Any) -> str | None:
        path, node = [], by_id.get(s.parent_id)
        while node is not None:
            if kind(node) == "AGENT" and node.span_id != root_agent:
                path.append(str(node.attrs.get("agent.name") or node.name))
            node = by_id.get(node.parent_id)
        return "/".join(reversed(path)) or None

    llms = sorted((s for s in spans if kind(s) == "LLM"), key=lambda s: s.start)
    tools = sorted((s for s in spans if kind(s) == "TOOL"), key=lambda s: s.start)
    groups: dict[tuple[Any, int], list[Call]] = defaultdict(list)
    order: list[tuple[Any, int]] = []
    for t in tools:
        agent = agent_of(t)
        turn = sum(1 for m in llms if m.end <= t.start and agent_of(m) == agent)
        key = (agent, turn)
        if key not in groups:
            order.append(key)
        failed = t.status_code == 2
        args = maybe_json(t.attrs.get("input.value"))
        groups[key].append(Call(t.span_id, str(t.attrs.get("tool.name") or t.name), args if isinstance(args, dict) else {"input": args},
                                "error" if failed else "ok", None if failed else maybe_json(t.attrs.get("output.value")),
                                {"type": "ToolError", "message": _exception(t)} if failed else None,
                                (t.end - t.start) / 1e6, agent=agent, parent_call_id=None))
    turns = [Turn(i, groups[k]) for i, k in enumerate(order, start=1)]

    def message(s: Any, prefix: str, role: str) -> str:
        i, said = 0, ""
        while f"{prefix}.{i}.message.role" in s.attrs:
            if s.attrs[f"{prefix}.{i}.message.role"] == role:
                said = str(s.attrs.get(f"{prefix}.{i}.message.content") or "")
                if role == "user":
                    return said
            i += 1
        return said

    root = min(spans, key=lambda s: s.start) if spans else None
    first, last = (llms[0], llms[-1]) if llms else (None, None)
    said_in = (message(first, "llm.input_messages", "user") if first else "") or (str(root.attrs.get("input.value") or "") if root else "")
    said_out = (message(last, "llm.output_messages", "assistant") if last else "") or (str(root.attrs.get("output.value") or "") if root else "")
    usage = {"input_tokens": sum(int(m.attrs.get("llm.token_count.prompt") or 0) for m in llms),
             "output_tokens": sum(int(m.attrs.get("llm.token_count.completion") or 0) for m in llms),
             "cost_usd": None, "model_turns": len(llms) or None, "model_latency_ms": round(sum((m.end - m.start) / 1e6 for m in llms), 1) if llms else None}
    model = first.attrs.get("llm.model_name") if first else None
    return Recording(
        case=case, agent={"name": str((agents[0].attrs.get("agent.name") or agents[0].name) if agents else "unknown"), "build": None,
                          "prompt_sha256": None},
        model={"provider": str((first.attrs.get("llm.provider") if first else None) or "unknown"), "route": None,
               "request_model": str(model or "unknown"), "response_model": None, "effort": None},
        tools=[], input_text=prompt or said_in, turns=turns, output_text=said_out, finish_reason=None,
        source=_source("openinference", root.trace_id if root else None), environment={"harness": "openinference"}, usage=usage,
    )


# ---- OpenAI Agents SDK ----------------------------------------------------------------

def from_openai_agents(items: list[dict[str, Any]], case: str, *, prompt: str | None = None, model: str | None = None) -> Recording:
    spans = [i for i in items if i.get("object") == "trace.span" and isinstance(i.get("span_data"), dict)]
    traces = [i for i in items if i.get("object") == "trace"]
    by_id = {s["id"]: s for s in spans}
    kind = lambda s: s["span_data"].get("type")  # noqa: E731
    agent_spans = sorted((s for s in spans if kind(s) == "agent"), key=lambda s: s.get("started_at") or "")
    main = agent_spans[0]["id"] if agent_spans else None

    def path(s: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
        """(agent path, the call that started it, the agent span the call belongs to)"""
        names, parent_call, own = [], None, None
        node = by_id.get(s.get("parent_id"))
        while node is not None:
            if kind(node) == "agent":
                own = own or node["id"]
                if node["id"] != main:
                    names.append(str(node["span_data"].get("name")))
            elif kind(node) == "function" and names and parent_call is None:
                parent_call = node["id"]
            node = by_id.get(node.get("parent_id"))
        return ("/".join(reversed(names)) or None), parent_call, own

    ordered = sorted(spans, key=lambda s: s.get("started_at") or "")
    current: dict[str | None, Turn | None] = defaultdict(lambda: None)
    turns: list[Turn] = []
    tokens = {"input": 0, "output": 0, "cached": 0}
    model_spans = 0
    seen_model = None
    said_in, said_out = "", ""
    for s in ordered:
        data = s["span_data"]
        k = data.get("type")
        agent, parent_call, owner = path(s)
        if k in ("response", "generation"):
            model_spans += 1
            current[owner] = None  # the next calls of this agent are a new model turn
            u = data.get("usage") or {}
            tokens["input"] += int(u.get("input_tokens") or u.get("prompt_tokens") or 0)
            tokens["output"] += int(u.get("output_tokens") or u.get("completion_tokens") or 0)
            tokens["cached"] += int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)
            seen_model = data.get("model") or seen_model
            if k == "generation":
                said_in = said_in or next((_text(m.get("content")) for m in data.get("input") or [] if isinstance(m, dict) and m.get("role") == "user"), "")
                said_out = next((_text(m.get("content")) for m in data.get("output") or [] if isinstance(m, dict) and m.get("content")), said_out)
            continue
        if k not in ("function", "handoff"):
            continue
        if k == "function":
            args = maybe_json(data.get("input"))
            err = s.get("error")
            call = Call(s["id"], str(data.get("name")), args if isinstance(args, dict) else ({} if args in (None, "") else {"input": args}),
                        "error" if err else "ok", None if err else maybe_json(data.get("output")),
                        {"type": "ToolError", "message": str((err or {}).get("message"))} if err else None,
                        agent=agent, parent_call_id=parent_call)
        else:
            call = Call(s["id"], "handoff", {"from": data.get("from_agent"), "to": data.get("to_agent")}, "ok", None,
                        agent=agent, parent_call_id=parent_call)
        if current[owner] is None:
            current[owner] = Turn(len(turns) + 1, [])
            turns.append(current[owner])
        current[owner].calls.append(call)
    first_trace = traces[0] if traces else {}
    usage = {"input_tokens": max(tokens["input"] - tokens["cached"], 0), "output_tokens": tokens["output"], "cache_read_input_tokens": tokens["cached"],
             "cost_usd": None, "model_turns": model_spans or None, "model_latency_ms": None}
    m = model or seen_model
    return Recording(
        case=case, agent={"name": str(agent_spans[0]["span_data"].get("name") if agent_spans else first_trace.get("workflow_name") or "unknown"),
                          "build": None, "prompt_sha256": None},
        model={"provider": "openai", "route": None, "request_model": str(m or "unknown"), "response_model": None, "effort": None},
        tools=[], input_text=prompt or said_in, turns=[t for t in turns if t.calls], output_text=said_out, finish_reason=None,
        source=_source("openai-agents", first_trace.get("id") or (spans[0].get("trace_id") if spans else None)),
        environment={"harness": "openai-agents", "workflow": first_trace.get("workflow_name")}, usage=usage,
    )


# ---- LangChain / LangGraph -------------------------------------------------------------

def from_langchain(messages: list[dict[str, Any]], case: str) -> Recording:
    turns: list[Turn] = []
    calls: dict[str, Call] = {}
    inputs: list[str] = []
    replies: list[str] = []
    last = ""
    main_name = None
    served = None
    tokens = {"input": 0, "output": 0, "cached": 0}
    ai_count = 0
    for m in messages:
        kind, data = m.get("type"), m.get("data") or {}
        if kind == "human":
            if inputs:
                replies.append(last)
                last = ""
            inputs.append(_text(data.get("content")))
        elif kind == "ai":
            ai_count += 1
            meta = data.get("response_metadata") or {}
            served = meta.get("model_name") or meta.get("model") or served
            u = data.get("usage_metadata") or {}
            tokens["input"] += int(u.get("input_tokens") or 0)
            tokens["output"] += int(u.get("output_tokens") or 0)
            tokens["cached"] += int((u.get("input_token_details") or {}).get("cache_read") or 0)
            name = data.get("name")
            main_name = main_name or name
            agent = name if name and main_name and name != main_name else None
            found = [Call(str(tc.get("id")), str(tc.get("name")), dict(tc.get("args") or {}), "error", None,
                          {"type": "NoResult", "message": "no tool message answered this call"}, user_turn=max(len(inputs), 1), agent=agent)
                     for tc in data.get("tool_calls") or []]
            if found:
                turns.append(Turn(len(turns) + 1, found, max(len(inputs), 1)))
                calls.update({c.call_id: c for c in found})
            elif _text(data.get("content")):
                last = _text(data.get("content"))
        elif kind == "tool":
            call = calls.get(str(data.get("tool_call_id")))
            if call is None:
                continue
            content = _text(data.get("content"))
            if data.get("status") == "error":
                call.status, call.result, call.error = "error", None, {"type": "ToolError", "message": content}
            else:
                call.status, call.result, call.error = "ok", maybe_json(content), None
    inputs = inputs or [""]
    usage = {"input_tokens": max(tokens["input"] - tokens["cached"], 0), "output_tokens": tokens["output"], "cache_read_input_tokens": tokens["cached"],
             "cost_usd": None, "model_turns": ai_count or None, "model_latency_ms": None}
    return Recording(
        case=case, agent={"name": str(main_name or "langgraph"), "build": None, "prompt_sha256": None},
        model={"provider": "unknown", "route": None, "request_model": str(served or "unknown"), "response_model": served, "effort": None},
        tools=[], input_text=inputs[0], followups=inputs[1:], replies=[*replies, last] if len(inputs) > 1 else [], turns=turns,
        output_text=last, finish_reason=None, source=_source("langchain"), environment={"harness": "langchain"}, usage=usage,
    )


def read_json_or_lines(text: str) -> Any:
    """A JSON document, or JSON lines as a list."""
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
