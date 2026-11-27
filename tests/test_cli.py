"""The command line: a suite rules file, and a plain sentence when a check cannot run."""

from __future__ import annotations

import sys

from test_gate import setup_cases

from trajectory_gate.cli import main


def test_check_takes_a_rules_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit"])
    rules = tmp_path / "trajectory-rules.yaml"
    rules.write_text("rules: trajectory-rules/v1\nmust_call: [cancel_order]\n", encoding="utf-8")
    assert main(["check", "--cases", str(cases), "--rules", str(rules), "--report-dir", str(tmp_path / "r")]) == 1
    assert "must call cancel_order" in (tmp_path / "r" / "comment.md").read_text(encoding="utf-8")


def test_check_says_why_it_cannot_run(tmp_path, monkeypatch, capsys):
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "TG_MODEL", "LLM_MODEL"):
        monkeypatch.delenv(var, raising=False)
    cases = setup_cases(tmp_path / "cases", ["cancel-placed"])
    assert main(["check", "--cases", str(cases), "--report-dir", str(tmp_path / "r")]) == 2
    err = capsys.readouterr().err
    assert "No key for anthropic: set ANTHROPIC_API_KEY" in err and "TG_MODEL=policy-bot" in err
    assert not (tmp_path / "r").exists()  # nothing was replayed, so no report

    monkeypatch.setenv("TG_MODEL", "policy-bot")
    assert main(["check", "--cases", str(tmp_path / "empty")]) == 2
    assert "no cases folder at" in capsys.readouterr().err
    (tmp_path / "empty").mkdir()
    assert main(["check", "--cases", str(tmp_path / "empty")]) == 2
    assert "no recordings in" in capsys.readouterr().err  # an empty folder never passes silently
    assert main(["check", "--cases", str(cases), "--case", "nope"]) == 2
    assert "no recording for nope" in capsys.readouterr().err
    assert main(["check", "--cases", str(cases), "--agent", "no_such_module"]) == 2
    assert "cannot import the agent module 'no_such_module'" in capsys.readouterr().err


def test_an_agent_module_in_the_current_directory_is_found(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    cases = setup_cases(tmp_path / "cases", ["cancel-placed"])
    (tmp_path / "my_gate.py").write_text("from trajectory_gate.sample.target import agent, live_tools, cases\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))  # tg adds the current directory; undo it afterwards
    assert main(["check", "--cases", str(cases), "--agent", "my_gate", "--report-dir", str(tmp_path / "r")]) == 0
