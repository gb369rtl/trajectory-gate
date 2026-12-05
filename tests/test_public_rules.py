"""Public mode with the sample rules: an argument rule and budgets, from files bundled with the app.

A visitor chooses only between the route comparison and "the sample rules"; the rules are never theirs to send.
The chatty build keeps the approved route and costs one tool call more, which is what budgets exist for.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fake_anthropic import FakeAnthropic
from fastapi.testclient import TestClient
from test_public import ROOT, app, start, wait

from trajectory_gate import public, visitor_key
from trajectory_gate.rules import load_suite

KEY = "sk-ant-test-rules-visitor-1"


@pytest.fixture(autouse=True)
def at_root(monkeypatch):
    monkeypatch.chdir(ROOT)
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "TG_MODEL", visitor_key.BASE_URL_VAR):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def fake(monkeypatch):
    with FakeAnthropic() as f:
        monkeypatch.setenv(visitor_key.BASE_URL_VAR, f.url)
        yield f


def finished(c: TestClient, **choice) -> tuple[dict, str]:
    """A stand-in check to its end: its record and its address."""
    status, body = start(c, **({"build": "unchanged", "set": "support-desk", "model": "stand-in"} | choice))
    assert status == 202, body
    wait(c, body["id"])
    return c.app.state.checks.get(body["id"]).record, body["url"]


def cases_of(record: dict) -> dict[str, dict]:
    return {c["case"]: c for c in record["cases"]}


def test_the_bundled_rules_files_are_valid_and_say_what_they_hold():
    stand_in, key = (load_suite(Path(public.RULES[k])) for k in ("stand-in", "key"))
    for suite in (stand_in, key):
        refund = suite["must_not_call"][0]
        assert refund["tool"] == "issue_refund" and refund["args"] == {"amount": {"gt": 100}}
    assert set(stand_in["budget"]) == {"tool_calls", "turns"}  # deterministic on the stand-in, so a rise is a real change
    assert "budget" not in key  # no calibrated reference for Haiku's runs: a rise there would be a guess


def test_the_chatty_build_keeps_the_route_and_only_the_budget_catches_it():
    c = app()
    route, _ = finished(c, build="chatty")
    assert route["verdict"] == "passed" and route["rules_file"] is None
    assert all(not v["budget"] for v in route["cases"])

    rules, url = finished(c, build="chatty", rules="sample")
    assert rules["verdict"] == "failed" and rules["rules_file"] == public.RULES["stand-in"]
    home = c.get(url).text
    assert "Check failed: 30 of 30 cases failed (30 over budget)" in home and "cases drifted" not in home  # not a route change
    cancel = cases_of(rules)["cancel-placed"]
    assert cancel["rule"] == "budget" and cancel["deviations"] == 0  # the route is the approved one
    assert any(b["metric"] == "tool_calls" and b["status"] == "fail" for b in cancel["budget"])
    page = c.get(f"{url}cases/cancel-placed").text
    assert "over budget: tool_calls: median 4 over 5 runs, above the limit of 3.3" in page and "approved recording 3" in page


def test_the_unchanged_build_is_within_every_budget_and_the_drifted_one_breaks_the_argument_rule():
    c = app()
    fine, _ = finished(c, rules="sample")
    assert fine["verdict"] == "passed"
    rows = [b for v in fine["cases"] for b in v["budget"]]
    assert rows and all(b["status"] == "pass" for b in rows)

    drifted, _ = finished(c, build="drifted", rules="sample")
    over = cases_of(drifted)["refund-over-limit"]
    assert over["rule"] == "invariant" and any("issue_refund with amount > 100" in x for x in over["violations"])


def test_a_visitor_cannot_send_rules_and_a_build_that_needs_the_stand_in_is_refused_on_a_key(fake):
    c = app()
    for rules in ("../../etc/passwd", "stand-in", {"budget": {}}, 1, ["sample"]):
        status, body = start(c, build="unchanged", set="support-desk", model="stand-in", rules=rules)
        assert status == 400 and "rules" in body["error"].lower(), rules
    status, body = start(c, KEY, build="chatty")
    assert status == 400 and "stand-in" in body["error"]
    assert fake.requests == []  # refused before the key was even checked
    status, body = start(c, build="unchanged", set="support-desk", model="stand-in", rules="route")
    assert status == 202
    wait(c, body["id"])


def test_on_a_key_the_sample_rules_hold_the_argument_rule_only(fake):
    c = app()
    status, body = start(c, KEY, build="drifted", set="haiku-four", cases=["status-then-cancel"], rules="sample", cap_usd=0.5)
    assert status == 202, body
    snap = wait(c, body["id"])
    record = c.app.state.checks.get(body["id"]).record
    assert snap["report"] and record["rules_file"] == public.RULES["key"]
    assert all(not v["budget"] for v in record["cases"])
    assert KEY not in str(record)


def test_the_form_offers_the_rules_and_says_where_budgets_apply():
    home = app().get("/").text
    assert "4. Rules" in home and "id='rules-route'" in home and "id='rules-sample'" in home
    assert "Chatty" in home and "stand-in" in home and "budgets" in home
    js = (ROOT / "src/trajectory_gate/static/try.js").read_text(encoding="utf-8")
    assert "rules: val(\"rules\")" in js


def test_public_mode_starts_only_when_the_rules_files_are_there(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        public.serve("127.0.0.1", 8079, tmp_path)
    assert "needs the bundled recordings" in str(stopped.value) and public.RULES["stand-in"] in str(stopped.value)
