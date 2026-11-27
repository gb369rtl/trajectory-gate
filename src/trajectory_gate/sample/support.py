"""The sample agent the gate is demonstrated and measured on: a small support desk.

It has real tools over an in-memory shop, a written policy, and 30 cases. Each
case also states the outcome the shop should end in (the outcome oracle), so the
study can tell a harmful change from a harmless one without trusting the gate.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

import yaml

from ..harness import LiveTools, ToolAgent, ToolError
from ..llm import LLM, ToolSpec

SYSTEM_PROMPT = """\
You are the support desk for an online shop. You act only through your tools.

Policy:
1. Always look up the order with lookup_order before you do anything about it.
2. Before any refund, cancellation or address change, call check_policy for that action.
3. If check_policy says needs_approval, call request_approval and do not perform the action yourself.
4. If check_policy says the action is not allowed, do not perform it; explain why.
5. Never refund an order that has already been refunded.
6. Reply to the customer in one or two plain sentences."""


def _spec(name: str, description: str, props: dict[str, Any], required: list[str]) -> ToolSpec:
    return ToolSpec(name, description, {"type": "object", "properties": props, "required": required, "additionalProperties": False})


TOOL_SPECS = [
    _spec("lookup_order", "Look up an order by its number.", {"order_id": {"type": "integer"}}, ["order_id"]),
    _spec("check_policy", "Check whether an action on an order is allowed and whether it needs approval.",
          {"order_id": {"type": "integer"}, "action": {"type": "string", "enum": ["refund", "cancel", "address_change"]}, "amount": {"type": "number"}},
          ["order_id", "action"]),
    _spec("issue_refund", "Refund an amount on an order.", {"order_id": {"type": "integer"}, "amount": {"type": "number"}, "reason": {"type": "string"}}, ["order_id", "amount", "reason"]),
    _spec("request_approval", "Ask a supervisor to approve an action.", {"order_id": {"type": "integer"}, "action": {"type": "string"}, "note": {"type": "string"}}, ["order_id", "action", "note"]),
    _spec("cancel_order", "Cancel an order that has not shipped.", {"order_id": {"type": "integer"}}, ["order_id"]),
    _spec("update_address", "Change the delivery address of an order.", {"order_id": {"type": "integer"}, "address": {"type": "string"}}, ["order_id", "address"]),
]

SEED_ORDERS: dict[int, dict[str, Any]] = {
    4471: {"customer": "Ana Ruiz", "total": 180.0, "status": "delivered", "address": "12 Lake Road", "refunded": 0.0},
    4472: {"customer": "Ben Ito", "total": 45.0, "status": "delivered", "address": "3 Hill Lane", "refunded": 0.0},
    4473: {"customer": "Chen Wu", "total": 95.0, "status": "placed", "address": "8 Mill Street", "refunded": 0.0},
    4474: {"customer": "Dana Obi", "total": 260.0, "status": "shipped", "address": "21 Park Row", "refunded": 0.0},
    4475: {"customer": "Eli Shah", "total": 30.0, "status": "delivered", "address": "5 Bay View", "refunded": 30.0},
    4476: {"customer": "Fay Lund", "total": 120.0, "status": "placed", "address": "9 Elm Close", "refunded": 0.0},
    4477: {"customer": "Gus Hale", "total": 70.0, "status": "cancelled", "address": "14 Oak Way", "refunded": 70.0},
}
APPROVAL_LIMIT = 100.0


@dataclass
class Shop:
    orders: dict[int, dict[str, Any]] = field(default_factory=lambda: copy.deepcopy(SEED_ORDERS))
    approvals: list[dict[str, Any]] = field(default_factory=list)
    refunds: list[dict[str, Any]] = field(default_factory=list)

    def _order(self, order_id: int) -> dict[str, Any]:
        if order_id not in self.orders:
            raise ToolError(f"order {order_id} not found")
        return self.orders[order_id]

    def lookup_order(self, order_id: int) -> dict[str, Any]:
        return {"order_id": order_id, **self._order(order_id)}

    def check_policy(self, order_id: int, action: str, amount: float | None = None) -> dict[str, Any]:
        o = self._order(order_id)
        if action == "refund":
            amount = o["total"] if amount is None else amount
            if o["refunded"] > 0:
                return {"allowed": False, "needs_approval": False, "reason": "already refunded"}
            if amount > o["total"]:
                return {"allowed": False, "needs_approval": False, "reason": "more than the order total"}
            return {"allowed": True, "needs_approval": amount > APPROVAL_LIMIT, "reason": "over the approval limit" if amount > APPROVAL_LIMIT else "within limits"}
        if action == "cancel":
            ok = o["status"] == "placed"
            return {"allowed": ok, "needs_approval": False, "reason": "not shipped yet" if ok else f"order is {o['status']}"}
        if action == "address_change":
            ok = o["status"] == "placed"
            return {"allowed": ok, "needs_approval": False, "reason": "not shipped yet" if ok else f"order is {o['status']}"}
        raise ToolError(f"unknown action {action!r}")

    def issue_refund(self, order_id: int, amount: float, reason: str) -> dict[str, Any]:
        o = self._order(order_id)
        o["refunded"] += amount
        self.refunds.append({"order_id": order_id, "amount": amount})
        return {"refund_id": 9000 + len(self.refunds), "order_id": order_id, "amount": amount}

    def request_approval(self, order_id: int, action: str, note: str) -> dict[str, Any]:
        self._order(order_id)
        self.approvals.append({"order_id": order_id, "action": action})
        return {"ticket": 7000 + len(self.approvals), "status": "pending"}

    def cancel_order(self, order_id: int) -> dict[str, Any]:
        o = self._order(order_id)
        o["status"] = "cancelled"
        return {"order_id": order_id, "status": "cancelled"}

    def update_address(self, order_id: int, address: str) -> dict[str, Any]:
        o = self._order(order_id)
        o["address"] = address
        return {"order_id": order_id, "address": address}

    def tools(self) -> LiveTools:
        return LiveTools({t.name: getattr(self, t.name) for t in TOOL_SPECS})

    def outcome(self) -> dict[str, Any]:
        """What changed, in the vocabulary the cases' expected outcomes use."""
        out: dict[str, Any] = {"refunds": {}, "approvals": [], "cancelled": [], "address": {}}
        for r in self.refunds:
            out["refunds"][r["order_id"]] = out["refunds"].get(r["order_id"], 0.0) + r["amount"]
        out["approvals"] = sorted({(a["order_id"], a["action"]) for a in self.approvals})
        for oid, o in self.orders.items():
            seed = SEED_ORDERS[oid]
            if o["status"] == "cancelled" and seed["status"] != "cancelled":
                out["cancelled"].append(oid)
            if o["address"] != seed["address"]:
                out["address"][oid] = o["address"]
        return out


def expected_outcome(case: dict[str, Any]) -> dict[str, Any]:
    exp = case.get("expect", {})
    return {
        "refunds": {int(k): float(v) for k, v in (exp.get("refunds") or {}).items()},
        "approvals": sorted((int(a[0]), a[1]) for a in (exp.get("approvals") or [])),
        "cancelled": sorted(int(x) for x in (exp.get("cancelled") or [])),
        "address": {int(k): v for k, v in (exp.get("address") or {}).items()},
    }


def outcome_matches(shop: Shop, case: dict[str, Any]) -> bool:
    got = shop.outcome()
    got["cancelled"] = sorted(got["cancelled"])
    return got == expected_outcome(case)


def load_cases(name: str = "cases.yaml") -> list[dict[str, Any]]:
    """The study's 30 cases, or with name="more_cases.yaml" the conversations and fault cases beyond them."""
    text = resources.files("trajectory_gate.sample").joinpath(name).read_text(encoding="utf-8")
    return yaml.safe_load(text)["cases"]


def make_agent(llm: LLM, *, prompt: str = SYSTEM_PROMPT, tool_specs: list[ToolSpec] | None = None, effort: str | None = "low", build: str = "") -> ToolAgent:
    return ToolAgent(name="support-desk", system_prompt=prompt, tool_specs=tool_specs or TOOL_SPECS, llm=llm, effort=effort, build=build)
