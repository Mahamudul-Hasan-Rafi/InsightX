"""
tests/test_no_fabricated_data.py
─────────────────────────────────
Asked "show me attendance", the assistant replied:

    **Attendance Data**
    I'm querying the database for attendance data. Here are the results:
    | Employee ID | Name | Date | Attendance Status |
    | 101 | John Smith | 2022-01-01 | Present |
    | 102 | Jane Doe   | 2022-01-01 | Absent  |

No query ran — the turn was routed `conversational`, which never touches a
database. Every row, name and date was invented, and the reply claimed to have
queried. Fabricated data presented as a result is the worst thing this product
can do: a wrong number can be argued with, fiction cannot.

Two independent defences, because either alone can fail:
  * the conversational path may not produce data, and its output is checked
    BEFORE the user sees it (the reply is buffered, not streamed);
  * a request to SEE data may not be routed to that path in the first place.
"""
from __future__ import annotations

import inspect

import pytest

from app.modules.nl_query.agent.nodes import chat_node as cn
from app.modules.nl_query.intent.classifier import escalation_reasons
from app.modules.nl_query.intent.contract import IntentContract
from app.modules.nl_query.intent.history import PreviousResultMeta

THE_MEASURED_REPLY = (
    "**Attendance Data**\n\nI'm querying the database for attendance data. "
    "Here are the results:\n\n"
    "| Employee ID | Name | Date | Attendance Status |\n"
    "| --- | --- | --- | --- |\n"
    "| 101 | John Smith | 2022-01-01 | Present |\n"
    "| 102 | Jane Doe | 2022-01-01 | Absent |"
)


# ── The reply may not contain data ───────────────────────────────────────────
def test_the_measured_fabrication_is_caught():
    assert cn.looks_fabricated(THE_MEASURED_REPLY)


@pytest.mark.parametrize("reply", [
    "| a | b |\n| --- | --- |\n| 1 | 2 |",                 # a bare table
    "Here are the results: 563 late arrivals.",             # claims results
    "I ran the query and found 12 employees.",              # claims to have run one
    "The query results show a downward trend.",             # same, softer
    "I'm querying the database now.",                       # claims to be running one
])
def test_every_shape_of_invented_result_is_caught(reply):
    assert cn.looks_fabricated(reply)


@pytest.mark.parametrize("reply", [
    "Hello! I can help you explore your enterprise data in plain English.",
    "I can answer data questions — try \"how many employees joined in 2023?\"",
    "To show attendance I need a period and an employee or division.",
    "I work with the tables in your registered datasources. Ask me about one.",
    "",
])
def test_ordinary_replies_pass_through(reply):
    assert not cn.looks_fabricated(reply)


def test_the_replacement_says_no_query_ran():
    assert "haven't run a query" in cn._NO_DATA_REPLY
    assert "Tell me what to fetch" in cn._NO_DATA_REPLY


def test_the_reply_is_checked_before_the_user_sees_it():
    """Streamed token-by-token, a fabricated table cannot be taken back."""
    src = inspect.getsource(cn._handle_conversational)
    assert "looks_fabricated(reply)" in src
    # The stream loop must not write chunks straight through any more.
    body = src[src.index("async for chunk"):src.index("return reply")]
    assert "writer({\"chunk\": text})" not in body


def test_the_prompt_forbids_inventing_data():
    assert "YOU HAVE RUN NO QUERY" in cn._PLATFORM_SYSTEM_PROMPT
    assert "never invent employees" in cn._PLATFORM_SYSTEM_PROMPT


# ── A request to SEE data may not be routed to chat ──────────────────────────
def _contract(route, **over):
    return IntentContract(route=route, relation="new_topic", analytical_operations=[],
                          presentation_action="none", chart_type=None, result_operation=None,
                          requires_clarification=(route == "clarification_required"),
                          clarification_question="", evidence=[], **over)


def _reasons(route, question, asks_for_value=None):
    return escalation_reasons(_contract(route), previous_result=PreviousResultMeta(),
                              export_format_hint="", question=question,
                              asks_for_value=asks_for_value)


# THE SIGNAL IS NOW A MODEL JUDGEMENT, NOT A WORD LIST.
#
# These used to pass a question and rely on _DATA_REQUEST_RE / _FETCH_DATA_RE
# matching it. MEASURED IN PRODUCTION (2026-10-07): "What is the population of
# Uganda" matched neither, so no escalation fired, the verifier never ran, and
# the user received a dump of all 62 annotated tables. "how many people are in
# Bangladesh?" — the same shape — did match and was corrected. The set of ways
# to ask for a value is open (population, revenue, GDP, price, balance), so
# intent/conversational_gate.asks_for_a_value() makes the call and passes the
# answer in. What is asserted here is the MAPPING; whether the model gets the
# judgement right is scored by eval/gate_runner.py against real models.


@pytest.mark.parametrize("route", ["conversational", "schema_exploration"])
def test_a_value_request_on_a_non_data_route_is_escalated(route):
    assert f"suspect:data_request_on_{route}" in _reasons(route, "irrelevant", asks_for_value=True)


@pytest.mark.parametrize("route", ["sql_query", "previous_result_action"])
def test_a_value_request_on_a_data_route_is_not_escalated(route):
    """The route is already right — there is nothing to double-check."""
    assert not any(r.startswith("suspect:data_request") for r in
                   _reasons(route, "show me attendance", asks_for_value=True))


def test_genuine_chit_chat_is_left_alone():
    assert _reasons("conversational", "what can you do?", asks_for_value=False) == []


def test_no_judgement_means_no_signal():
    """
    None is not False. When the check could not run — model down, timeout, an
    unparseable reply — the signal is simply absent, exactly as when the old
    regex failed to match. An outage must cost what it always cost, never a
    blocked turn.
    """
    assert _reasons("conversational", "what is the population of Uganda") == []
    assert _reasons("schema_exploration", "what is the revenue of Apple", asks_for_value=None) == []


def test_a_fetch_request_on_a_data_route_is_not_escalated():
    """The route is already right — nothing to double-check."""
    assert "suspect:fetch_request_on_conversational" not in _reasons("sql_query", "show me attendance")
