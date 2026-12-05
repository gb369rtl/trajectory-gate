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

A deviating case that the test does not fail is not simply passed. It passes
only if its runs also rule out a real rise: a second one-sided test asks
whether the rate could be as high as the baseline plus `margin` (0.2 by
default), and passes the case when that is unlikely (at most `beta`). When
neither test decides, the case is inconclusive: its deviation rate cannot be
told apart from its baseline with the runs allowed. Forcing such a case to pass
or fail is what makes a gate flap between runs of unchanged code.

Repeats are adaptive: a case starts with a few runs and escalates only if it
deviates, so a green pull request stays cheap while a red one gets enough runs
to be sure. A case may instead require an exact count, such as `5 of 5`.

A case's budget (budget.py) is judged on the same runs: a ceiling broken by
any run, or a median rise beyond both the allowed rise and the approved
build's own spread, fails the case; a rise within that spread leaves an
otherwise passing case inconclusive.

Runs made elsewhere (`--from-runs`: Claude Code or Codex runs from tg run-cli,
or any imported trajectories) are judged the same way, on the runs given:
there is no escalation, so a case the runs cannot decide is inconclusive and
says that more runs would decide it.

Escalation stops as soon as the verdict cannot change (curtailment): after each
batch of runs, if every way the remaining runs could turn out gives the same
verdict at `max_repeats`, the rest are not run. A fail is certain once even
all-matching remaining runs leave the p-value at or below alpha divided by the
number of cases, the strictest threshold Holm's correction can apply; a pass or
an inconclusive verdict is certain once even all-deviating remaining runs cannot
reach alpha, the loosest one. The verdicts are exactly those of running every
repeat, so the false-alarm rate is unchanged; only the runs that could not
matter are saved, and the report counts them.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import budget as budgets
from .harness import ToolAgent, model_id
from .recording import Recording
from .replay import replay
from .rules import CaseRun, Rules, judge, rules_path

DEFAULT_SEQUENCE = {"test": "binomial_vs_baseline", "alpha": 0.01, "start_repeats": 5, "max_repeats": 30,
                    "margin": 0.2, "beta": 0.1, "early_stop": True}


def binomial_tail(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    return min(1.0, sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1)))


def binomial_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p)."""
    if k < 0:
        return 0.0
    return min(1.0, sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(0, min(k, n) + 1)))


def baseline_rate(baseline: dict[str, Any] | None) -> float | None:
    """The approved build's deviation rate, with one pseudo-count each way so a clean baseline is not zero."""
    if not baseline:
        return None
    return (baseline["deviations"] + 1) / (baseline["runs"] + 2)


def baseline_mismatch(baseline: dict[str, Any] | None, model: dict[str, Any]) -> dict[str, Any] | None:
    """When the baseline was measured on another model than this run used, say so: its rate may not hold.

    Two ways to differ: another provider:model was asked for, or the same name was
    served by another model (the provider reports which one in its response, so a
    silent alias update shows up here). A baseline that predates recording the model
    cannot be compared, and is left alone.
    """
    if not baseline or not baseline.get("model"):
        return None
    now = model_id(model)
    if baseline["model"] != now:
        return {"baseline": baseline["model"], "now": now,
                "text": f"baseline measured on {baseline['model']}; this run used {now}; recalibrate with tg calibrate"}
    then_served, now_served = baseline.get("served_by"), model.get("response_model")
    if then_served and now_served and then_served != now_served:
        return {"baseline": f"{now} (served by {then_served})", "now": f"{now} (served by {now_served})",
                "text": f"baseline measured when {now} was served by {then_served}; this run was served by {now_served}; recalibrate with tg calibrate"}
    return None


def parse_pass_when(text: str) -> tuple[int, int]:
    """'5 of 5' -> (5, 5)."""
    left, _, right = text.partition(" of ")
    return int(left), int(right)


@dataclass
class CaseVerdict:
    case: str
    status: str  # pass | fail | inconclusive | error
    repeats: int
    deviations: int
    violations: list[str]
    p_value: float | None
    baseline: float | None
    runs: list[CaseRun] = field(repr=False, default_factory=list)
    replays: list[Recording] = field(repr=False, default_factory=list)
    reason: str = ""
    cost_usd: float | None = None
    billing: str = "api"  # api | local | mixed: "local" means the replays ran on a model the user runs, so cost_usd is 0 and no bill
    # The second test, for a deviating case with a baseline: P(this few deviations | rate = baseline + margin).
    p_pass: float | None = None
    margin: float | None = None
    beta: float | None = None
    baseline_measured: dict[str, Any] | None = None  # the baseline as calibrate wrote it
    pass_when: str | None = None
    quarantined: str | None = None  # why the case is out of the gate, from its rules file
    model: str | None = None  # provider:model the replays ran on
    model_mismatch: dict[str, Any] | None = None  # the baseline was measured on another model
    notes: list[str] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)  # the user messages, more than one in a conversation
    saved: int = 0  # repeats not run because the verdict could no longer change
    budget: list[dict[str, Any]] = field(default_factory=list)  # one row per budget limit, from budget.judge

    @property
    def first_deviation(self) -> CaseRun | None:
        return next((r for r in self.runs if not r.matches), None)


AgentFactory = Callable[[], ToolAgent]
# Called as progress(event, data) while a suite runs: "start" with the case names,
# then "case" once each case is decided.
Progress = Callable[[str, dict[str, Any]], None]


class Stopped(Exception):
    """The check was stopped before every case was decided."""


def case_paths(cases_dir: Path) -> list[Path]:
    """The recordings in a folder: every YAML file except rules files."""
    return sorted(p for p in cases_dir.glob("*.yaml") if not p.name.endswith(".rules.yaml"))


def _replay_many(factory: AgentFactory, rec: Recording, rules: Rules, n: int, start: int, workers: int,
                 stop: threading.Event | None = None) -> list[tuple[Recording, CaseRun, float | None]]:
    ignored = rules.ignored_in_lookup()

    def one(i: int):
        if stop is not None and stop.is_set():
            raise Stopped
        replayed, run, _ = replay(factory(), rec, ignored=ignored, repeat=start + i, faults=rules.faults)
        return replayed, judge(rec, replayed, rules), run.usage.cost_usd

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, range(n)))


def settled(k: int, n: int, total: int, p0: float, p1: float, alpha: float, beta: float, cases: int) -> str | None:
    """The verdict `total` runs must give after `k` deviations in the first `n`, or None while it can still change.

    fail: even if every remaining run matches, p stays at or below alpha / cases (Holm's strictest threshold).
    pass / inconclusive: even if every remaining run deviates, p stays above alpha (Holm's loosest), and the
    pass test (P(this few deviations | rate = p1) <= beta) holds for every outcome, or for none.
    """
    if binomial_tail(k, total, p0) <= alpha / max(cases, 1):
        return "fail"
    most = k + (total - n)
    if binomial_tail(most, total, p0) > alpha:
        if binomial_cdf(most, total, p1) <= beta:
            return "pass"
        if binomial_cdf(k, total, p1) > beta:
            return "inconclusive"
    return None


def _number(path: Path) -> tuple[int, str]:
    digits = "".join(ch if ch.isdigit() else " " for ch in path.stem).split()
    return (int(digits[-1]) if digits else 0, path.name)


def load_runs(runs_dir: Path, case: str, approved: Recording) -> list[Recording]:
    """The runs of one case made elsewhere: runs_dir/<case>/*.yaml, or raw *.jsonl (imported, with the case's prompt)."""
    from .importers import load

    folder = runs_dir / case
    if not folder.is_dir():
        return []
    yaml_runs = {p.stem: p for p in folder.glob("*.yaml") if not p.name.endswith(".rules.yaml")}
    raw = {p.stem: p for p in folder.glob("*.jsonl") if p.stem not in yaml_runs}
    out = []
    for path in sorted([*yaml_runs.values(), *raw.values()], key=_number):
        rec = Recording.load(path) if path.suffix == ".yaml" else load(path, case, prompt=approved.input_text)
        rec.source["repeat"] = _number(path)[0] or len(out) + 1
        out.append(rec)
    return out


def cassette_case(path: Path, factory: AgentFactory, suite: dict[str, Any] | None, stop: threading.Event | None) -> CaseVerdict:
    """The zero-model tier (cassette.py): one deterministic replay with the model's answers from the recording."""
    from . import cassette

    rec = Recording.load(path)
    rules = Rules.for_recording(path, suite)
    why = cassette.mismatch(factory(), rec)
    if why:
        return CaseVerdict(rec.case, "inconclusive", 0, 0, [], None, None, reason=f"needs a live run: {why}", inputs=rec.inputs,
                           notes=["the cassette tier plays the model's recorded answers, valid only while prompt, tools and model are unchanged"])
    results = _replay_many(lambda: cassette.wrap(factory(), rec), rec, rules, 1, 1, 1, stop)
    runs, replays = [r for _, r, _ in results], [x for x, _, _ in results]
    violations = sorted({v for r in runs for v in r.violations})
    deviations = sum(not r.comparison.passed for r in runs)
    v = CaseVerdict(rec.case, "pass", len(runs), deviations, violations, None, None, runs, replays, cost_usd=0.0,
                    baseline_measured=rules.baseline, quarantined=rules.verdict.get("quarantine"), inputs=rec.inputs,
                    model=model_id(replays[0].model) if replays else None)
    if violations:
        v.status, v.reason = "fail", "invariant broken: " + "; ".join(violations)
    elif deviations:
        v.status = "fail"
        v.reason = "with the model's recorded answers, the agent's code took another route: " + runs[0].comparison.summary
    return v


def billing_of(replays: list[Recording]) -> str:
    """"local" when every replay ran on a model the user runs, "api" when none did, else "mixed"."""
    kinds = {(r.usage or {}).get("billing", "api") for r in replays}
    return kinds.pop() if len(kinds) == 1 else ("mixed" if kinds else "api")


def run_case(path: Path, factory: AgentFactory | None, *, workers: int = 5, suite: dict[str, Any] | None = None,
             stop: threading.Event | None = None, alpha: float | None = None, cases: int = 1,
             runs: list[Recording] | None = None) -> CaseVerdict:
    """Replay one case and judge it. `alpha` and `cases` (the suite's size) let escalation stop early without changing the verdict.

    With `runs` (made elsewhere), those are judged instead of replays, and nothing escalates.
    """
    rec = Recording.load(path)
    rules = Rules.for_recording(path, suite)
    seq = {**DEFAULT_SEQUENCE, **(rules.verdict.get("sequence") or {})}
    alpha = float(seq["alpha"] if alpha is None else alpha)
    pass_when = rules.verdict.get("pass_when")
    if runs is not None:
        if not runs:
            raise ValueError("no runs to judge")
        results = [(r, judge(rec, r, rules), (r.usage or {}).get("cost_usd")) for r in runs]
        planned = total = len(results)
    else:
        planned = parse_pass_when(pass_when)[1] if pass_when else int(seq["start_repeats"])
        results = _replay_many(factory, rec, rules, planned, 1, workers, stop)
        total = int(seq["max_repeats"])
    deviations = sum(not r.comparison.passed for _, r, _ in results)
    broken = any(r.violations for _, r, _ in results)
    early, escalating = None, False
    # An invariant break already decides the case, and so does any deviation when no
    # baseline was measured (the rate to beat is zero), so no more paid runs are spent on it.
    if not pass_when and deviations and not broken and rules.baseline and planned < total:
        escalating = True  # without the stopping rule, every one of the `total` repeats would run
        p0 = baseline_rate(rules.baseline)
        p1 = min(1.0, p0 + float(seq["margin"]))
        batch = max(int(workers), 1) if seq.get("early_stop", True) else total
        while len(results) < total and not broken:
            if batch < total and (early := settled(deviations, len(results), total, p0, p1, alpha, float(seq["beta"]), cases)):
                break
            more = _replay_many(factory, rec, rules, min(batch, total - len(results)), len(results) + 1, workers, stop)
            results += more
            deviations = sum(not r.comparison.passed for _, r, _ in results)
            broken = any(r.violations for _, r, _ in more)
        if broken:
            early = None  # an invariant decided it; the counts below are as run

    runs = [r for _, r, _ in results]
    replays = [x for x, _, _ in results]
    violations = sorted({v for r in runs for v in r.violations})
    costs = [c for _, _, c in results]
    cost = None if any(c is None for c in costs) else sum(costs)
    n = len(runs)
    verdict = CaseVerdict(rec.case, "pass", n, deviations, violations, None, baseline_rate(rules.baseline), runs, replays,
                          cost_usd=cost, billing=billing_of(replays), baseline_measured=rules.baseline, pass_when=pass_when, quarantined=rules.verdict.get("quarantine"),
                          inputs=rec.inputs)
    if escalating and n < total:
        verdict.saved = total - n
    if runs is not None and rules.faults:
        verdict.notes.append("faults this case declares are not injected into runs made elsewhere")
    if replays:
        verdict.model = model_id(replays[0].model)
        verdict.model_mismatch = baseline_mismatch(rules.baseline, replays[0].model)
        if verdict.model_mismatch:
            verdict.notes.append(verdict.model_mismatch["text"])
    if violations:
        verdict.status, verdict.reason = "fail", "invariant broken: " + "; ".join(violations)
    elif pass_when:
        need, _ = parse_pass_when(pass_when)
        if n - deviations < need:
            verdict.status, verdict.reason = "fail", f"{n - deviations} of {n} runs matched; the case requires {pass_when}"
    elif deviations:
        p0 = verdict.baseline if verdict.baseline is not None else 0.0
        verdict.p_value = binomial_tail(deviations, n, p0) if p0 > 0 else 0.0
        if verdict.baseline is None:
            verdict.reason = f"{deviations} of {n} runs deviated; with no baseline measured (tg calibrate), any deviation counts"
        else:
            verdict.reason = f"{deviations} of {n} runs deviated; baseline rate {p0:.3f}"
            verdict.margin, verdict.beta = float(seq["margin"]), float(seq["beta"])
            p1 = min(1.0, p0 + verdict.margin)
            verdict.p_pass = binomial_cdf(deviations, n, p1)
            if early is not None:
                # Judge as if all `total` runs had been made, taking the outcome of the rest that is least
                # favourable to the verdict reached: the verdict is the same for every outcome.
                rest = total - n
                if early == "fail":
                    verdict.p_value, verdict.p_pass = binomial_tail(deviations, total, p0), binomial_cdf(deviations, total, p1)
                elif early == "pass":
                    verdict.p_value, verdict.p_pass = binomial_tail(deviations + rest, total, p0), binomial_cdf(deviations + rest, total, p1)
                else:
                    verdict.p_value, verdict.p_pass = binomial_tail(deviations + rest, total, p0), binomial_cdf(deviations, total, p1)
                verdict.reason += f"; stopped after {n} of {total} runs, as the other {rest} could not change the verdict"
    if rules.budget and replays:
        verdict.budget = budgets.judge(rules.budget, rec, replays, rules.baseline)
        over = [b["text"] for b in verdict.budget if b["status"] == "fail"]
        if over:
            verdict.status = "fail"
            said = "over budget: " + "; ".join(over)
            verdict.reason = f"{verdict.reason}; {said}" if verdict.reason else said
    return verdict


@dataclass
class SuiteResult:
    verdicts: list[CaseVerdict]
    alpha: float
    source: str = "replays"  # replays, or runs made elsewhere (--from-runs)

    @property
    def gating(self) -> list[CaseVerdict]:
        """The cases that decide the check: all but the quarantined ones."""
        return [v for v in self.verdicts if not v.quarantined]

    @property
    def quarantined(self) -> list[CaseVerdict]:
        return [v for v in self.verdicts if v.quarantined]

    @property
    def passed(self) -> bool:
        return all(v.status == "pass" for v in self.gating)

    @property
    def failed(self) -> list[CaseVerdict]:
        """Cases that failed or could not be judged (error): these fail the gate."""
        return [v for v in self.gating if v.status in ("fail", "error")]

    @property
    def inconclusive(self) -> list[CaseVerdict]:
        return [v for v in self.gating if v.status == "inconclusive"]

    @property
    def saved(self) -> int:
        """Repeats not run because their case's verdict could no longer change."""
        return sum(v.saved for v in self.verdicts)

    @property
    def verdict(self) -> str:
        """passed | failed | inconclusive: a failure wins; inconclusive means nothing failed but not every case was decided."""
        if self.failed:
            return "failed"
        return "inconclusive" if self.inconclusive else "passed"


def holm(verdicts: list[CaseVerdict], alpha: float) -> None:
    """Holm step-down over the cases that deviated: fail those whose p-value clears its threshold."""
    tested = sorted((v for v in verdicts if v.p_value is not None and v.status == "pass"), key=lambda v: v.p_value)
    m = len([v for v in verdicts if v.status == "pass"])
    for rank, v in enumerate(tested):
        threshold = alpha / max(m - rank, 1)
        if v.p_value <= threshold:
            v.status = "fail"
            if v.baseline is not None:
                v.reason += f"; p = {v.p_value:.4g} at or below the Holm threshold {threshold:.4g}"
        else:
            break


def settle(verdicts: list[CaseVerdict]) -> None:
    """After Holm: a deviating case the baseline test did not fail passes only if its runs rule out a real rise.

    A passing case with a budget rise its runs could not decide is inconclusive too.
    """
    for v in verdicts:
        undecided = [b["text"] for b in v.budget if b["status"] == "inconclusive"]
        if v.status == "pass" and undecided:
            v.status = "inconclusive"
            said = "budget undecided: " + "; ".join(undecided)
            v.reason = f"{v.reason}; {said}" if v.reason else said
            continue
        if v.status != "pass" or v.p_pass is None or v.beta is None:
            continue
        if v.p_pass > v.beta:
            v.status = "inconclusive"
            v.reason += (f"; more than the baseline, but too few deviations to call it a regression and too many to rule out "
                         f"a rise of {v.margin:g} in the rate (p = {v.p_pass:.3g} above {v.beta:g}): more runs, looser rules for "
                         f"this case, or a new baseline would decide it")
        else:
            v.reason += f"; within the baseline: a rise of {v.margin:g} in the rate is unlikely (p = {v.p_pass:.3g})"


def run_suite(cases_dir: Path, factory: AgentFactory | None, *, alpha: float = DEFAULT_SEQUENCE["alpha"], workers: int = 5,
              only: list[str] | None = None, suite: dict[str, Any] | None = None, progress: Progress | None = None,
              stop: threading.Event | None = None, from_runs: Path | None = None, tier: str = "live") -> SuiteResult:
    """Decide every case in the folder. Raises Stopped if `stop` is set before the last case is decided.

    With `from_runs`, each case is judged on its runs in from_runs/<case>/ instead of replays. With
    tier="cassette", the model's answers come from the recording too (cassette.py).
    """
    paths = case_paths(cases_dir)
    if only:
        paths = [p for p in paths if p.stem in only]
    if progress:
        progress("start", {"cases": [p.stem for p in paths]})
    verdicts = []
    for p in paths:
        if stop is not None and stop.is_set():
            raise Stopped
        try:
            runs = None
            if from_runs is not None:
                runs = load_runs(from_runs, p.stem, Recording.load(p))
                if not runs:
                    raise LookupError(f"no runs for {p.stem} in {from_runs}: make them with tg run-cli --out {from_runs}")
            if tier == "cassette":
                v = cassette_case(p, factory, suite, stop)
            else:
                v = run_case(p, factory, workers=workers, suite=suite, stop=stop, alpha=alpha, cases=len(paths), runs=runs)
        except Stopped:
            raise
        except Exception as exc:  # a broken case is reported, not fatal to the suite
            said = str(exc) if isinstance(exc, LookupError) else f"{type(exc).__name__}: {exc}"
            v = CaseVerdict(p.stem, "error", 0, 0, [], None, None, reason=said)
        verdicts.append(v)
        if progress:
            # A case that deviated is decided only after Holm's correction across all cases.
            pending = v.status == "pass" and v.p_value is not None
            progress("case", {"case": v.case, "status": "deviated" if pending else v.status, "repeats": v.repeats,
                              "deviations": v.deviations, "reason": v.reason})
    holm(verdicts, alpha)
    settle(verdicts)
    source = "runs" if from_runs is not None else ("cassette replays" if tier == "cassette" else "replays")
    return SuiteResult(verdicts, alpha, source)


def calibrate(cases_dir: Path, factory: AgentFactory | None, *, runs: int = 30, workers: int = 5, build: str = "",
              suite: dict[str, Any] | None = None, from_runs: Path | None = None) -> dict[str, dict[str, Any]]:
    """Replay the approved build many times and store each case's natural deviation rate in its rules file.

    Deviations are judged with the suite's rules too, but only the baseline is
    written: the case's own file keeps just what the case itself says. The
    baseline also keeps each budget metric's median and 95th percentile over
    the runs, the reference a budget's allowed rise is measured from.
    """
    out = {}
    for path in case_paths(cases_dir):
        rec = Recording.load(path)
        rules = Rules.for_recording(path, suite)
        if from_runs is not None:
            made = load_runs(from_runs, rec.case, rec)
            if not made:
                continue  # no runs of this case: its baseline is left as it was
            results = [(r, judge(rec, r, rules), None) for r in made]
        else:
            results = _replay_many(factory, rec, rules, runs, 1, workers)
        deviations = sum(not r.comparison.passed for _, r, _ in results)
        own = Rules.for_recording(path)
        own.baseline = {"runs": len(results), "deviations": deviations, "measured_on": build or "unknown"}
        if results:  # the model the rate belongs to, so a check on another model can say so
            model = results[0][0].model
            own.baseline["model"] = model_id(model)
            if model.get("response_model"):
                own.baseline["served_by"] = model["response_model"]
            if usage := budgets.stats([r for r, _, _ in results]):
                own.baseline["usage"] = usage
        rules_path(path).write_text(yaml.safe_dump(own.to_dict(), sort_keys=False), encoding="utf-8", newline="\n")
        out[rec.case] = own.baseline
    return out
