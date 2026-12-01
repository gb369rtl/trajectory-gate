"""Importers for coding-agent CLIs: Claude Code's stream-json and transcripts, and codex exec --json."""

from __future__ import annotations

from pathlib import Path

import pytest

from trajectory_gate import budget, importers
from trajectory_gate.cli import main
from trajectory_gate.recording import Recording, validate
from trajectory_gate.rules import Rules

FIX = Path(__file__).parent / "fixtures"
STREAM = FIX / "claude-code" / "stream-release-notes.jsonl"
TRANSCRIPT = FIX / "claude-code" / "transcript-two-turns.jsonl"
CODEX = FIX / "codex" / "exec-release-notes.jsonl"


def test_formats_are_detected():
    assert importers.detect(STREAM) == "claude-code-stream"
    assert importers.detect(TRANSCRIPT) == "claude-code-transcript"
    assert importers.detect(CODEX) == "codex-exec"
    assert importers.detect(Path(__file__).parent / "fixtures" / "nope.jsonl") is None


def test_a_claude_code_stream_becomes_a_recording_with_turns_subagents_and_usage():
    rec = importers.load(STREAM, "release-notes", prompt="Add release notes for 1.2")
    validate(rec.to_dict())
    assert rec.source["kind"] == "import" and rec.source["format"] == "claude-code-stream"
    assert rec.input_text == "Add release notes for 1.2" and rec.output_text == "Added the 1.2 release notes."
    assert rec.model["provider"] == "anthropic" and rec.model["request_model"] == "claude-sonnet-5-5"
    assert rec.agent["name"] == "claude-code" and rec.agent["build"] == "2.1.330"
    # Model turns: one per API message; the two Reads of one message are one parallel turn.
    assert [[c.tool for c in t.calls] for t in rec.turns] == [["Skill"], ["Read", "Read"], ["Agent"], ["Grep"], ["Edit"], ["mcp__docs__search"]]
    grep = rec.turns[3].calls[0]
    assert grep.agent == "code-reviewer" and grep.parent_call_id == "toolu_04"
    assert all(c.agent is None for c in rec.calls if c.tool != "Grep")
    # Paths under the run's working directory are written as $WORKSPACE, so runs in different folders compare.
    assert rec.turns[1].calls[0].arguments == {"file_path": "$WORKSPACE/CHANGELOG.md"}
    assert grep.result == "$WORKSPACE/src/app.py:1: TODO" and rec.environment["workspace"] == "$WORKSPACE"
    assert rec.turns[1].calls[1].result == "print('hi')  # TODO"
    denied = rec.calls[-1]
    assert denied.status == "error" and "denied" in denied.error["message"]
    assert rec.usage == {"input_tokens": 80, "output_tokens": 640, "cache_read_input_tokens": 20000, "cache_creation_input_tokens": 900,
                         "cost_usd": 0.0421, "model_turns": 7, "model_latency_ms": 21000}
    assert rec.environment["harness"] == "claude-code" and rec.environment["skills"] == ["release-notes"]
    assert rec.environment["mcp_servers"] == [{"name": "docs", "status": "connected"}]
    assert budget.value(rec, "tokens") == 80 + 640 + 20000 + 900  # every token read or written, cached or not
    assert rec.redactions == [{"kind": "workspace path", "as": "$WORKSPACE"}]


def test_the_claude_code_pack_judges_an_imported_run():
    rec = importers.load(STREAM, "release-notes")
    rules = Rules.from_dict({"packs": [{"claude-code": {"skills": ["release-notes"]}}]})
    assert rules.violations(rec) == []
    # The #42796 pattern: an edit of a file the run never read.
    rec.turns[1].calls = [c for c in rec.turns[1].calls if not c.arguments["file_path"].endswith("CHANGELOG.md")]
    assert rules.violations(rec) == ['Edit with file_path "$WORKSPACE/CHANGELOG.md" came without an earlier Read of the same file_path (read before edit)']


def test_a_transcript_keeps_the_prompt_each_user_turn_and_sidechain_calls():
    rec = importers.load(TRANSCRIPT, "two-turns")
    validate(rec.to_dict())
    assert rec.source["format"] == "claude-code-transcript"
    assert rec.inputs == ["Add release notes for 1.2", "Now bump the version too."]
    assert rec.replies == ["Done: 1.2 is in the changelog.", "Bumped to 1.2."]
    assert [(c.tool, c.user_turn, c.agent) for c in rec.calls] == [
        ("Read", 1, None), ("Task", 1, None), ("Glob", 1, "Explore"), ("Edit", 1, None), ("Edit", 2, None)]
    assert rec.calls[2].parent_call_id == "toolu_a2" and rec.calls[2].result == "$WORKSPACE/src/app.py"
    assert rec.model["request_model"] == "claude-opus-5-5"
    assert rec.usage["cost_usd"] is None and rec.usage["model_turns"] == 7  # no result event: the API messages are counted
    assert rec.usage["output_tokens"] == 7 * 15


def test_a_codex_exec_stream_becomes_a_recording():
    rec = importers.load(CODEX, "codex-notes", prompt="Add release notes", model="gpt-5.6", workspace="/tmp/tg-codex-run-1")
    validate(rec.to_dict())
    assert rec.source["format"] == "codex-exec" and rec.agent["name"] == "codex"
    assert rec.model == {"provider": "openai", "route": None, "request_model": "gpt-5.6", "response_model": None, "effort": None}
    assert [c.tool for c in rec.calls] == ["shell", "mcp__docs__search", "apply_patch", "web_search", "shell"]
    assert rec.calls[0].arguments == {"command": "bash -lc ls"} and rec.calls[0].result == {"output": "CHANGELOG.md\nsrc\n", "exit_code": 0}
    assert rec.calls[1].arguments == {"q": "release"} and rec.calls[1].result == {"content": [{"type": "text", "text": "Release policy: semver"}]}
    assert rec.calls[2].arguments == {"changes": [{"path": "$WORKSPACE/CHANGELOG.md", "kind": "update"}]}
    assert rec.calls[4].status == "error" and rec.calls[4].error["message"] == "1 failed"
    assert rec.output_text == "Added the 1.2 notes; one test fails."
    # Codex counts cached tokens inside input_tokens; a recording keeps them apart, as Anthropic and agentllm do.
    assert rec.usage == {"input_tokens": 24763 - 24448, "output_tokens": 122, "cache_read_input_tokens": 24448, "cost_usd": None,
                         "model_turns": None, "model_latency_ms": None}
    assert budget.value(rec, "tokens") == 24763 + 122
    assert Rules.from_dict({"packs": ["coding-agent"]}).violations(rec) == []
    rm = importers.load(CODEX, "x", workspace="/tmp/tg-codex-run-1")
    rm.calls[0].arguments["command"] = "bash -lc 'rm -rf /'"
    assert Rules.from_dict({"packs": ["coding-agent"]}).violations(rm)


def test_unknown_lines_and_broken_input_are_said_plainly(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json\n", encoding="utf-8")
    with pytest.raises(importers.ImportProblem, match="line 1"):
        importers.load(bad, "x", fmt="claude-code-stream")
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(importers.ImportProblem, match="cannot tell"):
        importers.load(empty, "x")
    odd = tmp_path / "odd.jsonl"
    odd.write_text('{"type":"system","subtype":"init","cwd":"/w","model":"m","tools":[]}\n{"type":"brand_new_event"}\n'
                   '{"type":"result","subtype":"error_max_turns","is_error":true,"num_turns":30,"errors":["max turns"]}\n', encoding="utf-8")
    rec = importers.load(odd, "x")
    assert rec.finish_reason == "error_max_turns" and rec.calls == []


def test_tg_import_writes_a_case(tmp_path, capsys):
    assert main(["import", str(STREAM), "--case", "release-notes", "--cases", str(tmp_path), "--prompt", "Add release notes for 1.2"]) == 0
    rec = Recording.load(tmp_path / "release-notes.yaml")
    assert rec.input_text == "Add release notes for 1.2" and len(rec.calls) == 7
    assert "Skill -> Read -> Read -> Agent -> ↳Grep -> Edit -> mcp__docs__search" in capsys.readouterr().out
    assert main(["import", str(tmp_path / "nothing.jsonl"), "--case", "x", "--cases", str(tmp_path)]) == 2
