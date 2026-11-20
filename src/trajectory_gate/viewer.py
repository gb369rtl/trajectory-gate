"""A static HTML page for one check: the timetable of cases and a line diagram per case.

Interlocking theme: a railway signal box. The approved route is the top line and
each replayed run is a line below it; tool calls are stations. A skipped step is
a hollow station with a break in the line, an extra call is a station on a spur
below, and a call with different arguments is a drifted station filled with
signal yellow inside an ink casing. One self-contained file, uploaded as a CI
artifact; nothing animates.
"""

from __future__ import annotations

import html
from datetime import UTC, datetime

from .compare import Row
from .gate import CaseVerdict, SuiteResult
from .report import _explain

COL = 150   # distance between stations
ROW = 64    # distance between lines
LEFT = 96   # room for the run labels
TOP = 34

CSS = """
:root{--ground:#FFFFFF;--ink:#0E1012;--ink-2:#4D535A;--rule:#8A9097;--hair:#C7CCD1;--signal:#FFC400;--proceed:#0B6E35;--stop:#B8121C;--caution:#8A4B00;--focus:#0E1012}
*{box-sizing:border-box}
body{margin:0;background:var(--ground);color:var(--ink);font:400 15px/22px "Overpass",system-ui,sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1440px;margin:0 auto;padding:40px 24px 80px;display:grid;grid-template-columns:repeat(12,minmax(0,1fr));column-gap:24px}
header{grid-column:1/-1;border-top:2px solid var(--ink);padding-top:16px;margin-bottom:24px}
h1{font-size:28px;line-height:32px;font-weight:700;margin:0 0 4px}
.sub{color:var(--ink-2);margin:0}
.timetable{grid-column:1/4;align-self:start;position:sticky;top:16px}
.lines{grid-column:4/-1;min-width:0}
table{border-collapse:collapse;width:100%}
th{text-align:left;font-weight:600;font-size:13px;color:var(--ink-2);padding:4px 6px;border-bottom:2px solid var(--ink)}
td{height:32px;padding:4px 6px;border-bottom:1px solid var(--hair);font-size:14px}
td.num{text-align:right}
.pass{color:var(--proceed)} .fail{color:var(--stop)} .error{color:var(--caution)}
a{color:var(--ink);text-underline-offset:3px}
:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
details{border-top:2px solid var(--ink);padding:12px 0 20px}
summary{cursor:pointer;font-size:20px;line-height:28px;font-weight:700;list-style-position:outside}
summary .state{font-size:15px;font-weight:600;margin-left:12px}
.why{margin:8px 0 12px;color:var(--ink)}
.why li{margin:2px 0}
.scroll{overflow-x:auto;border-top:1px solid var(--hair)}
svg text{font-family:"Overpass Mono",ui-monospace,monospace;font-size:12px;fill:var(--ink)}
svg .label{font-family:"Overpass",system-ui,sans-serif;font-size:13px;fill:var(--ink-2)}
svg .line{stroke:var(--ink);stroke-width:3;fill:none}
svg .break{stroke:var(--rule);stroke-width:2;stroke-dasharray:3 5;fill:none}
svg .spur{stroke:var(--ink-2);stroke-width:2;fill:none}
svg .station{fill:var(--ground);stroke:var(--ink);stroke-width:3}
svg .station.hit{fill:var(--ink)}
svg .station.drift{fill:var(--signal)}
svg .station.extra{fill:var(--ground);stroke:var(--ink-2)}
svg g.step:hover .station,svg g.step:focus .station{stroke-width:5}
.legend{display:flex;gap:24px;flex-wrap:wrap;color:var(--ink-2);font-size:13px;margin:8px 0 0}
.legend svg{vertical-align:middle;margin-right:6px}
.args{font:400 13px/20px "Overpass Mono",ui-monospace,monospace;white-space:pre-wrap;margin:8px 0 0}
@media (max-width:900px){.timetable,.lines{grid-column:1/-1;position:static}}
"""


def _layout(rows: list[Row]) -> list[tuple[str, float, Row]]:
    """(kind, x position, row) for one run; extras sit between the approved stations around them."""
    out: list[tuple[str, float, Row]] = []
    col = 0
    pending: list[Row] = []

    def flush() -> None:
        # Spread the extras evenly between the previous station (col - 1) and the next one (col).
        start = LEFT + (col - 1) * COL
        for k, e in enumerate(pending):
            out.append(("extra", max(LEFT / 2, start + COL * (k + 1) / (len(pending) + 1)), e))
        pending.clear()

    for r in rows:
        if r.status == "extra":
            pending.append(r)
            continue
        flush()
        out.append((r.status, LEFT + col * COL, r))
        col += 1
    flush()
    return out


def _svg(v: CaseVerdict) -> str:
    approved_rows = v.runs[0].comparison.rows if v.runs else []
    stations = [r.expected for r in approved_rows if r.expected is not None]
    runs = [(i, r) for i, r in enumerate(v.runs, start=1)]
    width = LEFT + max(len(stations), 1) * COL + 40
    height = TOP + (len(runs) + 1) * ROW
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="Route diagram for {html.escape(v.case)}">']

    def station(x: float, y: float, cls: str, label: str, title: str) -> str:
        return (f'<g class="step" tabindex="0"><title>{html.escape(title)}</title>'
                f'<circle class="station {cls}" cx="{x}" cy="{y}" r="9"/>'
                f'<text x="{x}" y="{y + 26}" text-anchor="middle">{html.escape(label[:18])}</text></g>')

    y = TOP
    parts.append(f'<text class="label" x="8" y="{y + 4}">approved</text>')
    if stations:
        parts.append(f'<line class="line" x1="{LEFT}" y1="{y}" x2="{LEFT + (len(stations) - 1) * COL}" y2="{y}"/>')
    for k, s in enumerate(stations):
        parts.append(station(LEFT + k * COL, y, "hit", s.tool, f"step {k + 1}: {s.tool} {s.arguments}"))
    for i, run in runs:
        y = TOP + i * ROW
        parts.append(f'<text class="label" x="8" y="{y + 4}">run {i}</text>')
        placed = _layout(run.comparison.rows)
        main = [(x, kind) for kind, x, _ in placed if kind != "extra"]
        for (x1, k1), (x2, k2) in zip(main, main[1:]):
            cls = "break" if "missing" in (k1, k2) else "line"
            parts.append(f'<line class="{cls}" x1="{x1}" y1="{y}" x2="{x2}" y2="{y}"/>')
        for kind, x, r in placed:
            if kind == "extra":
                sy = y + 22
                parts.append(f'<path class="spur" d="M{x - 16} {y} L{x} {sy} L{x + 16} {y}"/>')
                parts.append(station(x, sy, "extra", "+" + r.actual.tool, f"extra call: {r.actual.tool} {r.actual.arguments}"))
            elif kind == "missing":
                parts.append(station(x, y, "", "", f"skipped: {r.expected.tool}"))
            elif kind == "args_differ":
                parts.append(station(x, y, "drift", r.actual.tool, f"{r.actual.tool}: " + "; ".join(r.reasons)))
            else:
                parts.append(station(x, y, "hit", "", f"{r.actual.tool} {r.actual.arguments}"))
    parts.append("</svg>")
    return "".join(parts)


LEGEND = (
    '<p class="legend">'
    '<span><svg width="20" height="20"><circle cx="10" cy="10" r="7" fill="#0E1012"/></svg>call made as approved</span>'
    '<span><svg width="20" height="20"><circle cx="10" cy="10" r="7" fill="#fff" stroke="#0E1012" stroke-width="3"/></svg>approved call skipped</span>'
    '<span><svg width="20" height="20"><circle cx="10" cy="10" r="7" fill="#FFC400" stroke="#0E1012" stroke-width="3"/></svg>called with different arguments</span>'
    '<span><svg width="20" height="20"><circle cx="10" cy="10" r="7" fill="#fff" stroke="#4D535A" stroke-width="3"/></svg>extra call, on a spur below the line</span>'
    "</p>"
)


def render(result: SuiteResult, *, title: str = "Trajectory check") -> str:
    when = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    verdict = "passed" if result.passed else f"failed: {len(result.failed)} of {len(result.verdicts)} cases drifted"
    rows = "".join(
        f'<tr><td><a href="#case-{html.escape(v.case)}">{html.escape(v.case)}</a></td><td class="num">{v.repeats - v.deviations} of {v.repeats}</td>'
        f'<td class="{v.status}">{"■ passed" if v.status == "pass" else "□ " + ("failed" if v.status == "fail" else "error")}</td></tr>'
        for v in sorted(result.verdicts, key=lambda v: (v.status == "pass", v.case))
    )
    cases = []
    for v in sorted(result.verdicts, key=lambda v: (v.status == "pass", v.case)):
        why = "".join(f"<li>{html.escape(x)}</li>" for x in (v.violations + _explain(v)))
        args = "\n".join(
            f"step {r.expected.tool}: " + "; ".join(r.reasons)
            for run in v.runs for r in run.comparison.rows if r.status == "args_differ"
        )
        state = "passed" if v.status == "pass" else ("failed" if v.status == "fail" else "error")
        cases.append(
            f'<details id="case-{html.escape(v.case)}"{" open" if v.status != "pass" else ""}>'
            f'<summary>{html.escape(v.case)}<span class="state {v.status}">{state}</span></summary>'
            f'<p class="why">{html.escape(v.reason) if v.reason else "Every run followed the approved route."}</p>'
            + (f"<ul class='why'>{why}</ul>" if why else "")
            + f'<div class="scroll">{_svg(v)}</div>'
            + (f'<pre class="args">{html.escape(args)}</pre>' if args else "")
            + "</details>"
        )
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)}</title>"
        "<link rel='preconnect' href='https://fonts.googleapis.com'><link rel='preconnect' href='https://fonts.gstatic.com' crossorigin>"
        "<link rel='stylesheet' href='https://fonts.googleapis.com/css2?family=Overpass:wght@400;600;700&family=Overpass+Mono:wght@400&display=swap'>"
        f"<style>{CSS}</style></head><body><main>"
        f"<header><h1>{html.escape(title)}: {verdict}</h1><p class='sub'>{when} · alpha {result.alpha}</p>{LEGEND}</header>"
        f"<section class='timetable' aria-label='Cases'><table><thead><tr><th>Case</th><th>Runs matching</th><th>Result</th></tr></thead><tbody>{rows}</tbody></table></section>"
        f"<section class='lines' aria-label='Route diagrams'>{''.join(cases)}</section>"
        "</main></body></html>"
    )
