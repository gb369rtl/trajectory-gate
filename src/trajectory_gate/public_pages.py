"""The pages of the hosted try-it (public.py): the form, a visitor's check as it runs, and the frames around the serve pages.

Bundled reports, the bundled recordings and a visitor's finished check are drawn
by pages.py, exactly as `tg serve` draws them, with a band that says what each is:
a recorded check (the replay band) or the visitor's own check, run just now (the
live band). The form and a check under way are drawn here.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from . import __version__, pages
from .replay_pages import model_words
from .server import CaseFile, Config
from .viewer import esc, meta_line, verdict_line

REPO = "https://github.com/gb369rtl/trajectory-gate"
SITE = "https://gb369rtl.github.io/trajectory-gate/"
CONSOLE = "https://console.anthropic.com/"
KEY_LINE = "Used only for this session, sent only to Anthropic, never stored or logged."
LOST = ("This check is no longer here. A check is kept in memory for 30 minutes after it was last opened, this small "
        "server stops when nobody is using it, and it keeps only the 100 checks opened most recently, so a check is lost "
        "when any of those happens. Nothing you gave was kept. Start a new one.")
IDLE = {"state": "idle", "total": 0, "decided": 0, "started_at": None, "message": "", "cases": []}


def _footer() -> str:
    return (f"<span>trajectory-gate {__version__}</span><a href='/'>Try it</a><a href='{SITE}'>About, and recorded runs</a>"
            f"<a href='{REPO}'>repository</a><a href='/healthz'>health</a>")


def live_band(text: str) -> str:
    return (f"<div class='live-band' role='note'><p><span><span class='aspect' aria-hidden='true'></span>{text}</span>"
            "<a href='/'>Try it</a></p></div>")


def recorded_band(text: str) -> str:
    return f"<div class='replay-band' role='note'><p><span>{text}</span><a href='/'>Run a check yourself</a></p></div>"


def _href(prefix: str):
    def href(path: str) -> str:
        if path.startswith("/static/") or path == "/healthz":
            return path
        return prefix + ("/" if path == "/" else path)

    return href


def _when(stamp: str | None) -> str:
    return (stamp or "")[:16].replace("T", " ") + " UTC" if stamp else ""


def _model_text(model: dict[str, Any]) -> str:
    return model_words(model) + (", on your key" if model.get("key") else "")


def _form_link(set_name: str, build: str, words: str) -> str:
    return f"<a class='btn' href='/?set={esc(set_name)}&amp;build={esc(build)}#run'>{esc(words)}</a>"


# ---- the serve pages, framed for the try-it ----------------------------------------

def bundled_view(b: Any, case_set: Any, cases: list[CaseFile], record: dict[str, Any]) -> pages.View:
    model = record["model"]
    build = {"trajectory_gate.sample.drifted": "drifted", "trajectory_gate.sample.wobbly": "wobbly",
                                                         "trajectory_gate.sample.chatty": "chatty"}.get(record["agent"], "unchanged")
    band = recorded_band(f"<b>Bundled report</b>, a check recorded {esc(record['finished_at'][:10])} on {model_words(model)}: "
                         "not run by you, and not live.")
    panel = ("<div class='run'>" + _form_link(case_set.name, build, "Run this check now")
             + "<p class='run-state'>A real check, recorded and shipped with this app. Run the same build now, on the "
             + ("stand-in with no key." if model.get("stand_in") else "stand-in or with your own key.") + "</p></div>")
    cfg = Config(Path(case_set.cases), Path(b.report), model=model)
    replay = pages.Replay(band=band, run_note="", footer=_footer(), panel=panel, home="/")
    return pages.View(cfg=cfg, cases=cases, record=record, record_error=None, run=IDLE, href=_href(f"/reports/{b.name}"), replay=replay)


def set_view(case_set: Any, cases: list[CaseFile]) -> pages.View:
    with_model = (cases[0].recording.model if cases and cases[0].recording else {}) or {}
    stand_in = not case_set.on_key
    model = ({"provider": "scripted", "model": "policy-bot", "stand_in": True} if stand_in
             else {"provider": "anthropic", "model": case_set.recorded_with, "stand_in": False})
    recorded = model_words(model) if stand_in else model_words({**model, "model": with_model.get("request_model") or case_set.recorded_with})
    band = recorded_band(f"<b>Approved recordings</b>, made with {recorded}: what every check of these cases replays.")
    panel = ("<div class='run'>" + _form_link(case_set.name, "unchanged", "Run a check of these")
             + f"<p class='run-state'>{esc(case_set.about)} No check of them has run in this view; run one now.</p></div>")
    cfg = Config(Path(case_set.cases), Path(case_set.cases), model=model)
    replay = pages.Replay(band=band, run_note="", footer=_footer(), panel=panel, home="/")
    return pages.View(cfg=cfg, cases=cases, record=None, record_error=None, run=IDLE, href=_href(f"/sets/{case_set.name}"), replay=replay)


def run_view(run: Any, case_set: Any, cases: list[CaseFile], limits: Any) -> pages.View:
    model = run.choice.model_record()
    started = _when(run.started_at)
    band = live_band(f"<b>Your check</b>, started {esc(started)} on {_model_text(model)}: live, run for you now, not a recording. "
                     f"It is deleted {limits.idle_minutes} minutes after you last open it.")
    spent = (run.spend or {}).get("text") if run.choice.on_key else "On the stand-in: no model was called and nothing was spent."
    panel = ("<div class='run'><a class='btn' href='/#run'>Run another check</a>"
             f"<p class='run-state'>{esc(spent or '')}</p></div>")
    if run.choice.cases:
        shown = [c for c in cases if c.name in run.choice.cases]
    else:
        shown = cases
    cfg = Config(Path(case_set.cases), Path(case_set.cases), model=model)
    replay = pages.Replay(band=band, run_note="", footer=_footer(), panel=panel, home="/")
    return pages.View(cfg=cfg, cases=shown, record=run.record, record_error=None, run=run.snapshot(), href=_href(f"/runs/{run.id}"), replay=replay)


WORD = {"pass": "passed", "fail": "failed", "inconclusive": "inconclusive", "error": "error", "deviated": "deviated"}


def run_page(v: pages.View, run: Any, limits: Any) -> str:
    """A visitor's check while it runs, or after it stopped without a report."""
    snap, choice = v.run, run.choice
    state = snap["state"]
    model = choice.model_record()
    from .public import BUILDS, SETS

    facts = meta_line(f"started {_when(run.started_at)}", f"{len(v.cases)} cases: {SETS[choice.set].short}",
                      "with the sample rules" if choice.rules == "sample" else "route comparison only",
                      f"cap ${choice.cap_usd:.2f}" if choice.on_key else "no key, nothing spent")
    if state in ("running", "stopping"):
        title = "Running: " + BUILDS[choice.build].noun
        spent = (run.spend or {}).get("text") or ("Nothing spent yet." if choice.on_key else "On the stand-in: no model is called, nothing is spent.")
        rail = "".join(f'<li class="{esc(c["status"])}" title="{esc(c["case"])}"></li>' for c in snap["cases"])
        rail += "<li></li>" * max((snap["total"] or 0) - len(snap["cases"]), 0)
        panel = (
            f"<div class='run' data-run data-running='true' data-events='/api/runs/{esc(run.id)}/events' "
            f"data-stop='/api/runs/{esc(run.id)}/stop' data-lost='/api/runs/{esc(run.id)}' data-end='reload'>"
            "<button type='button' class='btn quiet' data-action='stop'>Stop</button>"
            f"<p class='run-state' role='status' aria-live='polite'>Running: {snap['decided']} of {snap['total'] or len(v.cases)} cases decided.</p>"
            f"<p class='spend' data-spend aria-live='polite'>{esc(spent)}</p>"
            f"<ol class='rail' aria-hidden='true'>{rail}</ol></div>")
        lines = ("<h2>The report appears here when every case is decided</h2>"
                 "<p>Each case is replayed at least 5 times with its tools answered from the recording; a case that deviates from "
                 "its baseline is re-run, up to 30 times, until its verdict is settled. Then Holm's correction is applied across the "
                 f"cases and the report opens. A check still running after {limits.check_seconds // 60} minutes is stopped.</p>")
    else:
        title = "The check could not finish" if state == "error" else "Check stopped"
        panel = ("<div class='run'><a class='btn' href='/#run'>Run another check</a>"
                 f"<p class='run-state' role='status'>{esc(snap['message'])}</p></div>")
        decided = "".join(f"<tr><td class='case'>{esc(c['case'])}</td><td class='num'>{c['repeats'] - c['deviations']} of {c['repeats']}</td>"
                          f"<td class='result {esc(c['status'])}'>{esc(WORD.get(c['status'], c['status']))}</td></tr>" for c in snap["cases"])
        lines = ("<h2>What was decided before it stopped</h2>" + (
            "<div class='table-scroll'><table><thead><tr><th scope='col'>Case</th><th scope='col' class='num'>Runs matching</th>"
            f"<th scope='col'>Before Holm's correction</th></tr></thead><tbody>{decided}</tbody></table></div>" if decided
            else "<p>No case was decided.</p>"))
        if run.spend and choice.on_key:
            lines += f"<p class='after'>{esc(run.spend['text'])}</p>"
    head = (f"<section class='head'><p class='crumb'><a href='/'>Try it</a> <span aria-hidden='true'>/</span> your check</p>"
            f"<h1>{esc(title)}</h1><p class='sub'>{facts}</p><p class='sub'>On {_model_text(model)}</p>{panel}</section>")
    return pages.frame(v, title, head + pages.timetable(v) + f"<section class='lines' aria-label='Results'>{lines}</section>", active="check")


# ---- the try-it's own pages ---------------------------------------------------------------

def frame(title: str, body: str, *, band: str, kind: str = "") -> str:
    nav = (f"<a href='/' aria-current='page'>Try it</a><a href='{SITE}ci/'>Add it to your CI</a>"
           f"<a href='{SITE}#recorded'>Recorded runs</a><a href='{REPO}'>Repository</a>")
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{esc(title)} · Trajectory Gate</title>"
        "<link rel='preload' href='/static/fonts/overpass.woff2' as='font' type='font/woff2' crossorigin>"
        "<link rel='stylesheet' href='/static/theme.css'><link rel='stylesheet' href='/static/app.css'>"
        f"<link rel='stylesheet' href='/static/try.css'>{pages.FAVICON}"
        "</head><body><a class='skip' href='#main'>Skip to the content</a>"
        f"{band}<header class='bar'><div class='bar-in'><a class='mark' href='/'>Trajectory Gate</a>"
        f"<nav aria-label='Pages'>{nav}</nav></div></header>"
        f"<main id='main' class='grid {kind}'>{body}</main>"
        f"<footer class='foot'>{_footer()}</footer>"
        "<script src='/static/app.js' defer></script><script src='/static/try.js' defer></script></body></html>"
    )


def _radio(group: str, value: str, title: str, about: str, *, checked: bool = False, extra: str = "") -> str:
    ident = f"{group}-{value}"
    return (f"<div class='option'{extra}><input type='radio' name='{group}' id='{ident}' value='{esc(value)}'{' checked' if checked else ''} "
            f"aria-describedby='{ident}-about'><label for='{ident}'>{title}</label>"
            f"<p class='hint' id='{ident}-about'>{about}</p></div>")


@cache
def _baseline(recording: str) -> str:
    """'7/30': the deviations in the calibration runs a case's rules file records, or '' when it has none."""
    path = Path(recording).with_name(Path(recording).stem + ".rules.yaml")
    if not path.exists():
        return ""
    b = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("baseline") or {}
    return f"{b['deviations']}/{b['runs']}" if b else ""


def home(*, limits: Any, reports: dict[str, dict[str, Any]], cases: dict[str, list[CaseFile]], basis: dict[str, Any]) -> str:
    from .public import BUILDS, DEFAULT_MODEL, MODELS, REPORTS, SETS, STAND_IN

    builds = "".join(_radio("build", b.name, esc(b.title),
                            esc(b.description[:1].upper() + b.description[1:]) + "." + (" Shown on the stand-in only." if b.stand_in_only else ""),
                            checked=b.name == "unchanged", extra=" data-on='stand-in'" if b.stand_in_only else "")
                     for b in BUILDS.values())
    rules = (
        _radio("rules", "route", "Route only",
               "Every case is judged on its tool-call route against its approved recording, and on the rules in its own file.", checked=True)
        + _radio("rules", "sample", "Plus the sample rules",
                 "Refunds over 100 must not be issued without approval (an argument rule), on the stand-in and on your key. "
                 "On the stand-in also two budgets: tool calls and model turns may rise at most 10% over the approved recording. "
                 "The budgets are not offered on your key: the Haiku recordings were calibrated before budgets existed. "
                 "The rules are bundled files, not yours to send."))
    models = (
        _radio("mode", STAND_IN, "The stand-in, no key",
               "<span class='mono'>policy-bot</span>: a rule-based stand-in for a model, not a real one. It shows how the gate "
               "works, in seconds and for nothing.", checked=True)
        + _radio("mode", "key", "Claude, on your own Anthropic key",
                 "The model runs for real and Anthropic bills your key for its tokens; the tools still cost nothing.")
        + "<div class='key-panel' id='key-panel' hidden>"
        "<div class='field'><label for='key'>Your Anthropic API key</label>"
        "<input type='password' id='key' name='key' autocomplete='off' spellcheck='false' aria-describedby='key-about'>"
        f"<p class='hint' id='key-about'>{KEY_LINE} <a href='{CONSOLE}'>Get a key at console.anthropic.com</a>.</p>"
        "<p><button type='button' class='btn quiet small' id='forget'>Forget the key</button></p></div>"
        "<div class='field-row'><div class='field'><label for='model'>Model</label><select id='model' name='model'>"
        + "".join(f"<option value='{m}'{' selected' if m == DEFAULT_MODEL else ''}>{esc(name)}</option>" for m, name in MODELS.items())
        + "</select><p class='hint'>The cases were recorded and calibrated with Haiku 5.5; another model is judged against "
        "Haiku's baselines, and the report says so.</p></div>"
        f"<div class='field'><label for='cap'>Cap, in US dollars</label><input type='number' id='cap' name='cap' value='{limits.cap_usd:.2f}' "
        f"min='{limits.cap_min_usd:.2f}' max='{limits.cap_max_usd:.2f}' step='0.01' inputmode='decimal' aria-describedby='cap-about'>"
        f"<p class='hint' id='cap-about'>The check stops before a call could pass it. From ${limits.cap_min_usd:.2f} to "
        f"${limits.cap_max_usd:.2f}.</p></div></div></div>")
    sets = []
    for s in SETS.values():
        mine = cases[s.name]
        on = "key" if s.on_key else STAND_IN
        about = esc(s.about)
        picker = ""
        if s.on_key:
            boxes = []
            for c in mine:
                base = _baseline(str(c.path))
                boxes.append(f"<li><input type='checkbox' name='case-{s.name}' id='case-{s.name}-{esc(c.name)}' value='{esc(c.name)}'>"
                             f"<label for='case-{s.name}-{esc(c.name)}'><span class='mono'>{esc(c.name)}</span>"
                             + (f"<span class='bl' title='baseline: deviations in calibration runs'>{base}</span>" if base else "")
                             + "</label></li>")
            picker = (f"<fieldset class='cases' id='cases-{s.name}' hidden><legend>Choose up to {limits.key_cases} cases "
                      "<span class='hint'>(baseline: how many of 30 calibration runs left the route)</span></legend>"
                      f"<ul>{''.join(boxes)}</ul></fieldset>")
        sets.append(_radio("set", s.name, esc(s.title), about + f" <a href='/sets/{s.name}/recordings'>The recordings</a>.",
                           checked=s.name == "support-desk", extra=f" data-on='{on}'") + picker)
    data = {"sets": {s.name: {"on": "key" if s.on_key else STAND_IN, "cases": [c.name for c in cases[s.name]]} for s in SETS.values()},
            "keyCases": limits.key_cases, "capMin": limits.cap_min_usd, "capMax": limits.cap_max_usd, "basis": basis,
            "standIn": STAND_IN, "models": MODELS,
            "defaults": {"haiku-four": [c.name for c in cases["haiku-four"]],
                         "study": ["refund-partial-small", "refund-typo", "cancel-placed", "address-placed", "status-shipped"]}}
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    form = (
        "<form id='try-form' class='try-form' novalidate>"
        f"<fieldset class='choice' id='builds'><legend>1. Build</legend>{builds}</fieldset>"
        f"<fieldset class='choice'><legend>2. Model</legend>{models}</fieldset>"
        f"<fieldset class='choice' id='sets'><legend>3. Cases</legend>{''.join(sets)}</fieldset>"
        f"<fieldset class='choice' id='rules'><legend>4. Rules</legend>{rules}</fieldset>"
        "<p class='estimate' id='estimate' aria-live='polite'>Every case of the set, at least 5 replays each, on the stand-in: "
        "no model is called and nothing is spent.</p>"
        "<div class='run'><button type='submit' class='btn' id='start'>Run check</button>"
        "<p class='run-state' id='start-state' role='status' aria-live='polite'></p></div>"
        f"<p class='hint limits'>Limits here: {limits.concurrent_checks} checks at once on this server; {limits.checks_per_hour} checks "
        f"an hour from one address; a check stops after {limits.check_seconds // 60} minutes; on your key, up to {limits.key_cases} "
        f"cases and a cap of at most ${limits.cap_max_usd:.2f}. Nothing to upload: the app runs only the sample cases. A check is "
        f"deleted {limits.idle_minutes} minutes after you last open it.</p>"
        "</form><noscript><p class='note'>Running a check needs JavaScript. The reports and recordings work without it.</p></noscript>"
        f"<script type='application/json' id='try-data'>{blob}</script>")

    def report_item(name: str) -> str:
        r, b = reports[name], REPORTS[name]
        return (f"<li><h3><a href='/reports/{name}/'>{esc(b.title)}</a></h3>"
                f"<p class='sub'>{meta_line(r['finished_at'][:10], verdict_line(r))}</p></li>")

    side = (
        "<aside class='try-side' aria-label='Recorded'>"
        "<section><h2>Bundled reports</h2><p class='hint'>Real checks, recorded and shipped with the app: not live.</p>"
        f"<ol class='plain'>{''.join(report_item(n) for n in REPORTS)}</ol></section>"
        "<section><h2>Your checks in this tab</h2><ol class='plain' id='mine'></ol>"
        "<p class='hint' id='mine-none'>None yet. Each check you start is listed here until you close the tab.</p></section>"
        "</aside>")
    head = ("<section class='head'><h1>Try the gate</h1>"
            "<p class='lede'>Replay the sample support-desk agent against its approved recordings, every tool answered from the "
            "recording, and see whether a build leaves the approved route, and where.</p>"
            f"<p class='sub'>The same app as <code>tg serve</code>, hosted. <a href='{SITE}'>What the gate is, and recorded runs</a>; "
            f"<a href='{SITE}ci/'>add it to your own CI</a>.</p></section>")
    band = live_band("<b>Live</b>: checks run here, now: on the rule-based stand-in with no key, or on Claude with your own key.")
    return frame("Try it", head + f"<section class='try-run' id='run' aria-labelledby='run-h'><h2 id='run-h'>Run a check</h2>{form}</section>"
                 + side, band=band, kind="try")


def lost(limits: Any) -> str:
    body = ("<section class='head'><h1>This check is no longer here</h1>"
            f"<p class='lede'>{esc(LOST)}</p><div class='run'><a class='btn' href='/#run'>Start a new check</a></div></section>")
    return frame("Check not found", body, band=live_band("<b>Live</b>: the hosted try-it."))


def missing(text: str) -> str:
    body = f"<section class='head'><h1>Not found</h1><p class='lede'>{esc(text)}</p><p><a href='/'>Back to Try it</a></p></section>"
    return frame("Not found", body, band=live_band("<b>Live</b>: the hosted try-it."))
