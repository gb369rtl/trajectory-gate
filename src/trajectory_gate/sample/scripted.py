"""A rule-based stand-in for a model, so the gate can be tested and demonstrated without a key.

It follows the support policy mechanically: look up the orders (one turn, calls
in parallel), check the policy for each action, then act or ask for approval,
then answer. Switches make it misbehave in the ways the study's mutations aim
at, so tests can confirm the gate notices each one.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..llm import ScriptedLLM, ToolResultsMessage, Turn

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


def policy_bot(*, skip_policy: bool = False, skip_lookup: bool = False, ignore_approval: bool = False, extra_lookup: bool = False) -> ScriptedLLM:
    def turn(req) -> Turn:
        text = req.messages[0].text
        orders = [int(o) for o in _ORDER.findall(text)]
        actions = _intents(text)
        amount_match = _AMOUNT.search(text)
        amount = float(amount_match.group(1)) if amount_match else None
        address = (m.group(1).strip() if (m := _ADDRESS.search(text.strip())) else None)
        results = [m for m in req.messages if isinstance(m, ToolResultsMessage)]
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
            return Turn("I am sorry, that is not possible under our policy for this order.")
        return Turn("Done. I have taken care of that for you.")

    return ScriptedLLM(turn, model="policy-bot")
