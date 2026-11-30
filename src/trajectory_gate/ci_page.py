"""The "Add it to your CI" page of the Pages site: the workflow for the released Action, filled in in the browser.

The page is live, not a recording: four answers (the cases folder, the agent's
entry point, runs per case and the model) fill in the workflow `tg init` writes
(scaffold.workflow_text) and the rules file it writes (scaffold.RULES) with the
runs per case added, and the page says what a check costs on the visitor's key.

The released Action (gb369rtl/trajectory-gate@v1) has no input for runs per case.
The number goes in the rules file instead, as verdict.sequence.start_repeats,
which the gate at v1 already reads. Every input the workflow passes to the Action
is one action.yml at v1 accepts; a test reads it at the tag to hold that.

The browser (static/ci.js) fills the templates by plain substitution of the
placeholders below, the substitution `fill` does here, so the page shows what
`tg init --cases C --agent A --model M` writes. Values are checked first by the
same rules as `problems`, so each one stays a plain string in YAML and in the
workflow's shell step.
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import Any

from .gate import DEFAULT_SEQUENCE
from .llm.prices import price_for
from .scaffold import ACTION_REF, RULES, workflow_text
from .viewer import esc

REPO = "https://github.com/gb369rtl/trajectory-gate"
INSTALL = f"git+{REPO}@v1"
PLACEHOLDER = {"cases": "__TG_CASES__", "agent": "__TG_AGENT__", "model": "__TG_MODEL__", "runs": "__TG_RUNS__"}
MODELS = (("anthropic:claude-haiku-5-5", "Claude Haiku 5.5"), ("anthropic:claude-sonnet-5-5", "Claude Sonnet 5.5"),
          ("anthropic:claude-opus-5-5", "Claude Opus 5.5"))
DEFAULTS = {"cases": "cases", "agent": "my_agent.gate", "runs": "5", "model": MODELS[0][0], "count": "10"}
RUNS_MAX = int(DEFAULT_SEQUENCE["max_repeats"])
COUNT_MAX = 500
NIGHTS = 30
# The measured cost a replay of the sample agent: the check of its unchanged build with Claude Haiku 5.5.
COST_RECORD = "replay/data/haiku-cases/check-unchanged/check.json"
BASE_MODEL = "anthropic:claude-haiku-5-5"

# Each path segment starts with a letter or _, so no value reads as a number, and . or .. never appear alone.
CASES_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]*(/[A-Za-z_][A-Za-z0-9._-]*)*$")
AGENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*(:[A-Za-z_][A-Za-z0-9_]*)?$")
# Words YAML 1.1 reads as true, false or null when unquoted.
YAML_WORDS = re.compile(r"^(y|yes|n|no|true|false|on|off|null)$", re.IGNORECASE)

RUNS_BLOCK = """
# Runs per case: how many times each case is replayed on every check. A case that
# deviates from its measured baseline is re-run, up to {most} times in all, and stops
# as soon as its verdict cannot change.
verdict:
  sequence:
    start_repeats: {runs}
"""


def workflow_template() -> str:
    return workflow_text(cases=PLACEHOLDER["cases"], agent=PLACEHOLDER["agent"], model=PLACEHOLDER["model"])


def rules_template() -> str:
    return RULES.format(cases=PLACEHOLDER["cases"]) + RUNS_BLOCK.format(most=RUNS_MAX, runs=PLACEHOLDER["runs"])


def fill(template: str, values: dict[str, str]) -> str:
    """Replace each placeholder with its value, as static/ci.js does."""
    for name, mark in PLACEHOLDER.items():
        template = template.replace(mark, str(values.get(name, "")))
    return template


def problems(values: dict[str, str]) -> dict[str, str]:
    """What is wrong with each answer, in a sentence; empty when every one can be used (static/ci.js says the same)."""
    out = {}
    cases, agent = values.get("cases", ""), values.get("agent", "")
    if not cases or len(cases) > 100 or not CASES_RE.match(cases) or YAML_WORDS.match(cases):
        out["cases"] = ("A folder inside the repository, such as cases or tests/cases: letters, digits, . _ - and /, "
                        "each part starting with a letter or _.")
    if not agent or len(agent) > 100 or not AGENT_RE.match(agent) or YAML_WORDS.match(agent):
        out["agent"] = "A Python module, or module:object, such as my_agent.gate or my_agent.gate:target."
    runs = values.get("runs", "")
    if not runs.isdigit() or not 1 <= int(runs) <= RUNS_MAX:
        out["runs"] = f"A whole number from 1 to {RUNS_MAX}."
    if values.get("model") not in {m for m, _ in MODELS}:
        out["model"] = "One of the models in the list."
    count = values.get("count", "")
    if not count.isdigit() or not 1 <= int(count) <= COUNT_MAX:
        out["count"] = f"A whole number from 1 to {COUNT_MAX}."
    return out


def commands(values: dict[str, str]) -> dict[str, str]:
    """The command lines of the steps, with the answers in them."""
    c, a, m = values["cases"], values["agent"], values["model"]
    return {
        "init": f"uvx --from {INSTALL} tg init --cases {c} --agent {a} --model {m}",
        "record": f"export ANTHROPIC_API_KEY=...   # your key, in your shell only\nTG_MODEL={m} uv run --with {INSTALL} tg record --agent {a} --cases {c}",
        "calibrate": f"TG_MODEL={m} uv run --with {INSTALL} tg calibrate --agent {a} --cases {c} --rules trajectory-rules.yaml --runs 30",
        "commit": f"git add {c} trajectory-rules.yaml .github/workflows/trajectory-gate.yml\ngit commit -m \"ci: gate the agent's tool calls\"",
    }


@cache
def measured(root: Path) -> dict[str, Any]:
    """The cost of a replay of the sample agent on Claude Haiku 5.5, from the recorded check, and list-price factors for the others."""
    record = json.loads((root / COST_RECORD).read_text(encoding="utf-8"))
    cost = sum(c["cost_usd"] for c in record["cases"])
    replays = record["counts"]["replays"]
    base = price_for(*BASE_MODEL.split(":", 1))
    factors = {}
    for spec, _ in MODELS:
        p = price_for(*spec.split(":", 1))
        factors[spec] = round(p["input"] / base["input"], 2)
    return {"per_replay": cost / replays, "cost": cost, "replays": replays, "date": record["finished_at"][:10],
            "factors": factors, "source": COST_RECORD}


def estimate(values: dict[str, str], cost: dict[str, Any]) -> dict[str, float]:
    """Dollars on the visitor's key: one check (fewest and most replays), a month of nightly checks, recording, calibrating."""
    each = cost["per_replay"] * cost["factors"][values["model"]]
    n, runs = int(values["count"]), int(values["runs"])
    low, high = n * runs * each, n * max(runs, RUNS_MAX) * each
    return {"check_low": low, "check_high": high, "nightly": low * NIGHTS, "record": n * each, "calibrate": n * 30 * each}


def money(usd: float) -> str:
    """$0.0042 below a cent, $0.42 above (static/ci.js formats the same way)."""
    if usd < 0.01:
        return f"${usd:.4f}"
    if usd < 100:
        return f"${usd:.2f}"
    return f"${usd:,.0f}"


def _field(name: str, label: str, control: str, hint: str) -> str:
    return (f"<div class='field'><label for='ci-{name}'>{label}</label>{control}"
            f"<p class='hint' id='ci-{name}-hint'>{hint}</p><p class='field-error' id='ci-{name}-error' role='alert' hidden></p></div>")


def _input(name: str, value: str, **attrs: str) -> str:
    extra = "".join(f" {k.replace('_', '-')}='{esc(v)}'" for k, v in attrs.items())
    return (f"<input id='ci-{name}' name='{name}' value='{esc(value)}' aria-describedby='ci-{name}-hint ci-{name}-error' "
            f"autocomplete='off' spellcheck='false'{extra}>")


def page_data(root: Path) -> dict[str, Any]:
    """What static/ci.js works from, embedded in the page as JSON: the templates, the limits and the measured cost."""
    return {"placeholder": PLACEHOLDER, "workflow": workflow_template(), "rules": rules_template(), "runsMax": RUNS_MAX,
            "countMax": COUNT_MAX, "nights": NIGHTS, "models": [m for m, _ in MODELS], "cost": measured(root), "install": INSTALL}


def page(root: Path, *, live_url: str, cost_href: str) -> str:
    """The body of ci/index.html, filled in with the defaults so it reads right before (or without) the script."""
    values = dict(DEFAULTS)
    cost = measured(root)
    est = estimate(values, cost)
    cmd = commands(values)
    workflow = fill(workflow_template(), values)
    rules = fill(rules_template(), values)
    model_options = "".join(f"<option value='{esc(spec)}'{' selected' if spec == values['model'] else ''}>{esc(name)}</option>"
                            for spec, name in MODELS)
    data = page_data(root)
    form = (
        "<form class='ci-form' id='ci-form' novalidate aria-describedby='ci-form-note'>"
        + _field("cases", "Cases folder", _input("cases", values["cases"], inputmode="text"),
                 "Where the approved recordings live, from the repository's root.")
        + _field("agent", "Agent entry point", _input("agent", values["agent"]),
                 "The module (or module:object) with <code>agent()</code>, <code>live_tools()</code> and <code>cases()</code>: "
                 f"<a href='{REPO}#gate-your-own-agent'>what it needs</a>.")
        + _field("runs", "Runs per case", _input("runs", values["runs"], type="number", min="1", max=str(RUNS_MAX), inputmode="numeric"),
                 f"Replays of each case on every check. A case that deviates from its baseline runs up to {RUNS_MAX} before the verdict.")
        + _field("model", "Model", f"<select id='ci-model' name='model' aria-describedby='ci-model-hint ci-model-error'>{model_options}</select>",
                 "Sets <code>TG_MODEL</code>; your agent reads it to choose its model.")
        + _field("count", "Cases in the folder", _input("count", values["count"], type="number", min="1", max=str(COUNT_MAX), inputmode="numeric"),
                 "Only for the cost below; it is not written anywhere.")
        + "<p class='hint' id='ci-form-note'>Everything below follows these answers as you type. Nothing leaves this page.</p></form>")
    costs = (
        "<aside class='measured ci-cost' aria-labelledby='cost-h' aria-live='polite'><h2 id='cost-h'>What a check costs on your key</h2>"
        "<div class='figures'>"
        f"<p><span class='big' data-est='check'>{money(est['check_low'])}</span>each check: a push to a pull request"
        f"<span class='ci'>up to <span data-est='check_high'>{money(est['check_high'])}</span> if every case deviates and is re-run</span></p>"
        f"<p><span class='big' data-est='nightly'>{money(est['nightly'])}</span>a month of nightly checks on main"
        f"<span class='ci'>{NIGHTS} checks; the workflow runs every night</span></p>"
        f"<p><span class='big' data-est='record'>{money(est['record'])}</span>recording the cases once"
        f"<span class='ci'>and <span data-est='calibrate'>{money(est['calibrate'])}</span> to calibrate them (30 runs a case)</span></p>"
        "</div>"
        f"<p class='sub'>Measured: {money(cost['per_replay'])} a replay of the sample support desk on Claude Haiku 5.5 "
        f"({cost['replays']} replays for {money(cost['cost'])}, {cost['date']}, <a href='{cost_href}'>the check</a>). "
        "Sonnet 5.5 and Opus 5.5 are scaled from it by list price "
        f"({cost['factors'][MODELS[1][0]]:g}&times; and {cost['factors'][MODELS[2][0]]:g}&times;). Your agent's cost follows its prompt, "
        "tools and turns. Tools cost nothing: every call is answered from the recording, and there is no judge model.</p></aside>")
    steps = (
        "<section class='ci-steps' aria-labelledby='steps-h'><h2 id='steps-h'>The steps</h2><ol class='steps-list'>"
        "<li><h3>Write the gate's view of your agent</h3><p>A module with <code>agent()</code> returning the agent under test, "
        "<code>live_tools()</code> for recording and <code>cases()</code>, the inputs to record. "
        f"<a href='{REPO}#gate-your-own-agent'>Gate your own agent</a> shows one.</p></li>"
        "<li><h3>Run <code>tg init</code></h3><p>From your repository's root. It writes <span class='mono'>trajectory-rules.yaml</span>, "
        "<span class='mono'>.github/workflows/trajectory-gate.yml</span> (the workflow below) and an example case, and never overwrites a file.</p>"
        f"<pre class='code' data-cmd='init'>{esc(cmd['init'])}</pre>"
        "<p>Then put the runs per case in <span class='mono'>trajectory-rules.yaml</span>: the file below has them at the end.</p></li>"
        "<li><h3>Record with <code>tg record</code></h3><p>It runs your agent once per case with its real tools and writes "
        "what it did, one file a case. This is the one step that calls your tools for real.</p>"
        f"<pre class='code' data-cmd='record'>{esc(cmd['record'])}</pre></li>"
        f"<li><h3>Review and commit the recordings</h3><p>Read each <span class='mono' data-val='cases'>{esc(values['cases'])}</span>"
        "<span class='mono'>/&lt;case&gt;.yaml</span>: the input, every tool call with its arguments and result, and the answer. "
        "If the steps are right, commit it like code; if not, fix the agent and record again. Delete the example case "
        "once yours are in.</p>"
        f"<pre class='code' data-cmd='commit'>{esc(cmd['commit'])}</pre>"
        "<p>Optional: measure each case's normal variation, so a model's own wobble does not fail the check:</p>"
        f"<pre class='code' data-cmd='calibrate'>{esc(cmd['calibrate'])}</pre></li>"
        "<li><h3>Add the secret <span class='mono'>ANTHROPIC_API_KEY</span></h3><p>In your repository on GitHub: Settings, "
        "Secrets and variables, Actions, New repository secret, named <span class='mono'>ANTHROPIC_API_KEY</span>. Or "
        "<code>gh secret set ANTHROPIC_API_KEY</code>. The workflow hands it to the check and nowhere else; pull requests "
        "from forks get no secrets, and the job says a maintainer run is needed.</p></li>"
        "<li><h3>Open a pull request</h3><p>The check replays every case with your agent's new build, puts the verdict table "
        "in the job summary and one comment on the pull request, and fails when the agent drifts. It also runs every night on "
        "the default branch, because a provider can change the model behind a name with no pull request.</p></li>"
        "</ol></section>")
    files = (
        "<section class='ci-files' aria-labelledby='files-h'><h2 id='files-h'>The files</h2>"
        "<div class='file'><div class='file-head'><h3 class='mono'>.github/workflows/trajectory-gate.yml</h3>"
        "<button type='button' class='btn quiet' data-copy='workflow'>Copy</button></div>"
        f"<pre class='code file-body' id='out-workflow' tabindex='0'>{esc(workflow)}</pre></div>"
        "<div class='file'><div class='file-head'><h3 class='mono'>trajectory-rules.yaml</h3>"
        "<button type='button' class='btn quiet' data-copy='rules'>Copy</button></div>"
        f"<pre class='code file-body' id='out-rules' tabindex='0'>{esc(rules)}</pre></div>"
        f"<p class='after'>The workflow passes the Action five inputs, <span class='mono'>cases</span>, <span class='mono'>rules</span>, "
        f"<span class='mono'>agent</span>, <span class='mono'>model</span> and <span class='mono'>report-path</span>, all inputs of "
        f"<a href='{REPO}/blob/v1.0.0/action.yml'>the v1 release</a>. <span class='mono'>@v1</span> follows the 1.x releases; "
        f"pin <span class='mono'>@v1.0.0</span> or a commit for an exact version. <a href='{REPO}#use-it-in-ci'>Every input and output</a>.</p>"
        "<p class='copy-state' role='status' aria-live='polite'></p></section>")
    hosted = (f"<a href='{esc(live_url)}'>the hosted try-it</a>" if live_url else "the hosted try-it (being deployed)")
    head = (
        "<section class='head'><p class='crumb'><a href='../index.html'>Home</a> <span aria-hidden='true'>/</span> add it to your CI</p>"
        "<h1>Add it to your CI</h1>"
        f"<p class='lede'>The gate runs in your repository's GitHub Actions, on your own key, with the released Action "
        f"<span class='mono'>{esc(ACTION_REF)}</span>. There is no server of ours in the loop. Answer four questions and copy two files.</p>"
        f"<p class='sub'>To see a check run first, without a key, open {hosted} or one of <a href='../index.html#recorded'>the recorded runs</a>.</p></section>")
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return (head + f"<section class='ci-answers' aria-label='Your repository'>{form}</section>" + costs + steps + files
            + f"<script type='application/json' id='ci-data'>{blob}</script>")
