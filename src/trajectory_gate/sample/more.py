"""The sample support desk with more cases: conversations and tool faults, beyond the study's 30.

The agent is the same as trajectory_gate.sample.target; only the cases differ, so
the study's fixed set of 30 stays as it was. Their approved recordings and rules
are in examples/cases-extra:

    TG_MODEL=policy-bot tg record --agent trajectory_gate.sample.more --cases examples/cases-extra
    TG_MODEL=policy-bot tg check --cases examples/cases-extra
"""

from __future__ import annotations

from .support import load_cases
from .target import DESCRIPTION, agent, live_tools, use_stand_in

__all__ = ["DESCRIPTION", "agent", "cases", "live_tools", "use_stand_in"]


def cases() -> list[tuple[str, str | list[str]]]:
    return [(c["case"], c["input"]) for c in load_cases("more_cases.yaml")]
