"""JUnit XML output, for CI systems that show test results from it (GitLab, Jenkins, Buildkite, CircleCI)."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from test_action import ACTION
from test_gate import flaky, setup_cases

from trajectory_gate.cli import main
from trajectory_gate.gate import run_suite
from trajectory_gate.junit import junit_xml


def test_each_case_is_a_testcase_with_its_verdict(tmp_path):
    setup_cases(tmp_path, ["refund-over-limit", "status-shipped", "cancel-placed"], "rules: trajectory-rules/v1\ncompare: superset\n")
    (tmp_path / "cancel-placed.rules.yaml").write_text("rules: trajectory-rules/v1\nverdict: {quarantine: \"flaky <since> the & rewrite\"}\n",
                                                       encoding="utf-8")
    result = run_suite(tmp_path, flaky(1, skip_lookup=True))  # every run skips the lookup
    root = ET.fromstring(junit_xml(result, suite="tests/cases", model="scripted:policy-bot"))
    assert root.tag == "testsuites" and root.get("tests") == "3" and root.get("failures") == "2" and root.get("skipped") == "1"
    suite = root.find("testsuite")
    assert suite.get("name") == "trajectory-gate: tests/cases"
    props = {p.get("name"): p.get("value") for p in suite.find("properties")}
    assert props == {"verdict": "failed", "model": "scripted:policy-bot", "alpha": "0.01"}
    cases = {c.get("name"): c for c in suite.findall("testcase")}
    assert set(cases) == {"refund-over-limit", "status-shipped", "cancel-placed"}
    failure = cases["refund-over-limit"].find("failure")
    assert failure is not None and "5 of 5 runs deviated" in failure.get("message") and "lookup_order" in failure.text
    skipped = cases["cancel-placed"].find("skipped")
    assert skipped.get("message") == 'quarantined: flaky <since> the & rewrite'  # escaped in the file, read back as written
    assert cases["status-shipped"].find("failure") is not None and cases["status-shipped"].get("classname") == "trajectory-gate.tests/cases"


def test_inconclusive_is_skipped_and_errors_are_errors(tmp_path):
    from trajectory_gate.gate import CaseVerdict, SuiteResult

    result = SuiteResult([CaseVerdict("a", "inconclusive", 30, 4, [], 0.02, 0.03, reason="could not tell"),
                          CaseVerdict("b", "error", 0, 0, [], None, None, reason="ValueError: broken"),
                          CaseVerdict("c", "pass", 5, 0, [], None, None)], 0.01)
    root = ET.fromstring(junit_xml(result))
    assert (root.get("tests"), root.get("failures"), root.get("errors"), root.get("skipped")) == ("3", "0", "1", "1")
    cases = {c.get("name"): c for c in root.iter("testcase")}
    assert cases["a"].find("skipped").get("message") == "inconclusive: could not tell"
    assert cases["b"].find("error").get("message") == "ValueError: broken"
    assert list(cases["c"]) == []


def test_tg_check_writes_it_and_the_action_can_ask_for_it(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    setup_cases(tmp_path / "cases", ["status-shipped"])
    out = tmp_path / "r" / "junit.xml"
    assert main(["check", "--cases", str(tmp_path / "cases"), "--report-dir", str(tmp_path / "r"), "--junit", str(out)]) == 0
    assert ET.parse(out).getroot().get("failures") == "0"
    assert ACTION["inputs"]["junit"]["default"] == ""  # empty: nothing new for v1 users
