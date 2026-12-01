"""A test agent for tg migrate: TG_MODEL picks one of two stand-in "models".

scripted:old-bot follows the policy; scripted:new-bot skips the policy check, as a model
migration might. Both are the rule-based stand-in, named apart so the recordings say which ran.
"""

import os

from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import Shop, load_cases, make_agent

CASES = ("refund-over-limit", "status-shipped", "cancel-placed")


def agent():
    spec = os.environ.get("TG_MODEL", "scripted:old-bot")
    llm = policy_bot(skip_policy=spec.endswith("new-bot"))
    llm.model = spec.partition(":")[2] or spec
    return make_agent(llm)


def live_tools():
    return Shop().tools()


def cases():
    return [(c["case"], c["input"]) for c in load_cases() if c["case"] in CASES]
