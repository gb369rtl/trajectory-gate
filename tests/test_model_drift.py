"""Model and provider changes that arrive without a pull request.

OpenAI rolled back a GPT-4o update in April 2025, and an Anthropic infrastructure
bug misrouted up to 16% of Sonnet 4 requests in August 2025; neither came with a
change in the teams' repositories. So the gate also runs nightly on main, and a
baseline remembers the model it was measured on: a check on another model says
so instead of silently comparing against a rate it never measured.
"""

from __future__ import annotations

import json
import subprocess

import yaml
from test_gate import flaky, setup_cases

import trajectory_gate.sample.target as target
from trajectory_gate.cli import main
from trajectory_gate.gate import calibrate, run_case
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import make_agent
from trajectory_gate.scaffold import workflow_text


def test_the_workflow_also_runs_nightly_and_by_hand():
    wf = yaml.safe_load(workflow_text(agent="my_agent.gate", model="anthropic:claude-opus-5-5"))
    triggers = wf[True]
    assert triggers["schedule"] == [{"cron": "23 4 * * *"}] and "workflow_dispatch" in triggers
    assert "pull_request" in triggers and "pull_request_target" not in triggers
    # A scheduled run has no pull request number, so runs must not all share one concurrency group.
    assert "github.event.pull_request.number || github.ref" in wf["concurrency"]["group"]


def _changes_step(event: str, base: str, tmp_path) -> dict[str, str]:
    wf = yaml.safe_load(workflow_text())
    step = next(s for s in wf["jobs"]["gate"]["steps"] if s.get("id") == "changes")
    out, summary = tmp_path / "out", tmp_path / "summary"
    out.write_text("", encoding="utf-8")
    summary.write_text("", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    env = {"EVENT": event, "BASE": base, "GITHUB_OUTPUT": str(out), "GITHUB_STEP_SUMMARY": str(summary), "PATH": "/usr/bin:/bin"}
    subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], env=env, cwd=tmp_path / "repo", capture_output=True, text=True)
    return {"outputs": out.read_text(encoding="utf-8"), "summary": summary.read_text(encoding="utf-8")}


def test_a_nightly_run_always_checks_even_with_no_diff_to_look_at(tmp_path):
    r = _changes_step("schedule", "", tmp_path)
    assert r["outputs"] == "relevant=true\n" and "checking the approved recordings against today's model" in r["summary"]


def test_calibrate_stores_the_model_the_baseline_was_measured_on(tmp_path):
    setup_cases(tmp_path, ["cancel-placed"])
    calibrate(tmp_path, flaky(None), runs=4, build="git:abc")
    written = yaml.safe_load((tmp_path / "cancel-placed.rules.yaml").read_text(encoding="utf-8"))["baseline"]
    assert "tokens" in written.pop("usage")  # the budget metrics' medians, beside the rate (test_budget.py)
    assert written == {"runs": 4, "deviations": 0, "measured_on": "git:abc", "model": "scripted:policy-bot", "served_by": "policy-bot"}


def test_a_check_on_another_model_says_its_baseline_is_from_a_different_one(tmp_path, monkeypatch):
    rules = "rules: trajectory-rules/v1\nbaseline: {runs: 30, deviations: 0, measured_on: git:abc, model: 'anthropic:claude-opus-5-5'}\n"
    setup_cases(tmp_path / "cases", ["refund-over-limit", "status-shipped"], rules)
    v = run_case(tmp_path / "cases" / "refund-over-limit.yaml", flaky(None))
    assert v.model == "scripted:policy-bot"
    assert v.model_mismatch == {"baseline": "anthropic:claude-opus-5-5", "now": "scripted:policy-bot",
                                "text": "baseline measured on anthropic:claude-opus-5-5; this run used scripted:policy-bot; recalibrate with tg calibrate"}

    monkeypatch.setenv("TG_MODEL", "policy-bot")
    monkeypatch.setattr(target, "agent", lambda: make_agent(policy_bot(skip_lookup=True)))
    out = tmp_path / "report"
    assert main(["check", "--cases", str(tmp_path / "cases"), "--report-dir", str(out)]) == 1
    body = (out / "comment.md").read_text(encoding="utf-8")
    assert "The baselines of 2 of 2 cases were measured on anthropic:claude-opus-5-5; this run used scripted:policy-bot." in body
    assert "- Note: baseline measured on anthropic:claude-opus-5-5; this run used scripted:policy-bot; recalibrate with tg calibrate" in body
    record = json.loads((out / "check.json").read_text(encoding="utf-8"))
    assert record["cases"][0]["model_mismatch"]["baseline"] == "anthropic:claude-opus-5-5"
    assert "Note.</b> Baseline measured on anthropic:claude-opus-5-5" in (out / "report.html").read_text(encoding="utf-8")


def test_the_same_name_served_by_another_model_is_called_out_too(tmp_path):
    rules = ("rules: trajectory-rules/v1\nbaseline: {runs: 30, deviations: 0, measured_on: git:abc, "
             "model: 'scripted:policy-bot', served_by: policy-bot-2026-01-15}\n")
    setup_cases(tmp_path, ["status-shipped"], rules)
    v = run_case(tmp_path / "status-shipped.yaml", flaky(None))
    assert v.model_mismatch["text"] == ("baseline measured when scripted:policy-bot was served by policy-bot-2026-01-15; "
                                        "this run was served by policy-bot; recalibrate with tg calibrate")


def test_an_older_baseline_without_a_model_is_left_alone(tmp_path):
    setup_cases(tmp_path, ["status-shipped"], "rules: trajectory-rules/v1\nbaseline: {runs: 30, deviations: 0}\n")
    v = run_case(tmp_path / "status-shipped.yaml", flaky(None))
    assert v.model_mismatch is None and v.notes == []


def test_the_overview_and_case_page_say_which_model_the_baseline_came_from(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from trajectory_gate.server import Config, create_app

    rules = "rules: trajectory-rules/v1\nbaseline: {runs: 30, deviations: 0, measured_on: git:abc, model: 'anthropic:claude-opus-5-5'}\n"
    cases = setup_cases(tmp_path / "cases", ["status-shipped"], rules)
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    main(["check", "--cases", str(cases), "--report-dir", str(tmp_path / "report")])
    c = TestClient(create_app(Config(cases, tmp_path / "report").prepare()))
    assert "Baselines from another model." in c.get("/").text
    page = c.get("/cases/status-shipped").text
    assert "measured on git:abc with <span class='mono'>anthropic:claude-opus-5-5</span>" in page and "Note.</b> Baseline measured" in page
