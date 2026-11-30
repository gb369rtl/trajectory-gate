"""A wobbly build of the sample agent: it leaves the route now and then, to show the inconclusive verdict.

It is the support desk with rule 1 of its policy softened from "Always look up the
order with lookup_order before you do anything about it" to "Look up the order
when you need its details". With a real model the softer wording acts through the
prompt, and the agent sometimes skips the lookup. The rule-based stand-in ignores
prompts, so under it the same effect comes from skipping the lookup on every
seventh replay, counted across the process: a few cases deviate a little more than
their baselines, too little to call a regression in 30 runs, and successive checks
in one `tg serve` disagree, which is what the flaky-case report is for.

    TG_MODEL=policy-bot tg check --agent trajectory_gate.sample.wobbly --cases examples/cases-extra
"""

from __future__ import annotations

import itertools
import os
import threading

from ..harness import ToolAgent
from ..llm import LLM, make_llm
from ..sample.support import SYSTEM_PROMPT
from . import more, target
from .scripted import policy_bot
from .support import make_agent

DESCRIPTION = "the sample support desk with rule 1, look the order up first, softened to \"when you need its details\""
RULE_1 = "1. Always look up the order with lookup_order before you do anything about it."
PROMPT = SYSTEM_PROMPT.replace(RULE_1, "1. Look up the order with lookup_order when you need its details.")
EVERY = 7

use_stand_in = target.use_stand_in
live_tools = target.live_tools
cases = more.cases

_builds = itertools.count(1)
_lock = threading.Lock()


def agent() -> ToolAgent:
    spec = target.model_spec()
    return stand_in_agent() if spec == "policy-bot" else agent_on(make_llm(spec))


def agent_on(llm: LLM) -> ToolAgent:
    """This build on a model built elsewhere (tg serve's public mode builds one with the visitor's own key)."""
    return make_agent(llm, prompt=PROMPT, effort=os.environ.get("TG_EFFORT") or "low", build="soften-rule-1")


def stand_in_agent() -> ToolAgent:
    """This build on the rule-based stand-in: every seventh replay in the process skips the lookup."""
    with _lock:
        n = next(_builds)
    return make_agent(policy_bot(skip_lookup=n % EVERY == 0), prompt=PROMPT, build="soften-rule-1")
