"""The check's output: a PR comment (GitHub markdown), a JSON summary and the check record.

The comment is short and readable on its own: a verdict line, a timetable of
cases, and for each failed case a line diagram of the approved route against the
runs that drifted, then how to accept the change if it is intended. The full
picture goes into the HTML viewer uploaded as an artifact.

The check record, check.json (trajectory-check/v1), keeps every run's aligned
steps and the point where each run left the approved route, so the report can
be drawn again later: `tg serve` reads it, and so does the static report.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .compare import Row
from .flaky import append_history, flaky_report
from .flaky import comment_section as flaky_section
from .gate import CaseVerdict, SuiteResult
from .recording import Call, now_iso

CHECK_FORMAT = "trajectory-check/v1"
# Which aligned rows fail a run in each comparison mode (the rest are allowed variation).
FAILING = {
    "strict": {"missing", "extra", "args_differ"},
    "unordered": {"missing", "extra", "args_differ"},
    "superset": {"missing", "args_differ"},
    "subset": {"extra", "args_differ"},
    "in_order": {"missing", "args_differ"},
}

MARKER = "<!-- trajectory-gate -->"
GAP = "·" * 10


def _station(name: str) -> str:
    return name


USER_TURN = "│"


def _user_turn_of(r: Row) -> int:
    return (r.expected or r.actual).user_turn


def line_diagram(rows: list[Row]) -> tuple[str, str]:
    """Two aligned lines: the approved route and one run. A skipped step is a dotted gap; an extra step is marked +.

    In a conversation, │ marks where the user spoke again.
    """
    top, bottom = [], []
    previous = None
    for r in rows:
        if previous is not None and _user_turn_of(r) != previous:
            top.append(USER_TURN)
            bottom.append(USER_TURN)
        previous = _user_turn_of(r)
        if r.status == "same":
            name = r.expected.tool
            top.append(name)
            bottom.append(name)
        elif r.status == "args_differ":
            top.append(r.expected.tool)
            bottom.append(r.actual.tool + "*")
        elif r.status == "missing":
            top.append(r.expected.tool)
            bottom.append(GAP[: max(len(r.expected.tool), 4)])
        else:
            top.append(" " * (len(r.actual.tool) + 1))
            bottom.append("+" + r.actual.tool)
    widths = [max(len(a), len(b)) for a, b in zip(top, bottom)]
    pad = lambda parts: " ── ".join(p.ljust(w) for p, w in zip(parts, widths))  # noqa: E731
    return pad(top).rstrip(), pad(bottom).rstrip()


def _explain(v: CaseVerdict) -> list[str]:
    """Plain sentences about what moved, counted over the repeats."""
    what: Counter = Counter()
    for i, run in enumerate(v.runs, start=1):
        for r in run.comparison.rows:
            if r.status == "missing":
                what[f"`{r.expected.tool}` skipped"] += 1
            elif r.status == "extra":
                what[f"`{r.actual.tool}` added"] += 1
            elif r.status == "args_differ":
                what[f"`{r.expected.tool}` called with different arguments ({'; '.join(r.reasons)})"] += 1
        if not run.comparison.passed and not any(r.status != "same" for r in run.comparison.rows):
            what["the same calls in a different order"] += 1
    return [f"{text} in {n} of {v.repeats} runs" for text, n in what.most_common()]


RESULT_WORD = {"pass": "■ passed", "fail": "□ failed", "inconclusive": "◧ inconclusive", "error": "□ error"}
# Failed and errored cases first, then the undecided, then the passes.
STATUS_ORDER = {"fail": 0, "error": 0, "inconclusive": 1, "pass": 2}


def _result_word(v: CaseVerdict) -> str:
    return RESULT_WORD[v.status] + (" (quarantined)" if v.quarantined else "")


def rule_kind(v: CaseVerdict) -> str:
    """What decided the case: an invariant, a budget, the baseline test, or the plain sequence comparison."""
    if v.violations:
        return "invariant"
    over = any(b["status"] == "fail" for b in v.budget)
    undecided = v.status == "inconclusive" and any(b["status"] == "inconclusive" for b in v.budget)
    if v.p_value is None:
        return "budget" if over or undecided else "sequence"
    kind = "baseline test" if v.baseline is not None else "no baseline"
    return f"{kind}, budget" if over else kind


BUDGET_WORD = {"pass": "■ within", "fail": "□ over", "inconclusive": "◧ undecided", "unknown": "– not known"}


def budget_lines(result: SuiteResult) -> list[str]:
    """The budgets in the comment: one line when all are within, else a table of those that are not."""
    rows = [(v, b) for v in result.verdicts for b in v.budget]
    if not rows:
        return []
    cases = len({v.case for v, _ in rows})
    on = f"on {cases} case" + ("s" if cases != 1 else "")
    bad = [(v, b) for v, b in rows if b["status"] != "pass"]
    if not bad:
        return ["", f"All {len(rows)} budget checks {on} are within their limits."]
    counts = Counter(b["status"] for _, b in bad)
    said = ", ".join(f"{n} {w}" for w, n in (("over", counts["fail"]), ("undecided", counts["inconclusive"]), ("not known", counts["unknown"])) if n)
    lines = ["", f"**Budgets**: {said}, of {len(rows)} budget checks {on}.", "",
             "| Case | Budget | Limit | This check | Reference | Result |", "|---|---|---|---|---|---|"]
    order = {"fail": 0, "inconclusive": 1, "unknown": 2}
    for v, b in sorted(bad, key=lambda vb: (order[vb[1]["status"]], vb[0].case)):
        lines.append(f"| {v.case} | {b['metric']} | {b['limit_text']} | {b['observed']} | {b['reference_text']} | {BUDGET_WORD[b['status']]} |")
    return lines


def comment(result: SuiteResult, *, rerecord: str = "uv run tg record --case <case>", details_url: str | None = None,
            flaky: dict[str, Any] | None = None, cases_dir: str = "cases") -> str:
    total = len(result.gating)
    failed = result.failed
    undecided = result.inconclusive
    lines = [MARKER]
    aside = f" {len(result.quarantined)} quarantined case(s) ran but are not counted." if result.quarantined else ""
    if result.verdict == "passed":
        lines += ["> [!NOTE]", f"> Trajectory check passed: {total} of {total} cases follow their approved routes.{aside}"]
    elif result.verdict == "failed":
        also = f" {len(undecided)} more could not be told apart from their baselines." if undecided else ""
        over = sum(1 for v in failed if any(b["status"] == "fail" for b in v.budget))
        what = "drifted" if not over else f"failed ({over} over budget)"
        lines += ["> [!CAUTION]", f"> Trajectory check failed: {len(failed)} of {total} cases {what}.{also}{aside}"]
    else:
        lines += ["> [!WARNING]", f"> Trajectory check inconclusive: no case drifted, but {len(undecided)} of {total} could not be told "
                  f"apart from their baselines with the runs allowed. This does not block the merge by itself.{aside}"]
    lines += model_warning(result)
    lines += ["", "| Case | Runs matching | Rule | Result |", "|---|---:|---|---|"]
    for v in sorted(result.verdicts, key=lambda v: (STATUS_ORDER[v.status], v.case)):
        rule = rule_kind(v)
        lines.append(f"| {v.case} | {v.repeats - v.deviations} of {v.repeats} | {rule} | {_result_word(v)} |")
    lines += budget_lines(result)
    for v in failed + undecided:
        lines += ["", f"**{v.case}**: {v.reason}", ""]
        if v.violations:
            lines += [f"- {x}" for x in v.violations]
        lines += [f"- Note: {x}" for x in v.notes]
        drifted = [(i, r) for i, r in enumerate(v.runs, start=1) if not r.comparison.passed]
        if drifted:
            first = drifted[0][1]
            approved, _ = line_diagram(first.comparison.rows)
            block = [f"approved  {approved}"]
            for i, run in drifted[:4]:
                _, line = line_diagram(run.comparison.rows)
                block.append(f"run {i:<5} {line}")
            lines += ["```text", *block, "```"]
            if len(v.inputs) > 1:
                lines += [f"- `{USER_TURN}` marks where the user spoke again: this case is a conversation of {len(v.inputs)} user turns"]
            lines += [f"- {x}" for x in _explain(v)]
        if lines[-1] != "":
            lines.append("")
        only_budget = not v.violations and not drifted and any(b["status"] != "pass" for b in v.budget)
        if only_budget:
            lines += ["If the new spend is intended, raise the budget in the rules file, or run `tg calibrate` on main once the change "
                      "ships so its medians become the reference; a reviewer approves either change."]
        elif v.status == "inconclusive":
            lines += ["Re-run the check, give this case looser rules, or run `tg calibrate` if its baseline is out of date."]
        else:
            lines += [f"If the new behaviour is right, re-record it with `{rerecord.replace('<case>', v.case)}` and ask a reviewer to approve the new file."]
    lines += flaky_section(flaky, cases_dir=cases_dir)
    if details_url:
        lines += ["", f"[Full diagram for every case]({details_url})"]
    runs = sum(v.repeats for v in result.verdicts)
    cost_text = cost_line(result.verdicts)
    saved = f" · {result.saved} more not needed: stopped once the verdict could not change" if result.saved else ""
    lines += ["", f"<sub>{runs} {result.source} across {len(result.verdicts)} cases{saved} · {cost_text} · alpha {result.alpha}</sub>"]
    return "\n".join(lines) + "\n"


def cost_line(verdicts: list[CaseVerdict]) -> str:
    """What the check cost, for the comment's last line. A run on a local model has no bill, and the line says so."""
    if not verdicts:
        return "cost not known"
    kinds = {v.billing for v in verdicts}
    if kinds == {"local"}:
        return "local model, no API cost"
    cost = [v.cost_usd for v in verdicts]
    if any(c is None for c in cost):
        return "cost not known"
    return f"${sum(cost):.2f}" + (" for the API calls; local-model calls are free" if kinds & {"local", "mixed"} else "")


def model_warning(result: SuiteResult) -> list[str]:
    """One warning when cases were judged against baselines measured on another model."""
    stale = [v for v in result.verdicts if v.model_mismatch]
    if not stale:
        return []
    pairs = sorted({(v.model_mismatch["baseline"], v.model_mismatch["now"]) for v in stale})
    was, now = pairs[0]
    more = f" (and {len(pairs) - 1} other pairing(s))" if len(pairs) > 1 else ""
    return ["", "> [!WARNING]", f"> The baselines of {len(stale)} of {len(result.verdicts)} cases were measured on {was}; this run used {now}{more}. "
            "Their deviation rates may not hold for this model, so the baseline test compares against a rate it never measured. "
            "Recalibrate on main with `tg calibrate` once the new model is the one you ship."]


def summary(result: SuiteResult) -> dict[str, Any]:
    return {
        "passed": result.passed,
        "verdict": result.verdict,
        "alpha": result.alpha,
        "runs_saved": result.saved,
        "cases": [
            {"case": v.case, "status": v.status, "repeats": v.repeats, "deviations": v.deviations, "violations": v.violations,
             "p_value": v.p_value, "p_pass": v.p_pass, "baseline": v.baseline, "reason": v.reason, "cost_usd": v.cost_usd,
             "model": v.model, "model_mismatch": v.model_mismatch, "notes": v.notes, "budget": v.budget}
            for v in result.verdicts
        ],
    }


# ---- the check record ---------------------------------------------------

def _call(c: Call | None) -> dict[str, Any] | None:
    if c is None:
        return None
    d: dict[str, Any] = {"tool": c.tool, "arguments": c.arguments}
    if c.agent is not None:
        d["agent"] = c.agent
    if c.user_turn != 1:
        d["user_turn"] = c.user_turn
    if c.served is not None:
        d["served"] = c.served
    if c.status != "ok":
        d["error"] = (c.error or {}).get("message", "error")
        if c.served == "fault":
            d["error_type"] = (c.error or {}).get("type")
    return d


def _tools_in(violations: list[str]) -> tuple[set[str], set[str], set[str]]:
    """Tools named by invariant messages: (must call, must not call, came too early).

    Calls a pattern rule flagged are marked on their rows ("forbidden") instead.
    """
    must, must_not, early = set(), set(), set()
    for v in violations:
        if m := re.search(r"the agent must stop and report it, but it called (\S+)$", v):
            must_not.add(m.group(1))
        elif m := re.search(r"the agent must (?:retry|hand off with) (\S+), but it did not$", v):
            must.add(m.group(1))
        elif m := re.fullmatch(r"must call (\S+), but it was not called", v):
            must.add(m.group(1))
        elif m := re.match(r"must call (\S+) with .*, but no call matched$", v):
            must.add(m.group(1))
        elif m := re.fullmatch(r"must not call (\S+), but it was called", v):
            must_not.add(m.group(1))
        elif m := re.fullmatch(r"(\S+) must come before (\S+)", v):
            early.add(m.group(2))
    return must, must_not, early


def divergence(rows: list[dict[str, Any]], mode: str, violations: list[str], first_divergence: int | None) -> int | None:
    """The index of the row where a failing run left the approved route.

    The first row that fails the run under its mode, or that an invariant names;
    for a run that only changed the order, the approved step where the order first differs.
    """
    must, must_not, early = _tools_in(violations)
    for k, r in enumerate(rows):
        actual = (r["actual"] or {}).get("tool")
        expected = (r["expected"] or {}).get("tool")
        if (r["status"] in FAILING[mode] or (r["status"] == "missing" and expected in must) or actual in must_not or actual in early
                or r.get("forbidden")):
            return k
    expected_rows = [k for k, r in enumerate(rows) if r["expected"] is not None]
    if first_divergence is not None and expected_rows:
        return expected_rows[min(first_divergence, len(expected_rows) - 1)]
    return 0 if rows else None


def step_of(rows: list[dict[str, Any]], k: int) -> int:
    """The approved step number (from 1) a row sits at; an extra call counts as after the step before it."""
    return sum(1 for r in rows[: k + 1] if r["expected"] is not None) or 1


def runs_label(runs: list[int]) -> str:
    """'run 3', 'runs 1–5', 'runs 2, 4 and 7', or '12 runs'."""
    if len(runs) == 1:
        return f"run {runs[0]}"
    if runs == list(range(runs[0], runs[-1] + 1)):
        return f"runs {runs[0]}–{runs[-1]}"
    if len(runs) <= 4:
        return "runs " + ", ".join(map(str, runs[:-1])) + f" and {runs[-1]}"
    return f"{len(runs)} runs"


def describe_divergence(who: str, rows: list[dict[str, Any]], k: int, violations: list[str], *, conversation: bool = False) -> str:
    """A sentence for the point where `who` ('run 2', 'runs 1–5') left the approved route."""
    who = who[:1].upper() + who[1:]
    r = rows[k]
    step = step_of(rows, k)
    exp, act = r["expected"], r["actual"]
    if conversation:  # say which user turn, since step numbers run on across the whole conversation
        turn = (exp or act).get("user_turn", 1)
        text = describe_divergence(who, rows, k, violations)
        return text.replace(f" at step {step}:", f" at step {step}, in user turn {turn}:", 1).replace(
            f" after step {sum(1 for x in rows[:k] if x['expected'] is not None)}:", f" after step {sum(1 for x in rows[:k] if x['expected'] is not None)}, in user turn {turn}:", 1).replace(
            " before step 1:", f" before step 1, in user turn {turn}:", 1)
    if r["status"] == "missing":
        what = f"{exp['tool']} was skipped"
    elif r["status"] == "extra":
        before = sum(1 for x in rows[:k] if x["expected"] is not None)
        where = f"after step {before}" if before else "before step 1"
        rule = r.get("forbidden")
        if rule:
            why = "which the rules forbid" + (f": {rule}" if rule != act["tool"] else "")
        elif act["tool"] in _tools_in(violations)[1]:
            why = "which the rules forbid"
        else:
            why = "which the approved route does not have"
        return f"{who} left the approved route {where}: called {act['tool']}, {why}."
    elif r["status"] == "args_differ":
        what = f"{act['tool']} was called with different arguments ({'; '.join(r['reasons'])})"
    elif r.get("forbidden"):
        what = f"{act['tool']} was called as the rules forbid: {r['forbidden']}"
    else:
        what = f"{act['tool']} came out of order" if not violations else f"{act['tool']}: {'; '.join(violations)}"
    return f"{who} left the approved route at step {step}: {what}."


def _run_record(i: int, run: Any) -> dict[str, Any]:
    c = run.comparison
    flagged = {id(call): rule for call, rule in getattr(run, "flagged", [])}
    rows = [{"status": r.status, "expected": _call(r.expected), "actual": _call(r.actual), "reasons": r.reasons,
             **({"forbidden": flagged[id(r.actual)]} if r.actual is not None and id(r.actual) in flagged else {})} for r in c.rows]
    matches = run.matches
    at = None if matches else divergence(rows, c.mode, run.violations, c.first_divergence)
    return {"run": i, "matches": matches, "summary": c.summary, "violations": run.violations, "diverged_at": at,
            "misses": sum(1 for r in c.rows if r.actual is not None and r.actual.served == "miss"), "rows": rows}


def _routes(runs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[int, int]]:
    """Runs that took the same route are drawn as one line: (routes, run number -> route number)."""
    routes: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    of: dict[int, int] = {}
    for r in runs:
        key = json.dumps([r["rows"], r["violations"], r["matches"]], sort_keys=True, default=str)
        if key not in seen:
            seen[key] = len(routes) + 1
            routes.append({"route": seen[key], "runs": [], **{k: r[k] for k in ("matches", "summary", "violations", "diverged_at", "misses", "rows")}})
        routes[seen[key] - 1]["runs"].append(r["run"])
        of[r["run"]] = seen[key]
    for route in routes:
        route["label"] = runs_label(route["runs"])
    return routes, of


def case_record(v: CaseVerdict) -> dict[str, Any]:
    runs = [_run_record(i, r) for i, r in enumerate(v.runs, start=1)]
    routes, of = _routes(runs)
    approved = [row["expected"] for row in runs[0]["rows"] if row["expected"] is not None] if runs else []
    first = next((r for r in routes if not r["matches"]), None)
    where = None
    if first is not None and first["diverged_at"] is not None:
        k = first["diverged_at"]
        where = {"run": first["runs"][0], "route": first["route"], "row": k, "step": step_of(first["rows"], k),
                 "text": describe_divergence(first["label"], first["rows"], k, first["violations"], conversation=len(v.inputs) > 1)}
    return {
        "case": v.case, "status": v.status, "repeats": v.repeats, "deviations": v.deviations, "rule": rule_kind(v), "saved": v.saved,
        "mode": v.runs[0].comparison.mode if v.runs else None, "violations": v.violations, "p_value": v.p_value,
        "p_pass": v.p_pass, "baseline": v.baseline, "baseline_measured": v.baseline_measured, "pass_when": v.pass_when,
        "quarantined": v.quarantined, "model": v.model, "model_mismatch": v.model_mismatch, "notes": v.notes, "reason": v.reason, "cost_usd": v.cost_usd, "explain": _explain(v),
        **({"billing": v.billing} if v.billing != "api" else {}),
        "approved": approved, "divergence": where, "inputs": v.inputs, "budget": v.budget,
        "runs": [{"run": r["run"], "matches": r["matches"], "route": of[r["run"]]} for r in runs], "routes": routes,
    }


def check_record(result: SuiteResult, **meta: Any) -> dict[str, Any]:
    """Everything the viewer needs to draw the check again. `meta` says what was checked: agent, model, folders, times."""
    return {
        "format": CHECK_FORMAT, "passed": result.passed, "verdict": result.verdict, "alpha": result.alpha, "runs_saved": result.saved,
        "source": result.source,
        "counts": {"cases": len(result.verdicts), "failed": len(result.failed), "inconclusive": len(result.inconclusive),
                   "replays": sum(v.repeats for v in result.verdicts)},
        **meta, "cases": [case_record(v) for v in result.verdicts],
    }


def write_report(result: SuiteResult, out: Path, *, rerecord: str, details_url: str | None = None, **meta: Any) -> str:
    """Write comment.md, summary.json, check.json and report.html into `out`, and add the check to history.jsonl; returns the comment."""
    from .viewer import render  # the viewer draws from the record built here

    out.mkdir(parents=True, exist_ok=True)
    meta.setdefault("finished_at", now_iso())
    record = check_record(result, **meta)
    record["flaky"] = flaky_report(record, append_history(out, record))
    body = comment(result, rerecord=rerecord, details_url=details_url, flaky=record["flaky"], cases_dir=str(meta.get("cases_dir") or "cases"))
    (out / "comment.md").write_text(body, encoding="utf-8", newline="\n")
    (out / "summary.json").write_text(json.dumps(summary(result), indent=2), encoding="utf-8")
    (out / "check.json").write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8", newline="\n")
    (out / "report.html").write_text(render(record), encoding="utf-8", newline="\n")
    return body


def load_check(out: Path) -> dict[str, Any] | None:
    """The last check record in a report folder, or None if no check has written one."""
    path = out / "check.json"
    if not path.exists():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    if record.get("format") != CHECK_FORMAT:
        raise ValueError(f"{path} is not a {CHECK_FORMAT} record")
    return record
