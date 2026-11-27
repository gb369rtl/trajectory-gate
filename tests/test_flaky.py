"""The flaky-case report and quarantine: the cases that make a gate noisy, listed with their rates.

Teams learn to ignore a gate that flaps (MIRA #4375). Listing the cases whose
verdict changed between recent checks, or whose own baseline is high, lets a
team fix or quarantine them on purpose instead of switching the gate off.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from test_gate import setup_cases

import trajectory_gate.sample.target as target
from trajectory_gate.cli import main
from trajectory_gate.flaky import HISTORY, read_history
from trajectory_gate.rules import RulesError, Rules, load_suite
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import make_agent
from trajectory_gate.server import Config, create_app


@pytest.fixture
def stand_in(monkeypatch):
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    monkeypatch.setattr(target, "_stand_in", False)

    def use(**switches):
        monkeypatch.setattr(target, "agent", lambda: make_agent(policy_bot(**switches)))

    return use


def check(cases, out, *extra) -> int:
    return main(["check", "--cases", str(cases), "--report-dir", str(out), *extra])


def test_a_case_whose_verdict_changed_between_checks_is_listed_with_its_rates(tmp_path, stand_in):
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit", "status-shipped"])
    out = tmp_path / "report"
    stand_in()
    assert check(cases, out) == 0
    stand_in(skip_policy=True)  # the next build skips check_policy: the refund case fails, the status case cannot
    assert check(cases, out) == 1
    assert len(read_history(out)) == 2 and (out / HISTORY).exists()
    flaky = json.loads((out / "check.json").read_text(encoding="utf-8"))["flaky"]
    assert flaky["checks"] == 2 and [f["case"] for f in flaky["cases"]] == ["refund-over-limit"]
    f = flaky["cases"][0]
    assert f["why"] == ["its verdict changed in the last 2 checks: passed, failed"]
    assert f["recent"] == {"checks": 2, "runs": 10, "deviations": 5, "statuses": ["pass", "fail"], "rate": 0.5}
    body = (out / "comment.md").read_text(encoding="utf-8")
    assert "Cases that make this gate noisy: 1 flaky, 2 with no baseline" in body
    assert "| refund-over-limit | its verdict changed in the last 2 checks: passed, failed | none | ■ □ | 5 of 10 |" in body
    assert "No baseline, so any deviation fails them: refund-over-limit, status-shipped" in body and "tg calibrate --cases" in body


def test_checks_of_another_agent_or_model_are_not_mixed_in(tmp_path, stand_in):
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit"])
    out = tmp_path / "report"
    assert main(["check", "--agent", "trajectory_gate.sample.drifted", "--cases", str(cases), "--report-dir", str(out)]) == 1
    stand_in()
    assert check(cases, out) == 0
    flaky = json.loads((out / "check.json").read_text(encoding="utf-8"))["flaky"]
    assert flaky["checks"] == 1 and flaky["cases"] == []


def test_a_high_baseline_is_listed_and_a_calibrated_case_is_not_called_uncalibrated(tmp_path, stand_in):
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit"], "rules: trajectory-rules/v1\nbaseline: {runs: 30, deviations: 6}\n")
    setup_cases(cases, ["status-shipped"], "rules: trajectory-rules/v1\nbaseline: {runs: 30, deviations: 0}\n")
    out = tmp_path / "report"
    stand_in()
    assert check(cases, out) == 0
    flaky = json.loads((out / "check.json").read_text(encoding="utf-8"))["flaky"]
    assert [f["case"] for f in flaky["cases"]] == ["refund-over-limit"] and flaky["no_baseline"] == []
    assert flaky["cases"][0]["why"] == ["its baseline is high: 6 of 30 runs of the approved build deviate"]
    assert flaky["cases"][0]["baseline"] == {"runs": 30, "deviations": 6}


def test_a_quarantined_case_runs_and_is_shown_but_does_not_decide_the_check(tmp_path, stand_in):
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit"], 'rules: trajectory-rules/v1\nverdict: {quarantine: "flaky since the prompt rewrite, #212"}\n')
    setup_cases(cases, ["status-shipped"])
    out = tmp_path / "report"
    stand_in(skip_policy=True)
    assert check(cases, out) == 0  # the refund case fails, but it is quarantined
    body = (out / "comment.md").read_text(encoding="utf-8")
    assert "Trajectory check passed: 1 of 1 cases follow their approved routes. 1 quarantined case(s) ran but are not counted." in body
    assert "| refund-over-limit | 0 of 5 | no baseline | □ failed (quarantined) |" in body
    assert "refund-over-limit (flaky since the prompt rewrite, #212; this run: failed)" in body
    record = json.loads((out / "check.json").read_text(encoding="utf-8"))
    assert record["passed"] is True and record["flaky"]["quarantined"][0]["case"] == "refund-over-limit"
    assert '<span class="tag">quarantined</span>' in (out / "report.html").read_text(encoding="utf-8")


def test_a_quarantine_is_a_reason_in_one_case_file():
    with pytest.raises(RulesError, match="verdict.quarantine is the reason"):
        Rules.from_dict({"verdict": {"quarantine": True}})


def test_a_suite_rules_file_cannot_quarantine(tmp_path):
    path = tmp_path / "rules.yaml"
    path.write_text('rules: trajectory-rules/v1\nverdict: {quarantine: "all of them"}\n', encoding="utf-8")
    with pytest.raises(RulesError, match="a quarantine belongs to one case"):
        load_suite(path)


def test_tg_flaky_prints_the_report(tmp_path, stand_in, capsys):
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit"])
    out = tmp_path / "report"
    stand_in()
    check(cases, out)
    stand_in(skip_policy=True)
    check(cases, out)
    capsys.readouterr()
    assert main(["flaky", "--report-dir", str(out)]) == 0
    text = capsys.readouterr().out
    assert "refund-over-limit" in text and "■ □" in text and "its verdict changed in the last 2 checks" in text
    assert "1 case(s) have no baseline" in text
    assert main(["flaky", "--report-dir", str(out), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["cases"][0]["case"] == "refund-over-limit"
    assert main(["flaky", "--report-dir", str(tmp_path / "nowhere")]) == 2


def test_the_flaky_page_in_tg_serve(tmp_path, stand_in):
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit"])
    out = tmp_path / "report"
    c = TestClient(create_app(Config(cases, out).prepare()))
    assert "No check has run yet" in c.get("/flaky").text and c.get("/api/flaky").status_code == 404
    stand_in()
    check(cases, out)
    stand_in(skip_policy=True)
    check(cases, out)
    page = c.get("/flaky").text
    assert "Flaky cases" in page and "aria-current=\"page\"" in page and "href=\"/cases/refund-over-limit\"" in page
    assert "its verdict changed in the last 2 checks: passed, failed" in page and "No baseline" in page
    assert c.get("/api/flaky").json()["cases"][0]["recent"]["statuses"] == ["pass", "fail"]
