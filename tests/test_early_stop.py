"""Cost per pull request: a deviating case stops its repeats once its verdict cannot change.

Every rerun costs model tokens, and escalation used to run all 30 repeats of every
deviating case, which is most expensive on exactly the pull requests that drift.
The stopping rule is curtailment of the same binomial test and Holm correction, so
it gives the same verdict as running every repeat; these tests check that on many
deviation patterns, and that the runs saved are reported.
"""

from __future__ import annotations

import json
import random
import threading

import pytest
from test_gate import setup_cases

import trajectory_gate.sample.target as target
from trajectory_gate.cli import main
from trajectory_gate.gate import baseline_rate, run_case, run_suite, settled
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import make_agent


def pattern(bad: set[int]):
    """Skips the order lookup on the builds numbered in `bad` (from 1); a lock keeps the count exact across threads."""
    counter = {"n": 0}
    lock = threading.Lock()

    def factory():
        with lock:
            counter["n"] += 1
            n = counter["n"]
        return make_agent(policy_bot(skip_lookup=n in bad))

    return factory


def rules(deviations: int, early: bool = True) -> str:
    stop = "" if early else "verdict: {sequence: {early_stop: false}}\n"
    return f"rules: trajectory-rules/v1\nbaseline: {{runs: 30, deviations: {deviations}}}\n{stop}"


def test_a_case_that_deviates_every_run_stops_as_soon_as_failing_is_certain(tmp_path):
    setup_cases(tmp_path, ["refund-over-limit"], rules(0))
    # In a suite of 30 cases: 5 of 5 is not yet enough (p could still end at 0.0022, above 0.01 / 30),
    # 10 of 10 is: even if the other 20 matched, P(X >= 10 | 30, 1/32) is far below 0.01 / 30.
    v = run_case(tmp_path / "refund-over-limit.yaml", pattern(set(range(1, 100))), cases=30, alpha=0.01)
    assert v.status == "pass" and v.p_value is not None  # still pending: Holm decides, and must fail it
    assert v.repeats == 10 and v.saved == 20 and "stopped after 10 of 30 runs" in v.reason
    assert v.p_value <= 0.01 / 30
    # Alone, 5 of 5 already settles it (p at most 0.0022 against 0.01), so 25 runs are saved.
    suite = run_suite(tmp_path, pattern(set(range(1, 100))))
    v = suite.verdicts[0]
    assert v.status == "fail" and v.repeats == 5 and suite.saved == 25 and "Holm threshold" in v.reason


def test_settled_is_the_verdict_of_every_possible_ending():
    p0 = baseline_rate({"runs": 30, "deviations": 0})
    p1 = min(1.0, p0 + 0.2)
    assert settled(10, 10, 30, p0, p1, 0.01, 0.1, 30) == "fail"
    assert settled(1, 5, 30, p0, p1, 0.01, 0.1, 30) is None
    assert settled(4, 26, 30, p0, p1, 0.01, 0.1, 1) is None  # 4 more deviations would fail it
    assert settled(4, 30, 30, p0, p1, 0.01, 0.1, 1) == "inconclusive"
    assert settled(1, 29, 30, p0, p1, 0.01, 0.1, 1) == "pass"
    flaky0 = baseline_rate({"runs": 30, "deviations": 6})  # a case that deviates often on the approved build
    # 9 deviations in 27: it can no longer pass (8 at most), and 3 more cannot reach a failure (13 needed).
    assert settled(9, 27, 30, flaky0, flaky0 + 0.2, 0.01, 0.1, 1) == "inconclusive"


@pytest.mark.parametrize("seed", range(40))
def test_stopping_early_never_changes_a_verdict(tmp_path, seed):
    rng = random.Random(seed)
    base = rng.choice([0, 1, 3, 6])
    rate = rng.choice([0.05, 0.15, 0.3, 0.6, 1.0])
    bad = {n for n in range(1, 31) if rng.random() < rate} | {rng.randint(1, 5)}  # at least one deviation in the first five
    verdicts = {}
    for early in (True, False):
        folder = tmp_path / ("early" if early else "full")
        setup_cases(folder, ["refund-over-limit"], rules(base, early))
        v = run_suite(folder, pattern(bad)).verdicts[0]
        verdicts[early] = v
    assert verdicts[True].status == verdicts[False].status, (base, sorted(bad))
    assert verdicts[False].repeats == 30 and verdicts[False].saved == 0
    assert verdicts[True].repeats + verdicts[True].saved == 30


def test_the_runs_saved_are_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit"], rules(0))
    monkeypatch.setattr(target, "agent", lambda: make_agent(policy_bot(skip_lookup=True)))
    out = tmp_path / "report"
    assert main(["check", "--cases", str(cases), "--report-dir", str(out)]) == 1
    body = (out / "comment.md").read_text(encoding="utf-8")
    assert "5 replays across 1 cases · 25 more not needed: stopped once the verdict could not change" in body
    assert json.loads((out / "summary.json").read_text(encoding="utf-8"))["runs_saved"] == 25
    record = json.loads((out / "check.json").read_text(encoding="utf-8"))
    assert record["runs_saved"] == 25 and record["cases"][0]["saved"] == 25
    assert "5 replays (25 more not needed: stopped once each verdict was settled)" in (out / "report.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("seed", range(25))
def test_stopping_early_never_changes_a_verdict_under_holms_correction(tmp_path, seed):
    from trajectory_gate.gate import holm, settle

    rng = random.Random(1000 + seed)
    names = ["refund-over-limit", "cancel-placed", "status-shipped"]
    plans = []
    for _ in names:
        rate = rng.choice([0.0, 0.1, 0.2, 0.4, 1.0])
        plans.append((rng.choice([0, 2, 6]), {n for n in range(1, 31) if rng.random() < rate} | ({rng.randint(1, 5)} if rate else set())))
    statuses = {}
    for early in (True, False):
        verdicts = []
        for name, (base, bad) in zip(names, plans, strict=True):
            folder = tmp_path / f"{'early' if early else 'full'}-{name}"
            setup_cases(folder, [name], rules(base, early))
            verdicts.append(run_case(folder / f"{name}.yaml", pattern(bad), alpha=0.01, cases=len(names)))
        holm(verdicts, 0.01)
        settle(verdicts)
        statuses[early] = [v.status for v in verdicts]
    assert statuses[True] == statuses[False], plans
