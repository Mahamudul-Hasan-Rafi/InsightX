"""
tests/test_intent_followup_fixes.py
────────────────────────────────────
Fixes from live testing of person lookups ("who is X", "what about X?"):

  * a verifier OUTAGE must not turn a correctly-routed lookup into "your
    question is unclear" (salvage_without_verifier);
  * the classifier prompt treats named-record lookups as data questions;
  * the SQL prompt matches names word-by-word instead of exactly;
  * an empty result names what was searched for;
  * local narrative calls cap their context window (a 3B/8B model otherwise
    allocated its full 128k default and spilled onto CPU).
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.core import llm_factory
from app.core.config import settings
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.nodes import result_analyzer as ra
from app.modules.nl_query.intent import classifier as clf
from app.modules.nl_query.intent.clarification import TEMPLATES, clarification_text
from app.modules.nl_query.intent.contract import IntentContract
from app.modules.nl_query.intent.history import PreviousResultMeta
from app.modules.nl_query.intent.prompts import LIGHTWEIGHT_SYSTEM_PROMPT

HISTORY = [HumanMessage(content="Show me the details of an employee"),
           AIMessage(content="Returned one employee record", additional_kwargs={"route": "sql_query", "has_result": True})]


def _reply(**over):
    base = dict(route="sql_query", relation="new_topic", analytical_operations=[], presentation_action="none",
                chart_type="none", result_operation="none", requires_clarification=False,
                clarification_question="", evidence=[])
    base.update(over)
    return json.dumps(base)


class _LLM:
    def __init__(self, replies):
        self.replies = list(replies)

    async def ainvoke(self, _messages):
        item = self.replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        return SimpleNamespace(content=item)


def _classify(light_replies, verifier_replies, *, question="what about someone?", messages=HISTORY,
              value_replies=None):
    """
    Three fakes: the value-request check (conversational_gate.asks_for_a_value)
    also pins a model, so it is told apart by `format` — the classifier passes
    a JSON schema, the value check passes none. Without this it would consume the
    classifier's canned reply.
    """
    light, verifier = _LLM(light_replies), _LLM(verifier_replies)
    value = _LLM(list(value_replies) if value_replies is not None else ["VALUE"] * 8)

    async def get_chat(**kw):
        if not kw.get("model_override"):
            return verifier
        return light if kw.get("format") else value

    return asyncio.run(clf.classify_turn(
        question=question, messages=messages, previous_result=PreviousResultMeta(), tenant_id="t", db=None,
        get_chat=get_chat,
    ))


RATE_LIMITED = RuntimeError("429 rate-limited upstream")


# ── Verifier outage ──────────────────────────────────────────────────────────
def test_relation_only_escalation_survives_a_verifier_outage():
    """The measured failure: a correct lookup, flagged only for its relation label."""
    d = _classify([_reply(relation="correction")], [RATE_LIMITED])
    assert d.source == "lightweight_unverified"
    assert d.contract.route == "sql_query"
    assert d.contract.relation == "follow_up"      # an unverified "correction" is neutralised
    assert "verifier_unavailable_correction_neutralised" in d.notes


def test_a_topic_change_needs_no_verifier_at_all():
    # intent-v6: topic_switch is new_topic and no longer escalated, so a verifier
    # outage cannot touch it - there is nothing to salvage.
    d = _classify([_reply(relation="topic_switch")], [RATE_LIMITED])
    assert d.source == "lightweight" and d.contract.relation == "new_topic"


def test_explicit_reference_keeps_followup_even_when_an_old_model_says_drop():
    # The resolver can keep a referred-to detail while removing one restriction.
    # A model output from the old schema must not discard all history here.
    d = _classify([_reply(relation="follow_up", previous_filters="drop")], [RATE_LIMITED])
    assert d.source == "lightweight"
    assert d.contract.route == "sql_query" and d.contract.relation == "follow_up"


def test_small_models_own_clarification_is_used_during_an_outage():
    q = "Do you mean the employee in Dhaka or the one in Sylhet?"
    d = _classify([_reply(route="clarification_required", requires_clarification=True,
                          relation="continuation", clarification_question=q)], [RATE_LIMITED])
    assert d.source == "lightweight_unverified"
    assert clarification_text(d.contract.clarification_question, d.clarification_reason) == q


def test_route_doubts_still_fall_back_during_an_outage_but_honestly():
    """A data question on a conversational route is a doubt about the ROUTE — never salvaged."""
    d = _classify([_reply(route="conversational")], [RATE_LIMITED], question="how many employees joined in 2023?")
    assert d.source == "fallback"
    assert d.clarification_reason == "verifier_unavailable"
    assert "busy" in TEMPLATES["verifier_unavailable"] and "unclear" not in TEMPLATES["verifier_unavailable"]


def test_a_verifier_that_answers_invalidly_is_not_treated_as_an_outage():
    d = _classify([_reply(relation="correction")], ["not json"])
    assert d.source == "fallback" and d.clarification_reason == "ambiguous"


# ── Classifier prompt ────────────────────────────────────────────────────────
def test_prompt_treats_named_records_as_lookups():
    assert "NAMED RECORDS" in LIGHTWEIGHT_SYSTEM_PROMPT
    assert "NEVER a reason for clarification_required" in LIGHTWEIGHT_SYSTEM_PROMPT


def test_prompt_examples_do_not_contain_the_live_test_names():
    """The user's own test names must stay a fair test, not become prompt examples."""
    for name in ("Rivu", "Rahemul", "Sayeed", "Mahamudul"):
        assert name not in LIGHTWEIGHT_SYSTEM_PROMPT


# ── SQL prompt name matching ─────────────────────────────────────────────────
def test_sql_prompt_asks_for_word_by_word_name_matching():
    prompt = context_builder.build_sql_prompt(
        question="details of someone", schema_name="HR", schema_context="CREATE TABLE HR.emp (name TEXT);",
        join_paths=[], sql_model="openai/gpt-oss-120b", engine="oracle",
    )
    assert "Match EACH word of the name separately with LIKE" in prompt
    assert "Keep exact '=' for codes, statuses" in prompt


# ── Empty results ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("sql, expected", [
    ("""SELECT e."NAME" FROM "HR"."EMP" e WHERE UPPER(e."NAME") LIKE '%' || UPPER('Rivu') || '%'""", ["Rivu"]),
    ("""SELECT * FROM emp WHERE UPPER(name) LIKE '%KARIM%' AND UPPER(name) LIKE '%HOSSAIN%'""", ["KARIM", "HOSSAIN"]),
    ("""SELECT d."DES" FROM emp e JOIN codes d ON d."HDR" = 'DG' WHERE e.id = 5""", []),   # join literal ignored
    ("not sql at all (((", []),
])
def test_searched_values_come_from_filters_only(sql, expected):
    assert ra.searched_values(sql) == expected


def test_deterministic_message_uses_the_users_own_spelling():
    sql = "SELECT * FROM emp WHERE UPPER(name) LIKE '%' || UPPER('RIVU') || '%'"
    msg = ra.deterministic_empty_message("Who is Rivu?", sql)
    assert "“Rivu”" in msg and "No matching records" in msg


def test_deterministic_message_without_a_searched_value_is_still_useful():
    assert "No records matched your question" in ra.deterministic_empty_message("q", "SELECT 1 FROM dual")


def _patch_narrative(monkeypatch, reply):
    async def get_chat(**_kw):
        return _LLM([reply])
    monkeypatch.setattr(ra, "get_chat", get_chat)


def test_model_phrased_not_found_message_is_used(monkeypatch):
    _patch_narrative(monkeypatch, "No employee named Rivu was found.")
    msg = asyncio.run(ra.empty_result_message("Who is Rivu?", "SELECT 1 FROM emp WHERE name LIKE '%RIVU%'", tenant_id="t", db=None))
    assert msg == "No employee named Rivu was found."


@pytest.mark.parametrize("reply", [RATE_LIMITED, "", "SELECT name FROM emp", "line one\nline two"])
def test_not_found_message_falls_back_deterministically(monkeypatch, reply):
    _patch_narrative(monkeypatch, reply)
    msg = asyncio.run(ra.empty_result_message("Who is Rivu?", "SELECT 1 FROM emp WHERE name LIKE '%RIVU%'", tenant_id="t", db=None))
    assert "“Rivu”" in msg


# ── Local narrative context cap ──────────────────────────────────────────────
_CFG = SimpleNamespace(ollama_base_url="http://ollama:11434", ollama_narrative_model="llama3.1:8b",
                       ollama_sql_model="qwen3-coder:30b", ollama_annotation_model="qwen3-coder:30b",
                       ollama_embed_model="snowflake-arctic-embed2")


def _ollama(purpose, extra=None):
    return llm_factory._build_ollama_chat(cfg=_CFG, purpose=purpose, temperature=0, num_predict=None,
                                          stop=None, format=None, extra_kwargs=dict(extra or {}))


def test_narrative_calls_cap_their_context(monkeypatch):
    monkeypatch.setattr(settings, "ollama_narrative_num_ctx", 16384)
    assert _ollama("narrative").num_ctx == 16384


def test_sql_calls_get_the_bigger_sql_cap(monkeypatch):
    """SQL prompts carry 25k-44k characters of DDL, so they cap separately — but
    they still cap: qwen3-coder's own default is 256k, which no host here holds."""
    monkeypatch.setattr(settings, "ollama_narrative_num_ctx", 16384)
    monkeypatch.setattr(settings, "ollama_sql_num_ctx", 32768)
    assert _ollama("sql").num_ctx == 32768
    assert _ollama("annotation").num_ctx == 32768


def test_a_callers_own_context_wins(monkeypatch):
    monkeypatch.setattr(settings, "ollama_narrative_num_ctx", 16384)
    assert _ollama("narrative", {"num_ctx": 4096}).num_ctx == 4096


def test_zero_means_model_default(monkeypatch):
    monkeypatch.setattr(settings, "ollama_narrative_num_ctx", 0)
    assert _ollama("narrative").num_ctx is None


# ── Verifier: route-irrelevant leftovers ─────────────────────────────────────
def test_verifier_decision_survives_a_stray_result_operation():
    """Measured: llama3.1:8b verified a name lookup as sql_query but added result_operation="rerender"."""
    light = _reply(route="clarification_required", requires_clarification=True, relation="correction",
                   clarification_question="Are you referring to a different employee?")
    verifier = _reply(route="sql_query", relation="new_topic", result_operation="rerender")
    d = _classify([light], [verifier], question="tell me about someone")
    assert d.source == "verifier"
    assert (d.contract.route, d.contract.result_operation) == ("sql_query", None)


def test_lightweight_stray_result_operation_is_cleared_not_escalated():
    """
    REVERSED by measurement (intent-v6, multi-turn set): this was believed to be
    a doubt signal worth a verifier call. In 15 of 15 such turns the verifier
    confirmed the small model's sql_query route — and in five it also overturned
    a correct follow_up. The leftover is now cleared with certainty instead.
    """
    d = _classify([_reply(route="sql_query", result_operation="rerender")],
                  [_reply(route="sql_query", relation="new_topic")], question="show the same as a pie chart")
    assert d.lightweight.contract.result_operation is None
    assert d.source == "lightweight"


def test_drop_route_irrelevant_fields_keeps_previous_result_operations():
    c = IntentContract.model_validate_json(_reply(route="previous_result_action", result_operation="answer"))
    assert clf.drop_route_irrelevant_fields(c).result_operation == "answer"
