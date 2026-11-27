"""The seam between an agent and its tools.

An agent under test calls its tools through a ToolHost. Live tools, the recorder
and the replayer all implement it, so the same agent code runs for real, while
being recorded, or offline from a recording, without knowing which.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .llm import LLM, ToolResult, ToolResultsMessage, ToolSpec, Usage, UserMessage
from .recording import Call, Recording, Turn, as_plain, now_iso, sha256_json, tool_entry


class ToolHost(Protocol):
    def begin_turn(self) -> None: ...

    def call(self, call_id: str, tool: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        """Run one call. Returns (ok, result) or (False, error message)."""
        ...


class ToolError(Exception):
    """Raised by a tool to report a failure the agent should see."""


class LiveTools:
    """Real tool functions, keyed by name."""

    def __init__(self, functions: dict[str, Callable[..., Any]]):
        self.functions = functions

    def begin_turn(self) -> None:
        pass

    def call(self, call_id: str, tool: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        fn = self.functions.get(tool)
        if fn is None:
            return False, f"unknown tool {tool!r}"
        try:
            return True, as_plain(fn(**arguments))
        except ToolError as exc:
            return False, str(exc)
        except TypeError as exc:  # wrong or missing arguments
            return False, f"bad arguments for {tool}: {exc}"


class Recorder:
    """Wraps a ToolHost and writes down every call, grouped by model turn."""

    def __init__(self, inner: ToolHost):
        self.inner = inner
        self.turns: list[Turn] = []

    def begin_turn(self) -> None:
        self.inner.begin_turn()
        self.turns.append(Turn(len(self.turns) + 1))

    def call(self, call_id: str, tool: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        if not self.turns:
            self.begin_turn()
        t0 = time.perf_counter()
        ok, value = self.inner.call(call_id, tool, arguments)
        ms = (time.perf_counter() - t0) * 1000
        call = Call(call_id, tool, as_plain(arguments), "ok" if ok else "error", value if ok else None,
                    None if ok else {"type": "ToolError", "message": str(value)}, ms)
        self.turns[-1].calls.append(call)
        return ok, value


@dataclass
class AgentRun:
    output_text: str
    finish_reason: str
    usage: Usage
    turns_used: int
    response_model: str | None = None  # the model the provider says served the last turn (gen_ai.response.model)


@dataclass
class ToolAgent:
    """A plain tool-using agent: a system prompt, tools, and a model, looping until it answers."""

    name: str
    system_prompt: str
    tool_specs: list[ToolSpec]
    llm: LLM
    effort: str | None = "low"
    max_turns: int = 12
    build: str = ""
    route: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def run(self, input_text: str, tools: ToolHost) -> AgentRun:
        messages: list[Any] = [UserMessage(input_text)]
        usage = Usage(cost_usd=0.0, cost_source="price_table")
        served = None
        for turn in range(1, self.max_turns + 1):
            resp = self.llm.complete(system=self.system_prompt, messages=messages, tools=self.tool_specs, effort=self.effort, max_tokens=4000)
            usage = usage + resp.usage
            served = resp.model or served
            messages.append(resp.message)
            if not resp.tool_calls:
                return AgentRun(resp.text, resp.stop, usage, turn, served)
            tools.begin_turn()
            results = []
            for c in resp.tool_calls:
                ok, value = tools.call(c.id, c.name, dict(c.arguments))
                results.append(ToolResult(c.id, c.name, value if isinstance(value, str) else _json(value), not ok))
            messages.append(ToolResultsMessage(tuple(results)))
        return AgentRun("", "max_turns", usage, self.max_turns, served)

    def describe(self) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
        """The agent, model and tool sections of a recording."""
        agent = {"name": self.name, "build": self.build or None, "prompt_sha256": sha256_json(self.system_prompt)}
        model = {"provider": self.llm.provider, "route": self.route, "request_model": self.llm.model, "response_model": None, "effort": self.effort}
        tools = [tool_entry(t.name, t.input_schema, t.description) for t in self.tool_specs]
        return agent, model, tools


def model_id(model: dict[str, Any]) -> str:
    """provider:model, as a recording's model section names it."""
    return f"{model.get('provider')}:{model.get('request_model')}"


def _json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def record_case(agent: ToolAgent, case: str, input_text: str, live: ToolHost, *, frozen_now: str | None = None) -> Recording:
    """Run the agent once with live tools and return the recording of what it did."""
    recorder = Recorder(live)
    run = agent.run(input_text, recorder)
    meta, model, tools = agent.describe()
    model = {**model, "response_model": getattr(run, "response_model", None)}
    return Recording(
        case=case, agent=meta, model=model, tools=tools, input_text=input_text, turns=recorder.turns,
        output_text=run.output_text, finish_reason=run.finish_reason,
        source={"kind": "live", "recorded_at": now_iso(), "recorder": "trajectory-gate/0.1"},
        environment={"frozen_now": frozen_now},
        usage={"input_tokens": run.usage.input_tokens, "output_tokens": run.usage.output_tokens,
               "cache_read_input_tokens": run.usage.cache_read_tokens, "cost_usd": run.usage.cost_usd},
    )
