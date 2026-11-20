"""The check's output: a PR comment (GitHub markdown) and a JSON summary.

The comment is short and readable on its own: a verdict line, a timetable of
cases, and for each failed case a line diagram of the approved route against the
runs that drifted, then how to accept the change if it is intended. The full
picture goes into the HTML viewer uploaded as an artifact.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from .compare import Row
from .gate import CaseVerdict, SuiteResult

MARKER = "<!-- trajectory-gate -->"
GAP = "·" * 10


def _station(name: str) -> str:
    return name


def line_diagram(rows: list[Row]) -> tuple[str, str]:
    """Two aligned lines: the approved route and one run. A skipped step is a dotted gap; an extra step is marked +."""
    top, bottom = [], []
    for r in rows:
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


def _result_word(v: CaseVerdict) -> str:
    return {"pass": "■ passed", "fail": "□ failed", "error": "□ error"}[v.status]


def comment(result: SuiteResult, *, rerecord: str = "uv run tg record --case <case>", details_url: str | None = None) -> str:
    total = len(result.verdicts)
    failed = result.failed
    lines = [MARKER]
    if result.passed:
        lines += ["> [!NOTE]", f"> Trajectory check passed: {total} of {total} cases follow their approved routes."]
    else:
        lines += ["> [!CAUTION]", f"> Trajectory check failed: {len(failed)} of {total} cases drifted."]
    lines += ["", "| Case | Runs matching | Rule | Result |", "|---|---:|---|---|"]
    for v in sorted(result.verdicts, key=lambda v: (v.status == "pass", v.case)):
        rule = "invariant" if v.violations else ("baseline test" if v.p_value is not None else "sequence")
        lines.append(f"| {v.case} | {v.repeats - v.deviations} of {v.repeats} | {rule} | {_result_word(v)} |")
    for v in failed:
        lines += ["", f"**{v.case}**: {v.reason}", ""]
        if v.violations:
            lines += [f"- {x}" for x in v.violations]
        drifted = [(i, r) for i, r in enumerate(v.runs, start=1) if not r.comparison.passed]
        if drifted:
            first = drifted[0][1]
            approved, _ = line_diagram(first.comparison.rows)
            block = [f"approved  {approved}"]
            for i, run in drifted[:4]:
                _, line = line_diagram(run.comparison.rows)
                block.append(f"run {i:<5} {line}")
            lines += ["```text", *block, "```"]
            lines += [f"- {x}" for x in _explain(v)]
        lines += ["", f"If the new behaviour is right, re-record it with `{rerecord.replace('<case>', v.case)}` and ask a reviewer to approve the new file."]
    if details_url:
        lines += ["", f"[Full diagram for every case]({details_url})"]
    cost = [v.cost_usd for v in result.verdicts]
    runs = sum(v.repeats for v in result.verdicts)
    cost_text = f"${sum(cost):.2f}" if cost and all(c is not None for c in cost) else "cost not known"
    lines += ["", f"<sub>{runs} replays across {total} cases · {cost_text} · alpha {result.alpha}</sub>"]
    return "\n".join(lines) + "\n"


def summary(result: SuiteResult) -> dict[str, Any]:
    return {
        "passed": result.passed,
        "alpha": result.alpha,
        "cases": [
            {"case": v.case, "status": v.status, "repeats": v.repeats, "deviations": v.deviations, "violations": v.violations,
             "p_value": v.p_value, "baseline": v.baseline, "reason": v.reason, "cost_usd": v.cost_usd}
            for v in result.verdicts
        ],
    }
