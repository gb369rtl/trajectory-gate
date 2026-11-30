"""A local fake of the Anthropic API, for testing the visitor's-key path without spending anything.

GET /v1/models and POST /v1/messages, on 127.0.0.1. The key decides what it does:

    ...-bad-...        401 authentication_error on everything
    ...-ratelimit-...  429 rate_limit_error on everything
    ...-nocredit-...   models answer; messages get 400 "credit balance is too low"
    ...-overload-...   models answer; messages get 529 overloaded_error
    ...-pricey-...     messages answer with usage that costs about $0.20 a call on Haiku 5.5
    anything else    messages answer as the sample agent's rule-based stand-in would

The key is read from x-api-key or from Authorization: Bearer (the SDK sends the latter). Every request
is kept (method, path, headers, body), so a test can see where the key went.
Run it alone for a manual look: python tests/fake_anthropic.py 8079
"""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from trajectory_gate.llm import AssistantMessage, ToolCall, ToolResult, ToolResultsMessage, UserMessage
from trajectory_gate.sample.scripted import policy_bot

CREDIT = "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing to upgrade or purchase credits."


def _error(kind: str, message: str) -> dict[str, Any]:
    return {"type": "error", "error": {"type": kind, "message": message}}


def to_messages(wire: list[dict[str, Any]]) -> list[Any]:
    """Anthropic's wire messages as the agent's own types, so the stand-in can answer them."""
    out: list[Any] = []
    names: dict[str, str] = {}
    for m in wire:
        content = m["content"]
        if m["role"] == "user" and isinstance(content, str):
            out.append(UserMessage(content))
        elif m["role"] == "user":
            results = tuple(ToolResult(b["tool_use_id"], names.get(b["tool_use_id"], ""), b["content"] if isinstance(b["content"], str)
                                       else json.dumps(b["content"]), bool(b.get("is_error"))) for b in content if b["type"] == "tool_result")
            texts = [b["text"] for b in content if b["type"] == "text"]
            out.append(ToolResultsMessage(results) if results else UserMessage(" ".join(texts)))
        else:
            blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
            calls = tuple(ToolCall(b["id"], b["name"], b.get("input") or {}) for b in blocks if b["type"] == "tool_use")
            for c in calls:
                names[c.id] = c.name
            out.append(AssistantMessage("".join(b.get("text", "") for b in blocks if b["type"] == "text"), calls))
    return out


class FakeAnthropic:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("request-id", "req_fake")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _record(self, body: Any) -> str:
                with fake.lock:
                    fake.requests.append({"method": self.command, "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                                          "body": body})
                bearer = self.headers.get("authorization", "")
                return self.headers.get("x-api-key") or (bearer[7:] if bearer.startswith("Bearer ") else "")

            def do_GET(self) -> None:
                key = self._record(None)
                if not self.path.startswith("/v1/models"):
                    return self._send(404, _error("not_found_error", "Not found"))
                if "-bad-" in key or not key:
                    return self._send(401, _error("authentication_error", "invalid x-api-key"))
                if "-ratelimit-" in key:
                    return self._send(429, _error("rate_limit_error", "Number of requests has exceeded your rate limit"))
                self._send(200, {"data": [{"type": "model", "id": "claude-haiku-5-5", "display_name": "Claude Haiku 5.5"}],
                                 "has_more": False, "first_id": "claude-haiku-5-5", "last_id": "claude-haiku-5-5"})

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                key = self._record(body)
                if not self.path.startswith("/v1/messages"):
                    return self._send(404, _error("not_found_error", "Not found"))
                if "-bad-" in key or not key:
                    return self._send(401, _error("authentication_error", "invalid x-api-key"))
                if "-ratelimit-" in key:
                    return self._send(429, _error("rate_limit_error", "Number of requests has exceeded your rate limit"))
                if "-nocredit-" in key:
                    return self._send(400, _error("invalid_request_error", CREDIT))
                if "-overload-" in key:
                    return self._send(529, _error("overloaded_error", "Overloaded"))
                turn = policy_bot().complete(system="", messages=to_messages(body["messages"]), tools=[])
                content = ([{"type": "text", "text": turn.text}] if turn.text else []) + [
                    {"type": "tool_use", "id": f"toolu_{c.id}", "name": c.name, "input": c.arguments} for c in turn.tool_calls]
                usage = ({"input_tokens": 10, "output_tokens": 400_000} if "-pricey-" in key
                         else {"input_tokens": 900, "output_tokens": 60, "cache_read_input_tokens": 1500, "cache_creation_input_tokens": 0})
                self._send(200, {"id": "msg_fake", "type": "message", "role": "assistant", "model": body.get("model"), "content": content,
                                 "stop_reason": "tool_use" if turn.tool_calls else "end_turn", "stop_sequence": None, "usage": usage})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> Self:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8079
    fake = FakeAnthropic()
    fake.server.server_close()
    fake.server = ThreadingHTTPServer(("127.0.0.1", port), fake.server.RequestHandlerClass)
    print(f"fake Anthropic API on http://127.0.0.1:{port}", flush=True)
    fake.server.serve_forever()
