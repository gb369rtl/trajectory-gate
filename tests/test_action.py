"""The GitHub Action (action.yml): its shape, and its shell steps run here as GitHub would run them.

GitHub Actions cannot run on this machine, so each composite step's `run:` script
is executed with bash, with its `env:` filled in the way the runner would fill it.
`uv run --with <action path> tg` is stood in for by a tiny `uv` on PATH that runs
tg from this test environment, so the glue (arguments, outputs, summary, exit
codes) is tested without building the package again.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_gate import setup_cases

from trajectory_gate.scaffold import ACTION_REF, workflow_text

ROOT = Path(__file__).resolve().parents[1]
ACTION = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
STEPS = {s.get("id") or s["name"]: s for s in ACTION["runs"]["steps"]}


def test_the_action_is_composite_with_the_inputs_a_team_sets():
    assert ACTION["runs"]["using"] == "composite"
    assert set(ACTION["inputs"]) >= {"cases", "rules", "model", "agent", "report-path", "comment"}
    uses = [s["uses"] for s in ACTION["runs"]["steps"] if "uses" in s]
    assert uses == ["astral-sh/setup-uv@v10.4.0", "actions/cache/restore@v6", "actions/cache/save@v6", "actions/upload-artifact@v7"]
    upload = next(s for s in ACTION["runs"]["steps"] if s.get("uses", "").startswith("actions/upload-artifact"))
    assert upload["if"].startswith("always()") and upload["with"]["path"] == "${{ inputs.report-path }}"
    # No ${{ }} inside a script: inputs reach the shell only through env, so they cannot inject commands.
    for step in ACTION["runs"]["steps"]:
        assert "${{" not in step.get("run", ""), step["name"]


def test_the_example_workflow_is_what_tg_init_writes_for_your_own_agent():
    example = (ROOT / "examples" / "github" / "trajectory-gate.yml").read_text(encoding="utf-8")
    assert example == workflow_text(agent="my_agent.gate", model="anthropic:claude-opus-5-5")


def test_every_uses_line_names_the_released_major_tag():
    """gb369rtl/trajectory-gate@v1 is the tag a user pins; the README, the action's own header and the example agree."""
    assert ACTION_REF == "gb369rtl/trajectory-gate@v1"
    example = (ROOT / "examples" / "github" / "trajectory-gate.yml").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    header = (ROOT / "action.yml").read_text(encoding="utf-8")
    assert f"uses: {ACTION_REF}\n" in example and f"- uses: {ACTION_REF} " in readme and f"#   - uses: {ACTION_REF}\n" in header
    assert "trajectory-gate@main" not in example + readme + header


def _env(step: dict, inputs: dict[str, str], context: dict[str, str]) -> dict[str, str]:
    values = {**{k: str(v.get("default", "")) for k, v in ACTION["inputs"].items()}, **inputs}

    def fill(text: str) -> str:
        def one(m: re.Match) -> str:
            expr = m.group(1).strip()
            if expr.startswith("inputs."):
                return values[expr.removeprefix("inputs.")]
            return context.get(expr, "")
        return re.sub(r"\$\{\{(.*?)\}\}", one, str(text))

    return {k: fill(v) for k, v in step.get("env", {}).items()}


def _run(step: dict, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    # GitHub runs composite `shell: bash` steps as: bash --noprofile --norc -eo pipefail {0}
    return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
                          env=env, cwd=cwd, capture_output=True, text=True, timeout=120)


@pytest.fixture
def runner(tmp_path):
    """A workspace, a stand-in `uv`, and the files GitHub gives every step."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(
        "#!/usr/bin/env bash\n"
        "# Stands in for `uv run --python 3.15 --with <action path> tg ...`.\n"
        f'[ "$1 $2 $3 $4 $5 $6" = "run --python 3.15 --with {ROOT} tg" ] || {{ echo "unexpected uv call: $*" >&2; exit 99; }}\n'
        'shift 6\n'
        f'exec "{sys.executable}" -m trajectory_gate.cli "$@"\n', encoding="utf-8")
    uv.chmod(uv.stat().st_mode | stat.S_IEXEC)
    work = tmp_path / "work"
    work.mkdir()

    def run(inputs: dict[str, str], extra_env: dict[str, str] | None = None) -> dict:
        output, summary = tmp_path / "output.txt", tmp_path / "summary.md"
        output.write_text("", encoding="utf-8")
        summary.write_text("", encoding="utf-8")
        base = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path), "GITHUB_OUTPUT": str(output),
                "GITHUB_STEP_SUMMARY": str(summary), "PYTHONPATH": os.pathsep.join(sys.path), **(extra_env or {})}
        context = {"github.action_path": str(ROOT), "github.event.pull_request.number": "", "github.token": ""}
        check = _run(STEPS["check"], {**base, **_env(STEPS["check"], inputs, context)}, work)
        outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
        context["steps.check.outputs.exit-code"] = outputs.get("exit-code", "")
        failer = STEPS["Fail the job on a failing verdict"]
        fail = _run(failer, {**base, **_env(failer, inputs, context)}, work) if outputs.get("exit-code") != "0" else None
        return {"check": check, "outputs": outputs, "summary": summary.read_text(encoding="utf-8"), "fail": fail, "work": work}

    return run


def test_a_passing_check_sets_outputs_and_writes_the_summary(runner, tmp_path):
    cases = setup_cases(tmp_path / "work" / "cases", ["refund-over-limit", "status-shipped"])
    (cases.parent / "rules.yaml").write_text("rules: trajectory-rules/v1\nmust_call: [lookup_order]\n", encoding="utf-8")
    r = runner({"model": "policy-bot", "rules": "rules.yaml"})
    assert r["check"].returncode == 0, r["check"].stderr
    assert r["outputs"] == {"verdict": "passed", "exit-code": "0", "passed": "true"}
    assert "Trajectory check passed: 2 of 2 cases" in r["summary"] and "| Case | Runs matching | Rule | Result |" in r["summary"]
    assert r["fail"] is None  # the failing step's `if:` is false
    assert (r["work"] / "tg-report" / "report.html").exists()  # what the upload step picks up


def test_a_drifting_build_fails_the_job_after_the_report_is_written(runner, tmp_path):
    setup_cases(tmp_path / "work" / "cases", ["refund-over-limit"])
    (tmp_path / "work" / "cases" / "tools.lock.json").write_text("{}", encoding="utf-8")  # pre-flight sees new tools
    r = runner({"model": "policy-bot", "agent": "trajectory_gate.sample.drifted", "report-path": "out"})
    assert r["check"].returncode == 0  # the step records the verdict; the job fails in the last step
    assert r["outputs"] == {"verdict": "failed", "exit-code": "1", "passed": "false"}
    assert "Tool changes since the recordings" in r["summary"] and "additive: `lookup_order` new tool" in r["summary"]
    assert "Trajectory check failed: 1 of 1 cases drifted" in r["summary"]
    assert (r["work"] / "out" / "check.json").exists()
    assert r["fail"].returncode == 1 and "::error title=Trajectory check failed::" in r["fail"].stdout


def test_a_check_that_cannot_run_says_why_in_the_summary(runner):
    r = runner({"model": "policy-bot", "cases": "nowhere"})
    assert r["outputs"] == {"verdict": "not-run", "exit-code": "2", "passed": "false"}
    assert "Trajectory check could not run: no cases folder at nowhere" in r["summary"]
    assert r["fail"].returncode == 1 and "could not run" in r["fail"].stdout


def test_when_tg_cannot_even_start_the_job_does_not_claim_drift(runner, tmp_path):
    # uv exits 1 when it cannot install tg (say, no Python 3.15); that must not read as "cases drifted".
    (tmp_path / "bin" / "uv").write_text("#!/usr/bin/env bash\necho 'error: No solution found' >&2\nexit 1\n", encoding="utf-8")
    r = runner({"model": "policy-bot"})
    assert r["outputs"] == {"exit-code": "2", "passed": "false"}
    assert "could not start: installing or launching tg failed (exit 1)" in r["summary"]
    assert "could not run" in r["fail"].stdout


WOBBLY = '''\
import itertools
import threading

from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import make_agent

_n = itertools.count(1)
_lock = threading.Lock()


def agent():
    # Build 1 is tg check making sure the agent can run; replays 2-31 are the case's 30 runs.
    with _lock:
        n = next(_n)
    return make_agent(policy_bot(skip_lookup=n in {4, 11, 18, 25}))
'''


def _inconclusive_workspace(tmp_path):
    work = tmp_path / "work"
    setup_cases(work / "cases", ["refund-over-limit"], "rules: trajectory-rules/v1\nbaseline: {runs: 30, deviations: 0}\n")
    (work / "wobbly_gate.py").write_text(WOBBLY, encoding="utf-8")


def test_an_inconclusive_check_warns_and_passes_the_job_by_default(runner, tmp_path):
    _inconclusive_workspace(tmp_path)
    r = runner({"model": "policy-bot", "agent": "wobbly_gate"})
    assert r["outputs"] == {"verdict": "inconclusive", "exit-code": "3", "passed": "false"}
    assert "Trajectory check inconclusive" in r["summary"] and "◧ inconclusive" in r["summary"]
    assert r["fail"].returncode == 0 and "::warning title=Trajectory check inconclusive::" in r["fail"].stdout


def test_a_workflow_can_treat_inconclusive_as_a_failure(runner, tmp_path):
    _inconclusive_workspace(tmp_path)
    r = runner({"model": "policy-bot", "agent": "wobbly_gate", "inconclusive": "fail"})
    assert r["outputs"]["exit-code"] == "3"
    assert r["fail"].returncode == 1 and "::error title=Trajectory check inconclusive::" in r["fail"].stdout


def test_the_history_rides_in_the_cache_between_runs():
    restore = next(s for s in ACTION["runs"]["steps"] if s.get("uses", "").startswith("actions/cache/restore"))
    save = next(s for s in ACTION["runs"]["steps"] if s.get("uses", "").startswith("actions/cache/save"))
    order = [s.get("id") or s["name"] for s in ACTION["runs"]["steps"]]
    assert order.index(restore["name"]) < order.index("check") < order.index(save["name"])
    assert restore["with"]["path"] == save["with"]["path"] == "${{ inputs.report-path }}/history.jsonl"
    # A pull request with no history of its own starts from its base branch's (the nightly run on main writes it).
    assert "trajectory-gate-history-${{ github.base_ref }}-" in restore["with"]["restore-keys"]
    assert save["if"].startswith("always()") and "exit-code != '2'" in save["if"]


def test_runs_made_elsewhere_are_judged_without_an_agent(runner, tmp_path, monkeypatch):
    """from-runs (after v1.0.0): Claude Code runs from tg run-cli, judged by the Action; empty keeps v1's behaviour."""
    from trajectory_gate.cli import main

    assert ACTION["inputs"]["from-runs"]["default"] == ""
    fake = str(Path(__file__).parent / "fakebin" / "claude")
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    (tmp_path / "prompts.yaml").write_text("release-notes: Add release notes for 1.2\n", encoding="utf-8")
    for k in ("ANTHROPIC_API_KEY", "CI", "GITHUB_ACTIONS", "FAKE_MODE", "FAKE_LOG"):
        monkeypatch.delenv(k, raising=False)
    work = tmp_path / "work"
    base = ["run-cli", "--engine", "claude-code", "--bin", fake, "--workspace", str(fixture)]
    assert main([*base, "--prompts", str(tmp_path / "prompts.yaml"), "--record", "--cases", str(work / "cases")]) == 0
    assert main([*base, "--cases", str(work / "cases"), "--runs", "3", "--out", str(work / "runs")]) == 0
    (work / "rules.yaml").write_text("rules: trajectory-rules/v1\npacks: [claude-code]\n", encoding="utf-8")
    r = runner({"from-runs": "runs", "rules": "rules.yaml", "agent": "no_such_agent_module"})
    assert r["check"].returncode == 0, r["check"].stderr
    assert r["outputs"] == {"verdict": "passed", "exit-code": "0", "passed": "true"}
    assert "3 runs across 1 cases" in r["summary"]
