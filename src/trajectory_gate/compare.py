"""Compare a replayed trajectory with the approved one.

Five modes. The first four follow LangChain agentevals' vocabulary and direction:

- strict: the same turns, in the same order; calls inside one turn (a parallel
  group) may come in any order
- unordered: the same calls overall, in any order
- superset: every approved call is made; extra calls are allowed
- subset: no call is made beyond the approved ones
- in_order: the approved calls appear in order, with extra calls allowed between

Calls are matched by maximum bipartite matching, not first-fit, so a run is
never failed just because a greedy choice paired the wrong two calls. Two calls
match when the tool is the same and the arguments pass the case's argument rules.

A subagent's call matches only a call of the same subagent (the same `agent`).

In a conversation, a call also matches only within the same user turn: acting in
the first turn on what the approved run did only after the user answered (say,
changing an address before the customer gave it) is a different route.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from .recording import Call, Recording

MODES = ("strict", "unordered", "superset", "subset", "in_order")

# (tool, expected arguments, actual arguments, the actual run so far) -> list of mismatch reasons
ArgMatcher = Callable[[str, dict, dict, list[Call]], list[str]]


def exact_args(tool: str, expected: dict, actual: dict, history: list[Call]) -> list[str]:
    return [] if expected == actual else [f"{tool}: arguments differ"]


@dataclass
class Row:
    """One line of the aligned view: an approved call, a replayed call, or both."""

    status: str  # same | args_differ | missing | extra
    expected: Call | None
    actual: Call | None
    reasons: list[str] = field(default_factory=list)


@dataclass
class Comparison:
    mode: str
    passed: bool
    missing: list[Call]
    extra: list[Call]
    arg_mismatches: list[tuple[Call, Call, list[str]]]
    rows: list[Row]
    first_divergence: int | None  # index into the flattened approved sequence

    @property
    def summary(self) -> str:
        if self.passed:
            return f"{self.mode}: matches"
        bits = []
        if self.missing:
            bits.append("skipped " + ", ".join(c.tool for c in self.missing))
        if self.extra:
            bits.append("added " + ", ".join(c.tool for c in self.extra))
        if self.arg_mismatches:
            bits.append("arguments differ on " + ", ".join(e.tool for e, _, _ in self.arg_mismatches))
        if not bits:
            bits.append("order differs")
        return f"{self.mode}: " + "; ".join(bits)


def _match(expected: list[Call], actual: list[Call], ok: Callable[[Call, Call], bool]) -> dict[int, int]:
    """Maximum bipartite matching (Kuhn's algorithm, from an in-order greedy start): expected index -> actual index."""
    edges = [[j for j, a in enumerate(actual) if ok(e, a)] for e in expected]
    owner: dict[int, int] = {}

    def augment(i: int, seen: set[int]) -> bool:
        for j in edges[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in owner or augment(owner[j], seen):
                owner[j] = i
                return True
        return False

    # First pair each approved call with the first free alike call, in order, so that two identical
    # calls (a call and its retry) are not paired crosswise; then augment to a maximum matching.
    for i in range(len(expected)):
        j = next((j for j in edges[i] if j not in owner), None)
        if j is not None:
            owner[j] = i
    paired = set(owner.values())
    for i in range(len(expected)):
        if i not in paired:
            augment(i, set())
    return {i: j for j, i in owner.items()}


def compare(approved: Recording, replayed: Recording, mode: str = "superset", args: ArgMatcher = exact_args) -> Comparison:
    if mode not in MODES:
        raise ValueError(f"unknown comparison mode {mode!r}; use one of {', '.join(MODES)}")
    exp, act = approved.calls, replayed.calls
    # Argument rules such as ref: look back over the calls made before this one.
    # Positions are by identity: two identical calls are still different calls.
    position = {id(a): j for j, a in enumerate(act)}

    def same(e: Call, a: Call) -> bool:
        return same_tool(e, a) and not args(e.tool, e.arguments, a.arguments, act[: position[id(a)]])

    def same_tool(e: Call, a: Call) -> bool:
        return e.tool == a.tool and e.user_turn == a.user_turn and e.agent == a.agent

    full = _match(exp, act, same)
    # Pairs that match on tool but not on arguments explain "arguments differ" rather than skipped+added.
    loose = _match([e for i, e in enumerate(exp) if i not in full], [a for j, a in enumerate(act) if j not in full.values()], same_tool)
    rest_e = [i for i in range(len(exp)) if i not in full]
    rest_a = [j for j in range(len(act)) if j not in full.values()]
    arg_pairs = {rest_e[i]: rest_a[j] for i, j in loose.items()}

    missing = [exp[i] for i in rest_e if i not in arg_pairs]
    extra = [act[j] for j in rest_a if j not in arg_pairs.values()]
    mismatches = [(exp[i], act[j], args(exp[i].tool, exp[i].arguments, act[j].arguments, act[:j])) for i, j in arg_pairs.items()]

    if mode == "unordered":
        passed = not missing and not extra and not mismatches
    elif mode == "superset":
        passed = not missing and not mismatches
    elif mode == "subset":
        passed = not extra and not mismatches
    elif mode == "strict":
        passed = _strict(approved, replayed, same)
    else:
        passed = not mismatches and _in_order(approved, replayed, same)

    return Comparison(mode, passed, missing, extra, mismatches, _rows(exp, act, full, arg_pairs, mismatches), _first_divergence(exp, act, same))


def _strict(approved: Recording, replayed: Recording, same: Callable[[Call, Call], bool]) -> bool:
    if len(approved.turns) != len(replayed.turns):
        return False
    for te, ta in zip(approved.turns, replayed.turns):
        if te.user_turn != ta.user_turn or len(te.calls) != len(ta.calls) or len(_match(te.calls, ta.calls, same)) != len(te.calls):
            return False
    return True


def _in_order(approved: Recording, replayed: Recording, same: Callable[[Call, Call], bool]) -> bool:
    """Each approved turn's calls appear, as a group, after the previous group, with extras allowed between."""
    act = replayed.calls
    position = 0
    for turn in approved.turns:
        found = False
        for start in range(position, len(act)):
            window = act[start:]
            matching = _match(turn.calls, window, same)
            if len(matching) == len(turn.calls):
                position = start + max(matching.values()) + 1
                found = True
                break
        if not found:
            return False
    return True


def _first_divergence(exp: list[Call], act: list[Call], same: Callable[[Call, Call], bool]) -> int | None:
    for i, e in enumerate(exp):
        if i >= len(act) or not same(e, act[i]):
            return i
    return len(exp) if len(act) > len(exp) else None


def _rows(exp, act, full, arg_pairs, mismatches) -> list[Row]:
    """Approved order first, with each replayed call placed beside its partner; extras where they occurred."""
    reasons = {id(e): r for e, _, r in mismatches}
    partner = {**full, **arg_pairs}
    used_actual = set(partner.values())
    rows: list[Row] = []
    next_actual = 0
    for i, e in enumerate(exp):
        j = partner.get(i)
        # Extras that happened before this partner are shown first, in run order.
        while next_actual < len(act) and next_actual not in used_actual and (j is None or next_actual < j):
            rows.append(Row("extra", None, act[next_actual]))
            next_actual += 1
        if j is None:
            rows.append(Row("missing", e, None))
            continue
        rows.append(Row("args_differ" if i in arg_pairs else "same", e, act[j], reasons.get(id(e), [])))
        next_actual = max(next_actual, j + 1)
    for k in range(len(act)):
        if k not in used_actual and not any(r.actual is act[k] for r in rows):
            rows.append(Row("extra", None, act[k]))
    return rows
