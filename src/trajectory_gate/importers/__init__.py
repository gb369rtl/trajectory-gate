"""Turn what other agents write down into trajectory-recording/v1, so their runs can be gated.

    tg import run.jsonl --case NAME --cases cases [--format F] [--prompt TEXT] [--model M] [--workspace DIR]

Formats, detected from the file when --format is not given:

- claude-code-stream: `claude -p --output-format stream-json --verbose`, and the
  Claude Agent SDK's messages (the same events)
- claude-code-transcript: a Claude Code session transcript (one JSON line per message)
- codex-exec: `codex exec --json`
- atif: ATIF, the Agent Trajectory Interchange Format (Harbor)
- openinference: OTLP JSON spans with OpenInference attributes (Phoenix, OpenInference instrumentors)
- openai-agents: the OpenAI Agents SDK's trace export (span.export() per line, or its {"data": [...]} batch)
- langchain: a LangChain or LangGraph message list (langchain_core messages_to_dict)
- otel: an OTLP JSON trace with the GenAI conventions (as `tg import-otel`)

The Claude Agent SDK's messages are the stream-json events; `trajectory_gate.adapters.claude_agent_sdk`
writes them out from the SDK's message objects.

What every importer does the same way:

- each model turn's tool calls are one turn of the recording (calls of one API
  message are a parallel group); a subagent's calls carry its path in `agent`
  and the call that started it in `parent_call_id`
- paths under the run's working folder are written as `$WORKSPACE/...`, in
  arguments and results alike, so runs made in different folders compare, and
  no local path ends up in a committed recording
- usage keeps tokens the way agentllm does (input_tokens uncached, cache reads
  and writes apart), the cost when the CLI reports it, model turns and the
  model's own time when it does
- a line that is not JSON is an error naming the line; an event of a type the
  importer does not know is skipped, since CLIs add event types often
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..recording import Recording

FORMATS = ("claude-code-stream", "claude-code-transcript", "codex-exec", "atif", "openinference", "openai-agents", "langchain", "otel")
WORKSPACE = "$WORKSPACE"


class ImportProblem(ValueError):
    """The file cannot be read as the format asked; the message names the line."""


def read_lines(path: Path) -> list[dict[str, Any]]:
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ImportProblem(f"{path.name} line {n} is not JSON ({exc.msg})") from None
        if isinstance(item, dict):
            out.append(item)
    return out


def detect(path: Path) -> str | None:
    """The format of a file, from its first lines; None when it cannot tell."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    head = text.lstrip()[:1]
    if head == "{" and '"resourceSpans"' in text[:4000]:
        return "openinference" if "openinference.span.kind" in text else "otel"
    if head in "{[":
        try:
            doc = json.loads(text)
        except json.JSONDecodeError:
            doc = None
        if isinstance(doc, dict) and str(doc.get("schema_version", "")).startswith("ATIF"):
            return "atif"
        items = doc.get("data") if isinstance(doc, dict) and isinstance(doc.get("data"), list) else doc
        if isinstance(items, list) and items and isinstance(items[0], dict):
            if items[0].get("object") in ("trace", "trace.span"):
                return "openai-agents"
            if items[0].get("type") in ("human", "ai", "tool", "system") and isinstance(items[0].get("data"), dict):
                return "langchain"
    for line in text.splitlines()[:20]:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if item.get("object") in ("trace", "trace.span"):
            return "openai-agents"
        if kind in ("human", "ai", "tool") and isinstance(item.get("data"), dict):
            return "langchain"
        if isinstance(kind, str) and (kind.startswith(("thread.", "turn.", "item.")) or kind == "error" and "message" in item and "uuid" not in item):
            return "codex-exec"
        if "sessionId" in item and "uuid" in item and kind in ("user", "assistant", "system", "summary"):
            return "claude-code-transcript"
        if kind in ("system", "assistant", "user", "result", "stream_event") and ("session_id" in item or kind == "result"):
            return "claude-code-stream"
    return None


def normalize(value: Any, workspace: str | None) -> Any:
    """Write paths under the run's working folder as $WORKSPACE/..., everywhere in a value."""
    if not workspace:
        return value
    root = workspace.rstrip("/")
    if isinstance(value, str):
        return value.replace(root + "/", WORKSPACE + "/") if root + "/" in value else (WORKSPACE if value == root else value)
    if isinstance(value, list):
        return [normalize(v, workspace) for v in value]
    if isinstance(value, dict):
        return {k: normalize(v, workspace) for k, v in value.items()}
    return value


def maybe_json(text: Any) -> Any:
    """A tool result that is a JSON object or list, as data; any other text as it is."""
    if isinstance(text, str) and text[:1] in "{[":
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
    return text


def load(path: Path, case: str, *, fmt: str | None = None, prompt: str | None = None, model: str | None = None,
         workspace: str | None = None) -> Recording:
    """Read one run from `path` as a recording named `case`."""
    if not path.exists():
        raise ImportProblem(f"no file at {path}")
    fmt = fmt or detect(path)
    if fmt is None:
        raise ImportProblem(f"cannot tell what format {path.name} is in; say it with --format ({', '.join(FORMATS)})")
    if fmt == "otel":
        from ..otel_import import NotReplayable, read_otlp, to_recording

        try:
            return to_recording(read_otlp(path), case)
        except NotReplayable as exc:
            raise ImportProblem(str(exc)) from None
    if fmt in ("atif", "openinference", "openai-agents", "langchain"):
        from . import frameworks

        if fmt == "openinference":
            from ..otel_import import read_otlp

            return frameworks.from_openinference(read_otlp(path), case, prompt=prompt)
        try:
            doc = frameworks.read_json_or_lines(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ImportProblem(f"{path.name} is not JSON ({exc.msg})") from None
        if fmt == "atif":
            if not isinstance(doc, dict):
                raise ImportProblem(f"{path.name}: an ATIF trajectory is one JSON object")
            return frameworks.from_atif(doc, case, prompt=prompt)
        items = doc.get("data") if isinstance(doc, dict) else doc
        if not isinstance(items, list):
            raise ImportProblem(f"{path.name}: expected a list of {'spans' if fmt == 'openai-agents' else 'messages'}")
        if fmt == "openai-agents":
            return frameworks.from_openai_agents(items, case, prompt=prompt, model=model)
        return frameworks.from_langchain(items, case)
    if fmt == "claude-code-stream":
        from .claude_code import from_stream

        return from_stream(read_lines(path), case, prompt=prompt, workspace=workspace)
    if fmt == "claude-code-transcript":
        from .claude_code import from_transcript

        return from_transcript(read_lines(path), case, workspace=workspace)
    if fmt == "codex-exec":
        from .codex import from_exec

        return from_exec(read_lines(path), case, prompt=prompt, model=model, workspace=workspace)
    raise ImportProblem(f"unknown format {fmt!r}: use one of {', '.join(FORMATS)}")
