"""The recording: one agent run as ordered tool calls, grouped into model turns.

A call made by a subagent (Claude Code's Agent tool, a handoff) carries `agent`,
the subagent's path, and `parent_call_id`, the call that started it: a nested
route inside the run. Calls match only within the same agent.

A run can also be a conversation: several user messages, replayed one after
another, each answered by its own model turns. `input.user_turns` says how many,
each model turn carries the `user_turn` it answered, and `output.messages` holds
one reply per user turn. A recording without `user_turns` is a single input, as
before, and reads and writes exactly as it did.

The format, trajectory-recording/v1, is shared with agent-tracer. It is YAML so
an approved recording reviews like code: the diff of a re-recorded case is the
change in behaviour. Field names map one to one to the OpenTelemetry GenAI
conventions (gen_ai.tool.name, gen_ai.tool.call.id, gen_ai.tool.call.arguments,
gen_ai.tool.call.result, gen_ai.provider.name, gen_ai.request.model ...).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import jsonschema
import yaml

FORMAT = "trajectory-recording/v1"
SEMCONV = "gen_ai@semantic-conventions-genai (Development)"


@dataclass
class Call:
    call_id: str
    tool: str
    arguments: dict[str, Any]
    status: str = "ok"  # ok | error
    result: Any = None
    error: dict[str, str] | None = None
    duration_ms: float | None = None
    served: str | None = None  # replay only: recorded | miss
    user_turn: int = 1  # which user message this call answered; written on its turn, not here
    agent: str | None = None  # a subagent's calls: its path ("code-reviewer", "planner/explorer"); None for the main agent
    parent_call_id: str | None = None  # a subagent's calls: the call that started the subagent

    def to_dict(self) -> dict[str, Any]:
        d = {"call_id": self.call_id, "tool": self.tool, "arguments": self.arguments, "status": self.status}
        if self.status == "ok":
            d["result"] = self.result
        else:
            d["error"] = self.error
        if self.duration_ms is not None:
            d["duration_ms"] = round(self.duration_ms, 1)
        if self.served is not None:
            d["served"] = self.served
        if self.agent is not None:
            d["agent"] = self.agent
            d["parent_call_id"] = self.parent_call_id
        return d


@dataclass
class Turn:
    turn: int
    calls: list[Call] = field(default_factory=list)
    user_turn: int = 1


@dataclass
class Recording:
    case: str
    agent: dict[str, Any]
    model: dict[str, Any]
    tools: list[dict[str, Any]]
    input_text: str
    turns: list[Turn] = field(default_factory=list)
    output_text: str = ""
    finish_reason: str | None = None
    source: dict[str, Any] = field(default_factory=lambda: {"kind": "live", "recorded_at": now_iso()})
    environment: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] | None = None
    redactions: list[dict[str, Any]] = field(default_factory=list)
    followups: list[str] = field(default_factory=list)  # the user's later messages, one per later user turn
    replies: list[str] = field(default_factory=list)  # in a conversation, the answer to each user turn

    # ---- views --------------------------------------------------------
    @property
    def inputs(self) -> list[str]:
        """Every user message, in the order they are replayed."""
        return [self.input_text, *self.followups]

    @property
    def is_conversation(self) -> bool:
        return bool(self.followups)

    @property
    def calls(self) -> list[Call]:
        return [c for t in self.turns for c in t.calls]

    @property
    def tool_sequence(self) -> list[str]:
        return [c.tool for c in self.calls]

    # ---- (de)serialisation --------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        message = lambda role, text: {"role": role, "parts": [{"type": "text", "content": text}]}  # noqa: E731
        talk = self.is_conversation
        inp: dict[str, Any] = {"messages": [message("user", t) for t in self.inputs]}
        if talk:
            inp["user_turns"] = len(self.inputs)
        turns = [{"turn": t.turn, **({"user_turn": t.user_turn} if talk else {}), "calls": [c.to_dict() for c in t.calls]} for t in self.turns]
        replies = self.replies if talk and self.replies else [self.output_text]
        d: dict[str, Any] = {
            "format": FORMAT,
            "case": self.case,
            "source": self.source,
            "semconv": SEMCONV,
            "agent": self.agent,
            "model": self.model,
            "tools": self.tools,
            "environment": self.environment,
            "input": inp,
            "turns": turns,
            "output": {
                "messages": [message("assistant", r) for r in replies],
                "finish_reason": self.finish_reason,
            },
        }
        if self.usage is not None:
            d["usage"] = self.usage
        if self.redactions:
            d["redactions"] = self.redactions
        return d

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.to_dict(), sort_keys=False, allow_unicode=True, width=100)

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_yaml(), encoding="utf-8", newline="\n")
        return path

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Recording:
        validate(d)
        turns = []
        for t in d["turns"]:
            ut = t.get("user_turn", 1)
            calls = [Call(**{k: c.get(k) for k in ("call_id", "tool", "arguments", "status", "result", "error", "duration_ms", "served",
                                                   "agent", "parent_call_id")}, user_turn=ut)
                     for c in t["calls"]]
            turns.append(Turn(t["turn"], calls, ut))
        text = lambda msgs: " ".join(p.get("content", "") for m in msgs for p in m["parts"] if p.get("type") == "text")  # noqa: E731
        followups, replies = [], []
        if d["input"].get("user_turns", 1) > 1:  # a conversation: each user message is its own turn
            said = [text([m]) for m in d["input"]["messages"] if m.get("role") == "user"]
            input_text, followups = said[0], said[1:]
            replies = [text([m]) for m in d["output"]["messages"]]
            output_text = replies[-1] if replies else ""
        else:
            input_text, output_text = text(d["input"]["messages"]), text(d["output"]["messages"])
        return cls(
            case=d["case"], agent=d["agent"], model=d["model"], tools=d["tools"],
            input_text=input_text, turns=turns, output_text=output_text,
            finish_reason=d["output"].get("finish_reason"), source=d["source"], environment=d.get("environment", {}),
            usage=d.get("usage"), redactions=d.get("redactions", []), followups=followups, replies=replies,
        )

    @classmethod
    def load(cls, path: Path) -> Recording:
        return cls.from_dict(yaml.safe_load(path.read_text(encoding="utf-8")))


def schema() -> dict[str, Any]:
    return json.loads(resources.files("trajectory_gate").joinpath("schemas/trajectory-recording.v1.json").read_text(encoding="utf-8"))


def validate(d: dict[str, Any]) -> None:
    """Raise jsonschema.ValidationError if `d` is not a valid trajectory-recording/v1."""
    jsonschema.validate(d, schema())


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_json(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def tool_entry(name: str, input_schema: dict[str, Any], description: str) -> dict[str, Any]:
    """A tool as recorded: its name and a hash of its definition, so a changed tool shows up before replay."""
    return {"name": name, "type": "function", "schema_sha256": sha256_json({"description": description, "input_schema": input_schema})}


def as_plain(obj: Any) -> Any:
    """JSON-safe copy (tuples to lists, dataclasses to dicts), so YAML stays plain."""
    if hasattr(obj, "__dataclass_fields__"):
        obj = asdict(obj)
    return json.loads(json.dumps(obj, default=str))
