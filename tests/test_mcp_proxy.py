"""tg mcp-proxy and tg mcp-tools: record an MCP session into a trajectory, replay it, and flag tool-definition changes.

The client is the official MCP Python SDK's, and so is the server (tests/fixtures/mcp/orders_server.py),
so the proxy is tested on the wire as real clients and servers speak it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import anyio
import pytest

from trajectory_gate.gate import run_suite
from trajectory_gate.mcp_proxy import MISS
from trajectory_gate.recording import Recording, validate
from trajectory_gate.rules import Rules

pytest.importorskip("mcp")
from mcp import ClientSession  # noqa: E402
from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: E402

SERVER = Path(__file__).parent / "fixtures" / "mcp" / "orders_server.py"
TG = [sys.executable, "-m", "trajectory_gate.cli"]


def session(args: list[str], steps, env: dict[str, str] | None = None):
    """Run `steps(session)` against `tg <args>` as an MCP server, with the SDK's client."""
    params = StdioServerParameters(command=TG[0], args=[*TG[1:], *args], env={**os.environ, **(env or {})})

    async def go():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return await steps(s)

    return anyio.run(go)


async def lookup_then_delete(s):
    tools = await s.list_tools()
    found = await s.call_tool("lookup_order", {"order_id": 4471})
    gone = await s.call_tool("delete_order", {"order_id": 4471})
    return [t.name for t in tools.tools], found, gone


def record(tmp_path: Path, case: str = "orders", env: dict[str, str] | None = None) -> Path:
    out = tmp_path / "cases" / f"{case}.yaml"
    session(["mcp-proxy", "--record", str(out), "--prompt", "Look up order 4471 and delete it", "--server-name", "orders",
             "--", sys.executable, str(SERVER)], lookup_then_delete, env)
    return out


def test_a_session_through_the_proxy_is_recorded_as_a_trajectory(tmp_path):
    out = record(tmp_path)
    rec = Recording.load(out)
    validate(rec.to_dict())
    assert rec.source["format"] == "mcp-stdio" and rec.input_text == "Look up order 4471 and delete it"
    assert [c.tool for c in rec.calls] == ["mcp__orders__lookup_order", "mcp__orders__delete_order"]
    assert rec.calls[0].arguments == {"order_id": 4471} and rec.calls[0].status == "ok"
    assert json.loads(rec.calls[0].result["content"][0]["text"]) == {"order_id": 4471, "status": "delivered", "total": 180.0}
    mcp = rec.environment["mcp"]
    assert mcp["server_info"]["name"] == "orders" and mcp["protocol_version"] == "2025-11-25"
    assert [t["name"] for t in mcp["tools"]] == ["lookup_order", "delete_order"]
    assert mcp["tools"][0]["description"] == "Look up an order by its number."
    assert [t["name"] for t in rec.tools] == ["mcp__orders__lookup_order", "mcp__orders__delete_order"]
    assert rec.agent["name"] == "mcp"  # the client's own name, from initialize
    # The mcp-writes pack sees the delete.
    assert Rules.from_dict({"packs": ["mcp-writes"]}).violations(rec)


def test_replay_answers_from_the_recording_with_no_server_and_traces_the_session(tmp_path):
    out = record(tmp_path)
    trace = tmp_path / "runs" / "orders" / "run-1.yaml"

    async def steps(s):
        tools = await s.list_tools()
        same = await s.call_tool("lookup_order", {"order_id": 4471})
        other = await s.call_tool("lookup_order", {"order_id": 9999})
        return tools, same, other

    tools, same, other = session(["mcp-proxy", "--replay", str(out), "--trace", str(trace)], steps)
    assert [t.name for t in tools.tools] == ["lookup_order", "delete_order"]
    assert tools.tools[0].description == "Look up an order by its number."
    assert not same.is_error and json.loads(same.content[0].text)["total"] == 180.0
    assert other.is_error and other.content[0].text == MISS
    run = Recording.load(trace)
    assert [(c.tool, c.served) for c in run.calls] == [("mcp__orders__lookup_order", "recorded"), ("mcp__orders__lookup_order", "miss")]
    assert run.case == "orders" and run.input_text == "Look up order 4471 and delete it"
    # The trace is a run like any other: the gate judges it against the approved recording.
    result = run_suite(out.parent, None, from_runs=tmp_path / "runs")
    v = result.verdicts[0]
    assert v.status == "fail" and "skipped mcp__orders__delete_order" in v.runs[0].comparison.summary


def test_replay_on_the_wire_answers_ping_ignores_notifications_and_refuses_unknown_methods(tmp_path):
    out = record(tmp_path)
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                                                          "clientInfo": {"name": "raw", "version": "1"}}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "ping"},
             {"jsonrpc": "2.0", "id": 3, "method": "resources/subscribe", "params": {"uri": "x"}},
             {"jsonrpc": "2.0", "id": "a", "method": "tools/call", "params": {"name": "delete_order", "arguments": {"order_id": 4471}}}]
    done = subprocess.run([*TG, "mcp-proxy", "--replay", str(out)], input="".join(json.dumps(x) + "\n" for x in lines) + "not json\n",
                          capture_output=True, text=True, timeout=30)
    answers = [json.loads(x) for x in done.stdout.splitlines()]
    assert [a.get("id") for a in answers] == [1, 2, 3, "a", None]
    assert answers[0]["result"]["serverInfo"]["name"] == "orders"
    assert answers[1]["result"] == {}
    assert answers[2]["error"]["code"] == -32601
    assert answers[3]["result"]["content"][0]["text"] == "deleted 4471"
    assert answers[4]["error"]["code"] == -32700  # a line that is not JSON: a parse error, and the proxy carries on
    assert done.returncode == 0


def test_tool_definition_changes_since_the_approved_recording_are_flagged(tmp_path):
    out = record(tmp_path)
    same = subprocess.run([*TG, "mcp-tools", "--against", str(out), "--", sys.executable, str(SERVER)], capture_output=True, text=True, timeout=60)
    assert same.returncode == 0 and "tool definitions unchanged" in same.stdout
    reworded = subprocess.run([*TG, "mcp-tools", "--against", str(out), "--", sys.executable, str(SERVER)], capture_output=True, text=True,
                              timeout=60, env={**os.environ, "ORDERS_VARIANT": "reworded"})
    assert reworded.returncode == 0 and "description  lookup_order: description reworded" in reworded.stdout
    strict = subprocess.run([*TG, "mcp-tools", "--against", str(out), "--strict", "--", sys.executable, str(SERVER)], capture_output=True,
                            text=True, timeout=60, env={**os.environ, "ORDERS_VARIANT": "reworded"})
    assert strict.returncode == 1  # --strict: a reworded description is a change worth a re-run
    renamed = subprocess.run([*TG, "mcp-tools", "--against", str(out), "--", sys.executable, str(SERVER)], capture_output=True, text=True,
                             timeout=60, env={**os.environ, "ORDERS_VARIANT": "renamed"})
    assert renamed.returncode == 1
    assert "breaking     delete_order: parameter order_id removed" in renamed.stdout
    assert "delete_order is used by 1 case(s): orders" in renamed.stdout
    added = subprocess.run([*TG, "mcp-tools", "--against", str(tmp_path / "cases"), "--", sys.executable, str(SERVER)], capture_output=True,
                           text=True, timeout=60, env={**os.environ, "ORDERS_VARIANT": "added"})
    assert added.returncode == 0 and "additive     cancel_order: new tool" in added.stdout


def test_recording_against_an_approved_one_notes_changed_definitions(tmp_path):
    approved = record(tmp_path)
    again = tmp_path / "again.yaml"
    session(["mcp-proxy", "--record", str(again), "--against", str(approved), "--", sys.executable, str(SERVER)], lookup_then_delete,
            {"ORDERS_VARIANT": "reworded"})
    rec = Recording.load(again)
    assert rec.environment["mcp"]["tool_changes"] == [{"tool": "lookup_order", "kind": "description", "detail": "description reworded"}]


def test_bad_invocations_are_said_plainly(tmp_path):
    for args, words in ((["mcp-proxy"], "--record FILE -- <server command>, or --replay FILE"),
                        (["mcp-proxy", "--record", str(tmp_path / "x.yaml")], "the server's command after --"),
                        (["mcp-proxy", "--replay", str(tmp_path / "none.yaml")], "no recording at"),
                        (["mcp-tools", "--against", str(tmp_path / "none.yaml"), "--", "true"], "no recording at")):
        done = subprocess.run([*TG, *args], capture_output=True, text=True, timeout=30)
        assert done.returncode == 2 and words in done.stderr, (args, done.stderr)
        assert done.stdout == ""  # stdout is the protocol channel: nothing else is ever written there
