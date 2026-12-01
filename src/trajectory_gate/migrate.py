"""Model migration: the same cases on the old and the new model, compared route by route.

    tg migrate --cases cases --from anthropic:claude-sonnet-4-5 --to anthropic:claude-sonnet-5-5 --runs 10
    tg migrate --cases cases --from-runs runs-old --to-runs runs-new        # runs made elsewhere (tg run-cli --model)

Models are retired on fixed dates, and an aggregate score hides regressions in
both directions: across three migrations, gains of up to 7.3 points held up to
8.3% of items that reliably regressed (arXiv 2608.17719). So the report is per
case. Each case is replayed `--runs` times on each model (TG_MODEL is set to
each in turn, as for any check), against the same approved recording, and the
report says, for each case:

- how many runs of each model matched the approved route, and whether the case
  moved: `regressed` when the new model leaves the route reliably more often
  (a one-sided Fisher exact test, Holm-corrected across the cases at --alpha),
  `improved` the other way round, `changed` when the routes differ but neither
  test decides, `same` otherwise
- where the new model's runs left the route, as the check report says it
- tools the new model called that the old never did, and the reverse; argument
  values the new model passed that the old never did ("date: 2026-09-08 ->
  today"); runs answered with no tool call at all on each side
- the median tokens, turns, tool calls, model time and cost on each side

It writes migration.md (for a pull request), migration.json and
migration.html, and exits 1 when a case reliably regressed and was not
approved. Approving is explicit: `--approve CASE` or `--approve-moved`
re-records those cases on the new model with live tools (or, for runs made
elsewhere, promotes the new model's most common route among its runs), and
`--calibrate-new` measures every case's baseline on the new model afterwards.
Nothing is re-recorded or recalibrated otherwise.
"""

from __future__ import annotations

import json
import math
import os
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import budget as budgets
from .gate import CaseVerdict, _replay_many, case_paths, load_runs
from .harness import model_id
from .recording import Recording, now_iso
from .rules import CaseRun, Rules, judge

DEFAULT_ALPHA = 0.05
MOVED_WORD = {"regressed": "□ regressed", "improved": "■ improved", "changed": "◧ changed", "same": "same route"}


def fisher_greater(k_new: int, n_new: int, k_old: int, n_old: int) -> float:
    """One-sided Fisher exact test: P(the new side has k_new or more deviations | both sides share one rate)."""
    total, k = n_new + n_old, k_new + k_old
    denom = math.comb(total, n_new)
    return min(1.0, sum(math.comb(k, x) * math.comb(total - k, n_new - x) for x in range(k_new, min(k, n_new) + 1)) / denom)


@dataclass
class Side:
    label: str
    runs: list[tuple[Recording, CaseRun]] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.runs)

    @property
    def deviating(self) -> int:
        return sum(not r.matches for _, r in self.runs)

    @property
    def recordings(self) -> list[Recording]:
        return [rec for rec, _ in self.runs]


def tool_changes(old: list[Recording], new: list[Recording]) -> tuple[list[str], list[str]]:
    """(tools the new side called that the old never did, tools the old side called that the new never did)"""
    a = {t for r in old for t in r.tool_sequence}
    b = {t for r in new for t in r.tool_sequence}
    return sorted(b - a), sorted(a - b)


def argument_changes(old: list[Recording], new: list[Recording], most: int = 5) -> list[str]:
    """Top-level argument values the new side passed that the old side never did, for tools both sides called."""
    def values(runs: list[Recording]) -> dict[tuple[str, str], set[str]]:
        out: dict[tuple[str, str], set[str]] = {}
        for r in runs:
            for c in r.calls:
                for key, v in (c.arguments or {}).items():
                    out.setdefault((c.tool, key), set()).add(json.dumps(v, ensure_ascii=False, sort_keys=True))
        return out

    a, b = values(old), values(new)
    found = []
    for (tool, key), vals in sorted(b.items()):
        if (tool, key) in a and vals - a[(tool, key)]:
            found.append(f"{tool}.{key}: {', '.join(sorted(a[(tool, key)]))} → {', '.join(sorted(vals - a[(tool, key)]))}")
    return found[:most]


def answered_without_tools(runs: list[Recording]) -> int:
    return sum(1 for r in runs if not r.calls)


def _medians(runs: list[Recording]) -> dict[str, float | None]:
    out = {}
    for m in budgets.STORED:
        xs = [budgets.value(r, m) for r in runs]
        out[m] = statistics.median(xs) if xs and all(x is not None for x in xs) else None
    return out


def _deltas(old: list[Recording], new: list[Recording]) -> dict[str, dict[str, Any]]:
    a, b = _medians(old), _medians(new)
    out = {}
    for m in budgets.STORED:
        change = (b[m] - a[m]) / a[m] if a[m] and b[m] is not None else None
        out[m] = {"old": budgets._plain(a[m]) if a[m] is not None else None, "new": budgets._plain(b[m]) if b[m] is not None else None,
                  "change": round(change, 4) if change is not None else None}
    return out


def _where(case: str, side: Side, inputs: list[str]) -> str | None:
    """Where the side's runs left the approved route, as the check report says it."""
    from .report import case_record

    if not side.deviating:
        return None
    v = CaseVerdict(case, "fail", side.n, side.deviating, sorted({x for _, r in side.runs for x in r.violations}), None, None,
                    [r for _, r in side.runs], side.recordings, inputs=inputs)
    where = case_record(v).get("divergence")
    return where["text"] if where else None


def compare_case(case: str, approved: Recording, old: Side, new: Side) -> dict[str, Any]:
    new_tools, dropped = tool_changes(old.recordings, new.recordings)
    worse = fisher_greater(new.deviating, new.n, old.deviating, old.n) if new.n and old.n else 1.0
    better = fisher_greater(old.deviating, old.n, new.deviating, new.n) if new.n and old.n else 1.0
    from .report import case_record

    record = case_record(CaseVerdict(case, "fail", new.n, new.deviating, [], None, None, [r for _, r in new.runs], new.recordings,
                                     inputs=approved.inputs)) if new.runs else None
    return {
        "case": case,
        "old": {"runs": old.n, "matching": old.n - old.deviating, "violations": sum(1 for _, r in old.runs if r.violations),
                "no_tools": answered_without_tools(old.recordings)},
        "new": {"runs": new.n, "matching": new.n - new.deviating, "violations": sum(1 for _, r in new.runs if r.violations),
                "no_tools": answered_without_tools(new.recordings)},
        "p_value": worse, "p_better": better,
        "routes_differ": _routes(old) != _routes(new),
        "where": _where(case, new, approved.inputs), "where_old": _where(case, old, approved.inputs),
        "new_tools": new_tools, "dropped_tools": dropped, "arguments": argument_changes(old.recordings, new.recordings),
        "deltas": _deltas(old.recordings, new.recordings), "record": record,
    }


def _routes(side: Side) -> Counter:
    return Counter(tuple(c.tool for c in rec.calls) for rec in side.recordings)


def decide(rows: list[dict[str, Any]], alpha: float) -> None:
    """Holm across the cases, once for regressions and once for improvements; then name how each case moved."""
    for key, word in (("p_value", "regressed"), ("p_better", "improved")):
        ordered = sorted(rows, key=lambda r: (r[key], r["case"]))
        m = len(ordered)
        for rank, r in enumerate(ordered):
            threshold = alpha / max(m - rank, 1)
            if key == "p_value":
                r["holm_threshold"] = threshold
            if r[key] <= threshold:
                r.setdefault("moved", word)
            else:
                break
    for r in rows:
        if "moved" not in r:
            r["moved"] = "changed" if r["routes_differ"] or r["old"]["matching"] != r["new"]["matching"] else "same"


def summary(rows: list[dict[str, Any]], runs: int) -> dict[str, int]:
    c = Counter(r["moved"] for r in rows)
    return {"cases": len(rows), "moved": len(rows) - c["same"], "regressed": c["regressed"], "improved": c["improved"],
            "changed": c["changed"], "same": c["same"], "old_matching": sum(r["old"]["matching"] for r in rows),
            "new_matching": sum(r["new"]["matching"] for r in rows), "runs": runs}


def _pct(x: float | None) -> str:
    return "" if x is None else f"{x * 100:+.0f}%"


def markdown(report: dict[str, Any]) -> str:
    s, a, b = report["summary"], report["from"]["label"], report["to"]["label"]
    total_old, total_new = s["old_matching"], s["new_matching"]
    runs_all = s["cases"] * s["runs"]
    lines = ["<!-- trajectory-gate migration -->",
             f"**Migration from {a} to {b}**: {s['moved']} of {s['cases']} cases moved; {s['regressed']} reliably regressed, "
             f"{s['improved']} reliably improved, {s['changed']} changed without a decision.", ""]
    if s["regressed"] and total_new >= total_old:
        lines += [f"> [!WARNING]\n> Overall the new model matched the approved routes as often or more ({total_new} of {runs_all} runs against "
                  f"{total_old}), yet {s['regressed']} case(s) reliably regressed: an aggregate score would have hidden them.", ""]
    else:
        lines += [f"Runs matching their approved route: {total_old} of {runs_all} on {a}, {total_new} of {runs_all} on {b}.", ""]
    lines += [f"| Case | {a} | {b} | Moved | Where the new model left the route | Tokens | Cost |", "|---|---:|---:|---|---|---:|---:|"]
    order = {"regressed": 0, "changed": 1, "improved": 2, "same": 3}
    for r in sorted(report["cases"], key=lambda r: (order[r["moved"]], r["case"])):
        d = r["deltas"]
        lines.append(f"| {r['case']} | {r['old']['matching']} of {r['old']['runs']} | {r['new']['matching']} of {r['new']['runs']} | "
                     f"{MOVED_WORD[r['moved']]} | {(r['where'] or '').replace('|', '/')} | {_pct(d['tokens']['change'])} | {_pct(d['cost_usd']['change'])} |")
    for r in report["cases"]:
        if r["moved"] == "same":
            continue
        bits = []
        if r["new_tools"]:
            bits.append("new tools: " + ", ".join(f"`{t}`" for t in r["new_tools"]))
        if r["dropped_tools"]:
            bits.append("no longer called: " + ", ".join(f"`{t}`" for t in r["dropped_tools"]))
        bits += [f"`{x}`" for x in r["arguments"]]
        if r["new"]["no_tools"] != r["old"]["no_tools"]:
            bits.append(f"answered with no tool call in {r['old']['no_tools']} of {r['old']['runs']} runs before, "
                        f"{r['new']['no_tools']} of {r['new']['runs']} after")
        if r["new"]["violations"] or r["old"]["violations"]:
            bits.append(f"runs breaking a rule: {r['old']['violations']} before, {r['new']['violations']} after")
        if bits:
            lines += ["", f"**{r['case']}** ({r['moved']}, p = {r['p_value']:.3g}): " + "; ".join(bits)]
    lines += ["", f"<sub>{s['runs']} runs per case per model · one-sided Fisher exact test, Holm-corrected at alpha {report['alpha']} · "
              f"{report['finished_at']}</sub>"]
    return "\n".join(lines) + "\n"


def html_page(report: dict[str, Any]) -> str:
    from .viewer import _inline_css, esc, route_svg

    s, a, b = report["summary"], report["from"]["label"], report["to"]["label"]
    rows = "".join(
        f"<tr><td class='case'>{esc(r['case'])}</td><td class='num'>{r['old']['matching']} of {r['old']['runs']}</td>"
        f"<td class='num'>{r['new']['matching']} of {r['new']['runs']}</td>"
        f"<td class='result {({'regressed': 'fail', 'improved': 'pass', 'changed': 'inconclusive'}).get(r['moved'], 'none')}'>{esc(r['moved'])}</td>"
        f"<td>{esc(r['where'] or '')}</td></tr>" for r in report["cases"])
    details = "".join(
        f"<details class='case' open><summary>{esc(r['case'])}<span class='state'>{esc(r['moved'])}</span></summary>"
        f"<p class='why'>{esc(r['where'] or 'The new model followed the approved route.')}</p>"
        + "".join(f"<p class='why'>{esc(x)}</p>" for x in r["arguments"])
        + (route_svg(r["record"], ids=False) if r.get("record") else "") + "</details>"
        for r in report["cases"] if r["moved"] != "same")
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>Migration from {esc(a)} to {esc(b)}</title><style>{_inline_css()}</style></head><body><main class='grid'>"
            f"<header class='head full'><h1>Migration from {esc(a)} to {esc(b)}</h1><p class='sub'>{s['moved']} of {s['cases']} cases moved; "
            f"{s['regressed']} reliably regressed, {s['improved']} reliably improved · {s['runs']} runs per case per model</p></header>"
            f"<section class='full'><div class='table-scroll'><table><thead><tr><th>Case</th><th class='num'>{esc(a)}</th><th class='num'>{esc(b)}</th><th>Moved</th>"
            f"<th>Where the new model left the route</th></tr></thead><tbody>{rows}</tbody></table></div></section>"
            f"<section class='full lines'>{details}</section></main></body></html>")


def build_report(cases: list[tuple[str, Recording, Side, Side]], *, alpha: float, runs: int, a: str, b: str) -> dict[str, Any]:
    rows = [compare_case(name, approved, old, new) for name, approved, old, new in cases]
    decide(rows, alpha)
    return {"format": "trajectory-migration/v1", "from": {"label": a}, "to": {"label": b}, "alpha": alpha, "summary": summary(rows, runs),
            "cases": rows, "finished_at": now_iso()}


def write(report: dict[str, Any], out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    plain = {**report, "cases": [{k: v for k, v in r.items() if k != "record"} for r in report["cases"]]}  # the record only draws the HTML
    (out / "migration.json").write_text(json.dumps(plain, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    (out / "migration.md").write_text(markdown(report), encoding="utf-8")
    (out / "migration.html").write_text(html_page(report), encoding="utf-8")


# ---- the two ways to get each side's runs ---------------------------------------------

def side_from_model(spec: str, factory, rec: Recording, rules: Rules, n: int, workers: int) -> Side:
    """Replay `rec` n times with TG_MODEL set to `spec` (put back afterwards)."""
    before = os.environ.get("TG_MODEL")
    os.environ["TG_MODEL"] = spec
    try:
        results = _replay_many(factory, rec, rules, n, 1, workers)
    finally:
        if before is None:
            os.environ.pop("TG_MODEL", None)
        else:
            os.environ["TG_MODEL"] = before
    return Side(spec, [(r, run) for r, run, _ in results])


def side_from_runs(folder: Path, rec: Recording, rules: Rules) -> Side:
    runs = load_runs(folder, rec.case, rec)
    return Side(model_id(runs[0].model) if runs else "", [(r, judge(rec, r, rules)) for r in runs])


def representative(side: Side) -> Recording | None:
    """The new side's most common route, as one of its runs."""
    if not side.runs:
        return None
    common = _routes(side).most_common(1)[0][0]
    return next(rec for rec in side.recordings if tuple(c.tool for c in rec.calls) == common)


def run(cases_dir: Path, *, alpha: float = DEFAULT_ALPHA, suite: dict[str, Any] | None = None, workers: int = 5,
        a: str | None = None, b: str | None = None, factory=None, runs: int = 10,
        from_runs: Path | None = None, to_runs: Path | None = None) -> tuple[dict[str, Any], dict[str, tuple[Recording, Side]]]:
    """Both sides for every case, and the report. Returns (report, case -> (approved, new side)) for approving."""
    cases = []
    new_sides: dict[str, tuple[Recording, Side]] = {}
    for path in case_paths(cases_dir):
        rec = Recording.load(path)
        rules = Rules.for_recording(path, suite)
        if from_runs is not None and to_runs is not None:
            old, new = side_from_runs(from_runs, rec, rules), side_from_runs(to_runs, rec, rules)
        else:
            old = side_from_model(a, factory, rec, rules, runs, workers)
            new = side_from_model(b, factory, rec, rules, runs, workers)
        cases.append((rec.case, rec, old, new))
        new_sides[rec.case] = (rec, new)
    labels = (a or next((s.label for _, _, s, _ in cases if s.label), "old"), b or next((s.label for _, _, _, s in cases if s.label), "new"))
    n = max((s.n for _, _, s, _ in cases), default=runs)
    return build_report(cases, alpha=alpha, runs=n, a=labels[0], b=labels[1]), new_sides
