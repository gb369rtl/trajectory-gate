"""The recording: one agent run as ordered tool calls, grouped into model turns.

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
        return d


@dataclass
class Turn:
    turn: int
    calls: list[Call] = field(default_factory=list)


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

    # ---- views --------------------------------------------------------
    @property
    def calls(self) -> list[Call]:
        return [c for t in self.turns for c in t.calls]

    @property
    def tool_sequence(self) -> list[str]:
        return [c.tool for c in self.calls]

    # ---- (de)serialisation --------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "format": FORMAT,
            "case": self.case,
            "source": self.source,
            "semconv": SEMCONV,
            "agent": self.agent,
            "model": self.model,
            "tools": self.tools,
            "environment": self.environment,
            "input": {"messages": [{"role": "user", "parts": [{"type": "text", "content": self.input_text}]}]},
            "turns": [{"turn": t.turn, "calls": [c.to_dict() for c in t.calls]} for t in self.turns],
            "output": {
                "messages": [{"role": "assistant", "parts": [{"type": "text", "content": self.output_text}]}],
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
        turns = [
            Turn(t["turn"], [Call(**{k: c.get(k) for k in ("call_id", "tool", "arguments", "status", "result", "error", "duration_ms", "served")}) for c in t["calls"]])
            for t in d["turns"]
        ]
        text = lambda msgs: " ".join(p.get("content", "") for m in msgs for p in m["parts"] if p.get("type") == "text")  # noqa: E731
        return cls(
            case=d["case"], agent=d["agent"], model=d["model"], tools=d["tools"],
            input_text=text(d["input"]["messages"]), turns=turns, output_text=text(d["output"]["messages"]),
            finish_reason=d["output"].get("finish_reason"), source=d["source"], environment=d.get("environment", {}),
            usage=d.get("usage"), redactions=d.get("redactions", []),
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
