"""The sample agent as the gate sees it: `tg --agent trajectory_gate.sample.target`.

Any agent can be gated the same way: a module with `agent()` returning a fresh
ToolAgent, and for recording `live_tools()` and `cases()`.

The model comes from TG_MODEL (or LLM_MODEL), as provider:model. TG_MODEL=policy-bot
uses the rule-based stand-in, so the whole gate can be tried without a key.
"""

from __future__ import annotations

import os

from ..harness import LiveTools, ToolAgent
from ..llm import default_spec, make_llm
from .scripted import policy_bot
from .support import Shop, load_cases, make_agent


def agent() -> ToolAgent:
    spec = os.environ.get("TG_MODEL") or default_spec()
    llm = policy_bot() if spec == "policy-bot" else make_llm(spec)
    return make_agent(llm, effort=os.environ.get("TG_EFFORT", "low"), build=os.environ.get("GITHUB_SHA", ""))


def live_tools() -> LiveTools:
    return Shop().tools()


def cases() -> list[tuple[str, str]]:
    return [(c["case"], c["input"]) for c in load_cases()]
