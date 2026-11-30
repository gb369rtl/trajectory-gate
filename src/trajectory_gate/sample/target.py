"""The sample agent as the gate sees it: `tg --agent trajectory_gate.sample.target`.

Any agent can be gated the same way: a module with `agent()` returning a fresh
ToolAgent, and for recording `live_tools()` and `cases()`.

The model comes from TG_MODEL (or LLM_MODEL), as provider:model. TG_MODEL=policy-bot
uses the rule-based stand-in, so the whole gate can be tried without a key.
`tg serve` calls use_stand_in() when no key is set, and says so on every page.
"""

from __future__ import annotations

import os

from ..harness import LiveTools, ToolAgent
from ..llm import LLM, default_spec, make_llm
from .scripted import policy_bot
from .support import Shop, load_cases, make_agent

DESCRIPTION = "the sample support desk, unchanged"
_stand_in = False


def use_stand_in() -> None:
    """Run on the rule-based stand-in from now on, whatever TG_MODEL says."""
    global _stand_in
    _stand_in = True


def model_spec() -> str:
    return "policy-bot" if _stand_in else (os.environ.get("TG_MODEL") or default_spec())


def agent() -> ToolAgent:
    spec = model_spec()
    return stand_in_agent() if spec == "policy-bot" else agent_on(make_llm(spec))


def agent_on(llm: LLM) -> ToolAgent:
    """The agent on a model built elsewhere (tg serve's public mode builds one with the visitor's own key)."""
    return make_agent(llm, effort=os.environ.get("TG_EFFORT") or "low", build=os.environ.get("GITHUB_SHA", ""))


def stand_in_agent() -> ToolAgent:
    """The agent on the rule-based stand-in, whatever TG_MODEL says."""
    return make_agent(policy_bot(), effort=os.environ.get("TG_EFFORT") or "low", build=os.environ.get("GITHUB_SHA", ""))


def live_tools() -> LiveTools:
    return Shop().tools()


def cases() -> list[tuple[str, str]]:
    return [(c["case"], c["input"]) for c in load_cases()]
