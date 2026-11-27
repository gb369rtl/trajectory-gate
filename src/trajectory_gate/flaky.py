"""The flaky-case report: which cases make the gate noisy, so a team can fix or quarantine them on purpose.

A case is listed when its verdict changed between the last few checks of the same
agent and model, or when its baseline (the approved build's own deviation rate,
measured by `tg calibrate`) is high. Each comes with its rates, so the decision
to loosen its rules, re-record it or quarantine it is made on numbers.

Cases with no baseline are listed apart: any deviation fails them, which is the
strictest setting and the likeliest to flap with a real model.

Every check appends one line to history.jsonl in its report folder (kept to the
last 200). The GitHub Action carries that file from run to run in the Actions
cache, so the nightly run on main and the pull requests that follow read the
same history.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HISTORY = "history.jsonl"
KEEP = 200
WINDOW = 5            # checks looked back over
HIGH_BASELINE = 0.1   # a baseline at or above this deviation rate counts as flaky
WORD = {"pass": "passed", "fail": "failed", "inconclusive": "inconclusive", "error": "error"}
GLYPH = {"pass": "■", "fail": "□", "inconclusive": "◧", "error": "□"}


def entry(record: dict[str, Any]) -> dict[str, Any]:
    """One line of history: what was checked, and each case's verdict and counts."""
    return {
        "finished_at": record.get("finished_at"), "agent": record.get("agent"),
        "model": (record.get("model") or {}).get("label"), "cases_dir": record.get("cases_dir"),
        "build": record.get("build"), "verdict": record.get("verdict"),
        "cases": {c["case"]: {"status": c["status"], "repeats": c["repeats"], "deviations": c["deviations"]} for c in record["cases"]},
    }


def read_history(out: Path) -> list[dict[str, Any]]:
    path = out / HISTORY
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:  # a torn line from an interrupted write is skipped, not fatal
            continue
    return rows


def append_history(out: Path, record: dict[str, Any]) -> list[dict[str, Any]]:
    """Add this check to the folder's history and return the history including it."""
    rows = (read_history(out) + [entry(record)])[-KEEP:]
    (out / HISTORY).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8", newline="\n")
    return rows


def _same_target(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return all(a.get(k) == b.get(k) for k in ("agent", "model", "cases_dir"))


def flaky_report(record: dict[str, Any], history: list[dict[str, Any]], *, window: int = WINDOW,
                 high_baseline: float = HIGH_BASELINE) -> dict[str, Any]:
    """The flaky cases in `record`, looking back over the last `window` checks of the same agent, model and cases."""
    current = entry(record)
    recent = [h for h in history if _same_target(h, current)][-window:]
    if not recent or recent[-1].get("finished_at") != current.get("finished_at") or recent[-1].get("cases") != current["cases"]:
        recent = (recent + [current])[-window:]  # the check itself always counts
    cases, no_baseline, quarantined = [], [], []
    for c in record["cases"]:
        name = c["case"]
        b = c.get("baseline_measured")
        seen = [h["cases"][name] for h in recent if name in h.get("cases", {})]
        statuses = [s["status"] for s in seen]
        runs = sum(s["repeats"] for s in seen)
        deviations = sum(s["deviations"] for s in seen)
        why = []
        if b and b.get("runs") and b["deviations"] / b["runs"] >= high_baseline:
            why.append(f"its baseline is high: {b['deviations']} of {b['runs']} runs of the approved build deviate")
        if len(set(statuses)) > 1:
            why.append(f"its verdict changed in the last {len(statuses)} checks: " + ", ".join(WORD.get(s, s) for s in statuses))
        if c.get("quarantined"):
            quarantined.append({"case": name, "reason": c["quarantined"], "status": c["status"]})
        if why:
            cases.append({
                "case": name, "why": why, "status": c["status"], "quarantined": c.get("quarantined"),
                "baseline": {"runs": b["runs"], "deviations": b["deviations"]} if b else None,
                "recent": {"checks": len(seen), "runs": runs, "deviations": deviations, "statuses": statuses,
                           "rate": round(deviations / runs, 3) if runs else None},
            })
        if not b and not c.get("pass_when") and c["status"] != "error":
            no_baseline.append(name)
    return {"window": window, "checks": len(recent), "high_baseline": high_baseline, "cases": cases,
            "no_baseline": no_baseline, "quarantined": quarantined}


def statuses_text(statuses: list[str]) -> str:
    """■ □ ■, oldest first."""
    return " ".join(GLYPH.get(s, "·") for s in statuses)


def comment_section(flaky: dict[str, Any] | None, *, cases_dir: str = "cases") -> list[str]:
    """Markdown for the PR comment: the flaky cases and the uncalibrated ones, folded away."""
    if not flaky or not (flaky["cases"] or flaky["no_baseline"] or flaky["quarantined"]):
        return []
    bits = []
    if flaky["cases"]:
        bits.append(f"{len(flaky['cases'])} flaky")
    if flaky["quarantined"]:
        bits.append(f"{len(flaky['quarantined'])} quarantined")
    if flaky["no_baseline"]:
        bits.append(f"{len(flaky['no_baseline'])} with no baseline")
    lines = ["", f"<details><summary>Cases that make this gate noisy: {', '.join(bits)}</summary>", ""]
    if flaky["cases"]:
        lines += [f"Over the last {flaky['checks']} check(s) of this agent and model:", "",
                  "| Case | Why | Baseline | Last checks, oldest first | Deviated |", "|---|---|---:|---|---:|"]
        for f in flaky["cases"]:
            b = f["baseline"]
            base = f"{b['deviations']} of {b['runs']}" if b else "none"
            r = f["recent"]
            lines.append(f"| {f['case']} | {'; '.join(f['why'])} | {base} | {statuses_text(r['statuses'])} | {r['deviations']} of {r['runs']} |")
        lines.append("")
    if flaky["quarantined"]:
        lines += ["Quarantined (they run and are reported, but do not decide the check): "
                  + "; ".join(f"{q['case']} ({q['reason']}; this run: {WORD.get(q['status'], q['status'])})" for q in flaky["quarantined"]), ""]
    if flaky["no_baseline"]:
        shown = ", ".join(flaky["no_baseline"][:12]) + (f" and {len(flaky['no_baseline']) - 12} more" if len(flaky["no_baseline"]) > 12 else "")
        lines += [f"No baseline, so any deviation fails them: {shown}. Measure one on main with "
                  f"`tg calibrate --cases {cases_dir} --runs 30`.", ""]
    lines += ["To take a case out of the gate while it is fixed, add `verdict: {quarantine: \"why\"}` to its rules file; "
              "the change is reviewed like any other.", "", "</details>"]
    return lines
