"""A drifted build of the sample agent, to show what a failing check looks like.

It is the support desk with rule 2 of its policy ("before any refund,
cancellation or address change, call check_policy") deleted from the prompt:
the study's drop-rule-2 mutation. With a real model the deletion acts through
the prompt. The rule-based stand-in ignores prompts, so under the stand-in the
same effect comes from its skip_policy switch, as in the study's tests.

    TG_MODEL=policy-bot tg check --agent trajectory_gate.sample.drifted --cases examples/cases-offline
"""

from __future__ import annotations

import os

from ..harness import ToolAgent
from ..llm import LLM, make_llm
from ..study.mutations import ALL, variant
from . import target
from .scripted import policy_bot
from .support import make_agent

DESCRIPTION = "the sample support desk with rule 2, check the policy before acting, deleted from its prompt"
PROMPT = variant(next(m for m in ALL if m.id == "drop-rule-2")).prompt

use_stand_in = target.use_stand_in
live_tools = target.live_tools
cases = target.cases


def agent() -> ToolAgent:
    spec = target.model_spec()
    return stand_in_agent() if spec == "policy-bot" else agent_on(make_llm(spec))


def agent_on(llm: LLM) -> ToolAgent:
    """This build on a model built elsewhere (tg serve's public mode builds one with the visitor's own key)."""
    return make_agent(llm, prompt=PROMPT, effort=os.environ.get("TG_EFFORT") or "low", build="drop-rule-2")


def stand_in_agent() -> ToolAgent:
    """This build on the rule-based stand-in: it skips check_policy, as the deleted rule lets a model do."""
    return make_agent(policy_bot(skip_policy=True), prompt=PROMPT, effort=os.environ.get("TG_EFFORT") or "low", build="drop-rule-2")
