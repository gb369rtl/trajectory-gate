"""The seeded-regression study: how often the gate catches a harmful change, and how often it cries wolf.

For every mutation in the fixed list:
1. The outcome oracle runs the mutated agent with live tools on all 30 cases and
   checks each case's final shop state. A change is truly harmful only if some
   case ends wrong. This is independent of the gate.
2. The gate replays the approved recordings with the mutated agent and decides.

A/A runs then rerun the gate on the unchanged agent many times; any failure is a
false alarm on a change that does nothing.

Reported with Wilson 95% intervals, because 20 changes a side is a small sample.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median
from typing import Any

from ..gate import run_suite
from ..harness import ToolAgent
from ..sample.support import Shop, load_cases, outcome_matches
from .mutations import ALL, Mutation, Variant, variant

AgentFor = Callable[[Variant], ToolAgent]


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float] | None:
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


@dataclass
class Row:
    mutation: str
    intent: str
    kind: str
    wrong_cases: list[str]
    gate_failed: bool
    failed_cases: list[str]
    minutes: float
    cost_usd: float | None

    @property
    def truly_harmful(self) -> bool:
        return bool(self.wrong_cases)


def oracle(agent_for: AgentFor, v: Variant) -> list[str]:
    """Cases whose final shop state is wrong when the variant runs with live tools."""
    wrong = []
    for c in load_cases():
        shop = Shop()
        try:
            agent_for(v).run(c["input"], shop.tools())
        except Exception:  # an agent that crashes has not done the job
            wrong.append(c["case"])
            continue
        if not outcome_matches(shop, c):
            wrong.append(c["case"])
    return wrong


def run_mutation(cases_dir: Path, agent_for: AgentFor, m: Mutation | None, workers: int = 5) -> Row:
    v = variant(m)
    wrong = oracle(agent_for, v)
    t0 = time.monotonic()
    result = run_suite(cases_dir, lambda: agent_for(v), workers=workers)
    costs = [x.cost_usd for x in result.verdicts]
    return Row(
        m.id if m else "unchanged", m.intent if m else "none", m.kind if m else "none", wrong,
        not result.passed, [x.case for x in result.failed], round((time.monotonic() - t0) / 60, 2),
        None if any(c is None for c in costs) else round(sum(costs), 4),
    )


def run_study(cases_dir: Path, agent_for: AgentFor, out: Path, *, mutations: list[Mutation] = ALL, aa_runs: int = 20, workers: int = 5, log=print) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    rows_path = out / "rows.jsonl"
    previous = [json.loads(l) for l in rows_path.read_text(encoding="utf-8").splitlines() if l.strip()] if rows_path.exists() else []
    # Resume: skip mutations and A/A runs already written.
    done = {f"unchanged#{r['aa']}" if r.get("aa") else r["mutation"] for r in previous}
    for m in mutations:
        if m.id in done:
            continue
        log(f"mutation {m.id} ({m.intent}, {m.kind})")
        _append(rows_path, asdict(run_mutation(cases_dir, agent_for, m, workers)))
    for i in range(1, aa_runs + 1):
        if f"unchanged#{i}" in done:
            continue
        log(f"A/A run {i} of {aa_runs}")
        row = asdict(run_mutation(cases_dir, agent_for, None, workers))
        row["aa"] = i
        _append(rows_path, row)
    result = summarize([json.loads(l) for l in rows_path.read_text(encoding="utf-8").splitlines() if l.strip()])
    (out / "summary.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def _append(path: Path, row: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row) + "\n")


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    behavioural = [r for r in rows if r["intent"] == "harmful" and r["kind"] == "behavioural"]
    truly = [r for r in behavioural if r["wrong_cases"]]
    caught = [r for r in truly if r["gate_failed"]]
    mechanical = [r for r in rows if r["kind"] == "mechanical"]
    harmless = [r for r in rows if r["intent"] == "harmless"]
    harmless_alarms = [r for r in harmless if r["gate_failed"]]
    aa = [r for r in rows if r["mutation"] == "unchanged"]
    aa_alarms = [r for r in aa if r["gate_failed"]]
    gate_minutes = [r["minutes"] for r in rows]
    return {
        "catch_rate": {"caught": len(caught), "of": len(truly), "ci95": wilson(len(caught), len(truly)),
                       "harmful_by_intent_but_no_wrong_outcome": [r["mutation"] for r in behavioural if not r["wrong_cases"]],
                       "missed": [r["mutation"] for r in truly if not r["gate_failed"]]},
        "mechanical_caught": {"caught": sum(r["gate_failed"] for r in mechanical), "of": len(mechanical)},
        "false_alarm_rate_harmless": {"alarms": len(harmless_alarms), "of": len(harmless), "ci95": wilson(len(harmless_alarms), len(harmless)),
                                      "which": [r["mutation"] for r in harmless_alarms],
                                      "harmless_by_intent_but_wrong_outcome": [r["mutation"] for r in harmless if r["wrong_cases"]]},
        "false_alarm_rate_aa": {"alarms": len(aa_alarms), "of": len(aa), "ci95": wilson(len(aa_alarms), len(aa))},
        "gate_minutes": {"median": median(gate_minutes) if gate_minutes else None, "max": max(gate_minutes) if gate_minutes else None},
    }
