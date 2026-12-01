"""The zero-model tier: the model's answers come from the recording too, so a check costs nothing and needs no key.

    tg check --cases cases --tier cassette

A replay normally runs the model for real and answers only the tools from the
recording. In the cassette tier the model's turns are played back as well:
each model turn of the approved recording, in order within its user turn,
then the recorded reply. What runs for real is the agent's own code: its loop,
how it dispatches calls and reads results, and the tools served from the file.

That is a valid check only when what the model would be sent is unchanged
since the case was recorded: the system prompt, the tool definitions, the
model and its effort. Each case checks that first (the recording keeps a hash
of the prompt and of every tool's definition); if anything differs the case is
"needs a live run", inconclusive, never a pass. So the tier fits pull requests
that touch code only, and pull requests from forks, which get no secrets: the
check runs, at no cost, where it used to say "maintainer run needed".

Runs are deterministic, so each case is played once and any deviation fails;
budgets and baselines are not judged (there is no model to measure).
It needs an agent built on ToolAgent (an `llm` it can stand in for).
"""

from __future__ import annotations

from typing import Any

from .harness import model_id
from .llm import AssistantMessage, ToolCall, ToolResultsMessage, UserMessage
from .llm.datatypes import Response, Usage
from .recording import Recording


def script(rec: Recording) -> list[list[Any]]:
    """Per user turn: its model turns (tuples of ToolCall), then the reply text."""
    replies = rec.replies if rec.is_conversation and rec.replies else [rec.output_text]
    out = []
    for n in range(1, len(rec.inputs) + 1):
        turns: list[Any] = [tuple(ToolCall(c.call_id, c.tool, dict(c.arguments)) for c in t.calls) for t in rec.turns if t.user_turn == n]
        turns.append(replies[n - 1] if n - 1 < len(replies) else "")
        out.append(turns)
    return out


class CassetteLLM:
    """Stands in for the agent's model: answers each call with the recorded model turn it reached."""

    def __init__(self, rec: Recording, real: Any):
        self.script = script(rec)
        self.provider = getattr(real, "provider", rec.model.get("provider"))
        self.model = getattr(real, "model", rec.model.get("request_model"))
        self.served = rec.model.get("response_model") or self.model

    def complete(self, *, system: str, messages: list[Any], tools: Any = (), effort: Any = None, max_tokens: int = 0, **_: Any) -> Response:
        user_turn = sum(1 for m in messages if isinstance(m, UserMessage))
        last_user = max(i for i, m in enumerate(messages) if isinstance(m, UserMessage))
        k = sum(1 for m in messages[last_user:] if isinstance(m, ToolResultsMessage))
        turns = self.script[min(user_turn, len(self.script)) - 1]
        step = turns[min(k, len(turns) - 1)]
        free = Usage(cost_usd=0.0, cost_source="cassette")
        if isinstance(step, str):
            return Response(AssistantMessage(step), "end", free, self.provider, self.served, 0.0)
        return Response(AssistantMessage("", step), "tool_use", free, self.provider, self.served, 0.0)


def mismatch(agent: Any, rec: Recording) -> str | None:
    """Why the recorded model answers are not valid for this build, or None when they are."""
    if not hasattr(agent, "describe") or not hasattr(agent, "llm"):
        return "the agent is not built on ToolAgent, so its model cannot be stood in for"
    meta, model, tools = agent.describe()
    if not rec.agent.get("prompt_sha256"):
        return "the recording has no hash of its system prompt, so a change could not be seen"
    if meta.get("prompt_sha256") != rec.agent.get("prompt_sha256"):
        return "the system prompt changed since the case was recorded"
    if model_id(model) != model_id(rec.model):
        return f"the model changed: recorded with {model_id(rec.model)}, this build uses {model_id(model)}"
    if (model.get("effort") or None) != (rec.model.get("effort") or None):
        return f"the effort changed: recorded with {rec.model.get('effort')}, this build uses {model.get('effort')}"
    then = {t["name"]: t.get("schema_sha256") for t in rec.tools}
    now = {t["name"]: t.get("schema_sha256") for t in tools}
    if then != now:
        changed = sorted(n for n in set(then) | set(now) if then.get(n) != now.get(n))
        return f"the tool definitions changed ({', '.join(changed)})"
    return None


def wrap(agent: Any, rec: Recording) -> Any:
    agent.llm = CassetteLLM(rec, agent.llm)
    return agent
