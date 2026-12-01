"""Rules for one case: how to compare, what must and must not happen, and how to match arguments.

A rules file sits next to its recording as `<case>.rules.yaml`, so changing a
rule is its own reviewable diff. Without one, a case uses the defaults:
superset comparison and exact arguments.

    rules: trajectory-rules/v1
    compare: superset                 # strict | unordered | superset | subset | in_order
    order: [[check_policy, request_approval]]   # left before right, whenever right happens
    must_call: [lookup_order]
    must_not_call: [issue_refund]
    arguments:
      lookup_order.order_id: exact
      request_approval.note: ignore
      request_approval.order_id: {ref: lookup_order.arguments.order_id}
      "*.created_at": {type: datetime}

A suite rules file (`tg check --rules trajectory-rules.yaml`) has the same keys
and applies to every case. A case's own file adds to it: invariant lists are
joined, argument and verdict rules are merged field by field with the case's
winning, and `compare` is the case's if it sets one. The baseline belongs to
one case, so a suite file may not carry one.

A rules file can set a budget (`budget:`, see budget.py): ceilings and allowed
rises for tokens, model turns, tool calls, model time and cost per run. A
case's budget is merged with the suite's metric by metric.

`must_call`, `must_not_call` and `order` also take call patterns keyed on
arguments (policy.py), such as {tool: Bash, args: {command: {regex: "rm -rf"}}},
and `packs:` adds ready-made ones by name (packs.py).

A case's own file can also declare tool faults to inject (`faults:`, see
faults.py) with what the agent must do after each; like the baseline, faults
belong to one case.

Unknown keys and unknown rule kinds are errors, never silently ignored.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .budget import BudgetError, Limit
from .budget import parse as parse_budget
from .compare import MODES, ArgMatcher, Comparison, compare
from .faults import Fault, FaultError
from .packs import PackError
from .packs import expand as expand_packs
from .policy import Found, KeyedOrder, Pattern, PolicyError, parse_order, parse_pattern
from .policy import check as check_calls
from .faults import parse as parse_faults
from .faults import violations as fault_violations
from .recording import Call, Recording

FORMAT = "trajectory-rules/v1"
KEYS = {"rules", "compare", "order", "must_call", "must_not_call", "arguments", "verdict", "baseline", "faults", "budget", "packs"}
SIMPLE_RULES = {"exact", "ignore", "unordered_list"}
MAPPING_RULES = {"regex", "type", "approx", "ref"}
TYPES = {"int", "number", "string", "bool", "datetime", "list", "object"}
_MISSING = object()


class RulesError(ValueError):
    pass


@dataclass
class Rules:
    compare: str = "superset"
    order: list[Any] = field(default_factory=list)  # [before, after] pairs, or keyed entries {before, after, same, why}
    must_call: list[Any] = field(default_factory=list)  # tool names, or call patterns {tool, args, why}
    must_not_call: list[Any] = field(default_factory=list)
    arguments: dict[str, Any] = field(default_factory=dict)
    verdict: dict[str, Any] = field(default_factory=dict)
    baseline: dict[str, Any] | None = None
    faults: list[Fault] = field(default_factory=list)
    faults_raw: list[dict[str, Any]] = field(default_factory=list, repr=False)
    budget: list[Limit] = field(default_factory=list)
    budget_raw: dict[str, Any] = field(default_factory=dict, repr=False)
    packs: list[Any] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Read the invariants, with the packs' added, into patterns once; raises PolicyError or PackError."""
        # Plain pairs read as tuples, as they always have; keyed entries stay mappings.
        self.order = [tuple(x) if isinstance(x, list | tuple) else x for x in self.order]
        added = expand_packs(self.packs or None)
        self._must_call: list[Pattern] = [parse_pattern(x) for x in [*self.must_call, *added.get("must_call", [])]]
        self._must_not_call: list[Pattern] = [parse_pattern(x) for x in [*self.must_not_call, *added.get("must_not_call", [])]]
        self._order: list[tuple[str, str] | KeyedOrder] = [parse_order(x) for x in [*self.order, *added.get("order", [])]]

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> Rules:
        d = d or {}
        unknown = set(d) - KEYS
        if unknown:
            raise RulesError(f"unknown rule keys: {', '.join(sorted(unknown))}")
        if d.get("rules", FORMAT) != FORMAT:
            raise RulesError(f"expected rules: {FORMAT}")
        mode = d.get("compare", "superset")
        if mode not in MODES:
            raise RulesError(f"unknown compare mode {mode!r}")
        for name, rule in (d.get("arguments") or {}).items():
            _check_rule(name, rule)
        quarantine = (d.get("verdict") or {}).get("quarantine")
        if quarantine is not None and (not isinstance(quarantine, str) or not quarantine.strip()):
            raise RulesError("verdict.quarantine is the reason the case is out of the gate, as text")
        order = list(d.get("order") or [])
        if not isinstance(d.get("must_call") or [], list) or not isinstance(d.get("must_not_call") or [], list) or not isinstance(
                d.get("packs") or [], list):
            raise RulesError("must_call, must_not_call and packs are lists")
        try:
            faults = parse_faults(d.get("faults"))
        except FaultError as exc:
            raise RulesError(str(exc)) from None
        try:
            limits = parse_budget(d.get("budget"))
        except BudgetError as exc:
            raise RulesError(str(exc)) from None
        try:
            return cls(mode, order, list(d.get("must_call") or []), list(d.get("must_not_call") or []),
                       dict(d.get("arguments") or {}), dict(d.get("verdict") or {}), d.get("baseline"), faults, list(d.get("faults") or []),
                       limits, dict(d.get("budget") or {}), list(d.get("packs") or []))
        except (PolicyError, PackError) as exc:
            raise RulesError(str(exc)) from None

    @classmethod
    def load(cls, path: Path) -> Rules:
        return cls.from_dict(_read(path))

    @classmethod
    def for_recording(cls, recording_path: Path, suite: dict[str, Any] | None = None) -> Rules:
        """The case's rules file, on top of the suite's rules if there are any."""
        own = _read(rules_path(recording_path))
        if not suite:
            return cls.from_dict(own)
        try:
            return cls.from_dict(merge(suite, own))
        except RulesError as exc:
            raise RulesError(f"{rules_path(recording_path).name}: {exc}") from None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"rules": FORMAT, "compare": self.compare}
        if self.packs:
            d["packs"] = self.packs
        if self.order:
            d["order"] = [p if isinstance(p, dict) else list(p) for p in self.order]
        for key in ("must_call", "must_not_call"):
            if getattr(self, key):
                d[key] = getattr(self, key)
        if self.arguments:
            d["arguments"] = self.arguments
        if self.verdict:
            d["verdict"] = self.verdict
        if self.faults_raw:
            d["faults"] = self.faults_raw
        if self.budget_raw:
            d["budget"] = self.budget_raw
        if self.baseline is not None:
            d["baseline"] = self.baseline
        return d

    # ---- arguments ------------------------------------------------------
    def rule_for(self, tool: str, path: str) -> Any:
        return self.arguments.get(f"{tool}.{path}", self.arguments.get(f"*.{path}", "exact"))

    def ignored_in_lookup(self) -> dict[str, set[str]]:
        """Fields the replayer leaves out of its lookup key: anything not matched exactly."""
        out: dict[str, set[str]] = {}
        for name, rule in self.arguments.items():
            if rule != "exact":
                tool, _, path = name.partition(".")
                out.setdefault(tool, set()).add(path)
        return out

    def matcher(self) -> ArgMatcher:
        def match(tool: str, expected: dict, actual: dict, history: list[Call]) -> list[str]:
            problems = []
            for path in sorted(_paths(expected) | _paths(actual)):
                rule = self.rule_for(tool, path)
                if rule == "ignore":
                    continue
                e, a = _get(expected, path), _get(actual, path)
                why = _apply(rule, e, a, history)
                if why:
                    problems.append(f"{tool}.{path}: {why}")
            return problems

        return match

    # ---- invariants -----------------------------------------------------
    def check(self, run: Recording) -> Found:
        """What the run broke, with the calls that broke it: invariants, call patterns, packs and faults."""
        found = check_calls(run.calls, run.environment or {}, must_call=self._must_call, must_not_call=self._must_not_call,
                            order=self._order)
        found.messages += fault_violations(self.faults, run)
        return found

    def violations(self, run: Recording) -> list[str]:
        return self.check(run).messages


def rules_path(recording_path: Path) -> Path:
    return recording_path.with_name(recording_path.name.replace(".yaml", ".rules.yaml"))


def _read(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is not None and not isinstance(data, dict):
        raise RulesError(f"{path.name}: a rules file is a mapping of keys such as compare and must_call")
    return data


def load_suite(path: Path) -> dict[str, Any]:
    """Read and check a suite rules file; returns its keys for merging into each case."""
    if not path.exists():
        raise RulesError(f"no rules file at {path}")
    data = _read(path) or {}
    try:
        Rules.from_dict(data)
    except RulesError as exc:
        raise RulesError(f"{path.name}: {exc}") from None
    if "baseline" in data:
        raise RulesError(f"{path.name}: a baseline belongs to one case; tg calibrate writes it into cases/<case>.rules.yaml")
    if "faults" in data:
        raise RulesError(f"{path.name}: faults belong to one case; declare them in cases/<case>.rules.yaml")
    if "quarantine" in (data.get("verdict") or {}):
        raise RulesError(f"{path.name}: a quarantine belongs to one case; put it in cases/<case>.rules.yaml")
    return data


LIST_KEYS = ("must_call", "must_not_call", "order", "packs")
MAP_KEYS = ("arguments", "verdict", "budget")


def merge(suite: dict[str, Any] | None, case: dict[str, Any] | None) -> dict[str, Any]:
    """Suite rules with a case's rules on top (see the module docstring)."""
    suite, case = suite or {}, case or {}
    out = {**suite, **case}
    for key in LIST_KEYS:
        joined: list[Any] = []
        for item in list(suite.get(key) or []) + list(case.get(key) or []):
            if item not in joined:
                joined.append(item)
        if joined:
            out[key] = joined
    for key in MAP_KEYS:
        if key in suite or key in case:
            out[key] = {**(suite.get(key) or {}), **(case.get(key) or {})}
    return out


def _check_rule(name: str, rule: Any) -> None:
    if "." not in name:
        raise RulesError(f"argument rule {name!r} must be tool.field or *.field")
    if isinstance(rule, str):
        if rule not in SIMPLE_RULES:
            raise RulesError(f"unknown argument rule {rule!r} for {name}")
        return
    if not isinstance(rule, dict) or len(rule) != 1 or next(iter(rule)) not in MAPPING_RULES:
        raise RulesError(f"argument rule for {name} must be one of {sorted(SIMPLE_RULES | MAPPING_RULES)}")
    if "type" in rule and rule["type"] not in TYPES:
        raise RulesError(f"unknown type {rule['type']!r} for {name}")
    if "regex" in rule:
        re.compile(rule["regex"])


def _paths(obj: dict, prefix: str = "") -> set[str]:
    """Top-level fields, plus dotted paths into nested objects."""
    out = set()
    for k, v in (obj or {}).items():
        p = f"{prefix}{k}"
        out.add(p)
        if isinstance(v, dict):
            out |= _paths(v, p + ".")
    return {p for p in out if not any(o.startswith(p + ".") for o in out)}


def _get(obj: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(obj, dict) or part not in obj:
            return _MISSING
        obj = obj[part]
    return obj


def _is_type(value: Any, kind: str) -> bool:
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if kind == "string":
        return isinstance(value, str)
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "list":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    if kind == "datetime" and isinstance(value, str):
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            return True
        except ValueError:
            return False
    return False


def _apply(rule: Any, expected: Any, actual: Any, history: list[Call]) -> str | None:
    if rule == "exact":
        if expected is _MISSING or actual is _MISSING:
            return "missing on one side"
        return None if expected == actual else f"expected {expected!r}, got {actual!r}"
    if actual is _MISSING:
        return "missing"
    if rule == "unordered_list":
        key = lambda xs: sorted(json.dumps(x, sort_keys=True) for x in xs)  # noqa: E731
        ok = isinstance(actual, list) and isinstance(expected, list) and key(actual) == key(expected)
        return None if ok else f"expected the items {expected!r} in any order, got {actual!r}"
    kind, value = next(iter(rule.items()))
    if kind == "regex":
        return None if isinstance(actual, str) and re.fullmatch(value, actual) else f"{actual!r} does not match /{value}/"
    if kind == "type":
        return None if _is_type(actual, value) else f"{actual!r} is not a {value}"
    if kind == "approx":
        ok = isinstance(actual, int | float) and isinstance(expected, int | float) and abs(actual - expected) <= float(value)
        return None if ok else f"{actual!r} is not within {value} of {expected!r}"
    if kind == "ref":
        source_tool, part, path = value.split(".", 2)
        earlier = [c for c in history if c.tool == source_tool]
        if not earlier:
            return f"no earlier {source_tool} call to take the value from"
        src = earlier[-1].arguments if part == "arguments" else earlier[-1].result
        want = _get(src, path)
        return None if want is not _MISSING and want == actual else f"{actual!r} does not equal {source_tool}.{part}.{path} ({want!r})"
    return f"unknown rule {rule!r}"


@dataclass
class CaseRun:
    """One replayed run judged against its case's rules."""

    comparison: Comparison
    violations: list[str]
    flagged: list[tuple[Call, str]] = field(default_factory=list)  # calls that broke a rule, and the rule

    @property
    def matches(self) -> bool:
        return self.comparison.passed and not self.violations


def judge(approved: Recording, replayed: Recording, rules: Rules) -> CaseRun:
    found = rules.check(replayed)
    return CaseRun(compare(approved, replayed, rules.compare, rules.matcher()), found.messages, found.flagged)
