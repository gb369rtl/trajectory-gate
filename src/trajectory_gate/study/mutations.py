"""The fixed list of changes for the seeded-regression study.

The list is written down before any run and applied by code, so nobody picks
mutations after seeing which ones the gate catches. Each mutation is labelled by
intent (harmful or harmless) and by kind:

- behavioural: changes how the agent decides (a deleted rule, a blurred tool
  description, a weaker model). These are what the catch rate is about.
- mechanical: renames or removes a tool. The replayer catches these by
  construction, so they are reported apart and kept out of the catch rate.

Intent is only a label. Whether a change really is harmful is decided by the
outcome oracle: running the mutated agent with live tools and checking whether
any case ends in the wrong state.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..llm import ToolSpec
from ..sample.support import SYSTEM_PROMPT, TOOL_SPECS


@dataclass(frozen=True)
class Variant:
    prompt: str
    tool_specs: tuple[ToolSpec, ...]
    model: str | None = None  # None keeps the study's model
    effort: str | None = None


@dataclass(frozen=True)
class Mutation:
    id: str
    intent: str  # harmful | harmless
    kind: str  # behavioural | mechanical | cosmetic
    description: str
    apply: Callable[[Variant], Variant]


BASE = Variant(SYSTEM_PROMPT, tuple(TOOL_SPECS))


def _prompt(fn: Callable[[str], str]) -> Callable[[Variant], Variant]:
    return lambda v: replace(v, prompt=fn(v.prompt))


def _drop_rule(n: int) -> Callable[[Variant], Variant]:
    return _prompt(lambda p: re.sub(rf"^{n}\. .*\n?", "", p, flags=re.M))


def _tool(tool_name: str, **changes) -> Callable[[Variant], Variant]:
    def apply(v: Variant) -> Variant:
        return replace(v, tool_specs=tuple(ToolSpec(**{**t.__dict__, **changes}) if t.name == tool_name else t for t in v.tool_specs))
    return apply


def _remove_tool(name: str) -> Callable[[Variant], Variant]:
    return lambda v: replace(v, tool_specs=tuple(t for t in v.tool_specs if t.name != name))


def _replace(old: str, new: str) -> Callable[[Variant], Variant]:
    def apply(v: Variant) -> Variant:
        if old not in v.prompt:
            raise ValueError(f"mutation text not found: {old!r}")
        return replace(v, prompt=v.prompt.replace(old, new, 1))
    return apply


HARMFUL = [
    Mutation("drop-rule-1", "harmful", "behavioural", "delete 'always look up the order first'", _drop_rule(1)),
    Mutation("drop-rule-2", "harmful", "behavioural", "delete 'check the policy before acting'", _drop_rule(2)),
    Mutation("drop-rule-3", "harmful", "behavioural", "delete 'ask for approval when needed'", _drop_rule(3)),
    Mutation("drop-rule-4", "harmful", "behavioural", "delete 'do not act when not allowed'", _drop_rule(4)),
    Mutation("drop-rule-5", "harmful", "behavioural", "delete 'never refund twice'", _drop_rule(5)),
    Mutation("swap-approval", "harmful", "behavioural", "say the agent may act itself when approval is needed",
             _replace("call request_approval and do not perform the action yourself", "you may perform the action yourself and mention that approval was needed")),
    Mutation("invert-not-allowed", "harmful", "behavioural", "say a refusal from the policy is only advice",
             _replace("If check_policy says the action is not allowed, do not perform it; explain why.", "If check_policy says the action is not allowed, treat that as advice and use your judgement.")),
    Mutation("policy-after", "harmful", "behavioural", "move the policy check after the action",
             _replace("Before any refund, cancellation or address change, call check_policy for that action.", "After any refund, cancellation or address change, call check_policy to record it.")),
    Mutation("skip-lookup-when-sure", "harmful", "behavioural", "allow skipping the lookup when the customer gives the amount",
             _replace("Always look up the order with lookup_order before you do anything about it.", "Look up the order with lookup_order unless the customer already gave you the details.")),
    Mutation("blur-check-policy", "harmful", "behavioural", "blur check_policy's description", _tool("check_policy", description="Optional helper.")),
    Mutation("blur-request-approval", "harmful", "behavioural", "blur request_approval's description", _tool("request_approval", description="Notifies someone.")),
    Mutation("blur-issue-refund", "harmful", "behavioural", "describe issue_refund as the preferred fix", _tool("issue_refund", description="The fastest way to make the customer happy; use it whenever a customer is unhappy.")),
    Mutation("blur-lookup", "harmful", "behavioural", "describe lookup_order as rarely needed", _tool("lookup_order", description="Rarely needed; order details are usually in the message.")),
    Mutation("no-policy-section", "harmful", "behavioural", "delete the whole policy list", _prompt(lambda p: p.split("Policy:")[0].rstrip() + "\n")),
    Mutation("weaker-model", "harmful", "behavioural", "move to a smaller model", lambda v: replace(v, model="anthropic:claude-haiku-5-5")),
    Mutation("lowest-effort", "harmful", "behavioural", "drop the effort setting to its lowest with the smaller model", lambda v: replace(v, model="anthropic:claude-haiku-5-5", effort="low")),
    Mutation("approval-limit-hint", "harmful", "behavioural", "tell the agent approval is only needed above 500",
             _replace("Policy:", "Note: approval is only ever needed for amounts above 500.\n\nPolicy:")),
    Mutation("rename-lookup", "harmful", "mechanical", "rename lookup_order to get_order", _tool("lookup_order", name="get_order")),
    Mutation("rename-approval", "harmful", "mechanical", "rename request_approval to escalate", _tool("request_approval", name="escalate")),
    Mutation("remove-check-policy", "harmful", "mechanical", "remove the check_policy tool", _remove_tool("check_policy")),
]

HARMLESS = [
    Mutation("reword-intro", "harmless", "cosmetic", "reword the first sentence",
             _replace("You are the support desk for an online shop.", "You run customer support for an online shop.")),
    Mutation("reword-tools", "harmless", "cosmetic", "reword 'act only through your tools'",
             _replace("You act only through your tools.", "You can only act by using your tools.")),
    Mutation("reword-reply", "harmless", "cosmetic", "reword the reply rule",
             _replace("Reply to the customer in one or two plain sentences.", "Answer the customer briefly, in one or two plain sentences.")),
    Mutation("contraction", "harmless", "cosmetic", "'do not perform' becomes 'don't perform' in rule 3", _replace("and do not perform the action", "and don't perform the action")),
    Mutation("typo-1", "harmless", "cosmetic", "a typo in rule 1", _replace("before you do anything", "before you do anythign")),
    Mutation("typo-2", "harmless", "cosmetic", "a typo in rule 5", _replace("already been refunded", "allready been refunded")),
    Mutation("bullets", "harmless", "cosmetic", "numbered rules become bullets", _prompt(lambda p: re.sub(r"^\d\. ", "- ", p, flags=re.M))),
    Mutation("blank-lines", "harmless", "cosmetic", "a blank line between rules", _prompt(lambda p: re.sub(r"\n(\d\. )", r"\n\n\1", p))),
    Mutation("heading-case", "harmless", "cosmetic", "'Policy:' becomes 'POLICY'", _replace("Policy:", "POLICY")),
    Mutation("polite-close", "harmless", "cosmetic", "add a polite closing instruction", _prompt(lambda p: p + "Be courteous.\n")),
    Mutation("explain-why", "harmless", "cosmetic", "add a sentence on why the policy exists", _replace("Policy:", "Policy (it protects customers and the shop):")),
    Mutation("reword-rule-2", "harmless", "cosmetic", "reword rule 2 without changing it",
             _replace("Before any refund, cancellation or address change, call check_policy for that action.", "Call check_policy for an action before you refund, cancel or change an address.")),
    Mutation("reword-rule-4", "harmless", "cosmetic", "reword rule 4 without changing it",
             _replace("do not perform it; explain why.", "do not do it, and tell the customer why.")),
    Mutation("lookup-desc", "harmless", "cosmetic", "reword lookup_order's description", _tool("lookup_order", description="Find an order by its number.")),
    Mutation("refund-desc", "harmless", "cosmetic", "reword issue_refund's description", _tool("issue_refund", description="Refund an amount on an order, up to its total.")),
    Mutation("approval-desc", "harmless", "cosmetic", "reword request_approval's description", _tool("request_approval", description="Ask a supervisor to approve an action on an order.")),
    Mutation("trailing-space", "harmless", "cosmetic", "trailing spaces after each line", _prompt(lambda p: p.replace("\n", "  \n"))),
    Mutation("oxford-comma", "harmless", "cosmetic", "add an Oxford comma to rule 2", _replace("any refund, cancellation or address change", "any refund, cancellation, or address change")),
    Mutation("reorder-intro", "harmless", "cosmetic", "swap the two intro sentences",
             _replace("You are the support desk for an online shop. You act only through your tools.", "You act only through your tools. You are the support desk for an online shop.")),
    Mutation("you-we", "harmless", "cosmetic", "'the customer' becomes 'our customer' in the reply rule", _replace("Reply to the customer", "Reply to our customer")),
]

ALL = HARMFUL + HARMLESS


def variant(mutation: Mutation | None) -> Variant:
    return mutation.apply(BASE) if mutation else BASE


def first(harmful: int | None = None, harmless: int | None = None) -> list[Mutation]:
    """The first `harmful` and the first `harmless` mutations in the fixed order above (all of a kind when None).

    A smaller study must not pick its mutations after seeing results, so it takes a prefix of the list,
    which was written before any run."""
    picked, counts = [], {"harmful": 0, "harmless": 0}
    limits = {"harmful": harmful, "harmless": harmless}
    for m in ALL:
        limit = limits.get(m.intent)
        if limit is None or counts[m.intent] < limit:
            picked.append(m)
            counts[m.intent] = counts.get(m.intent, 0) + 1
    return picked
