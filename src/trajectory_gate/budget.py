"""Budget gates: what each case may spend, in tokens, model turns, tool calls, model time and money.

A route can stay the same while the agent gets slower, wordier or dearer: a
prompt change that doubles the tokens, a model that loops twice as often, an
agent that starts calling a tool five times. Every replay already records what
it used, so a rules file can put limits on it:

    budget:
      tokens: "+15%"              # the median may rise at most 15% over the reference
      turns: {max: 8}             # no run may take more than 8 model turns
      tool_calls: {max: 12, rise: "+25%"}
      latency_ms: "+25%"          # model time
      cost_usd: {max: 0.05}
      calls.issue_refund: {max: 1}   # calls to one tool, per run

Metrics, per run:

- tokens: every token the model read or wrote: input and output, cached or not
- turns: model turns, the answer included
- tool_calls: tool calls
- latency_ms: model time; the run's time less the time its tools took, so a
  replay (whose tools answer from the file) and a live recording compare
- cost_usd: what the provider charged, when its price is known
- calls.<tool>: calls to that one tool (ceilings only)

Two kinds of limit:

- A ceiling, `{max: N}`, is a hard limit on every run, like an invariant: one
  run over it fails the case. It is for runaway loops and spend caps.
- A rise, `"+15%"`, is judged on the median over the case's runs, so one noisy
  run does not fail it. The reference is the median `tg calibrate` measured on
  the approved build; without calibration it is the approved recording's own
  value, and the report says so. A calibrated reference also gives the approved
  build's own spread (its 95th percentile). The rise fails only when the median
  is above both the limit and that spread; above the limit but within the
  spread, it is inconclusive: the approved build itself reached this far, so
  the runs cannot tell a real rise from noise.

  For an unchanged build, the median of n runs lands above its own 95th
  percentile only when more than half of them do: with 5 runs that chance is
  0.12% per budget (`false_alarm(5, 0.95)`), with 30 runs it is negligible.

A value a run did not record (a cost with no price, model time from an older
recording) is reported as not known and decides nothing.
"""

from __future__ import annotations

import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass
from typing import Any

from .recording import Recording

METRICS = {
    "tokens": "input and output tokens, cached or not",
    "turns": "model turns",
    "tool_calls": "tool calls",
    "latency_ms": "model time, ms",
    "cost_usd": "cost, USD",
}
STORED = tuple(METRICS)  # what tg calibrate keeps for each case
PER_TOOL = "calls."
RISE = re.compile(r"^\+(\d+(?:\.\d+)?)%$")
SPREAD = 0.95  # the approved build's own spread: this quantile of its calibrated runs


class BudgetError(ValueError):
    pass


@dataclass(frozen=True)
class Limit:
    metric: str
    kind: str  # max | rise
    max: float | None = None
    rise: float | None = None  # 0.15 for "+15%"

    @property
    def text(self) -> str:
        return f"at most {fmt(self.metric, self.max)}" if self.kind == "max" else f"+{self.rise * 100:g}%"


def _rise(metric: str, text: Any) -> float:
    m = RISE.match(text) if isinstance(text, str) else None
    if not m:
        raise BudgetError(f"budget {metric}: a rise is written as \"+15%\"")
    return float(m.group(1)) / 100


def parse(d: Any) -> list[Limit]:
    """Check and read a rules file's `budget:` mapping. Unknown metrics and forms are errors."""
    if d is None:
        return []
    if not isinstance(d, dict):
        raise BudgetError("budget is a mapping of metric to limit, e.g. {tokens: \"+15%\", turns: {max: 8}}")
    out: list[Limit] = []
    for metric, spec in d.items():
        per_tool = isinstance(metric, str) and metric.startswith(PER_TOOL)
        if per_tool and len(metric) == len(PER_TOOL):
            raise BudgetError("budget calls.<tool> names the tool, e.g. calls.issue_refund")
        if not per_tool and metric not in METRICS:
            raise BudgetError(f"unknown budget metric {metric!r}: use {', '.join(METRICS)} or calls.<tool>")
        if isinstance(spec, str):
            spec = {"rise": spec}
        if not isinstance(spec, dict) or not spec or set(spec) - {"max", "rise"}:
            raise BudgetError(f"budget {metric}: a limit is \"+15%\", {{max: N}} or {{max: N, rise: \"+15%\"}}")
        if "max" in spec:
            n = spec["max"]
            if not isinstance(n, int | float) or isinstance(n, bool) or n < 0:
                raise BudgetError(f"budget {metric}: max is a number, 0 or more")
            out.append(Limit(metric, "max", max=float(n)))
        if "rise" in spec:
            if per_tool:
                raise BudgetError(f"budget {metric}: calls to one tool take a ceiling only, {{max: N}}")
            out.append(Limit(metric, "rise", rise=_rise(metric, spec["rise"])))
    return out


# ---- measuring a run ------------------------------------------------------------

def value(rec: Recording, metric: str) -> float | None:
    """One metric of one run, or None when the run did not record it."""
    usage = rec.usage or {}
    if metric.startswith(PER_TOOL):
        return float(Counter(rec.tool_sequence)[metric[len(PER_TOOL):]])
    if metric == "tool_calls":
        return float(len(rec.calls))
    if metric == "turns":
        # Recordings made before model turns were kept: each turn with tool calls, plus the answer.
        return float(usage["model_turns"]) if usage.get("model_turns") is not None else float(len(rec.turns) + 1)
    if metric == "tokens":
        i, o = usage.get("input_tokens"), usage.get("output_tokens")
        if i is None or o is None:
            return None
        cached = (usage.get("cache_read_input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0)
        return float(i + o + cached)
    if metric == "latency_ms":
        ms = usage.get("model_latency_ms")
        return None if ms is None else float(ms)
    if metric == "cost_usd":
        c = usage.get("cost_usd")
        return None if c is None else float(c)
    raise BudgetError(f"unknown budget metric {metric!r}")


def measure(rec: Recording) -> dict[str, float | None]:
    return {m: value(rec, m) for m in METRICS}


def quantile(values: list[float], q: float) -> float:
    """Nearest-rank quantile: the smallest value with at least q of the values at or below it."""
    xs = sorted(values)
    return xs[max(math.ceil(q * len(xs)), 1) - 1]


def stats(runs: list[Recording]) -> dict[str, dict[str, float]]:
    """Each stored metric's median and spread over the approved build's runs, for the baseline."""
    out = {}
    for metric in STORED:
        xs = [value(r, metric) for r in runs]
        if xs and all(x is not None for x in xs):
            out[metric] = {"median": _plain(statistics.median(xs)), "p95": _plain(quantile(xs, SPREAD))}
    return out


def false_alarm(n: int, q: float = SPREAD) -> float:
    """P(the median of n runs of an unchanged build is above its own q-quantile): more than half must be."""
    k = n // 2 + 1
    p = 1 - q
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1))


# ---- judging a case --------------------------------------------------------------

def _plain(x: float) -> float | int:
    return int(x) if float(x).is_integer() else round(float(x), 6)


def fmt(metric: str, x: float | None) -> str:
    if x is None:
        return "not known"
    if metric == "cost_usd":
        return f"${x:.4f}" if x < 1 else f"${x:,.2f}"
    if metric == "latency_ms":
        return f"{x:,.0f} ms"
    return f"{x:,.0f}" if float(x).is_integer() else f"{x:,.1f}"


def _runs(numbers: list[int], total: int) -> str:
    if len(numbers) == 1:
        return f"run {numbers[0]}"
    if numbers == list(range(numbers[0], numbers[-1] + 1)):
        return f"runs {numbers[0]}–{numbers[-1]}"
    if len(numbers) <= 4:
        return "runs " + ", ".join(map(str, numbers[:-1])) + f" and {numbers[-1]}"
    return f"{len(numbers)} of {total} runs"


def reference(limit: Limit, approved: Recording, baseline: dict[str, Any] | None) -> dict[str, Any]:
    """What a rise is measured from: the calibrated median and spread, or the approved recording's own value."""
    stored = ((baseline or {}).get("usage") or {}).get(limit.metric)
    if stored:
        return {"kind": "calibrated", "median": stored["median"], "p95": stored.get("p95")}
    return {"kind": "recording", "median": value(approved, limit.metric), "p95": None}


def judge(limits: list[Limit], approved: Recording, runs: list[Recording], baseline: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """One row per limit: pass, fail, inconclusive, or unknown (a value the runs did not record)."""
    rows = []
    for limit in limits:
        m = limit.metric
        values = [value(r, m) for r in runs]
        row: dict[str, Any] = {"metric": m, "kind": limit.kind, "limit_text": limit.text,
                               "values": [_plain(v) if v is not None else None for v in values], "over_runs": []}
        if not values or any(v is None for v in values):
            row.update(status="unknown", median=None, limit=None, reference=None, observed="not known", reference_text="",
                       text=f"{m}: not known for these runs" + (" (the model has no price in the table)" if m == "cost_usd" else
                                                                " (an older recording, or an agent that does not report it)"))
            rows.append(row)
            continue
        median = statistics.median(values)
        row["median"] = _plain(median)
        if limit.kind == "max":
            over = [i for i, v in enumerate(values, start=1) if v > limit.max]
            row.update(limit=_plain(limit.max), reference=None, over_runs=over, reference_text="ceiling")
            if over:
                worst = max(values[i - 1] for i in over)
                row.update(status="fail", observed=f"{fmt(m, worst)} in {_runs(over, len(values))}", text=f"{m}: {fmt(m, worst)} in {_runs(over, len(values))}, over the ceiling of {fmt(m, limit.max)}")
            else:
                row.update(status="pass", observed=f"at most {fmt(m, max(values))}", text=f"{m}: at most {fmt(m, max(values))} in {len(values)} runs, within the ceiling of {fmt(m, limit.max)}")
            rows.append(row)
            continue
        ref = reference(limit, approved, baseline)
        row["reference"] = ref
        row["observed"] = f"median {fmt(m, median)} of {len(values)} runs"
        row["reference_text"] = (f"calibrated median {fmt(m, ref['median'])}, p95 {fmt(m, ref['p95'])}" if ref["kind"] == "calibrated"
                                 else f"approved recording {fmt(m, ref['median'])}")
        if ref["median"] is None:
            row.update(status="unknown", limit=None, text=f"{m}: no reference to measure a rise from (the approved recording did not record it); "
                       "tg calibrate measures one")
            rows.append(row)
            continue
        cap = ref["median"] * (1 + limit.rise)
        row["limit"] = _plain(cap)
        on = (f"+{limit.rise * 100:g}% on the calibrated median of {fmt(m, ref['median'])}" if ref["kind"] == "calibrated" else
              f"+{limit.rise * 100:g}% on the approved recording's {fmt(m, ref['median'])}; not calibrated, so one recording is the reference")
        said = f"{m}: median {fmt(m, median)} over {len(values)} runs"
        spread = ref.get("p95")
        if median <= cap:
            row.update(status="pass", text=f"{said}, within the limit of {fmt(m, cap)} ({on})")
        elif spread is not None and median <= spread:
            row.update(status="inconclusive", text=f"{said}, above the limit of {fmt(m, cap)} ({on}) but within the approved build's own spread "
                       f"(p95 {fmt(m, spread)}): the runs cannot tell a rise from noise; allow more, or recalibrate")
        else:
            beyond = f" and above the approved build's p95 of {fmt(m, spread)}" if spread is not None else ""
            row.update(status="fail", text=f"{said}, above the limit of {fmt(m, cap)} ({on}){beyond}")
        rows.append(row)
    return rows


def describe(limits: list[Limit]) -> list[str]:
    """'tokens +15%', 'turns at most 8': the limits as the rules page lists them."""
    return [f"{x.metric} {x.text}" for x in limits]
