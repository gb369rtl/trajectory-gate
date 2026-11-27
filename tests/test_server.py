"""tg serve: the pages, the JSON routes, and running the check from the browser."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient
from test_gate import setup_cases

import trajectory_gate.sample.target as sample
from trajectory_gate.cli import main
from trajectory_gate.server import Config, create_app

KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "TG_MODEL", "LLM_MODEL")


@pytest.fixture(autouse=True)
def no_keys(monkeypatch):
    for var in KEYS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(sample, "_stand_in", False)  # use_stand_in() flips a module switch; start each test clean


def client(cases, report, **kw) -> TestClient:
    return TestClient(create_app(Config(cases, report, **kw).prepare()))


def wait(c: TestClient, timeout: float = 30) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        snap = c.app.state.run.snapshot()
        if snap["state"] not in ("running", "stopping"):
            return snap
        time.sleep(0.02)
    raise AssertionError("the check did not finish")


def events(c: TestClient) -> list[tuple[str, dict]]:
    text = c.get("/api/check/events").text
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(":"))
        if lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_with_no_key_the_sample_runs_on_the_stand_in_and_every_page_says_so(tmp_path):
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit", "status-shipped"])
    c = client(cases, tmp_path / "report")
    health = c.get("/healthz").json()
    assert health["status"] == "ok" and health["cases"] == 2 and health["report"] is False and health["check"] == "idle"
    assert health["model"] == {"provider": "scripted", "model": "policy-bot", "stand_in": True} and health["ready"] is True
    for path in ("/", "/recordings", "/cases/refund-over-limit"):
        page = c.get(path).text
        assert "Stand-in model." in page and "no key for anthropic is set (ANTHROPIC_API_KEY" in page, path
    home = c.get("/").text
    assert "No check has run yet" in home and "not checked" in home and 'data-action="run">Run check' in home


def test_a_key_is_never_shown(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-1234")
    cases = setup_cases(tmp_path / "cases", ["status-shipped"])
    c = client(cases, tmp_path / "report")
    assert c.get("/healthz").json()["model"] == {"provider": "anthropic", "model": "claude-opus-5-5", "stand_in": False}
    for path in ("/", "/recordings", "/cases/status-shipped", "/healthz", "/api/state"):
        body = c.get(path).text
        assert "sk-ant-test-secret" not in body, path
    assert "Stand-in model." not in c.get("/").text and "anthropic:claude-opus-5-5" in c.get("/").text


def test_run_a_failing_check_from_the_page_and_land_on_the_divergence(tmp_path):
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit", "status-shipped"])
    report = tmp_path / "report"
    c = client(cases, report, agent="trajectory_gate.sample.drifted")
    started = c.post("/api/check")
    assert started.status_code == 202 and started.json()["state"] == "running"
    assert wait(c)["state"] == "failed"
    kinds = [e for e, _ in events(c)]
    assert kinds[0] == "start" and kinds.count("case") == 2 and kinds[-1] == "done"
    assert dict(events(c))["done"] == {"passed": False, "failed": 1, "cases": 2}
    assert (report / "check.json").exists() and (report / "report.html").exists()  # the same folder tg check writes

    home = c.get("/").text
    assert "Check failed: 1 of 2 cases drifted" in home
    assert "href='/cases/refund-over-limit#diverge'" in home  # a failing case links straight to its divergence
    page = c.get("/cases/refund-over-limit").text
    assert "id='diverge'" in page and "Runs 1–5 left the approved route at step 2: check_policy was skipped." in page
    assert 'id="diverge-refund-over-limit"' in page and "− check_policy" in page and "+ (not called)" in page
    assert "Show step 2 in the diagram" in page and "■" in page  # rule glyphs on the recorded arguments
    assert c.get("/cases/status-shipped").status_code == 200
    assert c.get("/report.html").status_code == 200
    assert c.get("/api/report").json()["counts"] == {"cases": 2, "failed": 1, "inconclusive": 0, "replays": 10}
    assert c.get("/api/cases/refund-over-limit").json()["result"]["status"] == "fail"


def test_a_check_can_be_stopped_and_the_last_report_stays(tmp_path, monkeypatch):
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit", "cancel-placed", "status-shipped", "refund-small-delivered"])
    (tmp_path / "slow_gate.py").write_text(
        "import time\nfrom trajectory_gate.sample.target import live_tools, cases, use_stand_in\n"
        "from trajectory_gate.sample import target\n"
        "def agent():\n    time.sleep(0.2)\n    return target.agent()\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    report = tmp_path / "report"
    c = client(cases, report, agent="slow_gate", workers=1)
    assert c.post("/api/check").status_code == 202
    assert c.post("/api/check").status_code == 409  # one check at a time
    assert c.post("/api/check/stop").status_code == 202
    snap = wait(c)
    assert snap["state"] == "stopped" and snap["decided"] < 4
    assert events(c)[-1][0] == "stopped" and "The last complete report is unchanged" in snap["message"]
    assert not (report / "check.json").exists()
    assert c.post("/api/check/stop").status_code == 409  # nothing to stop now
    assert "Stopped after" in c.get("/").text


def test_empty_and_broken_states_say_what_to_do(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    c = client(empty, tmp_path / "report")
    home = c.get("/").text
    assert "No recordings yet" in home and "tg init" in home and 'data-action="run" disabled' in home
    refused = c.post("/api/check")
    assert refused.status_code == 400 and refused.json() == {"error": f"There are no recordings in {empty} to replay."}
    assert c.get("/cases/nope").status_code == 404 and "No case called nope" in c.get("/cases/nope").text
    assert c.get("/api/cases/nope").json()["error"].startswith("There is no recording called nope")
    assert c.get("/api/report").status_code == 404 and c.get("/report.html").status_code == 404

    cases = setup_cases(tmp_path / "cases", ["status-shipped"])
    (cases / "broken.yaml").write_text("format: nope\n", encoding="utf-8")
    report = tmp_path / "bad-report"
    report.mkdir()
    (report / "check.json").write_text('{"format": "something-else"}', encoding="utf-8")
    c = client(cases, report)
    assert "cannot be read" in c.get("/recordings").text
    assert "The last report could not be read" in c.get("/").text
    assert c.get("/api/cases/broken").status_code == 422


def test_an_agent_that_cannot_load_is_explained_and_not_run(tmp_path):
    cases = setup_cases(tmp_path / "cases", ["status-shipped"])
    c = client(cases, tmp_path / "report", agent="no_such_agent_module")
    assert "The check cannot run." in c.get("/").text and "cannot import the agent module" in c.get("/").text
    assert c.post("/api/check").status_code == 400 and c.get("/healthz").json()["ready"] is False


def test_a_suite_rules_file_shows_on_the_case_page(tmp_path):
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit"])
    rules = tmp_path / "rules.yaml"
    rules.write_text("rules: trajectory-rules/v1\nmust_not_call: [issue_refund]\narguments:\n  request_approval.note: ignore\n", encoding="utf-8")
    page = client(cases, tmp_path / "report", rules_file=rules).get("/cases/refund-over-limit").text
    assert "Must not call" in page and "issue_refund" in page and str(rules) in page
    assert 'title="ignored"' in page  # the note field is marked as ignored


def test_serve_takes_host_and_port(monkeypatch):
    seen = {}
    monkeypatch.setattr("trajectory_gate.server.serve", lambda cfg, host, port: seen.update(host=host, port=port, cases=cfg.cases_dir))
    assert main(["serve", "--cases", "examples/cases-offline", "--host", "0.0.0.0", "--port", "8079"]) == 0
    assert seen["host"] == "0.0.0.0" and seen["port"] == 8079
    seen.clear()
    assert main(["serve"]) == 0 and seen["host"] == "127.0.0.1" and seen["port"] == 8070


def test_an_inconclusive_check_is_its_own_state_on_the_page(tmp_path):
    from test_inconclusive import CLEAN_BASELINE, pattern

    from trajectory_gate.gate import run_suite
    from trajectory_gate.report import write_report

    cases = setup_cases(tmp_path / "cases", ["refund-over-limit"], CLEAN_BASELINE)
    report = tmp_path / "report"
    write_report(run_suite(cases, pattern({3, 10, 17, 24})), report, rerecord="tg record --case <case>")
    c = client(cases, report)
    home = c.get("/").text
    assert "Check inconclusive: 1 of 1 cases could not be told apart from their baselines" in home
    assert "Cases the runs could not decide" in home and "They do not fail the check." in home
    assert '<td class="result inconclusive">◧ inconclusive</td>' in home
    assert "<span class='state inconclusive'>inconclusive</span>" in c.get("/cases/refund-over-limit").text
