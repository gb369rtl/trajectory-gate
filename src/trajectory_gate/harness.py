"""The seam between an agent and its tools.

An agent under test calls its tools through a ToolHost. Live tools, the recorder
and the replayer all implement it, so the same agent code runs for real, while
being recorded, or offline from a recording, without knowing which.

A conversation (several user messages) is played by `play`: it tells the host
which user turn is starting, then calls the agent's `run(text, tools,
history=...)` with the messages so far, so the agent answers each user message
in the context of the ones before.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .llm import LLM, ToolResult, ToolResultsMessage, ToolSpec, Usage, UserMessage
from .faults import Fault, FaultPlan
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

    def __init__(self, inner: ToolHost, faults: list[Fault] | None = None):
        self.inner = inner
        self.turns: list[Turn] = []
        self.user_turn = 1
        self.plan = FaultPlan(faults)

    def begin_user_turn(self, n: int) -> None:
        self.user_turn = n

    def begin_turn(self) -> None:
        self.inner.begin_turn()
        self.turns.append(Turn(len(self.turns) + 1, user_turn=self.user_turn))

    def call(self, call_id: str, tool: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        if not self.turns:
            self.begin_turn()
        if (fault := self.plan.hit(tool)) is not None:  # declared in the case's rules: the live tool is not called
            self.turns[-1].calls.append(Call(call_id, tool, as_plain(arguments), "error", None, fault.error, 0.0,
                                             served="fault", user_turn=self.user_turn))
            return False, fault.message
        t0 = time.perf_counter()
        ok, value = self.inner.call(call_id, tool, arguments)
        ms = (time.perf_counter() - t0) * 1000
        call = Call(call_id, tool, as_plain(arguments), "ok" if ok else "error", value if ok else None,
                    None if ok else {"type": "ToolError", "message": str(value)}, ms, user_turn=self.user_turn)
        self.turns[-1].calls.append(call)
        return ok, value


@dataclass
class AgentRun:
    output_text: str
    finish_reason: str
    usage: Usage
    turns_used: int
    response_model: str | None = None  # the model the provider says served the last turn (gen_ai.response.model)
    messages: list[Any] | None = None  # the conversation so far, to continue it with the next user message
    replies: list[str] = field(default_factory=list)  # in a conversation, the answer to each user turn
    latency_ms: float | None = None  # the model's own time, summed over its turns; None if the agent does not say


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

    def run(self, input_text: str, tools: ToolHost, *, history: list[Any] | None = None) -> AgentRun:
        """Answer one user message, after `history` (the messages of the conversation so far) if there is one."""
        messages: list[Any] = [*(history or []), UserMessage(input_text)]
        usage: Usage | None = None  # not seeded with a zero: Usage(cost_usd=0.0) counts as an API bill, which would turn local calls "mixed"
        served = None
        model_ms = 0.0
        for turn in range(1, self.max_turns + 1):
            resp = self.llm.complete(system=self.system_prompt, messages=messages, tools=self.tool_specs, effort=self.effort, max_tokens=4000)
            usage = resp.usage if usage is None else usage + resp.usage
            served = resp.model or served
            model_ms += resp.latency_ms or 0.0
            messages.append(resp.message)
            if not resp.tool_calls:
                return AgentRun(resp.text, resp.stop, usage, turn, served, messages, latency_ms=model_ms)
            tools.begin_turn()
            results = []
            for c in resp.tool_calls:
                ok, value = tools.call(c.id, c.name, dict(c.arguments))
                results.append(ToolResult(c.id, c.name, value if isinstance(value, str) else _json(value), not ok))
            messages.append(ToolResultsMessage(tuple(results)))
        return AgentRun("", "max_turns", usage or Usage(cost_usd=0.0, cost_source="price_table"), self.max_turns, served, messages, latency_ms=model_ms)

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


class NotConversational(TypeError):
    """The agent cannot continue a conversation, so a case with several user turns cannot be played."""


def play(agent: Any, inputs: list[str], tools: ToolHost) -> AgentRun:
    """Play the user messages in order, each answered in the context of the ones before.

    One message is a plain `agent.run(text, tools)`, exactly as for any agent. More
    than one needs `run(text, tools, history=...)` returning the messages so far
    (ToolAgent does this), and tells the host which user turn each call belongs to.
    """
    if len(inputs) == 1:
        return agent.run(inputs[0], tools)
    history, runs = None, []
    for n, text in enumerate(inputs, start=1):
        if hasattr(tools, "begin_user_turn"):
            tools.begin_user_turn(n)
        try:
            run = agent.run(text, tools, history=history)
        except TypeError as exc:
            if "history" not in str(exc):
                raise
            raise NotConversational(f"this case has {len(inputs)} user turns, so the agent's run() must accept history= "
                                    "(the messages so far) and return them as .messages; ToolAgent does") from None
        if getattr(run, "messages", None) is None:
            raise NotConversational("the agent's run() returned no .messages, so the next user turn has nothing to continue from")
        history = run.messages
        runs.append(run)
    usage = runs[0].usage
    for r in runs[1:]:
        usage = usage + r.usage
    last = runs[-1]
    ms = [getattr(r, "latency_ms", None) for r in runs]
    return AgentRun(last.output_text, last.finish_reason, usage, sum(r.turns_used for r in runs), last.response_model,
                    last.messages, [r.output_text for r in runs], None if any(m is None for m in ms) else sum(ms))


def timed_play(agent: Any, inputs: list[str], tools: Any) -> tuple[AgentRun, float]:
    """play(), and the run's wall time in ms."""
    t0 = time.perf_counter()
    run = play(agent, inputs, tools)
    return run, (time.perf_counter() - t0) * 1000


def usage_record(run: Any, wall_ms: float, turns: list[Turn]) -> dict[str, Any]:
    """A run's usage as a recording keeps it: tokens and cost, model turns, and the model's own time.

    Model time is what the agent reports (ToolAgent sums its model calls); for an agent that
    does not report it, the run's wall time less the time its tools took.
    """
    u = run.usage
    tool_ms = sum(c.duration_ms or 0.0 for t in turns for c in t.calls)
    model_ms = getattr(run, "latency_ms", None)
    if model_ms is None:
        model_ms = max(wall_ms - tool_ms, 0.0)
    return {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens, "cache_read_input_tokens": u.cache_read_tokens,
            **({"cache_creation_input_tokens": u.cache_write_tokens} if u.cache_write_tokens else {}), "cost_usd": u.cost_usd,
            # Only said when it is not an API bill, so recordings of API runs are unchanged: "local" is a model the user runs.
            **({"billing": u.billing} if u.billing != "api" else {}),
            "model_turns": getattr(run, "turns_used", None), "model_latency_ms": round(model_ms, 1)}


def record_case(agent: ToolAgent, case: str, input_text: str | list[str], live: ToolHost, *, frozen_now: str | None = None,
                faults: list[Fault] | None = None) -> Recording:
    """Run the agent once with live tools and return the recording of what it did.

    `input_text` is one user message, or a list of them for a conversation. `faults`
    (from the case's rules) are served instead of the live result at their calls.
    """
    inputs = [input_text] if isinstance(input_text, str) else list(input_text)
    recorder = Recorder(live, faults)
    run, wall_ms = timed_play(agent, inputs, recorder)
    meta, model, tools = agent.describe()
    model = {**model, "response_model": getattr(run, "response_model", None)}
    return Recording(
        case=case, agent=meta, model=model, tools=tools, input_text=inputs[0], followups=inputs[1:],
        replies=list(getattr(run, "replies", []) or []), turns=recorder.turns,
        output_text=run.output_text, finish_reason=run.finish_reason,
        source={"kind": "live", "recorded_at": now_iso(), "recorder": "trajectory-gate/0.1"},
        environment={"frozen_now": frozen_now},
        usage=usage_record(run, wall_ms, recorder.turns),
    )
