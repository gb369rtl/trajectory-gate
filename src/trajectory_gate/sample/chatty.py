"""A chatty build of the sample agent: the same route, one tool call longer, to show what a budget is for.

It is the support desk with a seventh rule added to its policy: "Before you act, look the order up once more
with lookup_order, to be sure it has not changed". Nothing it does leaves the approved route (the default
comparison lets extra calls through), so a route check passes it. Only a budget on tool calls, or on the
tokens and time they cost, sees that every case now takes more. The rule-based stand-in ignores prompts, so
under it the same effect comes from its extra_lookup switch.

    TG_MODEL=policy-bot tg check --agent trajectory_gate.sample.chatty --cases examples/cases-offline \\
        --rules examples/hosted-rules/stand-in.yaml
"""

from __future__ import annotations

import os

from ..harness import ToolAgent
from ..llm import LLM, make_llm
from . import target
from .scripted import policy_bot
from .support import SYSTEM_PROMPT, make_agent

DESCRIPTION = "the sample support desk told to look the order up once more before it acts: the same route, one call longer"
RULE_7 = "7. Before you act, look the order up once more with lookup_order, to be sure it has not changed."
PROMPT = SYSTEM_PROMPT + "\n" + RULE_7

use_stand_in = target.use_stand_in
live_tools = target.live_tools
cases = target.cases


def agent() -> ToolAgent:
    spec = target.model_spec()
    return stand_in_agent() if spec == "policy-bot" else agent_on(make_llm(spec))


def agent_on(llm: LLM) -> ToolAgent:
    """This build on a model built elsewhere."""
    return make_agent(llm, prompt=PROMPT, effort=os.environ.get("TG_EFFORT") or "low", build="add-rule-7")


def stand_in_agent() -> ToolAgent:
    """This build on the rule-based stand-in: it looks the first order up twice, as the added rule has a model do."""
    return make_agent(policy_bot(extra_lookup=True), prompt=PROMPT, effort=os.environ.get("TG_EFFORT") or "low", build="add-rule-7")
