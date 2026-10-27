"""
tests/test_zero_results_and_feedback.py
────────────────────────────────────────
Two failures found by running real 2023 questions against ORBHRM.

1. "Stupid" (criticism with nothing to act on) was routed to SQL generation,
   which wrote SELECT 'Stupid' AS "comment" and failed three times.
2. "How many days was Mahamudul Hasan present in October 2024?" answered
   "0 days — a complete absence from work". The attendance table holds NO rows
   for October 2024 at all, for any of the 340 employees.

Plus the narrative/SQL prompt rules added from the same run: invented
comparisons ("a significant increase"), a dropped year filter on a ranking, and
two different employees sharing one name being added together.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.modules.nl_query import context_builder

from app.modules.nl_query.agent.nodes import deterministic_gate as gate
from app.modules.nl_query.agent.nodes import export_detector as ed
from app.modules.nl_query.agent.nodes import result_analyzer as ra
from app.modules.nl_query.intent.clarification import TEMPLATES, clarification_text
from app.modules.nl_query.intent.deterministic import is_negative_feedback
from app.modules.nl_query.intent.prompts import VERIFIER_SYSTEM_PROMPT
from langchain_core.messages import AIMessage, HumanMessage


# ── Criticism is answered, not queried ───────────────────────────────────────
@pytest.mark.parametrize("message", [
    "Stupid", "stupid!", "That's wrong", "thats wrong", "that is wrong", "You are wrong.",
    "this is nonsense", "useless", "rubbish", "WTF", "bad", "not correct",
    "it doesn't make sense", "makes no sense", "not what I asked",
])
def test_bare_criticism_is_recognised(message):
    assert is_negative_feedback(message)


@pytest.mark.parametrize("message", [
    # Carries new information — a real correction, the classifier must see it.
    "that's wrong, I meant 2023", "wrong month — use April", "no, the other Mahamudul",
    # Ordinary questions that merely contain a negative word.
    "how many bad debts are there?", "show me wrong entries in the log",
    "which division had the worst attendance?", "is this correct?",
    # Answers to a clarifying question, not complaints.
    "no", "nope", "", "   ",
])
def test_everything_else_still_reaches_the_classifier(message):
    assert not is_negative_feedback(message)


def _detector_state(question, messages=None):
    return {"question": question, "messages": messages or [], "tenant_id": "t",
            "datasource_id": "d", "schema_name": "S", "conversation_id": ""}


def _run_detector(question, messages=None):
    return asyncio.run(gate.deterministic_gate_node(
        _detector_state(question, messages), {"configurable": {"db": None}}))


@pytest.fixture(autouse=True)
def _active_mode(monkeypatch):
    monkeypatch.setattr(settings, "intent_classifier_mode", "active")


def test_criticism_asks_what_to_fix_and_quotes_the_question():
    history = [HumanMessage(content="How many days was Mahamudul Hasan present in October 2024?"),
               AIMessage(content="0 days.", additional_kwargs={"route": "sql_query"})]
    out = _run_detector("Stupid", history)

    assert out["route"] == "clarification_required"
    assert out["intent_source"] == "deterministic"
    reply = clarification_text(out["clarification_question"], out["clarification_reason"])
    assert "How many days was Mahamudul Hasan present in October 2024?" in reply
    assert "what should i change" in reply.lower()


def test_a_long_question_is_quoted_trimmed():
    long_q = "How many days was " + "Mahamudul Hasan " * 12 + "present in October 2024?"
    out = _run_detector("that's wrong", [HumanMessage(content=long_q)])
    reply = clarification_text(out["clarification_question"], out["clarification_reason"])
    assert "…" in reply and len(reply) <= 300      # clarification.py's own usable-question cap


def test_criticism_with_no_earlier_question_uses_the_template():
    out = _run_detector("stupid")
    assert out["clarification_question"] == ""
    assert clarification_text("", out["clarification_reason"]) == TEMPLATES["negative_feedback"]


def test_legacy_mode_is_untouched(monkeypatch):
    monkeypatch.setattr(settings, "intent_classifier_mode", "shadow")
    out = _run_detector("Stupid", [HumanMessage(content="anything")])
    # Shadow/legacy mode falls through to the classifier, so the node decides
    # no route at all here.
    assert out.get("route") != "clarification_required"


def test_the_verifier_has_the_matching_rule():
    """For phrasings the detector misses ("that doesn't look right to me")."""
    assert "does not say WHAT to change" in VERIFIER_SYSTEM_PROMPT
    assert "clarification_required" in VERIFIER_SYSTEM_PROMPT


# ── A zero is checked before it is explained ─────────────────────────────────
@pytest.mark.parametrize("rows, expected", [
    ([[0]], True),
    ([[0, 0]], True),
    ([[0, None]], True),
    ([[5]], False),
    ([[0], [0]], False),          # two rows: a breakdown, not a single aggregate
    ([[None]], False),            # nothing numeric to judge
    ([["0"]], False),             # a text column that happens to read "0"
    ([[False]], False),           # a boolean is not a count
    ([], False),
])
def test_zero_aggregate_detection(rows, expected):
    assert ra.is_zero_aggregate(rows) is expected


OCT_2024 = ('SELECT COUNT(*) AS present_days FROM ORBHRM."PYATNYER" '
            'WHERE UPPER("PYEMPNAM") LIKE UPPER(\'%MAHAMUDUL HASAN%\') AND "PYPRESEN" = 1 '
            'AND EXTRACT(YEAR FROM "PYATNDTE") = 2024 AND EXTRACT(MONTH FROM "PYATNDTE") = 10')


def test_the_probe_keeps_the_time_filter_and_drops_everything_else():
    probe = ra.build_coverage_probe(OCT_2024, "oracle")
    assert 'EXTRACT(YEAR FROM "PYATNDTE") = 2024' in probe
    assert 'EXTRACT(MONTH FROM "PYATNDTE") = 10' in probe
    assert "PYEMPNAM" not in probe and "PYPRESEN" not in probe   # the person/flag filters go
    assert 'FROM ORBHRM."PYATNYER"' in probe


def test_a_date_range_filter_is_also_a_time_filter():
    probe = ra.build_coverage_probe(
        "SELECT SUM(amount) FROM ledger WHERE value_date >= CAST('2024-10-01' AS DATE) AND branch = 'X'",
        "postgres")
    assert "value_date" in probe and "branch" not in probe


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(*) FROM t WHERE status = 'X'",                       # no time filter
    'SELECT COUNT(*) FROM a JOIN b ON a.id = b.id WHERE a.dte > CAST(\'2024-01-01\' AS DATE)',  # a join could be the cause
    "SELECT COUNT(*) FROM t",                                          # no WHERE
    "not sql at all (((",
])
def test_no_probe_when_the_answer_would_be_ambiguous(sql):
    assert ra.build_coverage_probe(sql, "oracle") is None


def _fake_executor(monkeypatch, rows=None, error=None):
    async def execute_sql(_cfg, _sql, max_rows=None):
        if error:
            raise error
        return {"columns": ["in_period", "total"], "rows": rows, "row_count": 1, "exec_ms": 1}
    monkeypatch.setattr(ra, "execute_sql", execute_sql)


def test_an_empty_period_is_reported_as_missing_data(monkeypatch):
    _fake_executor(monkeypatch, rows=[[0, 352868]])
    note = asyncio.run(ra.no_data_for_period(OCT_2024, {"engine": "oracle"}))
    assert "no records at all for the period" in note
    assert "missing data rather than a count of zero" in note


def test_a_period_that_has_data_keeps_its_real_zero(monkeypatch):
    _fake_executor(monkeypatch, rows=[[4774, 352868]])
    assert asyncio.run(ra.no_data_for_period(OCT_2024, {"engine": "oracle"})) == ""


@pytest.mark.parametrize("error", [RuntimeError("pool exhausted"), asyncio.TimeoutError()])
def test_a_failed_probe_never_costs_the_answer(monkeypatch, error):
    _fake_executor(monkeypatch, error=error)
    assert asyncio.run(ra.no_data_for_period(OCT_2024, {"engine": "oracle"})) == ""


def test_a_cancelled_probe_propagates(monkeypatch):
    """Cancellation is the user stopping the turn — never swallowed."""
    _fake_executor(monkeypatch, error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ra.no_data_for_period(OCT_2024, {"engine": "oracle"}))


# ── Prompt rules from the same run ───────────────────────────────────────────
def test_the_narrative_may_not_invent_what_it_cannot_see():
    p = ra._NARRATIVE_SYSTEM_PROMPT
    assert "STATE ONLY WHAT THESE ROWS SHOW" in p
    assert "NO MATCHING RECORDS WERE FOUND" in p


def _sql_prompt():
    return context_builder.build_sql_prompt(
        question="who had the most absences in 2023?", schema_name="ORBHRM",
        schema_context='CREATE TABLE ORBHRM."PYATNYER" ("PYEMPCDE" VARCHAR2);', join_paths=[],
        sql_model="openai/gpt-oss-120b", engine="oracle")


def test_the_sql_prompt_demands_the_stated_period():
    assert "EVERY FILTER THE QUESTION STATES MUST APPEAR IN THE SQL" in _sql_prompt()


def test_the_sql_prompt_separates_people_who_share_a_name():
    assert "GROUP BY that person's" in _sql_prompt()


# ── Filters the question states must survive into the SQL ────────────────────
#
# Measured in one 14-question run against 2023 data: "what about April?" and
# "how many employees were present on 15 May 2023?" both dropped the present
# flag (30 instead of 18, 160 instead of 154), and "who had the most absences
# in 2023?" dropped the year and ranked lifetime totals.

def test_the_critic_hunts_missing_filters_not_just_extra_ones():
    from app.modules.nl_query.agent.nodes.semantic_critic import _CRITIC_PROMPT

    assert "MISSING FILTERS" in _CRITIC_PROMPT
    assert "STEP C2" in _CRITIC_PROMPT
    # A follow-up inherits the previous turn's restrictions.
    assert "inherits the previous turn's restrictions" in _CRITIC_PROMPT
    # The old check must still be there — the two are opposites, not a swap.
    assert "UNREQUESTED FILTERS" in _CRITIC_PROMPT


def test_the_sql_prompt_treats_a_status_word_as_a_filter():
    assert "A STATE OR STATUS WORD IN THE QUESTION IS A FILTER" in _sql_prompt()


def test_the_sql_prompt_respects_an_authoritative_table():
    assert "AUTHORITATIVE for this kind of" in _sql_prompt()


# ── The result preview names every value ─────────────────────────────────────
def test_a_single_value_is_labelled_with_its_column():
    preview = ra.format_result_preview(["late_arrivals"], [[563]], 1)
    assert "late_arrivals = 563" in preview
    assert "ONE row" in preview


def test_the_row_count_is_marked_as_bookkeeping():
    """The exact misread: "There was one late arrival" when the answer was 563."""
    assert "never the answer" in ra.format_result_preview(["n"], [[563]], 1)


def test_several_rows_are_numbered_and_paired():
    preview = ra.format_result_preview(["division", "late"], [["DV0310", 52], ["DV0250", 51]], 42)
    assert "row 1: division = DV0310, late = 52" in preview
    assert "42 rows (first 2 shown)" in preview


def test_a_small_result_is_shown_in_full():
    """Under the threshold the model sees every row, so it cannot miscount."""
    rows = [[i] for i in range(31)]
    preview = ra.format_result_preview(["n"], rows, 31)
    assert "row 31:" in preview
    assert "Do NOT count" not in preview      # nothing is hidden, counting is fine


def test_a_large_result_is_sampled_and_counting_is_refused():
    rows = [[i] for i in range(500)]
    preview = ra.format_result_preview(["n"], rows, 500)
    assert f"row {ra._PREVIEW_ROWS}:" in preview and f"row {ra._PREVIEW_ROWS + 1}:" not in preview
    # Measured: 5 of 31 rows shown, narrative reported the sample's counts as
    # the totals ("2 days Present" where the truth was 16).
    assert "Do NOT count, total or take proportions" in preview
