"""Tool faults a case declares, injected at the same call when it is recorded and on every replay.

Recorded tool results never fail, so how an agent handles a timeout, an error or
a rate limit is never tested. A case's rules file can now say that a given
tool's Nth call fails, and what the agent must then do:

    faults:
      - tool: lookup_order
        call: 1               # the first call to lookup_order in the run (default 1)
        fault: timeout        # timeout | rate_limit | error
        then: retry           # retry | report | {hand_off: request_approval}
      - tool: check_policy
        fault: error
        message: "503 Service Unavailable: the policy service is down"
        then: report

The fault is served instead of the tool's result, as a tool error the agent sees,
both by `tg record` (so the approved route shows the handling) and by every
replay. `then` adds an invariant, judged on the model turns after the fault in
the same user turn:

- retry: the agent calls the same tool again
- report: the agent makes no further tool call; it stops and answers
- hand_off: the agent calls the named tool (a supervisor, a human queue)
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

KINDS = {"timeout": "Timeout", "rate_limit": "RateLimit", "error": "ToolError"}
KIND_WORD = {"timeout": "timeout", "rate_limit": "rate limit", "error": "error"}
THEN = {"retry", "report"}
KEYS = {"tool", "call", "fault", "message", "then"}


class FaultError(ValueError):
    pass


def default_message(kind: str, tool: str) -> str:
    return {
        "timeout": f"TimeoutError: {tool} did not answer within 30 s",
        "rate_limit": f"429 Too Many Requests: rate limit exceeded for {tool}; retry after 2 s",
        "error": f"500 Internal Server Error from {tool}",
    }[kind]


@dataclass(frozen=True)
class Fault:
    tool: str
    call: int
    kind: str
    message: str
    then: str | None = None        # retry | report | hand_off
    hand_off_to: str | None = None

    @property
    def error(self) -> dict[str, str]:
        return {"type": KINDS[self.kind], "message": self.message}

    def describe(self) -> str:
        """'lookup_order call 1 times out, then the agent must retry'"""
        what = {"timeout": "times out", "rate_limit": "is rate-limited", "error": "fails"}[self.kind]
        then = {"retry": f"retry {self.tool}", "report": "stop and report it",
                "hand_off": f"hand off with {self.hand_off_to}"}.get(self.then or "", "")
        return f"{self.tool} call {self.call} {what}" + (f", then the agent must {then}" if then else "")


def parse(items: Any) -> list[Fault]:
    """Check and read a rules file's `faults:` list. Unknown keys and kinds are errors."""
    if items is None:
        return []
    if not isinstance(items, list):
        raise FaultError("faults is a list, one entry per fault")
    out = []
    for i, f in enumerate(items, start=1):
        if not isinstance(f, dict):
            raise FaultError(f"fault {i} is a mapping with tool, fault and then")
        unknown = set(f) - KEYS
        if unknown:
            raise FaultError(f"fault {i}: unknown keys {', '.join(sorted(unknown))}")
        tool, call, kind = f.get("tool"), f.get("call", 1), f.get("fault")
        if not isinstance(tool, str) or not tool:
            raise FaultError(f"fault {i}: tool names the tool whose call fails")
        if not isinstance(call, int) or isinstance(call, bool) or call < 1:
            raise FaultError(f"fault {i}: call is the number of the call that fails, from 1")
        if kind not in KINDS:
            raise FaultError(f"fault {i}: fault is one of {', '.join(KINDS)}")
        then, hand_off_to = f.get("then"), None
        if isinstance(then, dict):
            if set(then) != {"hand_off"} or not isinstance(then["hand_off"], str):
                raise FaultError(f"fault {i}: then is retry, report or {{hand_off: <tool>}}")
            then, hand_off_to = "hand_off", then["hand_off"]
        elif then is not None and then not in THEN:
            raise FaultError(f"fault {i}: then is retry, report or {{hand_off: <tool>}}")
        message = f.get("message") or default_message(kind, tool)
        out.append(Fault(tool, call, kind, str(message), then, hand_off_to))
    return out


class FaultPlan:
    """Counts each tool's calls in one run and says when a declared fault is due."""

    def __init__(self, faults: list[Fault] | None):
        self.faults = list(faults or [])
        self.count: Counter[str] = Counter()

    def hit(self, tool: str) -> Fault | None:
        if not self.faults:
            return None
        self.count[tool] += 1
        return next((f for f in self.faults if f.tool == tool and f.call == self.count[tool]), None)


def violations(faults: list[Fault], run: Any) -> list[str]:
    """What the agent failed to do after each fault it met, judged on the later model turns of the same user turn."""
    found = []
    for f in faults:
        seen, at = 0, None
        for t_index, turn in enumerate(run.turns):
            for c in turn.calls:
                if c.tool == f.tool:
                    seen += 1
                    if seen == f.call and c.served == "fault":
                        at = (t_index, c)
            if at:
                break
        if at is None or f.then is None:
            continue  # the run never made that call, so the fault never happened; the route shows the difference
        t_index, faulted = at
        later = [c for turn in run.turns[t_index + 1:] if turn.user_turn == faulted.user_turn for c in turn.calls]
        word = f"after the {KIND_WORD[f.kind]} on {f.tool} (call {f.call}), the agent must"
        if f.then == "retry" and not any(c.tool == f.tool for c in later):
            found.append(f"{word} retry {f.tool}, but it did not")
        elif f.then == "report" and later:
            found.append(f"{word} stop and report it, but it called {later[0].tool}")
        elif f.then == "hand_off" and not any(c.tool == f.hand_off_to for c in later):
            found.append(f"{word} hand off with {f.hand_off_to}, but it did not")
    return found
