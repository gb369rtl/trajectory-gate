"""The replayer: stands in for every tool and answers from the recording.

The agent and its model run for real; only the tools are served from the file,
so a replay needs no network, no test database and costs nothing per tool call.

Lookup: a call is matched on its tool name and its arguments, normalised as
canonical JSON, leaving out any argument fields the case's rules ignore.
Recorded results are consumed like a multiset: if the agent makes the same call
twice, it gets the recorded answers in the order they were recorded.

A miss (a call the recording does not contain) is a normal outcome, not a
crash: the agent gets a clearly marked error and carries on, and the miss is
reported, because an unexpected call is exactly what the gate exists to show.

A fault the case declares is served at its call whatever the recording holds
there. If the recording was made with the fault (tg record injects it too), the
recorded fault is used up, so a retry gets the recorded answer that followed it.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict, deque
from collections.abc import Iterable
from typing import Any

from .faults import Fault, FaultPlan
from .harness import AgentRun, ToolAgent, play
from .recording import Call, Recording, Turn, as_plain, now_iso

MISS_MESSAGE = "trajectory-gate replay: this call is not in the approved recording, so it has no recorded result"


def _strip(arguments: dict[str, Any], ignored: Iterable[str]) -> dict[str, Any]:
    """Drop ignored fields; dotted names reach into nested objects."""
    out = json.loads(json.dumps(arguments))
    for path in ignored:
        node = out
        parts = path.split(".")
        for p in parts[:-1]:
            node = node.get(p) if isinstance(node, dict) else None
            if node is None:
                break
        if isinstance(node, dict):
            node.pop(parts[-1], None)
    return out


def call_key(tool: str, arguments: dict[str, Any], ignored: dict[str, set[str]] | None = None) -> str:
    fields = (ignored or {}).get(tool, set()) | (ignored or {}).get("*", set())
    return tool + " " + json.dumps(_strip(arguments, fields), sort_keys=True, separators=(",", ":"))


class Replayer:
    """A ToolHost that serves results from a recording and writes down the new trajectory."""

    def __init__(self, recording: Recording, ignored: dict[str, set[str]] | None = None, faults: list[Fault] | None = None):
        self.recording = recording
        self.plan = FaultPlan(faults)
        self.ignored = ignored or {}
        self.pool: dict[str, deque[Call]] = defaultdict(deque)
        for c in recording.calls:
            self.pool[call_key(c.tool, c.arguments, self.ignored)].append(c)
        self.turns: list[Turn] = []
        self.misses: list[Call] = []
        self.user_turn = 1

    def begin_user_turn(self, n: int) -> None:
        self.user_turn = n

    def begin_turn(self) -> None:
        self.turns.append(Turn(len(self.turns) + 1, user_turn=self.user_turn))

    def call(self, call_id: str, tool: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        if not self.turns:
            self.begin_turn()
        t0 = time.perf_counter()
        queue = self.pool.get(call_key(tool, arguments, self.ignored))
        if (fault := self.plan.hit(tool)) is not None:
            if queue and queue[0].served == "fault":
                queue.popleft()  # the fault's own slot in a recording made with it
            self.turns[-1].calls.append(Call(call_id, tool, as_plain(arguments), "error", None, fault.error,
                                             (time.perf_counter() - t0) * 1000, served="fault", user_turn=self.user_turn))
            return False, fault.message
        if queue:
            recorded = queue.popleft()
            call = Call(call_id, tool, as_plain(arguments), recorded.status, recorded.result, recorded.error,
                        (time.perf_counter() - t0) * 1000, served="recorded", user_turn=self.user_turn)
            self.turns[-1].calls.append(call)
            return (True, recorded.result) if recorded.status == "ok" else (False, (recorded.error or {}).get("message", "error"))
        call = Call(call_id, tool, as_plain(arguments), "error", None, {"type": "ReplayMiss", "message": MISS_MESSAGE},
                    (time.perf_counter() - t0) * 1000, served="miss", user_turn=self.user_turn)
        self.turns[-1].calls.append(call)
        self.misses.append(call)
        return False, MISS_MESSAGE

    @property
    def unused(self) -> list[Call]:
        """Recorded calls the replayed run never made."""
        return [c for q in self.pool.values() for c in q]


def replay(agent: ToolAgent, recording: Recording, *, ignored: dict[str, set[str]] | None = None, repeat: int | None = None,
           faults: list[Fault] | None = None) -> tuple[Recording, AgentRun, Replayer]:
    """Run `agent` on the recording's input (every user turn, in order) with tools served from the recording."""
    replayer = Replayer(recording, ignored, faults)
    run = play(agent, recording.inputs, replayer)
    meta, model, tools = agent.describe()
    model = {**model, "response_model": getattr(run, "response_model", None)}
    result = Recording(
        case=recording.case, agent=meta, model=model, tools=tools, input_text=recording.input_text, followups=list(recording.followups),
        replies=list(getattr(run, "replies", []) or []), turns=replayer.turns,
        output_text=run.output_text, finish_reason=run.finish_reason,
        source={"kind": "replay", "recorded_at": now_iso(), "recorder": "trajectory-gate/0.1", "repeat": repeat},
        environment=recording.environment,
        usage={"input_tokens": run.usage.input_tokens, "output_tokens": run.usage.output_tokens,
               "cache_read_input_tokens": run.usage.cache_read_tokens, "cost_usd": run.usage.cost_usd},
    )
    return result, run, replayer
