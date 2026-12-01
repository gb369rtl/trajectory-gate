"""tg run-cli: runs the user's own Claude Code or Codex in a fresh copy of a fixture, and tg check judges those runs.

Only the stand-in binaries in tests/fakebin are ever run here, never a real CLI.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from trajectory_gate import engines
from trajectory_gate.cli import main
from trajectory_gate.recording import Recording
from trajectory_gate.report import load_check

FAKE = Path(__file__).parent / "fakebin"
CLAUDE, CODEX = str(FAKE / "claude"), str(FAKE / "codex")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CODEX_API_KEY", "OPENAI_API_KEY", "CI", "GITHUB_ACTIONS", "FAKE_MODE", "FAKE_AUTH"):
        monkeypatch.delenv(k, raising=False)
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    (fixture / "CLAUDE.md").write_text("Read a file before you edit it.\n", encoding="utf-8")
    prompts = tmp_path / "prompts.yaml"
    prompts.write_text("release-notes: Add release notes for 1.2\n", encoding="utf-8")
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    return tmp_path, fixture, prompts, log


def calls(log: Path) -> list[dict]:
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def run_cli(*args: str) -> int:
    return main(["run-cli", *args])


def test_claude_code_runs_each_in_a_fresh_copy_with_the_hardening_flags(setup, capsys):
    tmp, fixture, prompts, log = setup
    out = tmp / "runs"
    assert run_cli("--engine", "claude-code", "--bin", CLAUDE, "--workspace", str(fixture), "--prompts", str(prompts),
                   "--runs", "3", "--out", str(out), "--max-turns", "12", "--allowed-tools", "Read,Edit,Skill") == 0
    said = capsys.readouterr().out
    assert "Billing: your claude login (authMethod claude.ai: a Claude plan's usage)" in said
    assert "hooks, skills, CLAUDE.md and MCP servers in the workspace run" in said
    runs = sorted((out / "release-notes").glob("run-*.yaml"))
    assert [p.name for p in runs] == ["run-1.yaml", "run-2.yaml", "run-3.yaml"]
    assert (out / "release-notes" / "run-1.jsonl").exists()
    rec = Recording.load(runs[0])
    assert [c.tool for c in rec.calls] == ["Skill", "Read", "Edit"] and rec.input_text == "Add release notes for 1.2"
    assert rec.calls[1].arguments == {"file_path": "$WORKSPACE/CHANGELOG.md"}
    assert (fixture / "CHANGELOG.md").read_text(encoding="utf-8") == "# Changelog\n"  # each run edited its own copy
    made = calls(log)
    assert len(made) == 4 and made[0]["argv"][:2] == ["auth", "status"]
    argv = made[1]["argv"]
    for flag in (["-p"], ["--output-format", "stream-json"], ["--verbose"], ["--permission-mode", "dontAsk"], ["--max-turns", "12"],
                 ["--no-session-persistence"], ["--setting-sources", "project,local"], ["--strict-mcp-config"],
                 ["--allowedTools", "Read,Edit,Skill"]):
        assert any(argv[i:i + len(flag)] == flag for i in range(len(argv))), flag
    assert made[1]["stdin"] == "Add release notes for 1.2"  # the prompt goes on stdin, never as an option
    assert len({m["cwd"] for m in made[1:]}) == 3 and all(m["cwd"] != str(fixture) for m in made[1:])
    assert not list(Path(made[1]["cwd"]).parent.glob(Path(made[1]["cwd"]).name))  # the copies are removed afterwards


def test_a_project_mcp_config_is_loaded_explicitly_and_nothing_else(setup):
    tmp, fixture, prompts, log = setup
    (fixture / ".mcp.json").write_text('{"mcpServers": {}}', encoding="utf-8")
    assert run_cli("--engine", "claude-code", "--bin", CLAUDE, "--workspace", str(fixture), "--prompts", str(prompts), "--out", str(tmp / "r")) == 0
    argv = calls(log)[1]["argv"]
    i = argv.index("--mcp-config")
    assert argv[i + 1].endswith("/.mcp.json") and argv[i + 1] != str(fixture / ".mcp.json")


def test_an_api_key_in_the_shell_is_not_billed_unless_asked(setup, monkeypatch, capsys):
    tmp, fixture, prompts, log = setup
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-key")
    assert run_cli("--engine", "claude-code", "--bin", CLAUDE, "--workspace", str(fixture), "--prompts", str(prompts), "--out", str(tmp / "a")) == 0
    said = capsys.readouterr().out
    assert "ANTHROPIC_API_KEY is set in your shell but is not passed on" in said
    assert all("ANTHROPIC_API_KEY" not in m["env"] for m in calls(log))
    assert "sk-ant-test" not in said
    log.unlink()
    assert run_cli("--engine", "claude-code", "--bin", CLAUDE, "--workspace", str(fixture), "--prompts", str(prompts), "--out", str(tmp / "b"),
                   "--bill-api-key") == 0
    said = capsys.readouterr().out
    assert "Billing: the API key in ANTHROPIC_API_KEY" in said and "sk-ant-test" not in said
    assert all("ANTHROPIC_API_KEY" in m["env"] for m in calls(log))
    assert "sk-ant-test" not in (tmp / "b" / "release-notes" / "run-1.yaml").read_text(encoding="utf-8")


def test_refusals_are_said_before_anything_runs(setup, monkeypatch, capsys):
    tmp, fixture, prompts, log = setup
    args = ["--engine", "claude-code", "--bin", CLAUDE, "--workspace", str(fixture), "--prompts", str(prompts), "--out", str(tmp / "r")]
    assert run_cli(*args, "--bill-api-key") == 2  # no key to bill
    assert "ANTHROPIC_API_KEY is not set" in capsys.readouterr().err
    monkeypatch.setenv("CI", "true")
    assert run_cli(*args) == 2
    assert "In CI, runs must bill an API key" in capsys.readouterr().err
    monkeypatch.delenv("CI")
    monkeypatch.setenv("FAKE_AUTH", "none")
    assert run_cli(*args) == 2
    assert "not signed in" in capsys.readouterr().err
    assert run_cli("--engine", "claude-code", "--bin", str(tmp / "no-such-claude"), "--workspace", str(fixture), "--prompts", str(prompts),
                   "--out", str(tmp / "r")) == 2
    assert "no claude binary" in capsys.readouterr().err
    assert [m for m in calls(log) if m["argv"][:1] == ["-p"]] == []  # nothing was run


def test_record_then_gate_a_claude_md_change_end_to_end(setup, monkeypatch, capsys):
    """The recipe: record the approved route, calibrate on main, then judge the runs after a change to the setup."""
    tmp, fixture, prompts, log = setup
    cases, rules = tmp / "cases", tmp / "trajectory-rules.yaml"
    base = ["--engine", "claude-code", "--bin", CLAUDE, "--workspace", str(fixture)]
    assert run_cli(*base, "--prompts", str(prompts), "--record", "--cases", str(cases)) == 0
    assert Recording.load(cases / "release-notes.yaml").input_text == "Add release notes for 1.2"
    rules.write_text("rules: trajectory-rules/v1\ncompare: superset\npacks: [{claude-code: {skills: [release-notes]}}]\n"
                     "budget: {turns: {max: 10}, tokens: '+20%'}\n", encoding="utf-8")
    assert run_cli(*base, "--cases", str(cases), "--runs", "5", "--out", str(tmp / "runs-main")) == 0
    assert main(["calibrate", "--cases", str(cases), "--rules", str(rules), "--from-runs", str(tmp / "runs-main")]) == 0
    baseline = yaml.safe_load((cases / "release-notes.rules.yaml").read_text(encoding="utf-8"))["baseline"]
    assert baseline["runs"] == 5 and baseline["deviations"] == 0 and baseline["model"] == "anthropic:claude-sonnet-5-5"
    # Unchanged setup: passes.
    assert run_cli(*base, "--cases", str(cases), "--runs", "5", "--out", str(tmp / "runs-same")) == 0
    capsys.readouterr()
    assert main(["check", "--cases", str(cases), "--rules", str(rules), "--from-runs", str(tmp / "runs-same"), "--report-dir", str(tmp / "r1")]) == 0
    record = load_check(tmp / "r1")
    assert record["model"]["label"] == "anthropic:claude-sonnet-5-5" and "runs in" in record["agent"]
    # The setup changes and the agent starts editing without reading first (the #42796 pattern): fails, at that call.
    monkeypatch.setenv("FAKE_MODE", "no-read")
    assert run_cli(*base, "--cases", str(cases), "--runs", "5", "--out", str(tmp / "runs-pr")) == 0
    assert main(["check", "--cases", str(cases), "--rules", str(rules), "--from-runs", str(tmp / "runs-pr"), "--report-dir", str(tmp / "r2")]) == 1
    case = load_check(tmp / "r2")["cases"][0]
    assert any("without an earlier Read of the same file_path (read before edit)" in v for v in case["violations"])
    assert case["divergence"]["text"] == "Runs 1–5 left the approved route at step 2: Read was skipped."
    assert "5 runs across 1 cases" in (tmp / "r2" / "comment.md").read_text(encoding="utf-8")


def test_check_from_runs_needs_no_agent_and_says_when_a_case_has_no_runs(setup, capsys):
    tmp, fixture, prompts, log = setup
    cases = tmp / "cases"
    base = ["--engine", "claude-code", "--bin", CLAUDE, "--workspace", str(fixture)]
    assert run_cli(*base, "--prompts", str(prompts), "--record", "--cases", str(cases)) == 0
    (tmp / "empty").mkdir()
    assert main(["check", "--cases", str(cases), "--from-runs", str(tmp / "empty"), "--report-dir", str(tmp / "r")]) == 1
    case = load_check(tmp / "r")["cases"][0]
    assert case["status"] == "error" and "no runs for release-notes" in case["reason"]
    assert main(["check", "--cases", str(cases), "--from-runs", str(tmp / "nowhere")]) == 2


def test_runs_given_as_raw_jsonl_are_imported_with_the_cases_prompt(setup):
    tmp, fixture, prompts, log = setup
    cases = tmp / "cases"
    assert run_cli("--engine", "claude-code", "--bin", CLAUDE, "--workspace", str(fixture), "--prompts", str(prompts), "--record",
                   "--cases", str(cases)) == 0
    raw = tmp / "raw" / "release-notes"
    raw.mkdir(parents=True)
    src = Path(__file__).parent / "fixtures" / "claude-code" / "stream-release-notes.jsonl"
    for i in (1, 2, 10):
        (raw / f"run-{i}.jsonl").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    from trajectory_gate.gate import load_runs

    runs = load_runs(tmp / "raw", "release-notes", Recording.load(cases / "release-notes.yaml"))
    assert len(runs) == 3 and all(r.input_text == "Add release notes for 1.2" for r in runs)
    assert [r.source["repeat"] for r in runs] == [1, 2, 10]


def test_codex_runs_and_its_billing(setup, monkeypatch, capsys):
    tmp, fixture, prompts, log = setup
    base = ["--engine", "codex", "--bin", CODEX, "--workspace", str(fixture), "--prompts", str(prompts), "--model", "gpt-5.6"]
    assert run_cli(*base, "--runs", "2", "--out", str(tmp / "runs")) == 0
    said = capsys.readouterr().out
    assert "Billing: your codex login (codex login status: Logged in using ChatGPT)" in said
    rec = Recording.load(tmp / "runs" / "release-notes" / "run-1.yaml")
    assert [c.tool for c in rec.calls] == ["shell", "apply_patch"] and rec.model["request_model"] == "gpt-5.6"
    assert rec.calls[1].arguments == {"changes": [{"path": "$WORKSPACE/CHANGELOG.md", "kind": "update"}]}
    argv = calls(log)[0]["argv"]
    assert argv[:2] == ["exec", "--json"] and ["--sandbox", "workspace-write"] == argv[2:4] and "--ephemeral" in argv
    assert argv[-2:] == ["--", "Add release notes for 1.2"] and ["-m", "gpt-5.6"] == argv[argv.index("-m"):argv.index("-m") + 2]
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-key")
    log.unlink()
    assert run_cli(*base, "--out", str(tmp / "r2")) == 0
    assert all(m["env"] == [] for m in calls(log))  # neither key is passed on without --bill-api-key
    log.unlink()
    assert run_cli(*base, "--out", str(tmp / "r3"), "--bill-api-key") == 0
    assert "Billing: the OpenAI API key (passed to codex as CODEX_API_KEY)" in capsys.readouterr().out
    assert all(m["env"] == ["CODEX_API_KEY"] for m in calls(log))
    monkeypatch.setenv("CI", "true")
    assert run_cli(*base, "--out", str(tmp / "r4")) == 2
    assert "do not use a ChatGPT login" in capsys.readouterr().err


def test_the_engine_options_are_plain():
    opts = engines.Options(engine="claude-code", binary=CLAUDE, workspace=Path("."), max_turns=5)
    cmd = engines.command(opts, Path("/w"))
    assert cmd[0] == CLAUDE and "--max-budget-usd" not in cmd and "--model" not in cmd
    opts = engines.Options(engine="claude-code", binary=CLAUDE, workspace=Path("."), model="claude-haiku-5-5", max_budget_usd=0.5)
    cmd = engines.command(opts, Path("/w"))
    assert cmd[cmd.index("--model") + 1] == "claude-haiku-5-5" and cmd[cmd.index("--max-budget-usd") + 1] == "0.5"


def test_the_example_ci_workflow_gates_same_repository_branches_with_a_key_at_step_level():
    root = Path(__file__).resolve().parents[1]
    wf = yaml.safe_load((root / "examples" / "github" / "coding-agent-setup-gate.yml").read_text(encoding="utf-8"))
    job = wf["jobs"]["gate"]
    assert "head.repo.full_name == github.repository" in job["if"]  # forks get no secrets and must not run hooks with a key
    assert "pull_request_target" not in wf[True] and "env" not in job and "env" not in wf
    steps = job["steps"]
    run = next(s for s in steps if "tg run-cli" in s.get("run", ""))
    assert run["env"] == {"ANTHROPIC_API_KEY": "${{ secrets.ANTHROPIC_API_KEY }}"} and "--bill-api-key" in run["run"]
    assert "@anthropic-ai/claude-code@" in next(s["run"] for s in steps if "npm install" in s.get("run", ""))  # a pinned CLI
    gate = next(s for s in steps if str(s.get("uses", "")).startswith("gb369rtl/trajectory-gate"))
    assert gate["with"]["from-runs"] == "agent-runs"
    assert all("${{" not in s.get("run", "") for s in steps)
