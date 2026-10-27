"""
tests/test_intent_scalar_result_guard.py
─────────────────────────────────────────
A SCALAR previous result cannot answer a follow-up that needs several rows.

MEASURED on eval/datasets/intent_gold.jsonl, structured variant: four of the
nine route errors were this one shape — the classifier chose
previous_result_action/answer when the stored result held a SINGLE row.

    C011  "break that down by division"   previous result: 1 row ["JOINED"]
    C018  "and the least?"                previous result: 1 row (the maximum)
    C019  "list them"                     previous result: 1 row ["HOLIDAYS"]
    C023  "which of them are paid?"       previous result: 1 row ["LEAVE_TYPES"]

Fixing it moved route accuracy 62.5% -> 79.2% and macro-F1 58.1% -> 66.9%,
bringing the structured classifier level with legacy on routing while keeping its
relation accuracy (66.7% vs legacy's 12.5%).

WHY DETERMINISTIC
─────────────────
normalize() already carries the MIRROR IMAGE of this guard — a result too LARGE
to read is rerouted to SQL. Both are arithmetic over row_count, not judgement,
and handing the decision back to a model is what produced the misroute.

THE BIAS IS DELIBERATE
──────────────────────
The guard only ever reroutes TOWARD a real query. A false positive costs one
query that returns the correct answer anyway; a false negative reports a number
the stored rows do not contain. So the term list is permissive on purpose, and
these tests assert the asymmetry rather than a tight decision boundary.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.intent.classifier import needs_multiple_rows, normalize
from app.modules.nl_query.intent.contract import IntentContract
from app.modules.nl_query.intent.history import PreviousResultMeta


def _reuse(**over) -> IntentContract:
    """A contract that wants to answer from the stored result."""
    base = dict(route="previous_result_action", relation="continuation",
                result_operation="answer", requires_clarification=False)
    base.update(over)
    return IntentContract(**base)


SCALAR = PreviousResultMeta(available=True, row_count=1, columns=("HOLIDAYS",))
MANY = PreviousResultMeta(available=True, row_count=78,
                          columns=("DIVISION_NAME", "EMPLOYEE_COUNT"))


# ── the wording test ────────────────────────────────────────────────────────

@pytest.mark.parametrize("question", [
    "list them",
    "break that down by division",
    "and the least?",
    "which of them are paid?",
    "sort them by present days descending",
    "only the top 10 please",
    "which one has the most?",
    "show the distribution",
    "compare that with 2022",
])
def test_multi_row_wording_is_recognised(question):
    assert needs_multiple_rows(question) is True


@pytest.mark.parametrize("question", [
    "what is their designation?",
    "what was that number again?",
    "show that as a bar chart",
    "export that to excel",
    "thanks, that is helpful",
])
def test_single_row_wording_is_left_alone(question):
    """
    These must NOT trip the guard. Two of them are the re-render and export
    paths, which legitimately act on a stored result of any size — rerouting
    them to SQL would re-run a query to produce a chart we already had.
    """
    assert needs_multiple_rows(question) is False


def test_empty_question_is_not_multi_row():
    """run_lightweight's own normalize() call has no bare question; the guard
    must be inert there rather than guessing."""
    assert needs_multiple_rows("") is False
    assert needs_multiple_rows(None) is False


# ── the guard itself ────────────────────────────────────────────────────────

def test_a_scalar_result_reroutes_a_list_question_to_sql():
    out, notes = normalize(_reuse(), has_history=True, previous_result=SCALAR,
                           question="list them")
    assert out.route == "sql_query"
    assert out.result_operation is None
    assert "answer_result_too_small_rerouted_to_sql" in notes


def test_a_scalar_result_leaves_a_single_row_question_alone():
    """
    The COLUMNS have to match the question here, and that is not incidental. This
    test originally paired "what is their designation?" with a result whose only
    column was HOLIDAYS - incoherent data that happened to pass because nothing
    yet compared the two. The later result_cannot_answer() guard caught it, which
    is the guard working, not the guard misfiring: a holidays result genuinely
    cannot answer a designation question whatever its row count.
    """
    one_employee = PreviousResultMeta(
        available=True, row_count=1, columns=("PYEMPNAM", "DESIGNATION"),
    )
    out, notes = normalize(_reuse(), has_history=True, previous_result=one_employee,
                           question="what is their designation in these rows?",
                           previous_question="show me employee 000323")
    assert out.route == "previous_result_action"
    assert "answer_result_too_small_rerouted_to_sql" not in notes
    assert not [n for n in notes if "rerouted_to_sql" in n]


def test_a_MANY_row_result_is_never_rerouted_by_this_guard():
    """
    C007 — "which one has the most?" over 78 stored rows IS answerable from the
    result, and its wording trips needs_multiple_rows(). Only row_count decides.
    """
    out, notes = normalize(_reuse(), has_history=True, previous_result=MANY,
                           question="which one has the most among these rows?")
    assert out.route == "previous_result_action"
    assert "answer_result_too_small_rerouted_to_sql" not in notes


def test_the_guard_is_inert_without_a_question():
    out, notes = normalize(_reuse(), has_history=True, previous_result=SCALAR)
    assert out.route == "previous_result_action"
    assert "answer_result_too_small_rerouted_to_sql" not in notes


def test_it_only_touches_the_answer_operation_not_rerender_or_export():
    """
    A chart re-render or an export acts on the stored rows whatever their count.
    Rerouting those to SQL would re-run a query to rebuild something we have.
    """
    for op in ("rerender", "export"):
        out, notes = normalize(_reuse(result_operation=op), has_history=True,
                               previous_result=SCALAR, question="list them")
        assert out.route == "previous_result_action", op
        assert "answer_result_too_small_rerouted_to_sql" not in notes


def test_it_does_nothing_when_there_is_no_previous_result():
    out, notes = normalize(_reuse(), has_history=True,
                           previous_result=PreviousResultMeta(available=False),
                           question="list them")
    assert "answer_result_too_small_rerouted_to_sql" not in notes


def test_a_dependent_relation_survives_the_reroute():
    """
    The reroute must not relabel a dependent relation: relation drives what
    history SQL generation is allowed to see (context_policy), so changing it
    would change the prompt as well as the route. `correction` is the probe
    because it differs from the reroute's own fallback (`follow_up`).
    """
    out, _ = normalize(_reuse(relation="correction"), has_history=True,
                       previous_result=SCALAR, question="and the least?")
    assert out.route == "sql_query"
    assert out.relation == "correction"


def test_the_mirror_guard_still_works():
    """The too-LARGE reroute predates this change and must be untouched."""
    huge = PreviousResultMeta(available=True, row_count=10_000, columns=("X",))
    out, notes = normalize(_reuse(), has_history=True, previous_result=huge,
                           question="which one has the most?")
    assert out.route == "sql_query"
    assert "answer_result_too_large_rerouted_to_sql" in notes
