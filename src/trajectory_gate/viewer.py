"""Draw a check: the timetable of cases and a line diagram per case (Interlocking theme).

A railway signal box. The approved route is the top line and each replayed run
is a line below it; tool calls are stations. A skipped step is a hollow station
with a break in the line, an extra call is a station on a spur below, and a call
with different arguments is a drifted station filled with signal yellow inside
an ink casing. Where a failing run first leaves the route, a signal stands over
the station. Hovering or focusing a station highlights the same step on every
line; nothing else moves.

Everything here draws from the check record (report.check_record), so the
static report written by `tg check` and the pages of `tg serve` show the same
diagram. The static report is one self-contained file, fonts included, uploaded
as a CI artifact.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cache
from importlib import resources
from typing import Any

COL = 150    # distance between stations
ROW = 80     # distance between lines, with room for a signal over a station
X0 = 72      # first station; its label is centred under it
TOP = 32     # the approved line
BOTTOM = 60  # room under the last line for a spur and its label
LABELS = 76  # width of the run-label column

# Hover or focus on a station highlights the same approved step on every line of its diagram.
LINK_SCRIPT = """
(function(){
  function clear(){document.querySelectorAll('g.step.linked').forEach(function(g){g.classList.remove('linked')})}
  function link(e){
    var g=e.target.closest&&e.target.closest('g.step[data-step]');
    clear();
    if(!g)return;
    g.ownerSVGElement.querySelectorAll('g.step[data-step="'+g.dataset.step+'"]').forEach(function(x){x.classList.add('linked')});
  }
  document.addEventListener('mouseover',link);document.addEventListener('focusin',link);
  document.addEventListener('mouseleave',clear,true);
})();
"""


def _in_turn(call: dict[str, Any] | None, talk: bool) -> str:
    return f", user turn {call.get('user_turn', 1)}" if talk and call else ""


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def notes_html(case: dict[str, Any]) -> str:
    """Notes on how a case was judged, such as a baseline measured on another model."""
    notes = case.get("notes") or []
    return "".join(f'<p class="note"><b>Note.</b> {esc(n[:1].upper() + n[1:])}.</p>' for n in notes)


BUDGET_WORD = {"pass": "within", "fail": "over", "inconclusive": "undecided", "unknown": "not known"}
BUDGET_CLASS = {"pass": "pass", "fail": "fail", "inconclusive": "inconclusive", "unknown": "none"}


def budget_html(case: dict[str, Any]) -> str:
    """A case's budgets: a table of every limit, then the sentence for each that is not within."""
    rows = case.get("budget") or []
    if not rows:
        return ""
    body = "".join(
        f"<tr><td class='mono'>{esc(b['metric'])}</td><td>{esc(b['limit_text'])}</td><td>{esc(b.get('observed', ''))}</td>"
        f"<td>{esc(b.get('reference_text', ''))}</td><td class='result {BUDGET_CLASS[b['status']]}'>{BUDGET_WORD[b['status']]}</td></tr>"
        for b in rows)
    said = case.get("reason") or ""
    why = "".join(f"<li>{esc(b['text'])}</li>" for b in rows if b["status"] != "pass" and b["text"] not in said)
    return (f"<div class='table-scroll'><table class='budget'><caption>Budget</caption><thead><tr><th>Metric</th><th>Limit</th><th>This check</th>"
            f"<th>Reference</th><th>Result</th></tr></thead><tbody>{body}</tbody></table></div>" + (f"<ul class='why'>{why}</ul>" if why else ""))


def code_html(text: str) -> str:
    """Escape a sentence written for markdown, turning `tool` into <code>tool</code>."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", esc(text))


def args_text(arguments: dict[str, Any] | None) -> str:
    return json.dumps(arguments or {}, ensure_ascii=False, sort_keys=True)


def slug(case: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in case)


@cache
def theme_css() -> str:
    return resources.files("trajectory_gate").joinpath("static/theme.css").read_text(encoding="utf-8")


@cache
def _inline_css() -> str:
    """The theme with its fonts embedded, for a report that opens offline."""
    css = theme_css()
    for name in ("overpass.woff2", "overpass-mono.woff2"):
        data = base64.b64encode(resources.files("trajectory_gate").joinpath(f"static/fonts/{name}").read_bytes()).decode()
        css = css.replace(f"url(fonts/{name})", f"url(data:font/woff2;base64,{data})")
    return css


# The Content-Security-Policy of every page: scripts, styles and fonts from the site itself, nothing inline,
# nothing fetched from anywhere else. A <meta> element cannot carry frame-ancestors, so a server adds it.
PAGE_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
            "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'")
FRAME_CSP = "frame-ancestors 'none'"


def csp_meta(policy: str = PAGE_CSP) -> str:
    return f'<meta http-equiv="Content-Security-Policy" content="{policy}">'


def _sha256(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode() + "'"


@cache
def report_csp() -> str:
    """The one-file report keeps its style and script inline, so it opens offline: allowed by their hashes, nothing else."""
    return (f"default-src 'none'; style-src {_sha256(_inline_css())}; script-src {_sha256(LINK_SCRIPT)}; "
            "img-src data:; font-src data:; base-uri 'none'; form-action 'none'")


# ---- the diagram ----------------------------------------------------------

def _layout(rows: list[dict[str, Any]]) -> list[tuple[int, str, float, dict[str, Any]]]:
    """(row index, kind, x, row) for one run; extras sit between the approved stations around them."""
    out: list[tuple[int, str, float, dict[str, Any]]] = []
    col = 0
    pending: list[tuple[int, dict[str, Any]]] = []

    def flush() -> None:
        # Spread the extras evenly between the previous station (col - 1) and the next one (col).
        start = X0 + (col - 1) * COL
        for n, (k, e) in enumerate(pending):
            out.append((k, "extra", max(X0 / 2, start + COL * (n + 1) / (len(pending) + 1)), e))
        pending.clear()

    for k, r in enumerate(rows):
        if r["status"] == "extra":
            pending.append((k, r))
            continue
        flush()
        out.append((k, r["status"], X0 + col * COL, r))
        col += 1
    flush()
    return out


FAULT_WORD = {"Timeout": "timeout", "RateLimit": "rate limit", "ToolError": "error"}


def _a(word: str) -> str:
    """'a timeout', 'an error'."""
    return ("an " if word[:1] in "aeiou" else "a ") + word


def _fault(call: dict[str, Any] | None) -> str | None:
    """'timeout', 'rate limit' or 'error' when the case's rules injected a fault at this call."""
    if not call or call.get("served") != "fault":
        return None
    return FAULT_WORD.get(call.get("error_type") or "", "fault")


def _station(x: float, y: float, cls: str, label: str, title: str, *, step: int | None = None, ident: str | None = None,
             fault: str | None = None) -> str:
    attrs = f' data-step="{step}"' if step is not None else ""
    attrs += f' id="{esc(ident)}"' if ident else ""
    mark = ""
    if fault:  # a fault the case injected: a hollow station crossed out, with what failed under it
        cls = "fault"
        title += f" ({_a(fault)} injected by the case's rules)"
        mark = (f'<path class="fault-mark" d="M{x - 5} {y - 5} L{x + 5} {y + 5} M{x + 5} {y - 5} L{x - 5} {y + 5}"/>'
                f'<text class="fault-label" x="{x}" y="{y + (40 if label else 26)}" text-anchor="middle">{esc(fault)}</text>')
    return (f'<g class="step" tabindex="0"{attrs}><title>{esc(title)}</title>'
            f'<circle class="ring" cx="{x}" cy="{y}" r="15"/>'
            f'<circle class="station {cls}" cx="{x}" cy="{y}" r="9"/>{mark}'
            f'<text x="{x}" y="{y + 26}" text-anchor="middle">{esc(label[:18])}</text></g>')


def _signal(x: float, y: float) -> str:
    """A signal at danger over a station: a yellow aspect cased in ink, on a post."""
    return (f'<g class="signal" aria-hidden="true"><line class="post" x1="{x}" y1="{y - 12}" x2="{x}" y2="{y - 22}"/>'
            f'<rect class="aspect" x="{x - 6}" y="{y - 38}" width="12" height="16"/></g>')


def _name(call: dict[str, Any]) -> str:
    """A station's label: a subagent's call is marked ↳ (its agent is in the title)."""
    return ("↳" if call.get("agent") else "") + call["tool"]


def _who(call: dict[str, Any]) -> str:
    return f"in subagent {call['agent']}: " if call.get("agent") else ""


def route_svg(case: dict[str, Any], *, ids: bool = True, only: int | None = None) -> str:
    """The approved line, then one line per distinct route the runs took, labelled with its runs.

    Labels sit in their own column so they stay put while the line scrolls sideways.
    `only` draws just that route under the approved line.
    """
    stations = case.get("approved") or []
    routes = [r for r in case.get("routes") or [] if only is None or r["route"] == only]
    name = slug(case["case"])
    width = X0 + max(len(stations) - 1, 0) * COL + X0
    talk = len(case.get("inputs") or []) > 1
    row = ROW + 16 if any(_fault(s) for s in stations) else ROW  # room for the fault's word under a labelled station
    height = TOP + len(routes) * row + BOTTOM
    labels = [f'<svg class="labels" width="{LABELS}" height="{height}" aria-hidden="true">',
              f'<text class="label" x="8" y="{TOP + 4}">approved</text>']
    spoke = f", in {len(case['inputs'])} user turns" if talk else ""
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" '
             f'aria-label="Route diagram for {esc(case["case"])}: the approved route and the {len(routes)} route(s) its runs took{spoke}">']
    if talk:
        parts += _user_turns(stations, height)
    y = TOP
    if stations:
        parts.append(f'<line class="line" x1="{X0}" y1="{y}" x2="{X0 + (len(stations) - 1) * COL}" y2="{y}"/>')
    for k, s in enumerate(stations):
        parts.append(_station(X0 + k * COL, y, "hit", _name(s), f"step {k + 1}{_in_turn(s, talk)}: {_who(s)}{s['tool']} {args_text(s['arguments'])}",
                              step=k, fault=_fault(s)))
    first = (case.get("divergence") or {}).get("route")
    for i, route in enumerate(routes, start=1):
        y = TOP + i * row
        who = route["label"]
        short = who if len(who) <= 10 else f"{len(route['runs'])} runs"  # the column is narrow; the title has them all
        labels.append(f'<text class="label" x="8" y="{y + 4}"><title>{esc(who)}</title>{esc(short)}</text>')
        placed = _layout(route["rows"])
        main = [(x, kind) for _, kind, x, _ in placed if kind != "extra"]
        for (x1, k1), (x2, k2) in zip(main, main[1:], strict=False):
            cls = "break" if "missing" in (k1, k2) else "line"
            parts.append(f'<line class="{cls}" x1="{x1}" y1="{y}" x2="{x2}" y2="{y}"/>')
        step = 0
        for k, kind, x, r in placed:
            here = route.get("diverged_at") == k
            ident = None
            if ids:
                ident = f"diverge-{name}" if here and route["route"] == first else f"{name}-route{route['route']}-row{k}"
            if here:
                parts.append(_signal(x, y))
            if kind == "extra":
                sy = y + 22
                act = r["actual"]
                parts.append(f'<path class="spur" d="M{x - 16} {y} L{x} {sy} L{x + 16} {y}"/>')
                parts.append(_station(x, sy, "extra", "+" + _name(act), f"{who}, extra call: {_who(act)}{act['tool']} {args_text(act['arguments'])}",
                                      ident=ident))
                continue
            exp, act = r["expected"], r["actual"]
            if kind == "missing":
                parts.append(_station(x, y, "", "", f"{who}, step {step + 1} skipped: {exp['tool']}", step=step, ident=ident))
            elif kind == "args_differ":
                parts.append(_station(x, y, "drift", _name(act), f"{who}, step {step + 1}: {_who(act)}" + "; ".join(r["reasons"]), step=step, ident=ident))
            else:
                parts.append(_station(x, y, "hit", "", f"{who}, step {step + 1}: {act['tool']} {args_text(act['arguments'])}", step=step, ident=ident,
                                      fault=_fault(act)))
            step += 1
    parts.append("</svg>")
    labels.append("</svg>")
    return f'<div class="route">{"".join(labels)}<div class="scroll">{"".join(parts)}</div></div>'


def _user_turns(stations: list[dict[str, Any]], height: int) -> list[str]:
    """In a conversation: a dashed rule across every line where the user spoke again, labelled with the user turn."""
    out = []
    previous = None
    for k, s in enumerate(stations):
        turn = s.get("user_turn", 1)
        if turn == previous:
            continue
        if previous is None:
            out.append(f'<text class="user-label" x="{max(X0 - 24, 4)}" y="12">user {turn}</text>')
        else:
            x = X0 + (k - 0.5) * COL
            out.append(f'<line class="user-turn" x1="{x}" y1="2" x2="{x}" y2="{height - 8}"/>')
            out.append(f'<text class="user-label" x="{x + 6}" y="12">user {turn}</text>')
        previous = turn
    return out


def _glyph(body: str) -> str:
    return f'<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">{body}</svg>'


LEGEND = (
    '<ul class="legend" aria-label="Legend">'
    f'<li>{_glyph("<circle cx=\"10\" cy=\"10\" r=\"7\" fill=\"#0E1012\"/>")}call made as approved</li>'
    f'<li>{_glyph("<circle cx=\"10\" cy=\"10\" r=\"7\" fill=\"#fff\" stroke=\"#0E1012\" stroke-width=\"3\"/>")}approved call skipped</li>'
    f'<li>{_glyph("<circle cx=\"10\" cy=\"10\" r=\"7\" fill=\"#FFC400\" stroke=\"#0E1012\" stroke-width=\"3\"/>")}called with different arguments</li>'
    f'<li>{_glyph("<circle cx=\"10\" cy=\"10\" r=\"7\" fill=\"#fff\" stroke=\"#4D535A\" stroke-width=\"3\"/>")}extra call, on a spur below the line</li>'
    f'<li>{_glyph("<rect x=\"4\" y=\"1\" width=\"12\" height=\"16\" fill=\"#FFC400\" stroke=\"#0E1012\" stroke-width=\"2\"/>")}where a run first left the route</li>'
    "</ul>"
)
FAULT_GLYPH = ('<circle cx="10" cy="10" r="7" fill="#fff" stroke="#8A4B00" stroke-width="3"/>'
               '<path d="M6 6 L14 14 M14 6 L6 14" stroke="#8A4B00" stroke-width="2"/>')
FAULT_ITEM = f"<li>{_glyph(FAULT_GLYPH)}a fault the case injects (timeout, rate limit, error)</li>"
TALK_ITEM = f'<li>{_glyph("<line x1=\"10\" y1=\"1\" x2=\"10\" y2=\"19\" stroke=\"#8A9097\" stroke-width=\"2\" stroke-dasharray=\"2 3\"/>")}where the user spoke again</li>'


def legend(cases: list[dict[str, Any]]) -> str:
    """The legend, with an entry for each kind of mark these cases actually use."""
    extra = TALK_ITEM if any(len(c.get("inputs") or []) > 1 for c in cases) else ""
    if any(_fault(s) for c in cases for s in c.get("approved") or []):
        extra += FAULT_ITEM
    return LEGEND.replace("</ul>", extra + "</ul>") if extra else LEGEND


def diff_lines(case: dict[str, Any]) -> str:
    """The step where the first failing run diverged, as − approved and + run lines."""
    where = case.get("divergence")
    if not where:
        return ""
    route = case["routes"][where["route"] - 1]
    r = route["rows"][where["row"]]
    exp, act = r["expected"], r["actual"]
    minus = f"− {exp['tool']} {args_text(exp['arguments'])}" if exp else "− (no call here in the approved route)"
    plus = f"+ {act['tool']} {args_text(act['arguments'])}" if act else "+ (not called)"
    if act and act.get("served") == "miss":
        plus += "   [not in the recording: the replay answered with an error]"
    if act and _fault(act):
        plus += f"   [{_a(_fault(act))} the case's rules inject here]"
    return f'<pre class="diff"><span class="del">{esc(minus)}</span>\n{esc(plus)}</pre>'


# ---- the static report ----------------------------------------------------

STATE_WORD = {"pass": "passed", "fail": "failed", "inconclusive": "inconclusive", "error": "error"}
STATE_GLYPH = {"pass": "■", "fail": "□", "inconclusive": "◧", "error": "□"}
STATE_ORDER = {"fail": 0, "error": 0, "inconclusive": 1, "pass": 2}


QUARANTINE_TAG = ' <span class="tag">quarantined</span>'


def result_word(status: str) -> str:
    return f"{STATE_GLYPH.get(status, '·')} {STATE_WORD.get(status, status)}"


def verdict_of(record: dict[str, Any]) -> str:
    """passed | failed | inconclusive (records written before the third verdict have only passed)."""
    return record.get("verdict") or ("passed" if record["passed"] else "failed")


def verdict_line(record: dict[str, Any]) -> str:
    c = record["counts"]
    undecided = c.get("inconclusive", 0)
    verdict = verdict_of(record)
    if verdict == "passed":
        return f"passed: {c['cases']} of {c['cases']} cases follow their approved routes"
    if verdict == "inconclusive":
        return f"inconclusive: {undecided} of {c['cases']} cases could not be told apart from their baselines"
    also = f", {undecided} inconclusive" if undecided else ""
    # As the pull request comment says it: a case over a budget kept its route, so "drifted" would be wrong.
    over = sum(1 for case in record.get("cases", []) if any(b.get("status") == "fail" for b in case.get("budget") or []))
    what = f"failed ({over} over budget)" if over else "drifted"
    return f"failed: {c['failed']} of {c['cases']} cases {what}{also}"


def flaky_table(record: dict[str, Any], *, link: str = "#case-", case_href: Callable[[str], str] | None = None) -> str:
    """The flaky-case report as HTML: why each case is listed, its baseline and its recent verdicts.

    Each case links to `link` + its anchor, or to `case_href(case)` when given (a page of its own)."""
    from .flaky import statuses_text

    flaky = record.get("flaky")
    if not flaky:
        return "<p>This report was written before flaky cases were tracked. Run the check again to see them.</p>"
    parts = []
    if flaky["cases"]:
        rows = []
        for f in flaky["cases"]:
            b, r = f["baseline"], f["recent"]
            href = esc(case_href(f["case"])) if case_href else f"{link}{esc(slug(f['case']) if link.startswith('#') else f['case'])}"
            tag = QUARANTINE_TAG if f.get("quarantined") else ""
            base = f"{b['deviations']} of {b['runs']}" if b else "none"
            rows.append(f'<tr><td class="case"><a href="{href}">{esc(f["case"])}</a>{tag}</td><td>{esc("; ".join(f["why"]))}</td>'
                        f'<td class="num">{esc(base)}</td>'
                        f'<td class="mono seq" aria-label="{esc(", ".join(STATE_WORD.get(x, x) for x in r["statuses"]))}">'
                        + "".join(f'<span class="{esc(x)}" title="{esc(STATE_WORD.get(x, x))}">{esc(statuses_text([x]))}</span>' for x in r["statuses"])
                        + "</td>"
                        f'<td class="num">{r["deviations"]} of {r["runs"]}</td></tr>')
        parts.append(f"<p>Over the last {flaky['checks']} check(s) of this agent and model, oldest first.</p>"
                     "<div class='table-scroll'><table class='flaky'><thead><tr><th scope='col'>Case</th><th scope='col'>Why it is listed</th>"
                     "<th scope='col' class='num'>Baseline</th><th scope='col'>Last checks</th><th scope='col' class='num'>Runs deviated</th></tr></thead>"
                     f"<tbody>{''.join(rows)}</tbody></table></div>")
    else:
        parts.append(f"<p>No case changed its verdict over the last {flaky['checks']} check(s), and no baseline is at or above "
                     f"{flaky['high_baseline']:.0%}.</p>")
    if flaky["quarantined"]:
        items = "".join(f"<li><span class='mono'>{esc(q['case'])}</span>: {esc(q['reason'])} (this run: {esc(STATE_WORD.get(q['status'], q['status']))})</li>"
                        for q in flaky["quarantined"])
        parts.append(f"<h3>Quarantined</h3><p>They run and are reported, but do not decide the check.</p><ul class='why'>{items}</ul>")
    if flaky["no_baseline"]:
        names = ", ".join(f"<span class='mono'>{esc(n)}</span>" for n in flaky["no_baseline"])
        parts.append(f"<h3>No baseline</h3><p>Any deviation fails these {len(flaky['no_baseline'])} case(s), the strictest setting: {names}. "
                     f"Measure their natural variation on main with <code>tg calibrate --cases {esc(record.get('cases_dir') or 'cases')} --runs 30</code>.</p>")
    parts.append("<p class='after'>To take a case out of the gate while it is fixed, add <code>verdict: {quarantine: \"why\"}</code> "
                 "to its rules file. The change is reviewed like any other.</p>")
    return "".join(parts)


def ordered(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Failed and errored cases first, then inconclusive ones, then by name."""
    return sorted(record["cases"], key=lambda v: (STATE_ORDER.get(v["status"], 0), v["case"]))


def when_text(record: dict[str, Any]) -> str:
    stamp = record.get("finished_at")
    if not stamp:
        return datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return stamp[:16].replace("T", " ") + " UTC" if stamp.endswith("Z") else stamp


def meta_line(*items: str | None) -> str:
    """Facts on one line, separated by spaced middle dots."""
    return '<span class="sep" aria-hidden="true">·</span>'.join(f"<span>{esc(x)}</span>" for x in items if x)


def replays_text(record: dict[str, Any]) -> str:
    """'150 replays', or '80 replays (60 more not needed)' when escalation stopped early."""
    saved = record.get("runs_saved") or 0
    word = {"runs": "runs made elsewhere", "cassette replays": "cassette replays (no model called)"}.get(record.get("source"), "replays")
    return f"{record['counts']['replays']} {word}" + (f" ({saved} more not needed: stopped once each verdict was settled)" if saved else "")


def model_text(record: dict[str, Any]) -> str:
    model = record.get("model") or {}
    if not model:
        return "model not recorded"
    if model.get("stand_in"):
        return f"model {model['model']} (a rule-based stand-in, not a real model)"
    return f"model {model['provider']}:{model['model']}"


def render(record: Any, *, title: str = "Trajectory check", band: str = "", csp: bool = False) -> str:
    """The self-contained HTML report for one check (a record, or a SuiteResult).

    `band` is HTML put above everything else; the replay pages use it to say the report is a recording.
    `csp` adds the report's Content-Security-Policy as a <meta> element, for a site that cannot send headers."""
    if not isinstance(record, dict):
        from .report import check_record

        record = check_record(record)
    rows = "".join(
        f'<tr><td class="case"><a href="#case-{esc(slug(v["case"]))}">{esc(v["case"])}</a></td>'
        f'<td class="num">{v["repeats"] - v["deviations"]} of {v["repeats"]}</td>'
        f'<td class="result {v["status"]}">{result_word(v["status"])}{QUARANTINE_TAG if v.get("quarantined") else ""}</td></tr>'
        for v in ordered(record)
    )
    cases = []
    for v in ordered(record):
        why = "".join(f"<li>{code_html(x)}</li>" for x in v["violations"] + v["explain"])
        where = v.get("divergence")
        cases.append(
            f'<details class="case" id="case-{esc(slug(v["case"]))}"{" open" if v["status"] != "pass" else ""}>'
            f'<summary>{esc(v["case"])}<span class="state {v["status"]}">{STATE_WORD[v["status"]]}</span></summary>'
            f'<p class="why">{esc(v["reason"]) if v["reason"] else "Every run followed the approved route."}</p>'
            + notes_html(v)
            + (f'<p><a href="#diverge-{esc(slug(v["case"]))}">{esc(where["text"])}</a></p>' if where else "")
            + (f"<ul class='why'>{why}</ul>" if why else "")
            + budget_html(v)
            + (route_svg(v) if v["routes"] or v["approved"] else "")
            + diff_lines(v)
            + "</details>"
        )
    sub = meta_line(when_text(record), record.get("agent_description") or record.get("agent"), model_text(record),
                    replays_text(record), f"alpha {record['alpha']}")
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        + (csp_meta(report_csp()) if csp else "")
        + f"<title>{esc(title)}: {esc(verdict_line(record))}</title>"
        f"<style>{_inline_css()}</style></head><body>{band}<main class='grid'>"
        f"<header class='head'><h1>{esc(title)} {esc(verdict_line(record))}</h1><p class='sub'>{sub}</p>{legend(record['cases'])}</header>"
        f"<section class='timetable' aria-label='Cases'><table><thead><tr><th>Case</th><th class='num'>Runs matching</th><th>Result</th></tr></thead><tbody>{rows}</tbody></table></section>"
        f"<section class='lines' aria-label='Route diagrams'>{''.join(cases)}"
        f"<section class='flaky-report'><h2>Cases that make this gate noisy</h2>{flaky_table(record)}</section></section>"
        f"</main><script>{LINK_SCRIPT}</script></body></html>"
    )
