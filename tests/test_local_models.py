"""A local model under the gate: a plain message when no server is there, and a cost line that says the run was free.

The model is a fake OpenAI-compatible server on 127.0.0.1 (test_local.FakeServer, with a handler that answers
the way a model does for "Cancel order 4473."). Nothing here spends anything or needs a key.
"""

from __future__ import annotations

import json
import socket
import threading

import pytest
from test_gate import setup_cases
from test_local import MODELS, FakeServer, Handler

import trajectory_gate.sample.target as sample
from trajectory_gate import public
from trajectory_gate.cli import main
from trajectory_gate.gate import CaseVerdict
from trajectory_gate.recording import Recording
from trajectory_gate.report import cost_line
from trajectory_gate.server import Config
from trajectory_gate.targets import build, load, missing_key, model_info

CANCEL = [("lookup_order", {"order_id": 4473}), ("check_policy", {"order_id": 4473, "action": "cancel"}), ("cancel_order", {"order_id": 4473})]


class Desk(Handler):
    """A model that works through CANCEL one tool call a turn, then answers. Stateless, so parallel replays do not interleave."""

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        if not self.path.endswith("/v1/chat/completions"):
            return self.send(404, b"404 page not found", "text/plain")
        done = sum(1 for m in body["messages"] if m["role"] == "tool")
        usage = {"prompt_tokens": 200 + 100 * done, "completion_tokens": 20, "total_tokens": 220 + 100 * done}
        if done < len(CANCEL):
            name, args = CANCEL[done]
            message = {"role": "assistant", "content": None, "tool_calls": [
                {"id": f"call_{done}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}
            finish = "tool_calls"
        else:
            message, finish = {"role": "assistant", "content": "Order 4473 is cancelled."}, "stop"
        reply = {"id": "chatcmpl-1", "object": "chat.completion", "created": 0, "model": body["model"],
                 "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage}
        self.send(200, json.dumps(reply).encode())


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "TG_MODEL", "LLM_MODEL", "LOCAL_LLM_BASE_URL",
                "LOCAL_LLM_API_KEY", "COMPAT_LLM_BASE_URL", "COMPAT_LLM_API_KEY", "GITHUB_RUN_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(sample, "_stand_in", False)


@pytest.fixture
def desk():
    srv = FakeServer()
    srv.RequestHandlerClass = Desk
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def local(desk, monkeypatch):
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", desk.url)
    monkeypatch.setenv("TG_MODEL", f"local:{MODELS[0]}")
    return desk


def nothing_listening() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}/v1"


def test_a_check_with_no_local_server_says_so_before_replaying_anything(tmp_path, monkeypatch, capsys):
    url = nothing_listening()
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", url)
    monkeypatch.setenv("TG_MODEL", "local:qwen3:8b")
    assert main(["record", "--cases", str(tmp_path / "cases"), "--case", "cancel-placed"]) == 2
    err = capsys.readouterr().err
    assert f"No local model server at {url}" in err and "ollama serve" in err and "LOCAL_LLM_BASE_URL" in err
    assert not list((tmp_path / "cases").glob("*.yaml"))

    cases = tmp_path / "cases"
    setup_cases(cases, ["cancel-placed"])  # a recording to check against
    assert main(["check", "--cases", str(cases), "--report-dir", str(tmp_path / "r")]) == 2
    assert f"No local model server at {url}" in capsys.readouterr().err
    assert not (tmp_path / "r").exists()  # nothing was replayed, so no report


def test_a_model_the_server_does_not_have_is_named(tmp_path, local, monkeypatch, capsys):
    monkeypatch.setenv("TG_MODEL", "local:qwen3:14b")
    assert main(["record", "--cases", str(tmp_path / "cases")]) == 2
    err = capsys.readouterr().err
    assert "has no model 'qwen3:14b'" in err and "ollama pull qwen3:14b" in err
    assert not any(path == "/v1/chat/completions" for path, _, _ in local.requests)  # asked for the list, never for an answer


def test_compat_without_an_address_says_which_variable_to_set(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TG_MODEL", "compat:some-model")
    assert main(["record", "--cases", str(tmp_path / "cases")]) == 2
    err = capsys.readouterr().err
    assert "COMPAT_LLM_BASE_URL" in err and "No key for compat" not in err


def test_local_models_are_labelled_as_free_and_other_providers_are_not(local, monkeypatch):
    agent = build(load("trajectory_gate.sample.target"))
    info = model_info(agent)
    assert info["provider"] == "local" and info["model"] == "qwen3:8b" and info["billing"] == "local" and not info["stand_in"]
    assert info["label"] == "local:qwen3:8b (local model, no API cost)"
    assert missing_key(agent) is None  # the server is up and lists the model

    monkeypatch.setenv("TG_MODEL", "policy-bot")
    stand_in = model_info(build(load("trajectory_gate.sample.target")))
    assert stand_in["label"] == "policy-bot, a rule-based stand-in for a model" and "billing" not in stand_in

    monkeypatch.setenv("TG_MODEL", "anthropic:claude-haiku-5-5")
    assert "billing" not in model_info(build(load("trajectory_gate.sample.target")))


def test_a_local_check_runs_end_to_end_and_the_comment_says_it_cost_nothing(tmp_path, local, capsys):
    cases = tmp_path / "cases"
    assert main(["record", "--cases", str(cases), "--case", "cancel-placed"]) == 0
    rec = Recording.load(cases / "cancel-placed.yaml")
    assert rec.model["provider"] == "local" and rec.tool_sequence == ["lookup_order", "check_policy", "cancel_order"]
    assert rec.usage["cost_usd"] == 0.0 and rec.usage["billing"] == "local"  # carried through, not turned into "mixed"
    assert rec.usage["input_tokens"] == 200 + 300 + 400 + 500 and rec.usage["model_turns"] == 4
    asked = [h for p, h, _ in local.requests if p == "/v1/chat/completions"]
    assert asked and all(h["authorization"] == "Bearer not-needed" for h in asked)

    assert main(["check", "--cases", str(cases), "--report-dir", str(tmp_path / "r")]) == 0
    comment = (tmp_path / "r" / "comment.md").read_text(encoding="utf-8")
    assert "local model, no API cost" in comment and "$0.00" not in comment and "cost not known" not in comment
    record = json.loads((tmp_path / "r" / "check.json").read_text(encoding="utf-8"))
    assert record["model"]["billing"] == "local" and record["model"]["label"].endswith("(local model, no API cost)")
    assert record["cases"][0]["billing"] == "local"


def test_an_endpoint_that_cannot_list_models_is_still_used_through_compat(tmp_path, desk, monkeypatch):
    """A gateway need not offer GET /models; only 'nothing answers' and 'the key is refused' stop a compat check."""
    monkeypatch.setenv("COMPAT_LLM_BASE_URL", desk.url.removesuffix("/v1") + "/gw/v1")  # /gw/v1/models is a 404 here
    monkeypatch.setenv("TG_MODEL", "compat:gateway-model")
    # the desk answers any path ending /v1/chat/completions, whatever the model's name
    cases = tmp_path / "cases"
    assert main(["record", "--cases", str(cases), "--case", "cancel-placed"]) == 0
    rec = Recording.load(cases / "cancel-placed.yaml")
    assert rec.model["provider"] == "compat" and "billing" not in rec.usage and rec.usage["cost_usd"] is None  # no price for a gateway model, never guessed
    assert main(["check", "--cases", str(cases), "--report-dir", str(tmp_path / "r")]) == 0
    assert "cost not known" in (tmp_path / "r" / "comment.md").read_text(encoding="utf-8")


def verdict(cost: float | None, billing: str = "api") -> CaseVerdict:
    return CaseVerdict("c", "pass", 5, 0, [], None, None, cost_usd=cost, billing=billing)


def test_the_cost_line_says_local_when_every_replay_was_local_and_separates_a_mix():
    assert cost_line([verdict(0.0, "local"), verdict(0.0, "local")]) == "local model, no API cost"
    assert cost_line([verdict(0.5), verdict(0.25)]) == "$0.75"
    assert cost_line([verdict(0.5), verdict(None)]) == "cost not known"
    assert cost_line([verdict(0.5), verdict(0.0, "local")]) == "$0.50 for the API calls; local-model calls are free"
    assert cost_line([verdict(0.5, "mixed")]) == "$0.50 for the API calls; local-model calls are free"
    assert cost_line([]) == "cost not known"


def test_tg_serve_with_no_local_server_falls_back_to_the_stand_in_and_says_why(tmp_path, monkeypatch):
    url = nothing_listening()
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", url)
    monkeypatch.setenv("TG_MODEL", "local:qwen3:8b")
    cfg = Config(setup_cases(tmp_path / "cases", ["cancel-placed"]), tmp_path / "report").prepare()
    assert cfg.model["stand_in"] is True and cfg.agent_error is None
    assert cfg.stand_in_reason == f"no local model server at {url}"


def test_public_mode_never_inherits_the_servers_own_model_endpoints(monkeypatch):
    for name in ("LOCAL_LLM_BASE_URL", "LOCAL_LLM_API_KEY", "COMPAT_LLM_BASE_URL", "COMPAT_LLM_API_KEY"):
        monkeypatch.setenv(name, "http://10.0.0.5:11434/v1")
    removed = public.scrub_environment()
    assert {"LOCAL_LLM_BASE_URL", "LOCAL_LLM_API_KEY", "COMPAT_LLM_BASE_URL", "COMPAT_LLM_API_KEY"} <= set(removed)
