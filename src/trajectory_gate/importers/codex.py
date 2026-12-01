"""Codex runs as recordings: `codex exec --json`.

The stream (https://learn.chatgpt.com/docs/non-interactive-mode) is JSON lines:
thread.started, turn.started, item.started / item.updated / item.completed with
an `item`, turn.completed with `usage`, turn.failed and error. The documented
items are agent_message (text) and command_execution (command, status); the
page names reasoning, file changes, MCP tool calls, web searches and plan
updates too, without their fields. This importer reads completed items and is
defensive about every field beyond those:

- command_execution -> `shell` {command}, result {output, exit_code}; a failed
  command (status failed, or a non-zero exit code) is an error result
- file_change -> `apply_patch` {changes: [{path, kind}]}
- mcp_tool_call -> `mcp__<server>__<tool>` with its arguments and result, named
  as Claude Code names MCP tools, so one rule covers both
- web_search -> `web_search` {query}
- agent_message -> the answer (the last one); reasoning and plan updates
  (todo_list) are not tool calls and are left out
- any other item -> a call named by its type, with the item's other fields as
  arguments, so a new kind of action still shows on the route

Codex does not group calls into model turns in this stream, so each call is its
own turn. Its usage counts cached tokens inside input_tokens; the recording keeps
them apart, as agentllm does. The stream reports no cost and no model.
"""

from __future__ import annotations

from typing import Any

from ..recording import Call, Recording, Turn, now_iso
from . import WORKSPACE, maybe_json, normalize

SKIP = {"reasoning", "todo_list", "agent_message", "error"}


def _call(item: dict[str, Any]) -> Call | None:
    kind = item.get("type")
    cid = str(item.get("id") or "")
    status = item.get("status")
    if kind in SKIP:
        return None
    if kind == "command_execution":
        code = item.get("exit_code")
        output = item.get("aggregated_output") or ""
        failed = status in ("failed", "declined") or (isinstance(code, int) and code != 0)
        if failed:
            return Call(cid, "shell", {"command": item.get("command")}, "error", None,
                        {"type": "CommandFailed", "message": output or f"exit code {code}"})
        return Call(cid, "shell", {"command": item.get("command")}, "ok", {"output": output, "exit_code": code})
    if kind == "file_change":
        changes = [{"path": c.get("path"), "kind": c.get("kind")} for c in item.get("changes") or [] if isinstance(c, dict)]
        ok = status not in ("failed", "declined")
        return Call(cid, "apply_patch", {"changes": changes}, "ok" if ok else "error", {"status": status} if ok else None,
                    None if ok else {"type": "PatchFailed", "message": f"the change was {status}"})
    if kind == "mcp_tool_call":
        name = f"mcp__{item.get('server')}__{item.get('tool')}"
        args = item.get("arguments") if isinstance(item.get("arguments"), dict) else maybe_json(item.get("arguments")) or {}
        error = item.get("error")
        if error or status == "failed":
            message = error.get("message") if isinstance(error, dict) else str(error or "failed")
            return Call(cid, name, args if isinstance(args, dict) else {"arguments": args}, "error", None, {"type": "ToolError", "message": message})
        return Call(cid, name, args if isinstance(args, dict) else {"arguments": args}, "ok", item.get("result"))
    if kind == "web_search":
        return Call(cid, "web_search", {"query": item.get("query")}, "ok", None)
    rest = {k: v for k, v in item.items() if k not in ("id", "type", "status")}
    return Call(cid, str(kind or "unknown"), rest, "ok", None)


def from_exec(events: list[dict[str, Any]], case: str, *, prompt: str | None = None, model: str | None = None,
              workspace: str | None = None) -> Recording:
    turns: list[Turn] = []
    answer, finish, thread = "", None, None
    tokens = {"input_tokens": 0, "output_tokens": 0, "cached": 0}
    for ev in events:
        kind = ev.get("type")
        if kind == "thread.started":
            thread = ev.get("thread_id")
        elif kind == "item.completed" and isinstance(ev.get("item"), dict):
            item = ev["item"]
            if item.get("type") == "agent_message":
                answer = str(item.get("text") or "")
            call = _call(item)
            if call is not None:
                turns.append(Turn(len(turns) + 1, [call]))
        elif kind == "turn.completed":
            u = ev.get("usage") or {}
            tokens["input_tokens"] += int(u.get("input_tokens") or 0)
            tokens["output_tokens"] += int(u.get("output_tokens") or 0)
            tokens["cached"] += int(u.get("cached_input_tokens") or 0)
            finish = "completed"
        elif kind in ("turn.failed", "error"):
            finish = "failed"
    for t in turns:
        for c in t.calls:
            c.arguments = normalize(c.arguments, workspace)
            c.result = normalize(c.result, workspace)
            c.error = normalize(c.error, workspace)
    usage = {"input_tokens": max(tokens["input_tokens"] - tokens["cached"], 0), "output_tokens": tokens["output_tokens"],
             "cache_read_input_tokens": tokens["cached"], "cost_usd": None, "model_turns": None, "model_latency_ms": None}
    env: dict[str, Any] = {"harness": "codex"}
    if workspace:
        env["workspace"] = WORKSPACE
    return Recording(
        case=case, agent={"name": "codex", "build": None, "prompt_sha256": None},
        model={"provider": "openai", "route": None, "request_model": model or "unknown", "response_model": None, "effort": None},
        tools=[], input_text=normalize(prompt or "", workspace), turns=turns, output_text=normalize(answer, workspace), finish_reason=finish,
        source={"kind": "import", "format": "codex-exec", "trace_id": thread, "recorded_at": now_iso(), "recorder": "trajectory-gate import"},
        environment=env, usage=usage, redactions=[{"kind": "workspace path", "as": WORKSPACE}] if workspace else [],
    )
