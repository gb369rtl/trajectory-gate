"""tg init: a rules file, one example case and a CI workflow, never overwriting anything."""

from __future__ import annotations

import yaml

from trajectory_gate.cli import main
from trajectory_gate.rules import load_suite
from trajectory_gate.scaffold import ACTION_REF, EXAMPLE_CASE, workflow_text

FILES = ["trajectory-rules.yaml", f"cases/{EXAMPLE_CASE}.yaml", "cases/tools.lock.json", ".github/workflows/trajectory-gate.yml"]


def test_init_scaffolds_a_check_that_passes_with_no_key(tmp_path, monkeypatch, capsys):
    assert main(["init", "--dir", str(tmp_path)]) == 0
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()) == sorted(FILES)
    assert "created  trajectory-rules.yaml" in capsys.readouterr().out
    assert load_suite(tmp_path / "trajectory-rules.yaml")["compare"] == "superset"  # the rules file is valid as written

    monkeypatch.setenv("TG_MODEL", "policy-bot")
    monkeypatch.chdir(tmp_path)
    assert main(["check", "--cases", "cases", "--rules", "trajectory-rules.yaml", "--report-dir", "r"]) == 0
    assert main(["preflight", "--cases", "cases"]) == 0
    assert "tools unchanged" in capsys.readouterr().out


def test_init_never_overwrites(tmp_path, capsys):
    (tmp_path / "trajectory-rules.yaml").write_text("rules: trajectory-rules/v1\ncompare: strict\n", encoding="utf-8")
    (tmp_path / "cases").mkdir()
    (tmp_path / "cases" / "mine.yaml").write_text("mine", encoding="utf-8")
    assert main(["init", "--dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "kept     trajectory-rules.yaml  (already exists)" in out
    assert "cases/ already has recordings, so no example was added" in out
    assert (tmp_path / "trajectory-rules.yaml").read_text(encoding="utf-8").endswith("compare: strict\n")
    assert not (tmp_path / "cases" / f"{EXAMPLE_CASE}.yaml").exists() and not (tmp_path / "cases" / "tools.lock.json").exists()
    assert (tmp_path / ".github" / "workflows" / "trajectory-gate.yml").exists()
    # A second run changes nothing.
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert main(["init", "--dir", str(tmp_path)]) == 0
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_the_scaffolded_workflow_uses_the_action_safely(tmp_path):
    main(["init", "--dir", str(tmp_path), "--agent", "my_agent.gate"])
    wf = yaml.safe_load((tmp_path / ".github/workflows/trajectory-gate.yml").read_text(encoding="utf-8"))
    triggers = wf[True] if True in wf else wf["on"]
    assert "pull_request" in triggers and "pull_request_target" not in triggers and "paths" not in triggers["pull_request"]
    assert wf["permissions"] == {"contents": "read", "pull-requests": "write"}
    step = next(s for s in wf["jobs"]["gate"]["steps"] if s.get("uses") == ACTION_REF)
    # Another agent gets a real model by default; the sample keeps the stand-in so the first run needs no key.
    assert step["with"] == {"cases": "cases", "rules": "trajectory-rules.yaml", "agent": "my_agent.gate",
                            "model": "anthropic:claude-opus-5-5", "report-path": "tg-report"}
    assert "policy-bot" in workflow_text() and step["env"]["ANTHROPIC_API_KEY"] == "${{ secrets.ANTHROPIC_API_KEY }}"
