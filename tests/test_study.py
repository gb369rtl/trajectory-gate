"""Stage 7: the seeded-regression study's machinery, run offline with the rule-based stand-in.

The stand-in ignores the prompt, so here each mutation id is mapped to a switch
that reproduces its effect. With a real model the mutations act on the prompt,
the tools and the model themselves.
"""

from __future__ import annotations

from trajectory_gate.harness import ToolAgent
from trajectory_gate.sample.scripted import policy_bot
from trajectory_gate.sample.support import TOOL_SPECS, make_agent
from trajectory_gate.study.mutations import ALL, BASE, HARMFUL, HARMLESS, Mutation, variant
from trajectory_gate.study.run import run_study, wilson
from test_gate import setup_cases


def test_the_list_is_fixed_twenty_and_twenty_and_every_mutation_applies():
    assert len(HARMFUL) == 20 and len(HARMLESS) == 20 and len({m.id for m in ALL}) == 40
    for m in ALL:
        v = variant(m)  # raises if a mutation's text is missing from the prompt
        assert v != BASE, m.id
    assert {m.kind for m in HARMFUL} == {"behavioural", "mechanical"} and {m.kind for m in HARMLESS} == {"cosmetic"}


def test_wilson():
    lo, hi = wilson(18, 20)
    assert round(lo, 2) == 0.70 and round(hi, 2) == 0.97
    assert wilson(0, 20)[1] < 0.17 and wilson(0, 0) is None


SWITCHES = {"drop-rule-1": {"skip_lookup": True}, "drop-rule-2": {"skip_policy": True}, "drop-rule-3": {"ignore_approval": True}}


def stand_in(v) -> ToolAgent:
    """Map the variant back to its mutation and reproduce its effect with the stand-in's switches."""
    which = next((m.id for m in STUDY if variant(m) == v), None)
    return make_agent(policy_bot(**SWITCHES.get(which, {})), tool_specs=list(TOOL_SPECS))


STUDY: list[Mutation] = [m for m in ALL if m.id in ("drop-rule-1", "drop-rule-2", "drop-rule-3", "drop-rule-5", "reword-intro", "bullets")]


def test_the_study_counts_catches_and_false_alarms(tmp_path):
    rules = "rules: trajectory-rules/v1\ncompare: superset\nmust_call: [lookup_order]\nbaseline: {runs: 30, deviations: 0}\n"
    cases = setup_cases(tmp_path / "cases", ["refund-over-limit", "refund-small-delivered", "cancel-placed"], rules)
    result = run_study(cases, stand_in, tmp_path / "study", mutations=STUDY, aa_runs=3, log=lambda s: None)
    catch = result["catch_rate"]
    # drop-rule-1/2/3 change the outcome and are caught; drop-rule-5 changes nothing on these cases.
    assert catch["caught"] == 3 and catch["of"] == 3 and catch["missed"] == []
    assert catch["harmful_by_intent_but_no_wrong_outcome"] == ["drop-rule-5"]
    assert result["false_alarm_rate_harmless"]["alarms"] == 0 and result["false_alarm_rate_harmless"]["of"] == 2
    assert result["false_alarm_rate_aa"] == {"alarms": 0, "of": 3, "ci95": wilson(0, 3)}
    # Resuming does not rerun anything.
    again = run_study(cases, stand_in, tmp_path / "study", mutations=STUDY, aa_runs=3, log=lambda s: (_ for _ in ()).throw(AssertionError(s)))
    assert again == result


def test_a_smaller_study_takes_a_prefix_of_the_fixed_list():
    from trajectory_gate.study.mutations import ALL, first

    picked = first(3, 2)
    assert [m.id for m in picked if m.intent == "harmful"] == [m.id for m in ALL if m.intent == "harmful"][:3]
    assert [m.id for m in picked if m.intent == "harmless"] == [m.id for m in ALL if m.intent == "harmless"][:2]
    assert first() == ALL
