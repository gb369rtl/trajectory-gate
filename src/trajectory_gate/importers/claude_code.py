"""Claude Code runs as recordings: `claude -p --output-format stream-json --verbose`, the Agent SDK, and transcripts.

The stream (https://code.claude.com/docs/en/headless) starts with a system/init
event (cwd, model, tools, MCP servers, skills, plugins), then `assistant` and
`user` events whose `message` is the Anthropic message, and ends with a
`result` event (num_turns, duration_api_ms, total_cost_usd, usage). An API
message with several content blocks arrives as several assistant events with
the same message id: its tool_use blocks are one model turn. A subagent's events
carry `parent_tool_use_id`, the id of the Agent (formerly Task) or Skill call
that started it; the subagent's path comes from that call's `subagent_type`.

A transcript is one JSON line per message, with the user's own messages; a
subagent's lines are marked `isSidechain` and are given to the Agent or Task call
that is still waiting for its result. Each user message starts a user turn.

The Skill tool's input field is not documented; rules match `skill|command`.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any

from ..recording import Call, Recording, Turn, now_iso, sha256_json
from . import WORKSPACE, maybe_json, normalize

SUBAGENT_TOOLS = ("Agent", "Task")
RECORDER = "trajectory-gate import"


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            elif isinstance(block, dict):
                parts.append(f"[{block.get('type', 'content')}]")
        return "\n".join(parts)
    return "" if content is None else str(content)


def _user_text(content: Any) -> str | None:
    """The text of a user's own message; None for a message of tool results."""
    if isinstance(content, str):
        return content
    if isinstance(content, list) and content and all(isinstance(b, dict) and b.get("type") == "text" for b in content):
        return "\n".join(str(b.get("text", "")) for b in content)
    return None


class _Run:
    """Calls gathered in order, grouped into model turns, with subagents and results."""

    def __init__(self) -> None:
        self.turns: OrderedDict[tuple[Any, ...], Turn] = OrderedDict()
        self.calls: dict[str, Call] = {}
        self.child_agent: dict[str, str] = {}  # call id of an Agent/Skill call -> the path of the subagent it starts
        self.user_turn = 1
        self.inputs: list[str] = []
        self.replies: list[str] = []
        self.last_text = ""
        self.messages: set[str] = set()
        self.tokens = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}

    def user_says(self, text: str) -> None:
        if self.inputs:
            self.replies.append(self.last_text)
            self.user_turn += 1
        self.last_text = ""
        self.inputs.append(text)

    def assistant(self, message: dict[str, Any], parent: str | None, *, main: bool) -> None:
        mid = message.get("id") or f"anon-{len(self.turns)}"
        agent = self.child_agent.get(parent, "subagent") if parent else None
        if mid not in self.messages:
            self.messages.add(mid)
            for k in self.tokens:  # the usage of one API message, once however many events carry it
                self.tokens[k] += int((message.get("usage") or {}).get(k) or 0)
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and main:
                self.last_text = str(block.get("text", ""))
            elif block.get("type") == "tool_use":
                key = (agent, mid)
                turn = self.turns.get(key)
                if turn is None:
                    turn = self.turns[key] = Turn(len(self.turns) + 1, user_turn=self.user_turn)
                name = str(block.get("name"))
                args = block.get("input") if isinstance(block.get("input"), dict) else {}
                call = Call(str(block.get("id")), name, args, "error", None, {"type": "NoResult", "message": "the run ended before this call answered"},
                            user_turn=self.user_turn, agent=agent, parent_call_id=parent if agent else None)
                turn.calls.append(call)
                self.calls[call.call_id] = call
                if name in SUBAGENT_TOOLS:
                    kind = str(args.get("subagent_type") or "general-purpose")
                    self.child_agent[call.call_id] = f"{agent}/{kind}" if agent else kind
                elif name == "Skill":
                    skill = str(args.get("skill") or args.get("command") or "skill")
                    self.child_agent[call.call_id] = f"{agent}/skill:{skill}" if agent else f"skill:{skill}"

    def results(self, content: Any) -> None:
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            call = self.calls.get(str(block.get("tool_use_id")))
            if call is None:
                continue
            text = _result_text(block.get("content"))
            if block.get("is_error"):
                call.status, call.result, call.error = "error", None, {"type": "ToolError", "message": text}
            else:
                call.status, call.result, call.error = "ok", maybe_json(text), None

    def recording(self, case: str, *, fmt: str, workspace: str | None, model: str, served: str | None, version: str | None,
                  env: dict[str, Any], usage: dict[str, Any], output: str, finish: str | None, prompt: str | None,
                  tools: list[str]) -> Recording:
        turns = [t for t in self.turns.values() if t.calls]
        for i, t in enumerate(turns, start=1):
            t.turn = i
            for c in t.calls:
                c.arguments = normalize(c.arguments, workspace)
                c.result = normalize(c.result, workspace)
                if c.error:
                    c.error = normalize(c.error, workspace)
        inputs = self.inputs or [prompt or ""]
        replies = [*self.replies, output] if len(inputs) > 1 else []
        environment = {"harness": "claude-code", **env}
        if workspace:
            environment["workspace"] = WORKSPACE
        return Recording(
            case=case, agent={"name": "claude-code", "build": version, "prompt_sha256": None},
            model={"provider": "anthropic", "route": None, "request_model": model, "response_model": served, "effort": None},
            tools=[{"name": t, "type": "function", "schema_sha256": sha256_json({"name": t})} for t in tools],
            input_text=normalize(inputs[0], workspace), followups=[normalize(x, workspace) for x in inputs[1:]],
            replies=[normalize(r, workspace) for r in replies], turns=turns, output_text=normalize(output, workspace), finish_reason=finish,
            source={"kind": "import", "format": fmt, "recorded_at": now_iso(), "recorder": RECORDER},
            environment=environment, usage=usage,
            redactions=[{"kind": "workspace path", "as": WORKSPACE}] if workspace else [],
        )


def from_stream(events: list[dict[str, Any]], case: str, *, prompt: str | None = None, workspace: str | None = None) -> Recording:
    run = _Run()
    init: dict[str, Any] = {}
    result: dict[str, Any] = {}
    served = None
    for ev in events:
        kind = ev.get("type")
        if kind == "system" and ev.get("subtype") == "init":
            init = ev
        elif kind == "assistant" and isinstance(ev.get("message"), dict):
            parent = ev.get("parent_tool_use_id")
            run.assistant(ev["message"], parent, main=parent is None)
            if parent is None:
                served = ev["message"].get("model") or served
        elif kind == "user" and isinstance(ev.get("message"), dict):
            content = ev["message"].get("content")
            said = _user_text(content)
            if said is not None and ev.get("parent_tool_use_id") is None:
                run.user_says(said)
            else:
                run.results(content)
        elif kind == "result":
            result = ev
    workspace = workspace or init.get("cwd")
    u = result.get("usage") or {}
    usage = {"input_tokens": int(u.get("input_tokens") or 0), "output_tokens": int(u.get("output_tokens") or 0),
             "cache_read_input_tokens": int(u.get("cache_read_input_tokens") or 0),
             "cache_creation_input_tokens": int(u.get("cache_creation_input_tokens") or 0),
             "cost_usd": result.get("total_cost_usd"), "model_turns": result.get("num_turns"),
             "model_latency_ms": result.get("duration_api_ms")} if result else {
        **run.tokens, "cost_usd": None, "model_turns": len(run.messages) or None, "model_latency_ms": None}
    env = {k: v for k, v in (("harness_version", init.get("claude_code_version")), ("permission_mode", init.get("permissionMode")),
                             ("mcp_servers", init.get("mcp_servers")), ("mcp_server_errors", init.get("mcp_server_errors")),
                             ("skills", init.get("skills")), ("plugins", [p.get("name") for p in init.get("plugins") or [] if isinstance(p, dict)]),
                             ("permission_denials", len(result.get("permission_denials") or []) or None)) if v}
    output = result.get("result") if isinstance(result.get("result"), str) else run.last_text
    finish = result.get("subtype") if result else None
    return run.recording(case, fmt="claude-code-stream", workspace=workspace, model=str(init.get("model") or served or "unknown"), served=served,
                         version=init.get("claude_code_version"), env=env, usage=usage, output=output or "", finish=finish, prompt=prompt,
                         tools=[str(t) for t in init.get("tools") or []])


def from_transcript(lines: list[dict[str, Any]], case: str, *, workspace: str | None = None) -> Recording:
    run = _Run()
    waiting: list[str] = []  # Agent/Task calls of the main agent still waiting for their result
    served, version = None, None
    for line in lines:
        message = line.get("message")
        if not isinstance(message, dict) or line.get("type") not in ("user", "assistant"):
            continue
        workspace = workspace or line.get("cwd")
        version = version or line.get("version")
        side = bool(line.get("isSidechain"))
        parent = waiting[-1] if side and waiting else (None if not side else "sidechain")
        if line["type"] == "assistant":
            run.assistant(message, parent, main=not side)
            if not side:
                served = message.get("model") or served
                for block in message.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") in SUBAGENT_TOOLS:
                        waiting.append(str(block.get("id")))
        else:
            content = message.get("content")
            said = _user_text(content)
            if said is not None and not side:
                run.user_says(said)
                continue
            run.results(content)
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("tool_use_id") in waiting and not side:
                    waiting.remove(block["tool_use_id"])
    usage = {**run.tokens, "cost_usd": None, "model_turns": len([m for m in run.messages]) or None, "model_latency_ms": None}
    return run.recording(case, fmt="claude-code-transcript", workspace=workspace, model=str(served or "unknown"), served=served,
                         version=version, env={}, usage=usage, output=run.last_text, finish=None, prompt=None, tools=[])
