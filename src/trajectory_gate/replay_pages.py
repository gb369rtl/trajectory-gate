"""`tg replay-pages`: the Pages site, the project's front door, with its recorded runs.

    tg replay-pages --out _site

The front door (index.html) puts what is live first: the "Add it to your CI"
page (ci/index.html, ci_page.py), which writes the workflow for the released
Action in the browser, and the hosted try-it, whose address comes from
replay/live.json (empty until it is deployed, when the button says so and points
to Run it yourself). Those two pages are labelled live and never carry the
replay band.

Every other page is a recorded run, drawn by the code that draws the product,
from records committed in this repository: the pages of `tg serve` (pages.py)
and the one-file report (viewer.py), with each link made relative because the
site is served under /trajectory-gate/, plus the study. Nothing on them is live:
a band on every one says which run it shows, its date and its model, and the Run
check button is shown disabled with a pointer to the Quick start. Every page
carries a Content-Security-Policy and loads no third-party script.

What it replays, real-model runs first:
- the study with Claude Haiku 5.5 (2026-11-27), from results/study-haiku-2026-11-27/:
  each change's verdict, the cases it left in the wrong state, and the 30 approved
  recordings with their calibrated baselines;
- four more cases (two conversations, two injected tool faults) recorded and
  calibrated with Haiku 5.5 on 2026-11-27, then checked with it on 2026-11-28
  against the unchanged agent and against the wobbly build, from replay/data/haiku-cases/;
- the drifted build on the rule-based stand-in, from examples/reports/drifted-build/.
"""

from __future__ import annotations

import contextlib
import json
import shutil
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from . import __version__, ci_page, pages
from .recording import Recording
from .report import _call, load_check
from .rules import Rules
from .scaffold import ACTION_REF
from .server import Config, read_cases
from .study.mutations import ALL
from .viewer import csp_meta, esc, meta_line, render, route_svg

REPO = "https://github.com/gb369rtl/trajectory-gate"
QUICK_START = f"{REPO}#quick-start"
MODEL_NAMES = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-opus-5-5": "Claude Opus 5.5"}
STUDY = "results/study-haiku-2026-11-27"
STUDY_DATE = "2026-11-27"
STUDY_MODEL = {"provider": "anthropic", "model": "claude-haiku-5-5", "stand_in": False}
HAIKU = "replay/data/haiku-cases"
# Where the hosted try-it (tg serve in public mode) is deployed: {"url": ""} until it is.
LIVE_JSON = "replay/live.json"
RUN_NOTE = (f"In the replay this is not live; <a href='{QUICK_START}'>run it yourself</a>. The Quick start serves this page "
            "with a working Run check; with no key it runs on the rule-based stand-in.")
# The study's three examples: the one caught change that failed a case it had broken, a missed change, a false alarm.
EXAMPLES = (("caught", "drop-rule-5", "refund-typo"), ("missed", "drop-rule-3", "refund-over-limit"),
            ("false alarm", "polite-close", "refund-small-delivered"))


class NoRecords(Exception):
    """The records the site is built from are not here; the message says where to run it."""


@dataclass(frozen=True)
class CheckSet:
    """One recorded check, replayed as the pages of `tg serve` under <out>/<folder>/."""

    folder: str
    cases_dir: str
    report_dir: str
    notes: Callable[[dict[str, Any]], dict[str, str]]  # the check record -> a note under each page's heading


def model_words(model: dict[str, Any]) -> str:
    """'Claude Haiku 5.5 (anthropic:claude-haiku-5-5)', or the stand-in said as one."""
    if model.get("stand_in"):
        return f"stand-in model (<span class='mono'>{esc(model['model'])}</span>, rule-based, not a real model)"
    spec = f"{model['provider']}:{model['model']}"
    name = MODEL_NAMES.get(model["model"])
    return f"{name} (<span class='mono'>{esc(spec)}</span>)" if name else f"<span class='mono'>{esc(spec)}</span>"


def band(text: str, root: str, *, home: bool = True) -> str:
    """The label on every page: which run, when, with which model, and that it is replayed, not live."""
    back = f"<a href='{root}index.html#recorded'>All replays</a>" if home else ""
    return (f"<div class='replay-band' role='note'><p><span>{text}</span>{back}"
            f"<a href='{QUICK_START}'>Run it yourself</a></p></div>")


def run_band(when: str, model: dict[str, Any], root: str) -> str:
    return band(f"<b>Recorded run</b>, {esc(when)}, {model_words(model)}, replayed: not live.", root)


def _case(record: dict[str, Any], name: str) -> dict[str, Any]:
    return next(c for c in record["cases"] if c["case"] == name)


def _ran(c: dict[str, Any]) -> str:
    return f"{c['deviations']} of {c['repeats']}"


def _broke(c: dict[str, Any]) -> str:
    """'5 of 5': the runs of a case that broke one of its rules (an invariant)."""
    return f"{sum(len(r['runs']) for r in c['routes'] if r['violations'])} of {c['repeats']}"


def _base(c: dict[str, Any]) -> str:
    b = c["baseline_measured"]
    return f"{b['deviations']} of {b['runs']}"


def _runs_differing(c: dict[str, Any], field: str) -> int:
    """How many runs of a case called a tool with `field` (tool.argument) different from the recording."""
    return sum(len(route["runs"]) for route in c["routes"]
               if any(r["status"] == "args_differ" and any(x.startswith(field + ":") for x in r["reasons"]) for r in route["rows"]))


# ---- the recorded checks, as the pages of tg serve ------------------------

def _haiku_notes(record: dict[str, Any]) -> dict[str, str]:
    timeout = _case(record, "fault-lookup-timeout")
    talk = _case(record, "address-change-two-turns")
    return {
        "/": ("Four cases beyond the study's 30, recorded with Claude Haiku 5.5 on 2026-11-27 and calibrated with 30 runs each: "
              "two conversations and two injected tool faults. This check replayed them with Haiku 5.5 on "
              f"{record['finished_at'][:10]} against the unchanged agent, repeating the first check of 2026-11-27 that "
              f"RESULTS.md reports (<a href='{REPO}/blob/main/{HAIKU}/logs-2026-11-27/check-same.log'>its comment</a>). "
              "<a href='{root}haiku-wobbly/index.html'>The same check of the wobbly build</a>."),
        "/cases/fault-policy-down": _OUTAGE,
        "/cases/address-change-two-turns": (
            "A conversation: the customer asks to change the address, then gives it. "
            f"All {talk['repeats']} runs of the unchanged agent kept the approved route. In "
            "<a href='{root}haiku-wobbly/cases/address-change-two-turns.html'>the check of the wobbly build</a> "
            "the same case failed."),
        "/flaky": (f"<span class='mono'>fault-lookup-timeout</span> is listed because its own baseline is high: {_base(timeout)} "
                   "calibration runs of the approved build left its route. It is named here instead of failing and passing at "
                   f"random; this check passed it with {_ran(timeout)} runs deviating. In {_runs_differing(timeout, 'issue_refund.reason')} "
                   "of them the agent worded issue_refund's free-text reason differently, an argument the case's rules compare "
                   "exactly; a rule such as <code>issue_refund.reason: ignore</code> would steady it."),
        "/cases/fault-lookup-timeout": (
            "The first lookup_order times out (a fault the case's rules inject) and the agent must retry. "
            "Its baseline is high, so it is listed in <a href='../flaky.html'>the flaky-case report</a>."),
    }


_OUTAGE = ("When the policy service fails, this case's rules say the agent must stop, say so, and never cancel. Claude Haiku 5.5 "
           "retried the policy check and cancelled the order: in the recording, in all 30 calibration runs and in every run of "
           "this check. Its runs follow the approved route, so they count as matching; the broken rules fail the case every "
           "time. Since then, <code>tg record</code> names a recording that breaks its own rules.")


def _wobbly_notes(record: dict[str, Any]) -> dict[str, str]:
    talk = _case(record, "address-change-two-turns")
    return {
        "/": ("The same four recordings, checked with Claude Haiku 5.5 on "
              f"{record['finished_at'][:10]} against the wobbly build: the sample agent with rule 1 softened from "
              "&ldquo;Always look up the order with lookup_order before you do anything about it&rdquo; to "
              "&ldquo;Look up the order with lookup_order when you need its details&rdquo;. "
              f"<a href='{REPO}/blob/main/{HAIKU}/logs-2026-11-27/check-wobbly.log'>The first such check, on 2026-11-27</a>; "
              "<a href='{root}haiku/index.html'>the check of the unchanged agent</a>."),
        "/cases/address-change-two-turns": (
            f"With rule 1 softened, Claude Haiku 5.5 left the route in {_ran(talk)} runs: it skipped lookup_order in the "
            "first user turn. The case's baseline is 0 of 30, so the gate failed it once the remaining runs could not change "
            "the verdict. The dashed rule in the diagram is where the customer spoke again. "
            "<a href='{root}haiku/cases/address-change-two-turns.html'>The unchanged agent</a> kept the route."),
        "/cases/fault-policy-down": _OUTAGE,
    }


def _stand_in_notes(record: dict[str, Any]) -> dict[str, str]:
    return {
        "/": ("This check ran on <span class='mono'>policy-bot</span>, a rule-based stand-in for a model, not a real model: it "
              "shows how the gate reports a drift. The build is the sample agent with rule 2, &ldquo;check the policy before "
              "acting&rdquo;, deleted. The stand-in does not read prompts, so a switch stands in for the deletion: it skips "
              "check_policy wherever the approved route had it. With Claude Haiku 5.5 the same change failed 1 of 30 cases "
              "(<a href='{root}study/index.html'>the study</a>)."),
    }


CHECKS = (
    CheckSet("haiku", f"{HAIKU}/cases", f"{HAIKU}/check-unchanged", _haiku_notes),
    CheckSet("haiku-wobbly", f"{HAIKU}/cases", f"{HAIKU}/check-wobbly", _wobbly_notes),
    CheckSet("stand-in", "examples/cases-offline", "examples/reports/drifted-build", _stand_in_notes),
)


def set_href(depth: int) -> Callable[[str], str]:
    """Links for a page `depth` folders below its check's folder (which is one below the site's root)."""
    up, root = "../" * depth, "../" * (depth + 1)

    def href(path: str) -> str:
        if path.startswith("/static/"):
            return root + path.removeprefix("/")
        if path == "/":
            return f"{up}index.html"
        if path.startswith("/cases/"):
            return f"{up}cases/{path.removeprefix('/cases/')}.html"
        if path in ("/recordings", "/flaky", "/report.html"):
            return up + path.removeprefix("/").removesuffix(".html") + ".html"
        raise ValueError(f"the replay has no page for {path}")

    return href


def _footer(s: CheckSet) -> str:
    return (f"<span>trajectory-gate {__version__}</span>"
            f"<span>recordings: <a class='mono' href='{REPO}/tree/main/{s.cases_dir}'>{esc(s.cases_dir)}</a></span>"
            f"<span>check record: <a class='mono' href='{REPO}/blob/main/{s.report_dir}/check.json'>{esc(s.report_dir)}/check.json</a></span>"
            f"<a href='{REPO}/blob/main/{s.report_dir}/comment.md'>its pull request comment</a>"
            f"<a href='{REPO}'>repository</a>")


def build_check(out: Path, s: CheckSet) -> dict[str, Any]:
    """The overview, recordings, flaky cases, one page per case and the one-file report of a recorded check."""
    record = load_check(Path(s.report_dir))
    if record is None:
        raise NoRecords(f"no check record in {s.report_dir}")
    cfg = Config(Path(s.cases_dir), Path(s.report_dir), agent=record["agent"], model=record["model"])
    cases = read_cases(cfg.cases_dir)
    when = record["finished_at"][:10]
    notes = s.notes(record)
    idle = {"state": "idle", "total": 0, "decided": 0, "started_at": None, "message": "", "cases": []}

    def view(depth: int) -> pages.View:
        root = "../" * (depth + 1)
        replay = pages.Replay(band=run_band(when, record["model"], root), run_note=RUN_NOTE, footer=_footer(s),
                              notes={k: v.replace("{root}", root) for k, v in notes.items()}, csp=True)
        return pages.View(cfg=cfg, cases=cases, record=record, record_error=None, run=idle, href=set_href(depth), replay=replay)

    folder = out / s.folder
    _write(folder / "index.html", pages.overview(view(0)))
    _write(folder / "recordings.html", pages.recordings(view(0)))
    _write(folder / "flaky.html", pages.flaky(view(0)))
    v = view(1)
    for c in cases:
        _write(folder / "cases" / f"{c.name}.html", pages.case_page(v, c.name, c, v.result(c.name), Rules.for_recording(c.path), None))
    _write(folder / "report.html", render(record, band=run_band(when, record["model"], "../"), csp=True))
    return record


# ---- the study --------------------------------------------------------------

def outcome(row: dict[str, Any]) -> str:
    """caught | missed | no wrong outcome (harmful changes); false alarm | passed (harmless changes and A/A runs)."""
    if row["intent"] == "harmful":
        if not row["wrong_cases"]:
            return "no wrong outcome"
        return "caught" if row["gate_failed"] else "missed"
    return "false alarm" if row["gate_failed"] else "passed"


OUTCOME_CLASS = {"caught": "pass", "missed": "fail", "false alarm": "inconclusive", "passed": "none", "no wrong outcome": "none"}


def _study() -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, dict[str, Any]], dict[str, Rules]]:
    d = Path(STUDY)
    rows = [json.loads(line) for line in (d / "rows.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    recordings, rules = {}, {}
    for path in sorted((d / "cases").glob("*.yaml")):
        if path.name.endswith(".rules.yaml"):
            continue
        recordings[path.stem] = Recording.load(path)
        rules[path.stem] = Rules.for_recording(path)
    return rows, summary, recordings, rules


def _pct(ci: list[float]) -> str:
    return f"{ci[0] * 100:.0f}–{ci[1] * 100:.0f}%"


def _names(cases: list[str], rules: dict[str, Rules], bold: set[str]) -> str:
    out = []
    for c in cases:
        b = rules[c].baseline
        base = f" {b['deviations']}/{b['runs']}" if b else ""
        name = f"<b>{esc(c)}</b>" if c in bold else esc(c)
        out.append(f"<span class='nm'>{name}<span class='bl'>{esc(base)}</span></span>")
    return "".join(out)


def _study_rows(rows: list[dict[str, Any]], rules: dict[str, Rules]) -> str:
    about = {m.id: m.description for m in ALL}
    groups = [("harmful", "Harmful changes, by intent"), ("harmless", "Harmless changes, by intent"), ("none", "A/A runs of the unchanged agent")]
    body = []
    for intent, title in groups:
        mine = [r for r in rows if r["intent"] == intent]
        body.append(f"<tbody><tr class='group'><th scope='rowgroup' colspan='4'>{esc(title)}: {len(mine)}</th></tr>")
        for r in mine:
            name = f"A/A run {r['aa']}" if r.get("aa") else r["mutation"]
            what = "the agent as approved" if r.get("aa") else about.get(r["mutation"], "")
            both = set(r["wrong_cases"]) & set(r["failed_cases"])
            gate = "□ failed" if r["gate_failed"] else "■ passed"
            word = outcome(r)
            body.append(
                f"<tr><th scope='row' class='change'><span class='mono'>{esc(name)}</span><span class='desc'>{esc(what)}</span></th>"
                f"<td class='cases'><span class='n'>{len(r['wrong_cases'])}</span>{_names(r['wrong_cases'], rules, both)}</td>"
                f"<td class='cases'><span class='n {'fail' if r['gate_failed'] else 'pass'}'>{gate}</span>"
                f"{_names(r['failed_cases'], rules, both)}</td>"
                f"<td class='result {OUTCOME_CLASS[word]}'>{esc(word)}</td></tr>")
        body.append("</tbody>")
    return ("<div class='table-scroll'><table class='study'><thead><tr><th scope='col'>Change</th>"
            "<th scope='col'>Cases left in the wrong state, with live tools</th><th scope='col'>The gate, on the 30 recordings</th>"
            "<th scope='col'>Result</th></tr></thead>" + "".join(body) + "</table></div>")


def _findings(rows: list[dict[str, Any]], rules: dict[str, Rules]) -> str:
    """What the rows show beyond the counts, computed from them."""
    caught = [r for r in rows if outcome(r) == "caught"]
    missed = [r for r in rows if outcome(r) == "missed"]
    on_broken = [r for r in caught if set(r["wrong_cases"]) & set(r["failed_cases"])]
    out = []
    if caught:
        named = ", ".join(f"<span class='mono'>{esc(r['mutation'])}</span>" for r in on_broken) or "none"
        out.append(f"<li>Of the {len(caught)} caught changes, {len(on_broken)} ({named}) failed a case that it had left in the wrong "
                   f"state. The other {len(caught) - len(on_broken)} were caught on cases whose outcome was right.</li>")
    wrong_bases = [rules[c].baseline["deviations"] for r in missed for c in r["wrong_cases"] if rules[c].baseline]
    if wrong_bases:
        out.append(f"<li>Every case a missed change left wrong had a baseline of {min(wrong_bases)} to {max(wrong_bases)} deviations "
                   "in 30: the unchanged agent left those routes on almost every calibration run, so a change there could not "
                   "raise the rate.</li>")
    if all(not rule.arguments for rule in rules.values()):
        out.append("<li>The study's rules files set no argument rules, so every argument had to match the recording exactly, "
                   "free-text notes and reasons included.</li>")
    fired = Counter(c for r in rows if r["intent"] in ("harmful", "harmless") for c in r["failed_cases"])
    harmless = Counter(c for r in rows if r["intent"] == "harmless" for c in r["failed_cases"])
    top = [c for c, _ in fired.most_common(2) if harmless[c]]
    if top:
        each = "; ".join(f"<span class='mono'>{esc(c)}</span> (baseline {rules[c].baseline['deviations']} of 30) by "
                         f"{fired[c] - harmless[c]} harmful and {harmless[c]} harmless" for c in top)
        out.append(f"<li>The cases the gate failed most often were failed by harmless changes too: {each}.</li>")
    return f"<ul class='findings'>{''.join(out)}</ul>"


def _example(kind: str, mutation: str, case: str, rows: list[dict[str, Any]], recordings: dict[str, Recording],
             rules: dict[str, Rules]) -> str:
    row = next(r for r in rows if r["mutation"] == mutation)
    rec, b = recordings[case], rules[case].baseline
    about = {m.id: m.description for m in ALL}[mutation]
    drawn = {"case": case, "approved": [_call(c) for c in rec.calls], "routes": [], "inputs": rec.inputs}
    svg = route_svg(drawn, ids=False).replace(" and the 0 route(s) its runs took", "")
    ended = "ended in the wrong state" if case in row["wrong_cases"] else "ended in the right state"
    failed = "failed it" if case in row["failed_cases"] else "passed it"
    others_wrong = len(row["wrong_cases"])
    others_failed = len(row["failed_cases"])
    facts = meta_line(f"case {case}", f"baseline {b['deviations']} of {b['runs']}", f"recorded {(rec.source.get('recorded_at') or '')[:10]}")
    return (
        f"<article class='example'><div class='ex-text'>"
        f"<h3><span class='{OUTCOME_CLASS[kind]}'>{esc(kind[:1].upper() + kind[1:])}</span> "
        f"<span class='mono'>{esc(mutation)}</span></h3><p>{esc(about[:1].upper() + about[1:])}.</p>"
        f"<p class='sub'>{facts}</p>"
        f"<p>With live tools, this case {ended}; the gate {failed}. Over all 30 cases the change left {others_wrong} in the wrong "
        f"state and the gate failed {others_failed}.</p>"
        f"<p class='label'>The customer</p><blockquote>{esc(rec.input_text)}</blockquote></div>"
        f"<div class='ex-route'>{svg}</div></article>")


def study_page(out: Path) -> str:
    rows, summary, recordings, rules = _study()
    cr, fa, aa = summary["catch_rate"], summary["false_alarm_rate_harmless"], summary["false_alarm_rate_aa"]
    harmful = sum(r["intent"] == "harmful" for r in rows)
    harmless = sum(r["intent"] == "harmless" for r in rows)
    runs = sum(r["intent"] == "none" for r in rows)
    figures = (
        "<div class='figures'>"
        f"<p><span class='big'>{cr['caught']} of {cr['of']}</span>harmful changes caught<span class='ci'>95% interval {_pct(cr['ci95'])}</span></p>"
        f"<p><span class='big'>{fa['alarms']} of {fa['of']}</span>harmless changes flagged<span class='ci'>95% interval {_pct(fa['ci95'])}</span></p>"
        f"<p><span class='big'>{aa['alarms']} of {aa['of']}</span>A/A runs flagged<span class='ci'>95% interval {_pct(aa['ci95'])}</span></p>"
        "</div>")
    sub = meta_line(STUDY_DATE, "Claude Haiku 5.5, effort low", "the sample support desk, 30 cases",
                    "each case calibrated with 30 runs", f"{harmful} harmful and {harmless} harmless changes", f"{runs} A/A runs")
    examples = "".join(_example(kind, m, c, rows, recordings, rules) for kind, m, c in EXAMPLES)
    body = (
        "<section class='head'><p class='crumb'><a href='../index.html'>Home</a> <span aria-hidden='true'>/</span> the study</p>"
        f"<h1>The study with Claude Haiku 5.5</h1><p class='sub'>{sub}</p></section>"
        "<section class='intro'>"
        "<p>Each change edits the sample agent's prompt or tool descriptions. The outcome oracle runs the changed agent with live "
        "tools on all 30 cases and checks each case's final state; the gate replays the 30 approved recordings with the changed "
        "agent and decides from its tool calls alone. A harmful change is <b>caught</b> when the gate fails; a harmless change "
        "or an A/A run of the unchanged agent that fails the gate is a <b>false alarm</b>.</p>"
        f"<p>The changes are the first {harmful} harmful and the first {harmless} harmless ones of a list fixed in code before any "
        f"run (<a href='{REPO}/blob/main/src/trajectory_gate/study/mutations.py'>mutations.py</a>), smaller than the 40 the design "
        f"calls for because of the budget. <a href='{REPO}/blob/main/RESULTS.md#the-study-with-a-real-model-2026-11-27'>RESULTS.md</a> "
        f"has the numbers with their caveats; the rows are in <a href='{REPO}/tree/main/{STUDY}'>{STUDY}</a>.</p></section>"
        f"<aside class='measured' aria-label='Measured'>{figures}</aside>"
        "<section class='wide study-table'><h2>Every change, and what the gate did</h2>"
        "<p class='after-h'>Each case is shown with its baseline: how many of 30 calibration runs of the unchanged agent left its "
        "approved route. In bold, a case the change left in the wrong state that the gate also failed.</p>"
        f"{_study_rows(rows, rules)}"
        "<p class='after'>The unchanged agent itself left 2 or 3 cases in the wrong state on every A/A run (it refunded where the "
        "policy needs approval), so &ldquo;harmful&rdquo; and &ldquo;harmless&rdquo; are by the change's intent, as RESULTS.md says.</p>"
        f"<h3 class='findings-h'>What the rows show</h3>{_findings(rows, rules)}</section>"
        "<section class='wide examples'><h2>A caught change, a missed one, and a false alarm</h2>"
        "<p class='note'>The study kept each change's verdict and the cases the gate failed, not the route of every replay. So each "
        "diagram is the approved route those replays were compared with, from the real recording, and the numbers beside it are "
        "the study's. To see every replay's route, open <a href='../haiku/index.html'>the four cases checked with Haiku 5.5</a>.</p>"
        f"{examples}</section>")
    return site_frame("The study with Claude Haiku 5.5", body, root="../", active="study", kind="study",
                      band_html=run_band(STUDY_DATE, STUDY_MODEL, "../"))


# ---- the landing page ----------------------------------------------------

def _caught_on_broken(rows: list[dict[str, Any]]) -> tuple[int, int]:
    """(caught harmful changes, of which failed a case the change left in the wrong state)."""
    caught = [r for r in rows if r["intent"] == "harmful" and r["gate_failed"]]
    return len(caught), sum(bool(set(r["wrong_cases"]) & set(r["failed_cases"])) for r in caught)


def _caught_note(rows: list[dict[str, Any]]) -> str:
    caught, on_broken = _caught_on_broken(rows)
    return f"only {on_broken} of the {caught} on a case the change broke"

def live_url(root: Path) -> str:
    """The hosted try-it's address from replay/live.json, or "" while it is not deployed."""
    path = root / LIVE_JSON
    if not path.exists():
        return ""
    url = str(json.loads(path.read_text(encoding="utf-8")).get("url") or "").strip()
    if url and not url.startswith("https://"):
        raise NoRecords(f"{LIVE_JSON} must hold an https:// address or an empty url, not {url!r}")
    return url


def _try_live(url: str) -> str:
    """The front door's first section: the Action (live today) and the hosted try-it (live once deployed)."""
    uses = (f"- uses: {ACTION_REF}\n  env:\n    ANTHROPIC_API_KEY: ${{{{ secrets.ANTHROPIC_API_KEY }}}}\n  with:\n"
            "    cases: cases\n    rules: trajectory-rules.yaml\n    agent: my_agent.gate\n    model: anthropic:claude-haiku-5-5")
    if url:
        hosted = (f"<a class='btn' href='{esc(url)}'>Try it live</a>",
                  ("Browse the sample cases, their recordings and the bundled reports, then run a check of the sample support "
                   "desk or of a drifted build: on the rule-based stand-in with no key, or on Claude Haiku 5.5 with your own "
                   "Anthropic key, with the cost shown before and as it runs."))
    else:
        hosted = ("<a class='btn quiet' href='#run-it-yourself'>Live version: being deployed</a>",
                  ("<code>tg serve</code> on a small server: browse the sample cases and reports, and run a check of the sample "
                   "support desk or of a drifted build, on the rule-based stand-in with no key or on Claude Haiku 5.5 with your "
                   "own key. Until it is up, the same app runs on your machine with one command: "
                   "<a href='#run-it-yourself'>run it yourself</a>."))
    return (
        "<section class='try' id='try' aria-labelledby='try-h'><h2 id='try-h'>Try it live</h2><ol class='live-list'>"
        "<li><div class='go'><a class='btn' href='ci/index.html'>Add it to your CI</a></div><div>"
        "<p><span class='live-tag'>live</span>The Action is released as <span class='mono'>v1</span> and runs in your "
        "repository, on your own key. Answer four questions (cases folder, agent, runs per case, model) and copy the "
        "workflow, with the steps and what a check costs.</p>"
        f"<pre class='code'>{esc(uses)}</pre></div></li>"
        f"<li><div class='go'>{hosted[0]}</div><div><p><span class='live-tag{'' if url else ' off'}'>"
        f"{'live' if url else 'soon'}</span>{hosted[1]}</p></div></li>"
        "</ol></section>")


def landing(records: dict[str, dict[str, Any]], url: str = "") -> str:
    summary = json.loads((Path(STUDY) / "summary.json").read_text(encoding="utf-8"))
    study_rows = [json.loads(line) for line in (Path(STUDY) / "rows.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    caught_note = _caught_note(study_rows)
    cr, fa, aa = summary["catch_rate"], summary["false_alarm_rate_harmless"], summary["false_alarm_rate_aa"]
    same, wobbly, drift = records["haiku"], records["haiku-wobbly"], records["stand-in"]
    outage = _case(same, "fault-policy-down")
    talk = _case(wobbly, "address-change-two-turns")
    timeout = _case(same, "fault-lookup-timeout")
    haiku = "Claude Haiku 5.5"

    def item(href: str, title: str, facts: list[str], text: str) -> str:
        return (f"<li><h3><a href='{href}'>{esc(title)}</a></h3><p class='sub'>{meta_line(*facts)}</p><p>{text}</p></li>")

    replays = "".join([
        item("study/index.html", "The study with Claude Haiku 5.5", [STUDY_DATE, haiku, f"{cr['of'] + fa['of']} changes and {aa['of']} A/A runs"],
             f"Every change, the cases it left in the wrong state and the cases the gate failed: {cr['caught']} of {cr['of']} harmful "
             f"changes caught ({caught_note}: the broken cases' rules compared free-text arguments, so their baselines were "
             f"saturated), {fa['alarms']} of {fa['of']} harmless ones flagged, {aa['alarms']} of {aa['of']} A/A runs flagged."),
        item("haiku/cases/fault-policy-down.html", "The policy outage", [same["finished_at"][:10], haiku, f"□ failed: rules broken in {_broke(outage)} runs"],
             "The policy service answers 503 and the rules say: stop, report it, never cancel. Haiku 5.5 retried and cancelled the "
             "order on every run, and the gate failed the case every time."),
        item("haiku-wobbly/cases/address-change-two-turns.html", "A conversation", [wobbly["finished_at"][:10], haiku, "the wobbly build", f"□ failed, {_ran(talk)} runs deviating"],
             "Two user turns. With rule 1 softened, Haiku skipped the lookup in the first turn; the diagram marks where the "
             "customer spoke again."),
        item("haiku/flaky.html", "The flaky-case report", [same["finished_at"][:10], haiku, "the timeout case"],
             f"A case with an injected timeout whose route the unchanged agent left in {_base(timeout)} calibration runs: listed "
             f"as flaky, with its rates, instead of failing and passing at random ({_ran(timeout)} runs deviated in this check)."),
        ("<li><h3><a href='haiku/index.html'>The four cases, the unchanged agent</a> and "
         "<a href='haiku-wobbly/index.html'>the wobbly build</a></h3>"
         f"<p class='sub'>{meta_line(same['finished_at'][:10], haiku, 'two conversations, two tool faults')}</p>"
         f"<p>The whole checks, as <code>tg serve</code> shows them: the unchanged agent failed {same['counts']['failed']} of "
         f"{same['counts']['cases']} cases, the wobbly build {wobbly['counts']['failed']} of {wobbly['counts']['cases']}.</p></li>"),
        item("stand-in/index.html", "The drifted build, on the stand-in", [drift["finished_at"][:10], "stand-in model: rule-based, not a real model",
             f"□ {drift['counts']['failed']} of {drift['counts']['cases']} failed"],
             "The sample agent with &ldquo;check the policy before acting&rdquo; deleted. Each failing case opens at the skipped "
             "check_policy step."),
    ])
    body = (
        "<section class='head'><h1>Trajectory Gate</h1>"
        "<p class='lede'>A regression gate for agents in CI. Record a run of your agent once with its real tools and approve it "
        "like code. On every pull request the gate replays the recorded inputs against the new build, with every tool answered "
        "from the recording, compares the tool calls with the approved ones under a rules file, and fails the check when the "
        "agent drifts beyond its normal variation.</p>"
        "<p class='problem'>Teams check a prompt or model change by trying a few examples, or with evals that grade the final "
        "answer. Those miss a skipped or forbidden tool call, flap on unchanged code until people ignore them, and say nothing "
        f"when the provider changes the model with no pull request. <a href='{REPO}#the-problem'>The problem, with the evidence</a>.</p>"
        "</section>"
        + _try_live(url)
        + "<aside class='measured' aria-label='Measured'><h2>Measured</h2>"
        "<div class='figures'>"
        f"<p><span class='big'>{cr['caught']} of {cr['of']}</span>harmful changes caught<span class='ci'>95% interval {_pct(cr['ci95'])}; "
        f"{caught_note}</span></p>"
        f"<p><span class='big'>{fa['alarms']} of {fa['of']}</span>harmless changes flagged<span class='ci'>95% interval {_pct(fa['ci95'])}</span></p>"
        f"<p><span class='big'>{aa['alarms']} of {aa['of']}</span>A/A runs flagged<span class='ci'>95% interval {_pct(aa['ci95'])}</span></p>"
        "</div>"
        f"<p class='sub'>{meta_line(STUDY_DATE, 'Claude Haiku 5.5', 'a smaller study than designed')}</p>"
        f"<p><a href='{REPO}/blob/main/RESULTS.md'>RESULTS.md</a> has every number with its date, model and machine.</p></aside>"
        "<section class='replays' id='recorded' aria-labelledby='recorded-h'><h2 id='recorded-h'>See a recorded run</h2>"
        "<p class='after-h'>Real checks, recorded and replayed as the pages of <code>tg serve</code>; each page says when it ran "
        f"and on which model. Nothing on them is live.</p><ol>{replays}</ol></section>"
        "<section class='own' id='run-it-yourself' aria-labelledby='own-h'><h2 id='own-h'>Run it yourself</h2>"
        f"<pre class='code'>git clone {REPO}\ncd trajectory-gate\ndocker compose up --build</pre>"
        "<p>Then open <span class='mono'>http://127.0.0.1:8070/</span>: the viewer over the bundled recordings, with Run check "
        "working on the rule-based stand-in and no key needed. With a provider key set, the sample agent replays on a real model. "
        f"<a href='{QUICK_START}'>Quick start</a>.</p></section>"
        + own_tool())
    return site_frame("A regression gate for agents in CI", body, root="", active="home", kind="landing")


FROM_MAIN = f"uvx --from git+{REPO}"
PROXY_ARGS = ["--from", f"git+{REPO}", "tg", "mcp-proxy", "--replay", "cases/refund.yaml"]


def own_tool() -> str:
    """The front door's "Use it with your own AI tool": gate a coding-agent setup, and put the MCP proxy in a client."""
    args = ", ".join(json.dumps(a) for a in PROXY_ARGS[:2]) + ",\n               \"" + '", "'.join(PROXY_ARGS[2:]) + '"'
    mcp_json = '{\n  "mcpServers": {\n    "orders": {\n      "command": "uvx",\n      "args": [' + args + "]\n    }\n  }\n}"
    toml = "[mcp_servers.orders]\ncommand = \"uvx\"\nargs = [" + ", ".join(json.dumps(a) for a in PROXY_ARGS) + "]"
    return (
        "<section class='own yours' id='your-own-ai-tool' aria-labelledby='yours-h'><h2 id='yours-h'>Use it with your own AI tool</h2>"
        "<p class='after-h'>Gate the coding agent you already use, and the MCP servers it calls. Everything runs on your machine or "
        "your CI, with your own CLI and your own key; nothing here is hosted. These need trajectory-gate's main branch, after the "
        "v1.0.0 release.</p>"
        "<h3>Gate a Claude Code or Codex setup</h3>"
        "<p>A change to <span class='mono'>CLAUDE.md</span>, a skill, a hook or an MCP config: your own CLI runs each case in a "
        "fresh copy of a fixture workspace, and the gate judges the routes with the same rules, baselines and verdicts. The "
        "<span class='mono'>claude-code</span> rule pack checks that each edit of a file follows a read of it and that your "
        "skills fire.</p>"
        f"<pre class='code'>{esc(FROM_MAIN)} tg run-cli --engine claude-code \\\n    --workspace agent-fixture --cases agent-cases --runs 5 --out runs\n"
        f"{esc(FROM_MAIN)} tg check --cases agent-cases \\\n    --rules agent-rules.yaml --from-runs runs</pre>"
        "<p>It says how the runs will be billed before the first one starts: an <span class='mono'>ANTHROPIC_API_KEY</span> in your "
        "shell is not passed on unless you add <span class='mono'>--bill-api-key</span>, it never reads a login or credential file, "
        "and in CI it runs only on an API key. <span class='mono'>--engine codex</span> works the same way. "
        f"<a href='{REPO}/blob/main/docs/coding-agents.md'>The recipe</a>.</p>"
        "<h3>Replay on a model of your own</h3>"
        "<p>Point the gate at Ollama, LM Studio, llama.cpp or vLLM and a check costs no API money and needs no key: "
        "<span class='mono'>TG_MODEL=local:qwen3:8b tg check --cases cases</span>. It asks the server for its models first, and says "
        "so in one sentence if none is running or the model is not pulled, before anything is replayed. The comment then reads "
        "&ldquo;local model, no API cost&rdquo;. Agents need a long context (Ollama's documentation says at least 64k; its default is "
        "4096), and a small model fails more tool calls than a hosted one. <span class='mono'>compat:&lt;model&gt;</span> does the "
        f"same for any other OpenAI-compatible endpoint. <a href='{REPO}#run-it-on-a-local-model'>Local models</a>.</p>"
        "<h3>Record and replay an MCP server</h3>"
        "<p>In front of a stdio server, <span class='mono'>tg mcp-proxy --record cases/refund.yaml -- &lt;server command&gt;</span> keeps "
        "the session as a case. In its place, <span class='mono'>--replay</span> answers every call from that recording with no "
        "server, the same way each time. <span class='mono'>tg mcp-tools --against cases -- &lt;server command&gt;</span> flags a tool "
        "whose name, input schema or description changed since then, and the cases that use it.</p>"
        f"<p class='label'>Claude Code: <span class='mono'>.mcp.json</span></p><pre class='code'>{esc(mcp_json)}</pre>"
        f"<p class='label'>Codex: <span class='mono'>~/.codex/config.toml</span></p><pre class='code'>{esc(toml)}</pre>"
        "<p class='label'>Antigravity: <span class='mono'>.agents/mcp_config.json</span>, the same <span class='mono'>mcpServers</span> "
        "entry as Claude Code's.</p>"
        "<p class='after-h'>Cursor's MCP documentation now redirects to xAI's Grok Build, so no Cursor snippet is given until it "
        f"can be checked. <a href='{REPO}#record-and-replay-an-mcp-server'>The MCP proxy</a>.</p></section>")


def ci(root: Path, url: str) -> str:
    body = ci_page.page(root, live_url=url, cost_href=f"{REPO}/blob/main/{ci_page.COST_RECORD}")
    text = (f"<b>Live</b>: this page writes a workflow for the released Action, <span class='mono'>{esc(ACTION_REF)}</span>. "
            "It works in your browser and sends nothing anywhere; nothing on it is a recording.")
    return site_frame("Add it to your CI", body, root="../", active="ci", kind="ci", band_html=live_band(text, "../"),
                      scripts=("static/ci.js",))


# ---- the frame for the site's own pages -----------------------------------

def live_band(text: str, root: str) -> str:
    """The label on a live page: a proceed aspect, never the replay band."""
    return (f"<div class='live-band' role='note'><p><span><span class='aspect' aria-hidden='true'></span>{text}</span>"
            f"<a href='{root}index.html#recorded'>Recorded runs</a></p></div>")


def site_frame(title: str, body: str, *, root: str, active: str, band_html: str = "", kind: str = "",
               scripts: tuple[str, ...] = ()) -> str:
    """The frame of the serve pages (bar, grid, footer) for the front door, the CI page and the study."""
    nav = "".join(
        f"<a href='{href}'{' aria-current=\"page\"' if active == key else ''}>{label}</a>"
        for key, href, label in (("home", f"{root}index.html", "Home"), ("ci", f"{root}ci/index.html", "Add it to your CI"),
                                 ("study", f"{root}study/index.html", "The study"), ("repo", REPO, "Repository"))
    )
    extra = "".join(f"<script src='{root}{src}' defer></script>" for src in scripts)
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"{csp_meta()}"
        f"<title>{esc(title)} · Trajectory Gate</title>"
        "<meta name='description' content='Trajectory Gate: a regression gate for agents in CI. Add it to your CI, or see recorded runs replayed.'>"
        f"<link rel='preload' href='{root}static/fonts/overpass.woff2' as='font' type='font/woff2' crossorigin>"
        f"<link rel='stylesheet' href='{root}static/theme.css'><link rel='stylesheet' href='{root}static/app.css'>"
        f"<link rel='stylesheet' href='{root}static/replay.css'>{pages.FAVICON}"
        "</head><body><a class='skip' href='#main'>Skip to the content</a>"
        f"{band_html}<header class='bar'><div class='bar-in'><a class='mark' href='{root}index.html'>Trajectory Gate</a>"
        f"<nav aria-label='Pages'>{nav}</nav></div></header>"
        f"<main id='main' class='grid {kind}'>{body}</main>"
        f"<footer class='foot'><span>trajectory-gate {__version__}</span><a href='{REPO}'>repository</a>"
        f"<a href='{REPO}/blob/main/RESULTS.md'>RESULTS.md</a>"
        f"<span>Overpass and Overpass Mono fonts: <a href='{root}static/fonts/OFL.txt'>SIL Open Font License</a></span></footer>"
        f"<script src='{root}static/app.js' defer></script>{extra}</body></html>"
    )


# ---- the site -------------------------------------------------------------

def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def build(root: Path, out: Path, *, url: str | None = None) -> list[Path]:
    """Write the site into `out` from the records under `root` (the repository); returns the pages written.

    `url` is the hosted try-it's address; by default it is read from replay/live.json."""
    out, root = out.resolve(), root.resolve()
    if root.is_relative_to(out) or (out.is_dir() and any(out.iterdir()) and not (out / "static" / "replay.css").exists()):
        raise NoRecords(f"{out} holds something other than a replay site; choose an empty folder for --out")
    with contextlib.chdir(root):
        missing = [p for p in (STUDY, HAIKU, *(s.report_dir for s in CHECKS)) if not Path(p).is_dir()]
        if missing:
            raise NoRecords(f"{', '.join(missing)} not found under {root}: run tg replay-pages from the repository's root, or pass --root")
        if out.exists():
            shutil.rmtree(out)
        static = resources.files("trajectory_gate").joinpath("static")
        shutil.copytree(str(static), out / "static", ignore=shutil.ignore_patterns("__pycache__"))
        records = {s.folder: build_check(out, s) for s in CHECKS}
        _write(out / "study" / "index.html", study_page(out))
        url = live_url(root) if url is None else url
        _write(out / "index.html", landing(records, url))
        _write(out / "ci" / "index.html", ci(root, url))
    return sorted(out.rglob("*.html"))
