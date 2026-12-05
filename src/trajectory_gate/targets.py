"""The agent under test, as `--agent` names it, and the model it runs on.

A target is a module (or module:object) with `agent()` returning a fresh
ToolAgent, plus `live_tools()` and `cases()` for recording. Modules in the
current directory are found too, so `tg --agent my_agent.gate` works from the
root of the repository whose agent is gated.
"""

from __future__ import annotations

import importlib
import os
import sys
from typing import Any

from .llm import check_endpoint
from .llm.factory import KEY_VARS, has_credentials

DEFAULT_AGENT = "trajectory_gate.sample.target"
STAND_IN = "scripted"
ENDPOINT_PROVIDERS = ("local", "compat")  # servers the user runs or points at, found by address rather than by key


class TargetError(Exception):
    """The agent could not be loaded or built; the message says why in plain words."""


def load(spec: str) -> Any:
    module, _, attr = spec.partition(":")
    if os.getcwd() not in sys.path:
        sys.path.insert(0, os.getcwd())
    try:
        mod = importlib.import_module(module)
    except ImportError as exc:
        raise TargetError(f"cannot import the agent module {module!r} ({exc}); --agent takes module or module:object, "
                          "importable from the current directory or the environment") from None
    try:
        target = getattr(mod, attr) if attr else mod
    except AttributeError:
        raise TargetError(f"{module} has no {attr!r}") from None
    if not callable(getattr(target, "agent", None)):
        raise TargetError(f"{spec} has no agent() function returning the agent under test")
    return target


def build(target: Any) -> Any:
    """One fresh agent from the target, with construction errors turned into a sentence."""
    try:
        return target.agent()
    except Exception as exc:  # SDK clients raise their own types when a key is missing
        raise TargetError(f"the agent could not be built: {exc}") from None


def model_info(agent: Any) -> dict[str, Any]:
    """Which provider and model the agent runs on, and whether that is a stand-in. Never a key."""
    llm = getattr(agent, "llm", None)
    provider = getattr(llm, "provider", None) or "unknown"
    model = getattr(llm, "model", None) or "unknown"
    stand_in = provider == STAND_IN
    label = f"{model}, a rule-based stand-in for a model" if stand_in else f"{provider}:{model}"
    info = {"provider": provider, "model": model, "stand_in": stand_in, "label": label}
    if provider == "local":  # the user's own machine runs it: there is no bill, and the pages and the comment say so
        info |= {"billing": "local", "label": f"{label} (local model, no API cost)"}
    return info


def missing_key(agent: Any) -> str | None:
    """A sentence saying why the agent cannot call its model yet, or None when it can.

    For most providers that is a missing key. For `local:` and `compat:` it is the server: the
    endpoint is asked for its models (one short request, nothing is replayed), so "no local model
    server at <url>" is said before a check starts rather than as a failure on every case.
    """
    info = model_info(agent)
    provider = info["provider"]
    if provider in ENDPOINT_PROVIDERS:
        found = check_endpoint(provider, model=info["model"] if provider == "local" else None)
        # A gateway need not offer GET /models, and chat can work without it: only a server that is not there,
        # a key it refuses, or no address at all stops a compat check. A local server is expected to be Ollama-like.
        if not found.ok and not (provider == "compat" and found.message.startswith("Something answers at")):
            return found.message
        return None
    if provider not in KEY_VARS or has_credentials(provider):
        return None
    names = " or ".join(KEY_VARS[provider])
    return (f"No key for {provider}: set {names}, or choose another provider with TG_MODEL=provider:model. "
            "To try the gate without a key, TG_MODEL=policy-bot runs the sample agent's rule-based stand-in.")


def short_reason(why: str) -> str:
    """The first sentence of `why` as a lowercase clause, for "running on the stand-in because ..."."""
    first = why.split(". ")[0].rstrip(".")
    return first[:1].lower() + first[1:]


def check_meta(spec: str, target: Any, cases_dir: Any, rules_file: str | None, started_at: str) -> dict[str, Any]:
    """What a check record says about what was checked."""
    return {
        "agent": spec, "agent_description": getattr(target, "DESCRIPTION", None), "model": model_info(build(target)),
        "cases_dir": str(cases_dir), "rules_file": rules_file, "build": os.environ.get("GITHUB_SHA") or None,
        "started_at": started_at,
    }
