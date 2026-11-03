"""
tests/test_normalize_ranked.py
───────────────────────────────
normalize() as ranked, pure rules with a conflict-aware driver.

Before this shape, nine rules mutated one shared `updates` dict in order and the
last writer won. An equivalence run over 168,480 contract/fact combinations
(frozen pre-refactor implementation vs this one) found exactly ONE outcome
difference, in 2,592 combinations, and it was a latent bug in the old code —
pinned first below. Everything else differed only in notes: overridden rules are
now labelled, and equal-rank disagreements are escalated instead of hidden.
Pure — no model, no database.
"""
from __future__ import annotations

from app.modules.nl_query.intent import classifier as clf
from app.modules.nl_query.intent.classifier import Rank, normalize
from app.modules.nl_query.intent.contract import IntentContract
from app.modules.nl_query.intent.history import PreviousResultMeta

NO_RESULT = PreviousResultMeta(False, 0, ())


def _c(**kw) -> IntentContract:
    base = {"route": "sql_query", "relation": "new_topic"}
    base.update(kw)
    return IntentContract(**base)


# ── The latent bug the equivalence run found ─────────────────────────────────
def test_forget_that_wins_even_while_answering_our_question():
    """
    The assistant had asked a clarifying question; the user replied
    "forget that, how many holidays were there in March 2023?". The OLD code
    forced follow_up (answering a question), then its topic-switch rule compared
    the marker against the ORIGINAL label (already new_topic), saw nothing to
    change, and left follow_up in place — handing the abandoned topic's SQL to
    the new question. The user's own words must win.
    """
    out, notes = normalize(
        _c(relation="new_topic"), has_history=True, previous_result=NO_RESULT,
        answering_clarification=True,
        question="forget that, how many holidays were there in March 2023?",
    )
    assert out.relation == "new_topic"
    assert "overridden:relation_forced_follow_up_answering_clarification" in notes


# ── Rank, not order, decides ─────────────────────────────────────────────────
def test_a_higher_rank_wins_and_the_loser_is_recorded():
    # WORDING (correction marker) outranks CONCRETE (previous_filters=drop).
    out, notes = normalize(
        _c(relation="follow_up", previous_filters="drop"), has_history=True,
        previous_result=NO_RESULT, question="that is wrong, I meant 2022",
    )
    assert out.relation == "correction"
    assert "relation_forced_correction_marker" in notes
    # The correction refers to the prior request; its field changes are now
    # resolved downstream, so drop cannot erase that dependency.
    assert f"overridden:{clf.FILTERS_DROPPED_NOTE}" not in notes
    assert clf.FILTERS_DROPPED_NOTE not in notes   # a loser must not trigger its escalation


def test_equal_rank_disagreement_is_a_conflict_and_is_escalated():
    # Both WORDING: a topic-switch marker AND a correction naming new data.
    out, notes = normalize(
        _c(route="clarification_required", relation="follow_up"), has_history=True,
        previous_result=NO_RESULT, question="forget that, I wanted early departures instead",
    )
    assert "normalize_conflict:relation" in notes
    assert out.route == "sql_query"   # the route itself was not in dispute
    reasons = clf.escalation_reasons(out, previous_result=NO_RESULT, export_format_hint="",
                                     question="forget that, I wanted early departures instead",
                                     has_history=True, notes=notes)
    assert "normalize_conflict:relation" in reasons


def test_agreeing_rules_at_one_rank_are_not_a_conflict():
    # too-large AND wrong-rows both want sql_query: same value, same rank.
    big = PreviousResultMeta(True, 100_000, ("HOLIDAYS",))
    out, notes = normalize(
        _c(route="previous_result_action", relation="follow_up", result_operation="answer"),
        has_history=True, previous_result=big,
        question="how many employees are there in total?",
    )
    assert out.route == "sql_query"
    assert not any(n.startswith("normalize_conflict:") for n in notes)


def test_a_confirming_rule_still_claims_its_field():
    # The marker AGREES with the model (new_topic), so it records no note — but
    # it still claims the field at WORDING rank. The too-small reroute would
    # otherwise turn an unclaimed independent relation into follow_up; here it
    # must not, because the user said "forget that".
    one_row = PreviousResultMeta(True, 1, ("HOLIDAY_COUNT",))
    out, notes = normalize(
        _c(route="previous_result_action", relation="new_topic", result_operation="answer"),
        has_history=True, previous_result=one_row, question="forget that, list them all",
    )
    assert out.route == "sql_query"                       # the reroute still happened
    assert out.relation == "new_topic"                    # ...but could not move the relation
    assert "relation_forced_new_topic_marker" not in notes


def test_rerouted_relation_runs_only_after_a_result_fit_reroute():
    one_row = PreviousResultMeta(True, 1, ("EMPLOYEE_COUNT",))
    out, _ = normalize(
        _c(route="previous_result_action", relation="new_topic", result_operation="answer"),
        has_history=True, previous_result=one_row, question="break that down by division",
    )
    assert out.route == "sql_query" and out.relation == "follow_up"
    # No reroute -> the model's independent label stands.
    out, _ = normalize(_c(relation="new_topic"), has_history=True, previous_result=NO_RESULT,
                       question="how many employees joined in 2023?")
    assert out.relation == "new_topic"


def test_rank_order_is_the_documented_precedence():
    assert Rank.FACT < Rank.WORDING < Rank.ANSWERING < Rank.CONCRETE < Rank.RESULT_FIT


def test_rules_are_pure():
    # Every rule is a function of the facts alone: same input, same output,
    # and the contract it was given is never mutated.
    c = _c(route="previous_result_action", relation="follow_up", result_operation="answer",
           previous_filters="drop")
    f = clf.NormalizeFacts(c, True, PreviousResultMeta(True, 1, ("X",)), True,
                           "forget that, list them", "earlier")
    before = c.model_dump()
    for rule in clf._RULES:
        assert rule(f) == rule(f)
    assert c.model_dump() == before


# ── v6b: measured fixes from the first v6 benchmark ──────────────────────────
def test_answering_our_question_blocks_the_filters_dropped_flip():
    # M8T2: answering "compare attendance?" with "by division, for May 2023".
    # The model said follow_up AND drop; the answer must not be stranded.
    out, notes = normalize(
        _c(relation="follow_up", previous_filters="drop"), has_history=True,
        previous_result=NO_RESULT, answering_clarification=True,
        question="by division, for May 2023",
    )
    assert out.relation == "follow_up"
    assert f"overridden:{clf.FILTERS_DROPPED_NOTE}" in notes


def test_top_n_beyond_the_stored_rows_reroutes():
    # C059: "make it top 10" after a top-3 result.
    three = PreviousResultMeta(True, 3, ("EMPLOYEE_NAME", "LATE_COUNT"))
    out, notes = normalize(
        _c(route="previous_result_action", relation="follow_up", result_operation="answer"),
        has_history=True, previous_result=three, question="make it top 10",
        previous_question="Show the top 3 employees by late arrivals in January 2023.",
    )
    assert out.route == "sql_query"
    assert "answer_row_shortfall_rerouted_to_sql" in notes


def test_arithmetic_over_many_rows_reroutes_when_duckdb_is_disabled(monkeypatch):
    # The explicitly disabled legacy narrative path cannot compute percentages.
    monkeypatch.setattr(clf.settings, "previous_result_inmemory_enabled", False)
    rows78 = PreviousResultMeta(True, 78, ("DIVISION_NAME", "EMPLOYEE_COUNT"))
    out, notes = normalize(
        _c(route="previous_result_action", relation="follow_up", result_operation="answer"),
        has_history=True, previous_result=rows78, question="and what percentage is each division?",
        previous_question="List each division name with the number of employees.",
    )
    assert out.route == "sql_query"
    assert "answer_needs_arithmetic_rerouted_to_sql" in notes


def test_reading_one_row_is_still_allowed():
    # A single row may already BE the answer — no reroute for "who is at the top?"
    one = PreviousResultMeta(True, 1, ("EMPLOYEE_NAME", "LATE_COUNT"))
    out, _ = normalize(
        _c(route="previous_result_action", relation="follow_up", result_operation="answer"),
        has_history=True, previous_result=one, question="what is the total from that result?",
        previous_question="who had the most late arrivals?",
    )
    assert out.route == "previous_result_action"


def test_a_time_series_never_fits_in_one_row():
    # M8T4: "Show the monthly count of present days in 2023." vs a 1-row result.
    one = PreviousResultMeta(True, 1, ("HOLIDAY_COUNT",))
    out, notes = normalize(
        _c(route="previous_result_action", relation="follow_up", result_operation="answer"),
        has_history=True, previous_result=one,
        question="Show the monthly count of present days in 2023.",
        previous_question="forget that, how many holidays were there in March 2023?",
    )
    assert out.route == "sql_query"


def test_a_route_only_verifier_keeps_the_small_models_relation():
    # C022: the small model chose the wrong ROUTE but the right relation; the
    # verifier, summoned over the route, must not overturn the relation.
    import asyncio, json
    from langchain_core.messages import AIMessage, HumanMessage

    def reply(**over):
        base = dict(route="sql_query", relation="new_topic", analytical_operations=[],
                    presentation_action="none", result_operation="none", previous_filters="none",
                    clarification_question="", evidence=[])
        base.update(over)
        return json.dumps(base)

    class FakeLLM:
        def __init__(self, replies): self.replies = list(replies)
        async def ainvoke(self, *_a, **_k):
            class R: pass
            r = R(); r.content = self.replies.pop(0); return r

    light = FakeLLM([reply(route="previous_result_action", relation="follow_up")])
    verifier = FakeLLM([reply(route="sql_query", relation="new_topic")])

    async def get_chat(**kw):
        # model_override, not prefer_local: the small model pins its own name,
        # the verifier takes the tenant's narrative pick. prefer_local stopped
        # telling them apart when the intent layer gained a provider switch.
        return light if kw.get("model_override") else verifier

    hist = [HumanMessage(content="Show the monthly count of present days in 2023."),
            AIMessage(content="12 months", additional_kwargs={"route": "sql_query", "has_result": True})]
    d = asyncio.run(clf.classify_turn(
        question="do the same for 2022", messages=hist,
        previous_result=PreviousResultMeta(True, 12, ("MONTH", "PRESENT_DAYS")),
        tenant_id="t", db=None, get_chat=get_chat,
    ))
    assert d.source == "verifier"
    assert d.contract.route == "sql_query"          # the verifier's route
    assert d.contract.relation == "follow_up"       # the small model's relation


# ── Personal pronoun with history (2026-11-02) ───────────────────────────────
# "How many days did he stay after 7:00 PM …" was labelled new_topic after two
# turns about Ashiqur Rahman Ashik; with no history the SQL model copied an
# example employee code ('000030') from a column annotation. See
# classifier._rule_personal_pronoun.
import pytest  # noqa: E402

LIVE_PRONOUN_QUESTION = "How many days did he stay after 7:00 PM from Feb 1, 2024, to Dec 31, 2024."


@pytest.mark.parametrize("relation", ["new_topic", "topic_switch"])
@pytest.mark.parametrize("question", [
    LIVE_PRONOUN_QUESTION,
    "what is his department?",
    "Show her leave balance for 2024",
    "Can you rank his late days count compared to all other employees?",
])
def test_a_pronoun_question_with_history_becomes_a_follow_up(relation, question):
    out, notes = normalize(_c(relation=relation), has_history=True,
                           previous_result=NO_RESULT, question=question)
    assert out.relation == "follow_up"
    assert "relation_forced_follow_up_personal_pronoun" in notes


@pytest.mark.parametrize("question,has_history,kw", [
    (LIVE_PRONOUN_QUESTION, False, {}),                             # nothing to refer to
    ("Did Rafi submit his leave in March?", True, {}),              # names its own person
    ("employee 000472's grade and his division", True, {}),        # names its own person
    ("forget that, what is his salary?", True, {}),                 # user starts something new
    ("How many employees joined in 2024 and what is their grade?", True, {}),  # they/their excluded
    ("how many days was it closed in 2024?", True, {}),             # it/that excluded
    ("what is his department?", True, {"route": "schema_exploration"}),  # not a data query
])
def test_the_pronoun_rule_leaves_other_turns_alone(question, has_history, kw):
    contract = _c(**kw)
    out, notes = normalize(contract, has_history=has_history,
                           previous_result=NO_RESULT, question=question)
    assert "relation_forced_follow_up_personal_pronoun" not in notes
    if has_history and not question.startswith("forget"):
        assert out.relation == contract.relation


def test_an_already_dependent_pronoun_question_is_untouched():
    out, notes = normalize(_c(relation="follow_up"), has_history=True,
                           previous_result=NO_RESULT, question=LIVE_PRONOUN_QUESTION)
    assert out.relation == "follow_up" and notes == []
