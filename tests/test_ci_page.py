"""The "Add it to your CI" page: what it writes is what tg init writes, it only passes inputs the v1 release
accepts, the runs per case reach the gate at v1, the browser fills and checks the same way, and the cost comes
from a measured check."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

from trajectory_gate.ci_page import (
    DEFAULTS,
    MODELS,
    commands,
    estimate,
    fill,
    measured,
    money,
    page_data,
    problems,
    rules_template,
    workflow_template,
)
from trajectory_gate.rules import load_suite
from trajectory_gate.scaffold import RULES, workflow_text

ROOT = Path(__file__).resolve().parents[1]
ACTION = "gb369rtl/trajectory-gate@v1"
FORMS = [
    dict(DEFAULTS),
    {"cases": "tests/cases", "agent": "my_pkg.agents.support:gate", "runs": "12", "model": "anthropic:claude-opus-5-5", "count": "3"},
    {"cases": "evals/tg_cases.v2", "agent": "_bot", "runs": "30", "model": "anthropic:claude-sonnet-5-5", "count": "500"},
    {"cases": "Cases-2026", "agent": "gate", "runs": "1", "model": "anthropic:claude-haiku-5-5", "count": "1"},
]


def _git(*args: str) -> bytes | None:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def _at_v1(*args: str) -> bytes:
    out = _git(*args)
    if out is None:
        if os.environ.get("CI"):  # CI fetches the tags for this; a missing tag there is a failure, not a skip
            pytest.fail("the v1 tag is not in this checkout")
        pytest.skip("the v1 tag is not in this checkout (a git clone with tags has it)")
    return out


@pytest.fixture(scope="module")
def v1_inputs() -> set[str]:
    return set(yaml.safe_load(_at_v1("show", "v1:action.yml"))["inputs"])


@pytest.fixture(scope="module")
def v1_src(tmp_path_factory) -> Path:
    """The package as released at v1, to run its own tg against what the page writes."""
    out = tmp_path_factory.mktemp("v1")
    with tarfile.open(fileobj=io.BytesIO(_at_v1("archive", "--format=tar", "v1", "src/trajectory_gate"))) as tar:
        tar.extractall(out, filter="data")
    return out / "src"


def _tg_v1(v1_src: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess:
    code = ("import sys, trajectory_gate, trajectory_gate.cli as c; "
            f"assert trajectory_gate.__file__.startswith({str(v1_src)!r}), trajectory_gate.__file__; sys.exit(c.main(sys.argv[1:]))")
    env = {k: v for k, v in os.environ.items() if not k.endswith(("_API_KEY", "_AUTH_TOKEN"))} | {
        "PYTHONPATH": str(v1_src), "TG_MODEL": "policy-bot"}
    return subprocess.run([sys.executable, "-c", code, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=120, check=False)


def _gate_step(workflow: dict) -> dict:
    steps = [s for job in workflow["jobs"].values() for s in job["steps"] if str(s.get("uses", "")).startswith("gb369rtl/trajectory-gate")]
    assert len(steps) == 1
    return steps[0]


def test_every_input_the_workflow_passes_is_one_the_v1_release_accepts(v1_inputs):
    assert {"cases", "rules", "agent", "model", "report-path"} <= v1_inputs
    for values in FORMS:
        assert problems(values) == {}, values
        step = _gate_step(yaml.safe_load(fill(workflow_template(), values)))
        assert step["uses"] == ACTION
        assert set(step["with"]) <= v1_inputs, set(step["with"]) - v1_inputs
        assert step["with"] == {"cases": values["cases"], "rules": "trajectory-rules.yaml", "agent": values["agent"],
                                "model": values["model"], "report-path": "tg-report"}
        assert step["env"]["ANTHROPIC_API_KEY"] == "${{ secrets.ANTHROPIC_API_KEY }}"


def test_the_page_writes_what_tg_init_writes():
    for values in FORMS:
        assert fill(workflow_template(), values) == workflow_text(cases=values["cases"], agent=values["agent"], model=values["model"])
        rules = fill(rules_template(), values)
        assert rules.startswith(RULES.format(cases=values["cases"]))
        assert yaml.safe_load(rules)["verdict"] == {"sequence": {"start_repeats": int(values["runs"])}}
        assert "__TG_" not in rules and "__TG_" not in fill(workflow_template(), values)


def test_the_runs_per_case_reach_the_gate_at_v1_and_its_tg_init_writes_the_same_workflow(v1_src, tmp_path):
    repo = tmp_path / "repo"
    done = _tg_v1(v1_src, tmp_path, "init", "--dir", str(repo), "--cases", "tests/cases", "--agent", "trajectory_gate.sample.target",
                  "--model", "policy-bot")
    assert done.returncode == 0, done.stderr
    values = {"cases": "tests/cases", "agent": "trajectory_gate.sample.target", "model": "policy-bot", "runs": "3"}
    assert (repo / ".github/workflows/trajectory-gate.yml").read_text(encoding="utf-8") == fill(workflow_template(), values)
    (repo / "trajectory-rules.yaml").write_text(fill(rules_template(), values), encoding="utf-8")
    assert load_suite(repo / "trajectory-rules.yaml")["verdict"]["sequence"]["start_repeats"] == 3
    check = _tg_v1(v1_src, repo, "check", "--cases", "tests/cases", "--rules", "trajectory-rules.yaml", "--report-dir", "r")
    assert check.returncode == 0, check.stdout + check.stderr
    record = json.loads((repo / "r" / "check.json").read_text(encoding="utf-8"))
    assert [c["repeats"] for c in record["cases"]] == [3]


def test_answers_yaml_or_the_shell_would_misread_are_refused():
    base = dict(DEFAULTS)
    for bad in ("", "true", "On", "no", "null", "1.5", "0x1F", "2026", "/abs", "../up", "a//b", "a/../b", "cases/", "a b",
                "a'b", 'a"b', "a$b", "a;b", "c" * 101):
        assert "cases" in problems(base | {"cases": bad}), bad
    for bad in ("", "on", "yes", "1mod", "my-agent", "a..b", "a:b:c", "a.b:", "a b", "a;b"):
        assert "agent" in problems(base | {"agent": bad}), bad
    for bad in ("0", "31", "x", "2.5", "-1", ""):
        assert "runs" in problems(base | {"runs": bad}), bad
    assert "model" in problems(base | {"model": "openai:gpt-5"}) and "count" in problems(base | {"count": "0"})
    for good in ("cases", "tests/cases", "evals/tg_cases.v2", "_x", "Cases-2026", "y2", "onboarding"):
        assert problems(base | {"cases": good}) == {} and yaml.safe_load(f"k: {good}")["k"] == good, good
    for good in ("gate", "my_agent.gate", "a.b:c", "yes_bot", "on_call.agent"):
        assert problems(base | {"agent": good}) == {} and yaml.safe_load(f"k: {good}")["k"] == good, good


def test_the_cost_comes_from_the_measured_check_and_list_prices():
    record = json.loads((ROOT / "replay/data/haiku-cases/check-unchanged/check.json").read_text(encoding="utf-8"))
    cost = measured(ROOT)
    assert cost["per_replay"] == pytest.approx(sum(c["cost_usd"] for c in record["cases"]) / record["counts"]["replays"])
    assert record["model"]["model"] == "claude-haiku-5-5" and not record["model"]["stand_in"]
    assert cost["factors"] == {"anthropic:claude-haiku-5-5": 1, "anthropic:claude-sonnet-5-5": 20, "anthropic:claude-opus-5-5": 40}
    est = estimate(dict(DEFAULTS), cost)
    assert est["check_low"] == pytest.approx(10 * 5 * cost["per_replay"]) and est["check_high"] == pytest.approx(10 * 30 * cost["per_replay"])
    assert est["nightly"] == pytest.approx(30 * est["check_low"])
    assert money(0.004213) == "$0.0042" and money(0.4213) == "$0.42" and money(1234.4) == "$1,234"


def test_the_browser_fills_checks_and_prices_the_same_way(tmp_path):
    node = shutil.which("node")
    if node is None:
        if os.environ.get("CI"):
            pytest.fail("node is needed to run static/ci.js")
        pytest.skip("node is not installed")
    data = page_data(ROOT)
    tries = FORMS + [DEFAULTS | {"cases": "true"}, DEFAULTS | {"agent": "a b", "runs": "31"}, DEFAULTS | {"model": "x", "count": "0"}]
    script = tmp_path / "run.js"
    script.write_text(
        "const api = require(process.argv[2]);\n"
        "const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
        "const out = input.tries.map(v => {\n"
        "  const bad = api.problems(v, input.data);\n"
        "  if (Object.keys(bad).length) return {bad};\n"
        "  const est = api.estimate(v, input.data);\n"
        "  const money = {}; for (const k in est) money[k] = api.money(est[k]);\n"
        "  return {bad, workflow: api.fill(input.data.workflow, input.data.placeholder, v),\n"
        "          rules: api.fill(input.data.rules, input.data.placeholder, v), est, money, commands: api.commands(v, input.data)};\n"
        "});\n"
        "process.stdout.write(JSON.stringify(out));\n", encoding="utf-8")
    ran = subprocess.run([node, str(script), str(ROOT / "src/trajectory_gate/static/ci.js")], input=json.dumps({"data": data, "tries": tries}),
                         capture_output=True, text=True, timeout=60, check=False)
    assert ran.returncode == 0, ran.stderr
    for values, got in zip(tries, json.loads(ran.stdout), strict=True):
        assert got["bad"] == problems(values), values
        if got["bad"]:
            continue
        assert got["workflow"] == fill(workflow_template(), values) and got["rules"] == fill(rules_template(), values)
        assert got["commands"] == commands(values)
        est = estimate(values, data["cost"])
        renamed = {"check": "check_low", "check_high": "check_high", "nightly": "nightly", "record": "record", "calibrate": "calibrate"}
        for js, py in renamed.items():
            assert got["est"][js] == pytest.approx(est[py]) and got["money"][js] == money(est[py]), (values, js)


def test_the_page_shows_the_defaults_filled_in_before_any_script_runs(tmp_path):
    from trajectory_gate.replay_pages import build

    build(ROOT, tmp_path / "site", url="")
    text = (tmp_path / "site" / "ci" / "index.html").read_text(encoding="utf-8")
    import html as _html
    assert _html.escape(fill(workflow_template(), DEFAULTS), quote=True) in text
    assert _html.escape(commands(DEFAULTS)["init"], quote=True) in text
    assert money(estimate(DEFAULTS, measured(ROOT))["check_low"]) in text
    assert "<script src='../static/ci.js' defer></script>" in text and "id='ci-data'" in text
    for spec, name in MODELS:
        assert f"<option value='{spec}'" in text and name in text
    blob = text.split("id='ci-data'>", 1)[1].split("</script>", 1)[0]
    assert json.loads(blob.replace("<\\/", "</"))["workflow"] == workflow_template()
