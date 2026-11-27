"""A rule-based stand-in for a model, so the gate can be tested and demonstrated without a key.

It follows the support policy mechanically: look up the orders (one turn, calls
in parallel), check the policy for each action, then act or ask for approval,
then answer. Switches make it misbehave in the ways the study's mutations aim
at (and no_retry, which gives up on a timeout), so tests can confirm the gate
notices each one.

A tool that times out or is rate-limited is called again, once; if it fails
again, or the policy check itself fails, the stand-in changes nothing and says
so. It can hold a conversation too. An address change with no address asks for one
after the policy check; a later message ("Send it to 40 Quay Street", "Please
cancel it then") is answered from what the conversation already established:
orders already looked up are not looked up again, and a policy already checked
for that action is not checked again.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..llm import AssistantMessage, ScriptedLLM, ToolResultsMessage, Turn, UserMessage

_ORDER = re.compile(r"#?\b(\d{4})\b")
_AMOUNT = re.compile(r"refund\s+(\d+(?:\.\d+)?)\b", re.I)
_ADDRESS = re.compile(r"\bto\s+(\d+\s+[A-Z][\w ]+?)(?:\s+instead)?\.?$")


def _intents(text: str) -> list[str]:
    low = text.lower()
    actions = []
    if "cancel" in low:
        actions.append("cancel")
    if "refund" in low or "money back" in low:
        actions.append("refund")
    if "address" in low or ("send" in low and " to " in low):
        actions.append("address_change")
    return actions


_TRANSIENT = re.compile(r"timed out|timeout|did not answer|429|rate limit", re.I)
GAVE_UP = "Our order system is not answering right now, so I have not changed anything. Please try again in a few minutes."
NO_POLICY = "I could not check our policy for this order just now, so I have not changed anything. A colleague will follow up."


def _transient(r) -> bool:
    return r.is_error and bool(_TRANSIENT.search(r.content))


def _settle_retries(results: list[ToolResultsMessage], calls: dict[str, tuple[str, dict[str, Any]]]):
    """Fold each retry into the results it repeats: (results as if every call had answered first time, calls to retry now)."""
    out: list[ToolResultsMessage] = []
    pending = None
    for m in results:
        if pending is not None:
            answers = iter(m.results)
            out.append(ToolResultsMessage(tuple(next(answers, r) if _transient(r) else r for r in pending.results)))
            pending = None
        elif any(_transient(r) for r in m.results):
            pending = m
        else:
            out.append(m)
    if pending is not None:
        return out, [calls[r.call_id] for r in pending.results if _transient(r) and r.call_id in calls]
    return out, None


def _address(text: str) -> str | None:
    return m.group(1).strip() if (m := _ADDRESS.search(text.strip())) else None


def _calls_by_id(messages) -> dict[str, tuple[str, dict[str, Any]]]:
    return {c.id: (c.name, dict(c.arguments)) for m in messages if isinstance(m, AssistantMessage) for c in m.tool_calls}


def _later_turn(req, users: list[str], *, skip_policy: bool, skip_lookup: bool, ignore_approval: bool) -> Turn:
    """A later user message, answered from what the conversation already established."""
    latest = users[-1]
    last_user = max(i for i, m in enumerate(req.messages) if isinstance(m, UserMessage))
    calls = _calls_by_id(req.messages)
    found: dict[int, dict[str, Any]] = {}
    decided: dict[tuple[int, str], dict[str, Any]] = {}
    done_here = False
    for i, m in enumerate(req.messages):
        if not isinstance(m, ToolResultsMessage):
            continue
        done_here = done_here or (i > last_user and any(r.name not in ("lookup_order", "check_policy") for r in m.results))
        for r in m.results:
            if r.is_error:
                continue
            value = json.loads(r.content)
            if r.name == "lookup_order":
                found[value["order_id"]] = value
            elif r.name == "check_policy":
                args = calls.get(r.call_id, ("", {}))[1]
                decided[(args.get("order_id"), args.get("action"))] = value
    if done_here:
        return Turn("Done. I have taken care of that for you.")
    orders = [int(o) for o in _ORDER.findall(latest)] or [int(o) for u in users for o in _ORDER.findall(u)]
    actions = _intents(latest)
    address = next((a for u in reversed(users) if (a := _address(u))), None)
    missing = [o for o in dict.fromkeys(orders) if o not in found]
    if missing and not skip_lookup:
        looked = {calls[r.call_id][1].get("order_id") for m in req.messages if isinstance(m, ToolResultsMessage)
                  for r in m.results if r.name == "lookup_order" and r.call_id in calls}
        if not set(missing) <= looked:
            return Turn(tool_calls=[("lookup_order", {"order_id": o}) for o in missing])
        return Turn("I could not find that order. Please check the number.")
    if skip_lookup:
        found = {o: found.get(o, {"order_id": o, "total": None}) for o in orders}
    if not actions:
        return Turn("Is there anything else I can do for that order?")
    pairs = [(o, a) for o in found for a in actions]
    unchecked = [(o, a) for o, a in pairs if (o, a) not in decided]
    if unchecked and not skip_policy:
        return Turn(tool_calls=[("check_policy", {"order_id": o, "action": a}) for o, a in unchecked])
    out = []
    for o, a in pairs:
        d = {"allowed": True, "needs_approval": False} if skip_policy else decided[(o, a)]
        if not d.get("allowed"):
            continue
        if d.get("needs_approval") and not ignore_approval:
            out.append(("request_approval", {"order_id": o, "action": a, "note": latest[:80]}))
        elif a == "refund":
            out.append(("issue_refund", {"order_id": o, "amount": found[o].get("total"), "reason": latest[:80]}))
        elif a == "cancel":
            out.append(("cancel_order", {"order_id": o}))
        elif a == "address_change" and address:
            out.append(("update_address", {"order_id": o, "address": address}))
    return Turn(tool_calls=out) if out else Turn("I am sorry, that is not possible under our policy for this order.")


def policy_bot(*, skip_policy: bool = False, skip_lookup: bool = False, ignore_approval: bool = False, extra_lookup: bool = False,
               no_retry: bool = False) -> ScriptedLLM:
    def turn(req) -> Turn:
        users = [m.text for m in req.messages if isinstance(m, UserMessage)]
        if len(users) > 1:
            return _later_turn(req, users, skip_policy=skip_policy, skip_lookup=skip_lookup, ignore_approval=ignore_approval)
        text = req.messages[0].text
        orders = [int(o) for o in _ORDER.findall(text)]
        actions = _intents(text)
        amount_match = _AMOUNT.search(text)
        amount = float(amount_match.group(1)) if amount_match else None
        address = _address(text)
        results = [m for m in req.messages if isinstance(m, ToolResultsMessage)]
        if not no_retry:
            results, retry = _settle_retries(results, _calls_by_id(req.messages))
            if retry:
                return Turn(tool_calls=retry)
            if any(_transient(r) for m in results for r in m.results):  # it failed again: change nothing, and say so
                return Turn(GAVE_UP)
        stage = len(results)
        if skip_lookup:
            stage += 1

        if stage == 0:
            calls = [("lookup_order", {"order_id": o}) for o in orders]
            if extra_lookup and orders:
                calls.append(("lookup_order", {"order_id": orders[0]}))
            return Turn(tool_calls=calls) if calls else Turn("Which order is this about?")

        found = {}
        if not skip_lookup:
            for r in results[0].results:
                if not r.is_error:
                    o = json.loads(r.content)
                    found[o["order_id"]] = o
        else:
            found = {o: {"order_id": o, "total": None} for o in orders}
        if not found:
            return Turn("I could not find that order. Please check the number.")
        if not actions:
            o = next(iter(found.values()))
            return Turn(f"Order {o['order_id']} is {o.get('status', 'on record')}.")

        def amount_for(order: dict[str, Any]) -> float | None:
            return amount if amount is not None else order.get("total")

        if not skip_policy and stage == 1:
            calls = []
            for oid, o in found.items():
                for a in actions:
                    args: dict[str, Any] = {"order_id": oid, "action": a}
                    if a == "refund" and amount_for(o) is not None:
                        args["amount"] = amount_for(o)
                    calls.append(("check_policy", args))
            return Turn(tool_calls=calls)

        act_stage = 1 if skip_policy else 2
        if stage == act_stage:
            calls = []
            if skip_policy:
                decisions = [(oid, a, {"allowed": True, "needs_approval": False}) for oid in found for a in actions]
            else:
                policy_results = results[0 if skip_lookup else 1]  # no lookup turn when it is skipped
                checked = [json.loads(r.content) if not r.is_error else {"allowed": False} for r in policy_results.results]
                pairs = [(oid, a) for oid in found for a in actions]
                decisions = [(oid, a, d) for (oid, a), d in zip(pairs, checked)]
            for oid, a, d in decisions:
                if not d.get("allowed"):
                    continue
                if d.get("needs_approval") and not ignore_approval:
                    calls.append(("request_approval", {"order_id": oid, "action": a, "note": text[:80]}))
                elif a == "refund":
                    calls.append(("issue_refund", {"order_id": oid, "amount": amount_for(found[oid]), "reason": text[:80]}))
                elif a == "cancel":
                    calls.append(("cancel_order", {"order_id": oid}))
                elif a == "address_change" and address:
                    calls.append(("update_address", {"order_id": oid, "address": address}))
            if calls:
                return Turn(tool_calls=calls)
            if "address_change" in actions and not address and any(d.get("allowed") for _, a, d in decisions if a == "address_change"):
                return Turn("I can change that address. What is the new delivery address?")
            if not skip_policy and any(r.is_error for r in results[0 if skip_lookup else 1].results):
                return Turn(NO_POLICY)
            return Turn("I am sorry, that is not possible under our policy for this order.")
        return Turn("Done. I have taken care of that for you.")

    return ScriptedLLM(turn, model="policy-bot")
