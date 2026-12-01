"""The HTML pages of `tg serve`, in the Interlocking theme.

Server-rendered; a small script (static/app.js) links the same step across
lines on hover and runs the check with live progress. The route diagram is the
one the static report draws (viewer.route_svg).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import __version__
from .rules import Rules
from .viewer import (
    QUARANTINE_TAG,
    STATE_WORD,
    args_text,
    budget_html,
    code_html,
    csp_meta,
    diff_lines,
    esc,
    flaky_table,
    legend,
    meta_line,
    model_text,
    notes_html,
    replays_text,
    ordered,
    result_word,
    route_svg,
    slug,
    verdict_line,
    when_text,
)

RULE_GLYPH = {"exact": ("■", "must match exactly"), "ignore": ("–", "ignored")}
COMPARE_TEXT = {
    "strict": "the same turns in the same order; calls within one turn in any order",
    "unordered": "the same calls, in any order",
    "superset": "every approved call is made; extra calls are allowed",
    "subset": "no call beyond the approved ones",
    "in_order": "the approved calls in order, with extras allowed between",
}


def same_path(path: str) -> str:
    return path


@dataclass
class Replay:
    """A static copy of the pages (tg replay-pages): what each page says in place of the live parts."""

    band: str      # the label band at the top of every page (HTML)
    run_note: str  # replaces the Run check panel's state line (HTML)
    footer: str    # the footer's contents (HTML)
    notes: dict[str, str] = field(default_factory=dict)  # what a page shows, said under its heading: "/", "/flaky", "/cases/<case>"
    csp: bool = False  # carry the Content-Security-Policy as a <meta> element (a static site cannot send headers)
    panel: str | None = None  # replaces the Run check panel (HTML): the hosted try-it's own, live or a link to its form
    home: str | None = None  # where the wordmark leads, when that is not the page's own check


def _replay_note(v: View, page: str) -> str:
    note = v.replay.notes.get(page) if v.replay else None
    return f"<p class='note replay-note'>{note}</p>" if note else ""


@dataclass
class View:
    cfg: Any
    cases: list[Any]
    record: dict[str, Any] | None
    record_error: str | None
    run: dict[str, Any]
    # Maps a route of tg serve (/cases/x, /static/theme.css) to the link written in the page;
    # the replay pages make each one a relative file path, since they are served under a subfolder.
    href: Callable[[str], str] = same_path
    replay: Replay | None = None

    def result(self, case: str) -> dict[str, Any] | None:
        return next((c for c in (self.record or {}).get("cases", []) if c["case"] == case), None)


# ---- the frame ------------------------------------------------------------

# A signal aspect: yellow, cased in ink.
FAVICON = ("<link rel='icon' href='data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 16 16%22%3E"
           "%3Crect x=%224%22 y=%221%22 width=%228%22 height=%2211%22 fill=%22%23FFC400%22 stroke=%22%230E1012%22 stroke-width=%222%22/%3E%3C/svg%3E'>")


def _model_bar(v: View) -> str:
    cfg = v.cfg
    if cfg.agent_error and not cfg.model:
        return '<p class="model"><span class="k">Model</span> not available</p>'
    m = cfg.model
    name = esc(m.get("model", "unknown")) if m.get("stand_in") else esc(f"{m.get('provider')}:{m.get('model')}")
    tag = ' <span class="tag">stand-in</span>' if m.get("stand_in") else ""
    return f'<p class="model"><span class="k">Model</span> <span class="mono">{name}</span>{tag}</p>'


def _notice(v: View) -> str:
    cfg = v.cfg
    if cfg.agent_error:
        return f'<p class="notice" role="alert"><b>The check cannot run.</b> {esc(cfg.agent_error)}</p>'
    if cfg.model.get("stand_in"):
        why = f" because {esc(cfg.stand_in_reason)}" if cfg.stand_in_reason else ""
        return (f'<p class="notice"><b>Stand-in model.</b> Checks run from this page use <span class="mono">{esc(cfg.model.get("model"))}</span>, '
                f"a rule-based stand-in for a model{why}. It shows how the gate works; it is not a test of a real model. "
                "Set a provider key (or TG_MODEL) and restart to replay with one.</p>")
    return ""


def frame(v: View, title: str, body: str, *, active: str, kind: str = "") -> str:
    nav = "".join(
        f'<a href="{esc(v.href(href))}"{" aria-current=\"page\"" if active == key else ""}>{label}</a>'
        for key, href, label in (("check", "/", "Check"), ("recordings", "/recordings", "Recordings"), ("flaky", "/flaky", "Flaky cases"))
    )
    replay = v.replay
    foot = replay.footer if replay else (
        f"<span>trajectory-gate {__version__}</span>"
        f"<span>cases: <span class='mono'>{esc(v.cfg.cases_dir)}</span></span>"
        f"<span>report: <span class='mono'>{esc(v.cfg.report_dir)}</span></span>"
        f"<a href='{esc(v.href('/healthz'))}'>health</a>")
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        + (csp_meta() if replay and replay.csp else "")
        + f"<title>{esc(title)} · Trajectory Gate</title>"
        f"<link rel='preload' href='{esc(v.href('/static/fonts/overpass.woff2'))}' as='font' type='font/woff2' crossorigin>"
        f"<link rel='stylesheet' href='{esc(v.href('/static/theme.css'))}'><link rel='stylesheet' href='{esc(v.href('/static/app.css'))}'>"
        f"{FAVICON}"
        "</head><body>"
        "<a class='skip' href='#main'>Skip to the content</a>"
        + (replay.band if replay else "")
        + "<header class='bar'><div class='bar-in'>"
        f"<a class='mark' href='{esc(replay.home if replay and replay.home else v.href('/'))}'>Trajectory Gate</a>"
        f"<nav aria-label='Pages'>{nav}</nav>{_model_bar(v)}"
        f"</div>{'' if replay else _notice(v)}</header>"
        f"<main id='main' class='grid{' ' + kind if kind else ''}'>{body}</main>"
        f"<footer class='foot'>{foot}</footer>"
        f"<script src='{esc(v.href('/static/app.js'))}' defer></script></body></html>"
    )


# ---- shared pieces --------------------------------------------------------

def timetable(v: View, current: str | None = None) -> str:
    """Case | runs matching | result. Failing cases first; a failing case links straight to its divergence."""
    checked = {c["case"]: c for c in (v.record or {}).get("cases", [])}
    names = [c["case"] for c in ordered(v.record)] if v.record else []
    names += sorted(c.name for c in v.cases if c.name not in checked)
    if not names:
        return ""
    rows = []
    for name in names:
        r = checked.get(name)
        href = esc(v.href(f"/cases/{name}")) + ("#diverge" if r and r.get("divergence") else "")
        cur = ' aria-current="page"' if name == current else ""
        if r is None:
            runs, result = "–", '<td class="result none">not checked</td>'
        else:
            runs = f'{r["repeats"] - r["deviations"]} of {r["repeats"]}' if r["repeats"] else "–"
            tag = QUARANTINE_TAG if r.get("quarantined") else ""
            result = f'<td class="result {r["status"]}">{result_word(r["status"])}{tag}</td>'
        rows.append(f'<tr{cur}><td class="case"><a href="{href}">{esc(name)}</a></td><td class="num">{runs}</td>{result}</tr>')
    return ("<section class='timetable' aria-label='Cases'><table><thead><tr><th scope='col'>Case</th>"
            "<th scope='col' class='num'>Runs matching</th><th scope='col'>Result</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></section>")


def _aspect() -> str:
    return '<svg class="glyph" width="14" height="18" viewBox="0 0 14 18" aria-hidden="true"><rect x="1" y="1" width="12" height="16" fill="#FFC400" stroke="#0E1012" stroke-width="2"/></svg>'


def run_panel(v: View) -> str:
    cfg, run = v.cfg, v.run
    n = len(v.cases)
    state = run["state"]
    running = state in ("running", "stopping")
    not_ready = cfg.agent_error or (None if n else f"There are no recordings in {cfg.cases_dir} to replay.")
    if running:
        text = f"Running: {run['decided']} of {run['total'] or n} cases decided."
    elif state == "stopped" or state == "error":
        text = run["message"]
    elif not_ready:
        text = not_ready
    else:
        model = cfg.model.get("model") if cfg.model.get("stand_in") else f"{cfg.model.get('provider')}:{cfg.model.get('model')}"
        stand_in = ", the stand-in" if cfg.model.get("stand_in") else ""
        text = (f"Replays each of the {n} recordings at least 5 times with {model}{stand_in} (up to 30 for a case that deviates from "
                f"its baseline, stopping once its verdict is settled), tools answered from the recording, then writes the report to {cfg.report_dir}.")
    rail = "".join(f'<li class="{esc(c["status"])}" title="{esc(c["case"])}"></li>' for c in run["cases"])
    rail += "<li></li>" * max((run["total"] or 0) - len(run["cases"]), 0)
    if v.replay and v.replay.panel is not None:
        return v.replay.panel
    if v.replay:  # a static copy: the button is shown as it was, but cannot run anything
        return ('<div class="run">'
                '<button type="button" class="btn" disabled>Run check</button>'
                f'<p class="run-state">{v.replay.run_note}</p></div>')
    return (
        f'<div class="run" data-run data-running="{"true" if running else "false"}">'
        f'<button type="button" class="btn" data-action="run"{" disabled" if (running or not_ready) else ""}>Run check</button>'
        f'<button type="button" class="btn quiet" data-action="stop"{"" if running else " hidden"}>Stop</button>'
        f'<p class="run-state" role="status" aria-live="polite">{esc(text)}</p>'
        f'<ol class="rail" aria-hidden="true"{"" if running else " hidden"}>{rail}</ol>'
        "</div>"
    )


# ---- pages ----------------------------------------------------------------

def overview(v: View) -> str:
    cfg, record = v.cfg, v.record
    if record:
        title = f"Check {verdict_line(record)}"
        sub = meta_line(when_text(record), record.get("agent_description") or record.get("agent"), model_text(record),
                        replays_text(record), f"alpha {record['alpha']}")
    elif not v.cases:
        title, sub = "No recordings yet", meta_line(f"cases folder {cfg.cases_dir}")
    else:
        title, sub = "No check has run yet", meta_line(f"{len(v.cases)} recordings in {cfg.cases_dir}")
    stale, note = [c for c in (record or {}).get("cases", []) if c.get("model_mismatch")], ""
    if stale:
        m = stale[0]["model_mismatch"]
        note = (f"<p class='note'><b>Baselines from another model.</b> {len(stale)} of {len(record['cases'])} cases were judged against "
                f"baselines measured on <span class='mono'>{esc(m['baseline'])}</span>; this check used <span class='mono'>{esc(m['now'])}</span>. "
                "Their rates may not hold for this model: recalibrate with <code>tg calibrate</code>.</p>")
    head = f"<section class='head'><h1>{esc(title)}</h1><p class='sub'>{sub}</p>{note}{_replay_note(v, '/')}{run_panel(v)}</section>"

    if v.record_error:
        lines = f"<h2>The last report could not be read</h2><p>{esc(v.record_error)}</p>"
    elif not v.cases and not record:
        lines = ("<h2>Nothing to check</h2>"
                 f"<p>There are no recordings in <span class='mono'>{esc(cfg.cases_dir)}</span>. A recording is one approved run of "
                 "your agent, reviewed like code. Make them with <code>tg record --cases "
                 f"{esc(cfg.cases_dir)}</code>, or put an example and a rules file in place with <code>tg init</code>.</p>")
    elif not record:
        lines = ("<h2>Run the check to see where runs drift</h2>"
                 "<p>Each recording is replayed with every tool answered from the file, so nothing reaches a network or a database. "
                 "The report shows, for every case, the approved route against the routes the runs took, and where a run left it.</p>"
                 f"<p>From a terminal: <code>tg check --cases {esc(cfg.cases_dir)} --report-dir {esc(cfg.report_dir)}</code></p>")
    else:
        failing = [c for c in ordered(record) if c["status"] in ("fail", "error")]
        undecided = [c for c in ordered(record) if c["status"] == "inconclusive"]
        if not failing and not undecided:
            lines = (f"<h2>Every case followed its approved route</h2><p>{record['counts']['replays']} replays across "
                     f"{record['counts']['cases']} cases. Open a case to see its recording, its rules and its runs.</p>"
                     f"{route_families(record, v.href)}<p class='after'><a href='{esc(v.href('/report.html'))}'>The full report as one file</a>, as uploaded by CI.</p>")
        else:
            sections = []
            if failing:
                sections.append(f"<h2>Where the failing cases left the route</h2>{legend(failing + undecided)}{''.join(_drift_block(v, c) for c in failing)}")
            if undecided:
                sections.append(
                    "<h2 class='undecided-h'>Cases the runs could not decide</h2>"
                    "<p class='after-h'>Each deviated more than its baseline, but too little to call a regression with the runs allowed. "
                    "They do not fail the check. Re-run it, give the case looser rules, or recalibrate if its baseline is out of date.</p>"
                    + ("" if failing else legend(undecided)) + "".join(_drift_block(v, c, reason=True) for c in undecided))
            lines = "".join(sections) + f"<p class='after'><a href='{esc(v.href('/report.html'))}'>The full report as one file</a>, as uploaded by CI.</p>"
    return frame(v, title, head + timetable(v) + f"<section class='lines' aria-label='Results'>{lines}</section>", active="check")


def _drift_block(v: View, c: dict[str, Any], *, reason: bool = False) -> str:
    """One case on the overview: where its runs left the route, and the line of the first run that did."""
    where = c.get("divergence")
    text = where["text"] if where else c["reason"]
    diagram = route_svg(c, ids=False, only=where["route"]) if where else ""
    why = f"<p class='why-small'>{esc(c['reason'])}</p>" if reason and where and c["reason"] else ""
    return (f"<article class='drift'><h3><a href='{esc(v.href('/cases/' + c['case']))}#diverge'>{esc(c['case'])}</a>"
            f"<span class='state {c['status']}'>{STATE_WORD[c['status']]}</span></h3>"
            f"<p>{esc(text)}</p>{why}{diagram}</article>")


def route_families(record: dict[str, Any], href: Callable[[str], str] = same_path) -> str:
    """The distinct approved routes in a check and the cases that share each, most common first."""
    families: dict[tuple[str, ...], list[str]] = {}
    for c in record["cases"]:
        families.setdefault(tuple(s["tool"] for s in c["approved"]), []).append(c["case"])
    rows = "".join(
        f"<tr><td class='route-text mono'>{' ─ '.join(esc(t) for t in route) or 'no tool calls'}</td><td class='num'>{len(names)}</td>"
        f"<td>{', '.join(f'<a href=\'{esc(href("/cases/" + n))}\'>{esc(n)}</a>' for n in names)}</td></tr>"
        for route, names in sorted(families.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    )
    return ("<h3 class='families-h'>The approved routes</h3><div class='table-scroll'><table class='families'><thead><tr><th scope='col'>Route</th>"
            f"<th scope='col' class='num'>Cases</th><th scope='col'>Which</th></tr></thead><tbody>{rows}</tbody></table></div>")


def recordings(v: View) -> str:
    cfg = v.cfg
    head = (f"<section class='head'><h1>Recordings</h1><p class='sub'>{meta_line(f'{len(v.cases)} in {cfg.cases_dir}', 'each is one approved run, reviewed like code')}</p>"
            f"{_replay_note(v, '/recordings')}</section>")
    if not v.cases:
        body = (f"<section class='wide'><p>There are no recordings in <span class='mono'>{esc(cfg.cases_dir)}</span>. "
                f"Make them with <code>tg record --cases {esc(cfg.cases_dir)}</code>, or start from an example with <code>tg init</code>.</p></section>")
        return frame(v, "Recordings", head + body, active="recordings")
    rows = []
    for c in v.cases:
        r = v.result(c.name)
        result = f'<td class="result {r["status"]}">{result_word(r["status"])}</td>' if r else '<td class="result none">not checked</td>'
        if c.recording is None:
            rows.append(f'<tr><td class="case">{esc(c.name)}</td><td class="num">–</td><td class="error" colspan="2">cannot be read: {esc(c.error)}</td>{result}</tr>')
            continue
        rec = c.recording
        route = _route_text(rec) or "<span class='none'>no tool calls</span>"
        recorded = (rec.source.get("recorded_at") or "")[:10]
        rows.append(f'<tr><td class="case"><a href="{esc(v.href("/cases/" + c.name))}">{esc(c.name)}</a></td><td class="num">{len(rec.calls)}</td>'
                    f'<td class="route-text mono">{route}</td><td class="when">{esc(recorded)}</td>{result}</tr>')
    table = ("<section class='wide'><div class='table-scroll'><table class='recs'><thead><tr><th scope='col'>Case</th><th scope='col' class='num'>Steps</th>"
             "<th scope='col'>Approved route</th><th scope='col'>Recorded</th><th scope='col'>Last check</th></tr></thead>"
             f"<tbody>{''.join(rows)}</tbody></table></div></section>")
    return frame(v, "Recordings", head + table, active="recordings")


def _route_text(rec: Any) -> str:
    """lookup_order ─ check_policy │ update_address: │ where the user spoke again."""
    out, previous = [], None
    for call in rec.calls:
        if previous is not None and call.user_turn != previous:
            out.append("│")
        out.append(esc(call.tool))
        previous = call.user_turn
    return " ─ ".join(out).replace(" ─ │ ─ ", " │ ")


def _flat(args: dict[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    out = []
    for k, val in (args or {}).items():
        if isinstance(val, dict) and val:
            out += _flat(val, f"{prefix}{k}.")
        else:
            out.append((f"{prefix}{k}", val))
    return out


def _rule_glyph(rules: Rules | None, tool: str, path: str) -> tuple[str, str]:
    rule = rules.rule_for(tool, path) if rules else "exact"
    if isinstance(rule, str) and rule in RULE_GLYPH:
        return RULE_GLYPH[rule]
    if isinstance(rule, dict):
        kind, value = next(iter(rule.items()))
        return "□", f"may vary: {kind} {value}"
    return "□", f"may vary: {rule}"


def _steps(rec: Any, rules: Rules | None, *, user_turn: int | None = None, start: int = 0) -> str:
    """The recorded calls as numbered steps; in a conversation, those of one user turn (numbering runs on from `start`)."""
    items = []
    n = start
    for turn in rec.turns:
        if user_turn is not None and turn.user_turn != user_turn:
            continue
        for call in turn.calls:
            n += 1
            fields = []
            for path, value in _flat(call.arguments):
                glyph, meaning = _rule_glyph(rules, call.tool, path)
                fields.append(f'<li><span class="rg" title="{esc(meaning)}" aria-label="{esc(meaning)}">{glyph}</span>'
                              f'<span class="f">{esc(path)}</span> <span class="v">{esc(json.dumps(value, ensure_ascii=False))}</span></li>')
            outcome = (f"<details><summary>result</summary><pre class='json'>{esc(args_text(call.result) if isinstance(call.result, dict) else str(call.result))}</pre></details>"
                       if call.status == "ok" else f"<p class='error'>error: {esc((call.error or {}).get('message', ''))}</p>")
            if call.served == "fault":
                outcome += "<p class='fault-note'>A fault the case's rules inject at this call, on every replay too.</p>"
            items.append(f'<li id="step-{n}"><span class="n">{n}</span><div><p class="tool"><span class="mono">{esc(call.tool)}</span>'
                         f'<span class="turn">{"model turn" if user_turn is not None else "turn"} {turn.turn}</span></p><ul class="args">{"".join(fields) or "<li>no arguments</li>"}</ul>{outcome}</div></li>')
    if items:
        return f"<ol class='steps' start='{start + 1}'>{''.join(items)}</ol>"
    return "<p>No tool calls in this turn.</p>" if user_turn is not None else "<p>The approved run made no tool calls.</p>"


def _conversation(rec: Any, rules: Rules | None) -> str:
    """Each user message, the calls made to answer it, and the reply, in order."""
    parts, start = [], 0
    replies = rec.replies or [""] * (len(rec.inputs) - 1) + [rec.output_text]
    for n, (said, reply) in enumerate(zip(rec.inputs, replies, strict=False), start=1):
        parts.append(f"<div class='user-turn-block'><p class='label'>User, turn {n}</p><blockquote>{esc(said)}</blockquote>"
                     f"{_steps(rec, rules, user_turn=n, start=start)}"
                     f"<p class='label'>Reply</p><blockquote>{esc(reply) or '<span class=none>no answer</span>'}</blockquote></div>")
        start += sum(len(t.calls) for t in rec.turns if t.user_turn == n)
    return "".join(parts)


def _rules_dl(v: View, case: str, rules: Rules | None, rules_error: str | None) -> str:
    if rules_error:
        return f"<p class='error'>The rules for this case cannot be used: {esc(rules_error)}</p>"
    if rules is None:
        return "<p>No rules apply: the recording could not be read.</p>"
    sources = [str(v.cfg.rules_file)] if v.cfg.rules_file else []
    own = v.cfg.cases_dir / f"{case}.rules.yaml"
    if own.exists():
        sources.append(str(own))
    rows = [("Compare", f"<span class='mono'>{esc(rules.compare)}</span>: {esc(COMPARE_TEXT[rules.compare])}")]
    if rules.packs:
        rows.append(("Packs", ", ".join(f"<span class='mono'>{esc(p if isinstance(p, str) else args_text(p))}</span>" for p in rules.packs)))
    patterns = lambda items: "<br>".join(f"<span class='mono'>{esc(p.describe())}</span>" for p in items)  # noqa: E731
    if rules._must_call:
        rows.append(("Must call", patterns(rules._must_call)))
    if rules._must_not_call:
        rows.append(("Must not call", patterns(rules._must_not_call)))
    if rules._order:
        rows.append(("Order", "<br>".join(
            f"<span class='mono'>{esc(o[0])}</span> before <span class='mono'>{esc(o[1])}</span>" if isinstance(o, tuple) else
            f"<span class='mono'>{esc(o.before.describe(why=False))}</span> before each <span class='mono'>{esc(o.after.describe(why=False))}</span>"
            + (f" with the same <span class='mono'>{esc(o.same[0])}</span>" if o.same else "") + (f" ({esc(o.why)})" if o.why else "")
            for o in rules._order)))
    if rules.arguments:
        rows.append(("Arguments", "<br>".join(f"<span class='mono'>{esc(k)}</span>: {esc(r if isinstance(r, str) else args_text(r))}" for k, r in rules.arguments.items())))
    if rules.faults:
        rows.append(("Faults", "<br>".join(esc(f.describe()) for f in rules.faults)))
    if rules.budget:
        rows.append(("Budget", "<br>".join(f"<span class='mono'>{esc(x.metric)}</span> {esc(x.text)}" for x in rules.budget)))
    if rules.verdict:
        rows.append(("Verdict", esc(args_text(rules.verdict))))
    b = rules.baseline
    if b:
        on_model = f" with <span class='mono'>{esc(b['model'])}</span>" if b.get("model") else ""
        served = f" (served by <span class='mono'>{esc(b['served_by'])}</span>)" if b.get("served_by") else ""
        rows.append(("Baseline", f"{b['deviations']} deviations in {b['runs']} runs, measured on {esc(b.get('measured_on', 'unknown'))}{on_model}{served}"))
    else:
        rows.append(("Baseline", "not measured, so any deviation fails the case (<code>tg calibrate</code> measures it)"))
    rows.append(("From", ", ".join(f"<span class='mono'>{esc(s)}</span>" for s in sources) or "the defaults (no rules file)"))
    return "<dl class='rules'>" + "".join(f"<dt>{k}</dt><dd>{d}</dd>" for k, d in rows) + "</dl>"


def case_page(v: View, case: str, found: Any, result: dict[str, Any] | None, rules: Rules | None, rules_error: str | None) -> str:
    rec = found.recording if found else None
    state = f"<span class='state {result['status']}'>{STATE_WORD[result['status']]}</span>" if result else "<span class='state none'>not checked</span>"
    facts = []
    if rec:
        talk = f", {len(rec.inputs)} user turns" if rec.is_conversation else ""
        facts += [f"{len(rec.calls)} steps in {len(rec.turns)} turns{talk}", f"recorded {(rec.source.get('recorded_at') or '')[:16].replace('T', ' ')}",
                  f"recorded with {rec.model.get('provider')}:{rec.model.get('request_model')}"]
    if rules:
        facts.append(f"compare {rules.compare}")
    head = (f"<section class='head'><p class='crumb'><a href='{esc(v.href('/'))}'>Check</a> <span aria-hidden='true'>/</span> {esc(case)}</p>"
            f"<h1>{esc(case)}{state}</h1><p class='sub'>{meta_line(*facts)}</p>{_replay_note(v, '/cases/' + case)}</section>")

    parts = []
    where = (result or {}).get("divergence")
    if where:
        parts.append(
            f"<section id='diverge' class='diverge' tabindex='-1' aria-labelledby='diverge-h'><h2 id='diverge-h'>Where it left the route</h2>"
            f"<p class='signal-line'>{_aspect()}<span>{esc(where['text'])}</span></p>{diff_lines(result)}"
            f"<p><a href='#diverge-{esc(slug(case))}'>Show step {where['step']} in the diagram</a></p></section>")
    if result:
        why = "".join(f"<li>{code_html(x)}</li>" for x in result["violations"] + result["explain"])
        parts.append(
            f"<section><h2>Last check</h2><p>{esc(result['reason']) if result['reason'] else 'Every run followed the approved route.'}</p>"
            + notes_html(result) + (f"<ul class='why'>{why}</ul>" if why else "") + budget_html(result) + legend([result]) + (route_svg(result) if result["routes"] or result["approved"] else "") + "</section>")
    else:
        parts.append("<section><h2>Last check</h2><p>This recording was not in the last check. Run the check to replay it.</p></section>")
    if rec and rec.is_conversation:
        parts.append(
            f"<section><h2>Approved recording: a conversation of {len(rec.inputs)} user turns</h2>"
            "<p>Each user message is replayed in turn, after the conversation so far. A call matches the approved one only in the same user turn.</p>"
            "<p class='legend-line'><span>■ must match exactly</span><span>□ may vary within its rule</span><span>– ignored</span></p>"
            f"{_conversation(rec, rules)}</section>")
    elif rec:
        parts.append(
            "<section><h2>Approved recording</h2>"
            f"<p class='label'>Input</p><blockquote>{esc(rec.input_text)}</blockquote>"
            "<p class='legend-line'><span>■ must match exactly</span><span>□ may vary within its rule</span><span>– ignored</span></p>"
            f"{_steps(rec, rules)}<p class='label'>Answer</p><blockquote>{esc(rec.output_text) or '<span class=none>no answer</span>'}</blockquote></section>")
    elif found:
        parts.append(f"<section><h2>Approved recording</h2><p class='error'>{esc(found.path.name)} cannot be read: {esc(found.error)}</p></section>")
    parts.append(f"<section><h2>Rules</h2>{_rules_dl(v, case, rules, rules_error)}</section>")
    return frame(v, case, head + timetable(v, current=case) + f"<section class='lines'>{''.join(parts)}</section>", active="check", kind="case-view")


def flaky(v: View) -> str:
    """The flaky-case report of the last check: what makes the gate noisy, with the rates to decide on."""
    record = v.record
    head = ("<section class='head'><h1>Flaky cases</h1><p class='sub'>"
            + meta_line("cases whose verdict changed between recent checks, or whose baseline is high",
                        when_text(record) if record else None) + f"</p>{_replay_note(v, '/flaky')}</section>")
    if v.record_error:
        body = f"<section class='wide'><h2>The last report could not be read</h2><p>{esc(v.record_error)}</p></section>"
    elif not record:
        body = ("<section class='wide'><p>No check has run yet. Each check adds a line to <span class='mono'>history.jsonl</span> "
                "in the report folder; this page compares the last five of the same agent and model.</p></section>")
    else:
        body = f"<section class='wide flaky-page'>{flaky_table(record, case_href=lambda name: v.href('/cases/' + name))}</section>"
    return frame(v, "Flaky cases", head + body, active="flaky")


def not_found(v: View, case: str) -> str:
    body = (f"<section class='head'><h1>No case called {esc(case)}</h1><p class='sub'>There is no recording by that name in "
            f"{esc(v.cfg.cases_dir)}, and the last check has none either.</p></section>"
            f"<section class='wide'><p><a href='{esc(v.href('/'))}'>Back to the check</a> or <a href='{esc(v.href('/recordings'))}'>see every recording</a>.</p></section>")
    return frame(v, "Not found", body, active="")
