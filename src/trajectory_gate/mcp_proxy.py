"""An MCP proxy over stdio: record a session into a trajectory, replay it with no server, flag changed tools.

MCP clients (Claude Code, Codex, Cursor, a custom agent) start a stdio server
as a command. Put the proxy in front of the real command and it records every
tool call; put it in place of the server and it answers from that recording:

    tg mcp-proxy --record cases/refund.yaml --prompt "Refund order 4471" --server-name orders -- python orders_server.py
    tg mcp-proxy --replay cases/refund.yaml --trace runs/refund/run-1.yaml
    tg mcp-tools --against cases/refund.yaml -- python orders_server.py

Recording relays newline-delimited JSON-RPC both ways untouched (any protocol
version the two sides agree on) and writes trajectory-recording/v1 when the
client disconnects: each tools/call with its arguments and result (an error
result, or a JSON-RPC error, is an error call), calls sent while others were
still waiting grouped as one parallel turn, the server's initialize answer and
its tool definitions (names, input schemas, descriptions) under
environment.mcp. `--server-name` names tools as Claude Code does
(mcp__<server>__<tool>), so a recording here and a Claude Code run compare.

Replaying answers initialize, tools/list and any other request the recording
holds with what the server said, ping with {}, and tools/call from the
recorded calls: matched on the tool and its arguments (canonical JSON, less
the fields a rules file ignores), identical calls served in recorded order. A
call the recording lacks gets an error result that says so, never a guess.
Anything else is "method not found". `--trace` writes what the client did,
in turn, as a run `tg check --from-runs` judges.

Tool definitions are what a model reads to choose a tool, and the MCP spec
has no tool versioning: a reworded description or a renamed parameter can
change an agent's route with every test still green. `tg mcp-tools` asks the
server for its tools and compares them with the approved recording's, as
breaking, additive or description changes, and names the cases that use a
changed tool. `--record --against` notes the same in the new recording.

Only stdout carries the protocol; everything the proxy says goes to stderr.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from .preflight import ToolChange, _schema_changes
from .recording import Call, Recording, Turn, now_iso, tool_entry
from .replay import call_key

MISS = "trajectory-gate mcp-proxy: this call is not in the approved recording, so it has no recorded result"
CLIENT_PROTOCOL = "2025-11-25"


class ProxyError(Exception):
    """Said to the user on stderr; the proxy exits 2."""


def _say(text: str) -> None:
    print(f"tg mcp-proxy: {text}", file=sys.stderr, flush=True)


def _messages(line: bytes) -> list[dict[str, Any]] | None:
    try:
        data = json.loads(line)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    items = data if isinstance(data, list) else [data]
    return [m for m in items if isinstance(m, dict)]


# ---- recording ---------------------------------------------------------------

@dataclass
class Session:
    """What passed through the proxy, as it happened."""

    prefix: str = ""
    turns: list[Turn] = field(default_factory=list)
    pending: dict[Any, tuple[str, dict[str, Any], float]] = field(default_factory=dict)  # id -> (method, params, sent at)
    open_calls: dict[Any, Call] = field(default_factory=dict)
    answers: dict[str, Any] = field(default_factory=dict)  # method -> the server's first answer (initialize, tools/list ...)
    tools: list[dict[str, Any]] = field(default_factory=list)
    client: dict[str, Any] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def from_client(self, m: dict[str, Any]) -> None:
        if "method" not in m or "id" not in m:
            return  # a notification, or the client's answer to a server request
        with self.lock:
            params = m.get("params") or {}
            self.pending[m["id"]] = (m["method"], params, time.perf_counter())
            if m["method"] == "initialize":
                self.client = params.get("clientInfo") or {}
            if m["method"] == "tools/call":
                if not self.open_calls or not self.turns:
                    self.turns.append(Turn(len(self.turns) + 1))
                call = Call(str(m["id"]), self.prefix + str(params.get("name")), dict(params.get("arguments") or {}), "error", None,
                            {"type": "NoAnswer", "message": "the server did not answer this call"})
                self.turns[-1].calls.append(call)
                self.open_calls[m["id"]] = call

    def from_server(self, m: dict[str, Any]) -> None:
        if "id" not in m or "method" in m:
            return  # a notification, or a request of the server's own
        with self.lock:
            method, params, sent = self.pending.pop(m["id"], (None, {}, 0.0))
            if method is None:
                return
            if method == "tools/list" and "result" in m:
                self.tools += list((m["result"] or {}).get("tools") or [])
            if method == "tools/call":
                call = self.open_calls.pop(m["id"], None)
                if call is None:
                    return
                call.duration_ms = (time.perf_counter() - sent) * 1000
                result, error = m.get("result"), m.get("error")
                if error is not None:
                    call.status, call.result, call.error = "error", None, {"type": "JsonRpcError", "message": str((error or {}).get("message"))}
                elif isinstance(result, dict) and result.get("isError"):
                    text = " ".join(str(c.get("text", "")) for c in result.get("content") or [] if isinstance(c, dict))
                    call.status, call.result, call.error = "error", None, {"type": "ToolError", "message": text or "error"}
                else:
                    call.status, call.result, call.error = "ok", result, None
            elif method not in self.answers:
                self.answers[method] = {"result": m["result"]} if "result" in m else {"error": m.get("error")}

    def recording(self, case: str, prompt: str, changes: list[ToolChange] | None) -> Recording:
        init = (self.answers.get("initialize") or {}).get("result") or {}
        mcp: dict[str, Any] = {"server_info": init.get("serverInfo"), "protocol_version": init.get("protocolVersion"), "tools": self.tools,
                               "answers": self.answers}
        if changes is not None:
            mcp["tool_changes"] = [{"tool": c.tool, "kind": c.kind, "detail": c.detail} for c in changes]
        if self.prefix:
            mcp["prefix"] = self.prefix
        return Recording(
            case=case, agent={"name": str(self.client.get("name") or "mcp-client"), "build": self.client.get("version"), "prompt_sha256": None},
            model={"provider": "unknown", "route": None, "request_model": "unknown", "response_model": None, "effort": None},
            tools=[tool_entry(self.prefix + str(t.get("name")), t.get("inputSchema") or {}, t.get("description") or "") for t in self.tools],
            input_text=prompt, turns=[t for t in self.turns if t.calls], output_text="",
            source={"kind": "import", "format": "mcp-stdio", "recorded_at": now_iso(), "recorder": "trajectory-gate mcp-proxy"},
            environment={"harness": "mcp-proxy", "mcp": mcp}, usage=None,
        )


def record(server: list[str], out: Path, *, case: str | None = None, prompt: str = "", prefix: str = "", against: Path | None = None,
           stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> int:
    """Relay one client session to `server` and write it to `out` when the client is done."""
    if not server:
        raise ProxyError("give the server's command after --, e.g. tg mcp-proxy --record cases/x.yaml -- python server.py")
    approved = approved_tools(against) if against else None
    stdin, stdout = stdin or sys.stdin.buffer, stdout or sys.stdout.buffer
    try:
        proc = subprocess.Popen(server, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    except OSError as exc:
        raise ProxyError(f"cannot start the server {server[0]!r} ({exc.strerror})") from None
    s = Session(prefix=prefix)

    def up() -> None:
        try:
            for line in stdin:
                for m in _messages(line) or []:
                    s.from_client(m)
                proc.stdin.write(line)
                proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    threading.Thread(target=up, daemon=True).start()
    for line in proc.stdout:
        for m in _messages(line) or []:
            s.from_server(m)
        try:
            stdout.write(line)
            stdout.flush()
        except BrokenPipeError:
            break
    proc.wait()
    changes = diff_tools(approved, s.tools) if approved is not None else None
    for c in changes or []:
        _say(f"{c.kind}: {c.tool}: {c.detail} (since the approved recording)")
    rec = s.recording(case or out.stem, prompt, changes)
    rec.save(out)
    _say(f"recorded {len(rec.calls)} tool call(s) to {out}")
    return 0


# ---- replaying -----------------------------------------------------------------

class Replay:
    """Answers a client from a recording."""

    def __init__(self, rec: Recording, ignored: dict[str, set[str]] | None = None):
        self.rec = rec
        mcp = (rec.environment or {}).get("mcp") or {}
        self.prefix = mcp.get("prefix") or ""
        self.answers = mcp.get("answers") or {}
        self.tools = mcp.get("tools") or []
        self.ignored = ignored or {}
        self.pool: dict[str, deque[Call]] = defaultdict(deque)
        for c in rec.calls:
            self.pool[call_key(c.tool, c.arguments, self.ignored)].append(c)
        self.turns: list[Turn] = []

    def answer(self, m: dict[str, Any]) -> dict[str, Any] | None:
        method, mid = m.get("method"), m.get("id")
        if method is None or mid is None:
            return None  # notifications and stray answers need no reply
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": mid}
        if method == "ping":
            return {**reply, "result": {}}
        if method == "tools/list":
            return {**reply, "result": {"tools": self.tools}}
        if method == "tools/call":
            return {**reply, "result": self.call(m.get("params") or {})}
        if method in self.answers:
            return {**reply, **self.answers[method]}
        return {**reply, "error": {"code": -32601, "message": f"Method not found: the recording holds no answer to {method}"}}

    def call(self, params: dict[str, Any]) -> dict[str, Any]:
        tool = self.prefix + str(params.get("name"))
        args = dict(params.get("arguments") or {})
        queue = self.pool.get(call_key(tool, args, self.ignored))
        self.turns.append(Turn(len(self.turns) + 1))
        if queue:
            rec = queue.popleft()
            self.turns[-1].calls.append(Call(f"r{len(self.turns)}", tool, args, rec.status, rec.result, rec.error, 0.0, served="recorded"))
            if rec.status == "ok":
                return rec.result if isinstance(rec.result, dict) else {"content": [{"type": "text", "text": json.dumps(rec.result)}]}
            return {"content": [{"type": "text", "text": (rec.error or {}).get("message", "error")}], "isError": True}
        self.turns[-1].calls.append(Call(f"r{len(self.turns)}", tool, args, "error", None, {"type": "ReplayMiss", "message": MISS}, 0.0, served="miss"))
        return {"content": [{"type": "text", "text": MISS}], "isError": True}

    def trace(self) -> Recording:
        r = self.rec
        return Recording(case=r.case, agent=r.agent, model=r.model, tools=r.tools, input_text=r.input_text, turns=self.turns,
                         source={"kind": "replay", "format": "mcp-stdio", "recorded_at": now_iso(), "recorder": "trajectory-gate mcp-proxy"},
                         environment=r.environment, usage=None)


def replay(path: Path, *, trace: Path | None = None, rules: Path | None = None, stdin: BinaryIO | None = None,
           stdout: BinaryIO | None = None) -> int:
    if not path.exists():
        raise ProxyError(f"no recording at {path}: record one with tg mcp-proxy --record {path} -- <server command>")
    from .rules import Rules

    rec = Recording.load(path)
    ignored = Rules.load(rules).ignored_in_lookup() if rules else None
    r = Replay(rec, ignored)
    stdin, stdout = stdin or sys.stdin.buffer, stdout or sys.stdout.buffer
    for line in stdin:
        if not line.strip():
            continue
        messages = _messages(line)
        if messages is None:
            out = [{"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error: a line that is not JSON"}}]
        else:
            out = [a for a in (r.answer(m) for m in messages) if a is not None]
        for a in out:
            stdout.write((json.dumps(a, ensure_ascii=False) + "\n").encode())
        stdout.flush()
    if trace is not None:
        r.trace().save(trace)
        _say(f"traced {sum(len(t.calls) for t in r.turns)} tool call(s) to {trace}")
    return 0


# ---- tool definitions ----------------------------------------------------------

def approved_tools(path: Path) -> dict[str, dict[str, Any]]:
    """name -> {description, input_schema}: the tools of one recording, or of every MCP recording in a folder."""
    if not path.exists():
        raise ProxyError(f"no recording at {path}")
    files = [path] if path.is_file() else sorted(p for p in path.glob("*.yaml") if not p.name.endswith(".rules.yaml"))
    out: dict[str, dict[str, Any]] = {}
    for f in files:
        for t in ((Recording.load(f).environment or {}).get("mcp") or {}).get("tools") or []:
            out.setdefault(str(t.get("name")), {"description": t.get("description") or "", "input_schema": t.get("inputSchema") or {}})
    return out


def diff_tools(approved: dict[str, dict[str, Any]], current: list[dict[str, Any]]) -> list[ToolChange]:
    now = {str(t.get("name")): {"description": t.get("description") or "", "input_schema": t.get("inputSchema") or {}} for t in current}
    changes: list[ToolChange] = []
    for name in sorted(set(approved) - set(now)):
        changes.append(ToolChange(name, "breaking", "tool removed or renamed"))
    for name in sorted(set(now) - set(approved)):
        changes.append(ToolChange(name, "additive", "new tool"))
    for name in sorted(set(approved) & set(now)):
        if approved[name]["description"] != now[name]["description"]:
            changes.append(ToolChange(name, "description", "description reworded"))
        changes += _schema_changes(name, approved[name]["input_schema"], now[name]["input_schema"])
    return changes


def list_tools(server: list[str], timeout: float = 30) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Start `server`, introduce ourselves, and read every page of its tools: (initialize result, tools)."""
    try:
        proc = subprocess.Popen(server, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise ProxyError(f"cannot start the server {server[0]!r} ({exc.strerror})") from None
    ids = iter(range(1, 10_000))

    def ask(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        mid = next(ids)
        proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, **({"params": params} if params is not None else {})}) + "\n").encode())
        proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                raise ProxyError(f"the server closed the connection before answering {method}")
            for m in _messages(line) or []:
                if m.get("id") == mid and "method" not in m:
                    if "error" in m:
                        raise ProxyError(f"the server refused {method}: {(m['error'] or {}).get('message')}")
                    return m.get("result") or {}
        raise ProxyError(f"the server did not answer {method} within {timeout:g} s")

    try:
        init = ask("initialize", {"protocolVersion": CLIENT_PROTOCOL, "capabilities": {}, "clientInfo": {"name": "trajectory-gate", "version": "1"}})
        proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        proc.stdin.flush()
        tools, cursor = [], None
        while True:
            page = ask("tools/list", {"cursor": cursor} if cursor else None)
            tools += page.get("tools") or []
            cursor = page.get("nextCursor")
            if not cursor:
                return init, tools
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def affected(path: Path, changes: list[ToolChange]) -> dict[str, list[str]]:
    """Changed tool -> the cases whose recordings call it (by its MCP name, with or without a server prefix)."""
    tools = sorted({c.tool for c in changes if c.kind != "additive"})
    files = [path] if path.is_file() else sorted(p for p in path.glob("*.yaml") if not p.name.endswith(".rules.yaml"))
    out: dict[str, list[str]] = {t: [] for t in tools}
    for f in files:
        rec = Recording.load(f)
        used = {c.tool.rsplit("__", 1)[-1] for c in rec.calls}
        for t in tools:
            if t in used:
                out[t].append(rec.case)
    return out
