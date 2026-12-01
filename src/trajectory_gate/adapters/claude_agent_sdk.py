"""The Claude Agent SDK's messages as a recording.

The SDK yields the same messages `claude -p --output-format stream-json` prints,
as objects (SystemMessage, AssistantMessage, UserMessage, ResultMessage, with
TextBlock, ToolUseBlock and ToolResultBlock content). Keep them as they arrive
and hand them over at the end of a run:

    from claude_agent_sdk import query
    from trajectory_gate.adapters import claude_agent_sdk as tg

    messages = [m async for m in query(prompt=task, options=options)]
    tg.save(messages, "runs/release-notes/run-1.jsonl")              # for tg check --from-runs, or tg import
    rec = tg.recording(messages, "release-notes", prompt=task)        # or a Recording directly

This module does not import the SDK: it reads the messages by their class name
and fields, so it works with whatever SDK version produced them, and the
gate does not depend on it. Nothing is sent anywhere.
"""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from ..importers.claude_code import from_stream
from ..recording import Recording


def _plain(obj: Any) -> Any:
    if is_dataclass(obj) and not isinstance(obj, type):
        return {k: _plain(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {k: _plain(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_plain(v) for v in obj]
    return obj


def _block(b: Any) -> dict[str, Any]:
    kind = type(b).__name__
    if isinstance(b, dict):
        return b
    if kind == "TextBlock":
        return {"type": "text", "text": b.text}
    if kind == "ToolUseBlock":
        return {"type": "tool_use", "id": b.id, "name": b.name, "input": _plain(b.input)}
    if kind == "ToolResultBlock":
        return {"type": "tool_result", "tool_use_id": b.tool_use_id, "content": _plain(b.content), "is_error": bool(b.is_error)}
    if kind == "ThinkingBlock":
        return {"type": "thinking"}
    return {"type": kind}


def event(m: Any) -> dict[str, Any] | None:
    """One SDK message as the stream-json event it stands for; None for a message the importer has no use for."""
    kind = type(m).__name__
    if isinstance(m, dict):
        return m
    if kind == "SystemMessage":
        return {"type": "system", "subtype": m.subtype, **_plain(m.data or {})}
    if kind == "AssistantMessage":
        content = [_block(b) for b in m.content or []]
        return {"type": "assistant", "parent_tool_use_id": m.parent_tool_use_id, "session_id": getattr(m, "session_id", None),
                "message": {"id": getattr(m, "message_id", None), "role": "assistant", "model": m.model, "content": content,
                            "usage": _plain(getattr(m, "usage", None) or {})}}
    if kind == "UserMessage":
        content = m.content if isinstance(m.content, str) else [_block(b) for b in m.content or []]
        return {"type": "user", "parent_tool_use_id": m.parent_tool_use_id, "message": {"role": "user", "content": content}}
    if kind == "ResultMessage":
        return {"type": "result", "subtype": m.subtype, "is_error": m.is_error, "num_turns": m.num_turns, "duration_ms": m.duration_ms,
                "duration_api_ms": m.duration_api_ms, "total_cost_usd": m.total_cost_usd, "usage": _plain(m.usage or {}),
                "result": m.result, "session_id": m.session_id}
    return None


def events(messages: list[Any]) -> list[dict[str, Any]]:
    return [e for e in (event(m) for m in messages) if e is not None]


def save(messages: list[Any], path: str | Path) -> Path:
    """Write the messages as stream-json lines, which tg import and tg check --from-runs read."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e, ensure_ascii=False, default=str) + "\n" for e in events(messages)), encoding="utf-8")
    return path


def recording(messages: list[Any], case: str, *, prompt: str | None = None) -> Recording:
    return from_stream(events(messages), case, prompt=prompt)
