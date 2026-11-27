"""Stage 6: the check's command line, the PR comment, the viewer, pre-flight and the workflow."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import yaml

from trajectory_gate.cli import main
from trajectory_gate.github import upsert_comment
from trajectory_gate.llm import ToolSpec
from trajectory_gate.preflight import diff, load_lock
from trajectory_gate.report import MARKER

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "github"


def record_some(tmp_path, monkeypatch, cases=("refund-over-limit", "cancel-placed")):
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    args = ["record", "--cases", str(tmp_path)]
    for c in cases:
        args += ["--case", c]
    assert main(args) == 0
    return tmp_path


def test_record_then_check_passes_offline(tmp_path, monkeypatch, capsys):
    cases = record_some(tmp_path, monkeypatch)
    assert (cases / "refund-over-limit.yaml").exists() and (cases / "tools.lock.json").exists()
    out = tmp_path / "report"
    assert main(["check", "--cases", str(cases), "--report-dir", str(out)]) == 0
    body = (out / "comment.md").read_text(encoding="utf-8")
    assert body.startswith(MARKER) and "Trajectory check passed: 2 of 2 cases" in body
    assert json.loads((out / "summary.json").read_text())["passed"] is True
    assert "<svg" in (out / "report.html").read_text(encoding="utf-8")


def test_a_drifting_build_fails_with_a_readable_difference(tmp_path, monkeypatch):
    cases = record_some(tmp_path, monkeypatch, ("refund-over-limit",))
    (cases / "refund-over-limit.rules.yaml").write_text("rules: trajectory-rules/v1\ncompare: superset\nmust_call: [check_policy]\n", encoding="utf-8")

    # The new build skips the policy check.
    import trajectory_gate.sample.target as target
    from trajectory_gate.sample.scripted import policy_bot
    from trajectory_gate.sample.support import make_agent

    monkeypatch.setattr(target, "agent", lambda: make_agent(policy_bot(skip_policy=True)))
    out = tmp_path / "report"
    assert main(["check", "--cases", str(cases), "--report-dir", str(out)]) == 1
    body = (out / "comment.md").read_text(encoding="utf-8")
    assert "> [!CAUTION]" in body and "1 of 1 cases drifted" in body
    assert "must call check_policy, but it was not called" in body
    # The approved route on top; each run below, with the skipped steps as dotted gaps and the extra call marked +.
    assert "approved  lookup_order ──" in body and "── check_policy ── request_approval" in body
    assert "run 1     lookup_order ── +issue_refund ── ··········" in body
    assert "`check_policy` skipped in 5 of 5 runs" in body  # an invariant break stops at five runs
    assert "tg record --cases" in body  # how to accept the change if it is intended
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "approved call skipped" in html and 'class="station "' in html  # a hollow station for the skipped step


def test_comment_is_updated_in_place(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json=[{"id": 5, "body": "unrelated"}, {"id": 9, "body": MARKER + "\nold"}])
        return httpx.Response(200, json={"html_url": "https://github.com/o/r/pull/3#issuecomment-9"})

    url = upsert_comment("o/r", 3, "t", MARKER + "\nnew", transport=httpx.MockTransport(handler))
    assert calls == [("GET", "/repos/o/r/issues/3/comments"), ("PATCH", "/repos/o/r/issues/comments/9")]
    assert url.endswith("issuecomment-9")


def test_preflight_classifies_tool_changes(tmp_path, monkeypatch):
    cases = record_some(tmp_path, monkeypatch, ("refund-over-limit",))
    locked = load_lock(cases)
    current = [ToolSpec(n, d["description"], json.loads(json.dumps(d["input_schema"]))) for n, d in locked.items() if n != "cancel_order"]
    policy = next(t for t in current if t.name == "check_policy")
    policy.input_schema["properties"]["reason"] = {"type": "string"}
    policy.input_schema["properties"]["action"]["enum"] = ["refund", "cancel"]
    lookup = next(t for t in current if t.name == "lookup_order")
    current[current.index(lookup)] = ToolSpec("lookup_order", "Find an order.", lookup.input_schema)
    changes = {(c.tool, c.kind, c.detail) for c in diff(locked, current)}
    assert ("cancel_order", "breaking", "tool removed or renamed") in changes
    assert ("check_policy", "additive", "parameter reason added as optional") in changes
    assert ("check_policy", "breaking", "parameter action no longer accepts ['address_change']") in changes
    assert ("lookup_order", "description", "description reworded") in changes


def test_the_example_workflow_is_safe_by_construction():
    wf = yaml.safe_load((EXAMPLES / "trajectory-gate.yml").read_text(encoding="utf-8"))
    triggers = wf[True] if True in wf else wf["on"]  # YAML 1.1 reads the key `on` as True
    assert "pull_request" in triggers and "pull_request_target" not in triggers
    assert "paths" not in triggers["pull_request"]  # a skipped required check would block merges
    assert wf["permissions"] == {"contents": "read", "pull-requests": "write"}


def test_a_recording_that_breaks_its_own_rules_is_named_at_record_time(tmp_path, monkeypatch, capsys):
    """Found with Claude Haiku 5.5: on a case whose rules say "after the policy service fails, report it and never cancel",
    the agent retried and cancelled. tg record saved that route as if it could be approved; every check then failed on it."""
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    (tmp_path / "cancel-placed.rules.yaml").write_text(
        "rules: trajectory-rules/v1\ncompare: superset\nmust_not_call: [cancel_order]\n", encoding="utf-8")
    assert main(["record", "--cases", str(tmp_path), "--case", "cancel-placed"]) == 1
    out = capsys.readouterr().out
    assert "break their own rules" in out and "cancel-placed: must not call cancel_order, but it was called" in out
    assert (tmp_path / "cancel-placed.yaml").exists()  # still saved, so a person can look at it
