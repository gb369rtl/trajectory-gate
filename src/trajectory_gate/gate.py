"""Repeats and the verdict: run each case several times and decide pass or fail.

A model does not answer the same way every time, so one replay proves little.
Each case is replayed several times and judged on two tiers:

1. Invariants (must_call, must_not_call, order) fail the case on any violation
   in any repeat. These are the steps that must always happen.
2. Sequence deviations are counted and tested against the case's baseline: the
   deviation rate the approved build shows on main, measured by `calibrate` and
   stored in the rules file. A one-sided binomial test asks whether the change
   deviates more than that baseline; Holm's correction keeps the chance of a
   false alarm across all cases at alpha.

Repeats are adaptive: a case starts with a few runs and escalates only if it
deviates, so a green pull request stays cheap while a red one gets enough runs
to be sure. A case may instead require an exact count, such as `5 of 5`.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .harness import ToolAgent
from .recording import Recording
from .replay import replay
from .rules import CaseRun, Rules, judge

DEFAULT_SEQUENCE = {"test": "binomial_vs_baseline", "alpha": 0.01, "start_repeats": 5, "max_repeats": 30}


def binomial_tail(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    return min(1.0, sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1)))


def baseline_rate(baseline: dict[str, Any] | None) -> float | None:
    """The approved build's deviation rate, with one pseudo-count each way so a clean baseline is not zero."""
    if not baseline:
        return None
    return (baseline["deviations"] + 1) / (baseline["runs"] + 2)


def parse_pass_when(text: str) -> tuple[int, int]:
    """'5 of 5' -> (5, 5)."""
    left, _, right = text.partition(" of ")
    return int(left), int(right)


@dataclass
class CaseVerdict:
    case: str
    status: str  # pass | fail | error
    repeats: int
    deviations: int
    violations: list[str]
    p_value: float | None
    baseline: float | None
    runs: list[CaseRun] = field(repr=False, default_factory=list)
    replays: list[Recording] = field(repr=False, default_factory=list)
    reason: str = ""
    cost_usd: float | None = None

    @property
    def first_deviation(self) -> CaseRun | None:
        return next((r for r in self.runs if not r.matches), None)


AgentFactory = Callable[[], ToolAgent]


def _replay_many(factory: AgentFactory, rec: Recording, rules: Rules, n: int, start: int, workers: int) -> list[tuple[Recording, CaseRun, float | None]]:
    ignored = rules.ignored_in_lookup()

    def one(i: int):
        replayed, run, _ = replay(factory(), rec, ignored=ignored, repeat=start + i)
        return replayed, judge(rec, replayed, rules), run.usage.cost_usd

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, range(n)))


def run_case(path: Path, factory: AgentFactory, *, workers: int = 5) -> CaseVerdict:
    rec = Recording.load(path)
    rules = Rules.for_recording(path)
    seq = {**DEFAULT_SEQUENCE, **(rules.verdict.get("sequence") or {})}
    pass_when = rules.verdict.get("pass_when")
    planned = parse_pass_when(pass_when)[1] if pass_when else int(seq["start_repeats"])
    results = _replay_many(factory, rec, rules, planned, 1, workers)
    deviations = sum(not r.comparison.passed for _, r, _ in results)
    broken = any(r.violations for _, r, _ in results)
    # An invariant break already decides the case, so no more paid runs are spent on it.
    if not pass_when and deviations and not broken and planned < int(seq["max_repeats"]):
        results += _replay_many(factory, rec, rules, int(seq["max_repeats"]) - planned, planned + 1, workers)
        deviations = sum(not r.comparison.passed for _, r, _ in results)

    runs = [r for _, r, _ in results]
    violations = sorted({v for r in runs for v in r.violations})
    costs = [c for _, _, c in results]
    cost = None if any(c is None for c in costs) else sum(costs)
    n = len(runs)
    verdict = CaseVerdict(rec.case, "pass", n, deviations, violations, None, baseline_rate(rules.baseline), runs, [x for x, _, _ in results], cost_usd=cost)
    if violations:
        verdict.status, verdict.reason = "fail", "invariant broken: " + "; ".join(violations)
    elif pass_when:
        need, _ = parse_pass_when(pass_when)
        if n - deviations < need:
            verdict.status, verdict.reason = "fail", f"{n - deviations} of {n} runs matched; the case requires {pass_when}"
    elif deviations:
        p0 = verdict.baseline if verdict.baseline is not None else 0.0
        verdict.p_value = binomial_tail(deviations, n, p0) if p0 > 0 else 0.0
        verdict.reason = f"{deviations} of {n} runs deviated; baseline rate {p0:.3f}"
    return verdict


@dataclass
class SuiteResult:
    verdicts: list[CaseVerdict]
    alpha: float

    @property
    def passed(self) -> bool:
        return all(v.status == "pass" for v in self.verdicts)

    @property
    def failed(self) -> list[CaseVerdict]:
        return [v for v in self.verdicts if v.status != "pass"]


def holm(verdicts: list[CaseVerdict], alpha: float) -> None:
    """Holm step-down over the cases that deviated: fail those whose p-value clears its threshold."""
    tested = sorted((v for v in verdicts if v.p_value is not None and v.status == "pass"), key=lambda v: v.p_value)
    m = len([v for v in verdicts if v.status == "pass"])
    for rank, v in enumerate(tested):
        threshold = alpha / max(m - rank, 1)
        if v.p_value <= threshold:
            v.status = "fail"
            v.reason += f"; p = {v.p_value:.4g} at or below the Holm threshold {threshold:.4g}"
        else:
            break


def run_suite(cases_dir: Path, factory: AgentFactory, *, alpha: float = DEFAULT_SEQUENCE["alpha"], workers: int = 5, only: list[str] | None = None) -> SuiteResult:
    paths = sorted(p for p in cases_dir.glob("*.yaml") if not p.name.endswith(".rules.yaml"))
    if only:
        paths = [p for p in paths if p.stem in only]
    verdicts = []
    for p in paths:
        try:
            verdicts.append(run_case(p, factory, workers=workers))
        except Exception as exc:  # a broken case is reported, not fatal to the suite
            verdicts.append(CaseVerdict(p.stem, "error", 0, 0, [], None, None, reason=f"{type(exc).__name__}: {exc}"))
    holm(verdicts, alpha)
    return SuiteResult(verdicts, alpha)


def calibrate(cases_dir: Path, factory: AgentFactory, *, runs: int = 30, workers: int = 5, build: str = "") -> dict[str, dict[str, Any]]:
    """Replay the approved build many times and store each case's natural deviation rate in its rules file."""
    out = {}
    for path in sorted(p for p in cases_dir.glob("*.yaml") if not p.name.endswith(".rules.yaml")):
        rec = Recording.load(path)
        rules = Rules.for_recording(path)
        results = _replay_many(factory, rec, rules, runs, 1, workers)
        deviations = sum(not r.comparison.passed for _, r, _ in results)
        rules.baseline = {"runs": runs, "deviations": deviations, "measured_on": build or "unknown"}
        rules_path = path.with_name(path.name.replace(".yaml", ".rules.yaml"))
        rules_path.write_text(yaml.safe_dump(rules.to_dict(), sort_keys=False), encoding="utf-8", newline="\n")
        out[rec.case] = rules.baseline
    return out
