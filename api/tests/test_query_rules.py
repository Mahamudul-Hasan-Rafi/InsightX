"""
tests/test_query_rules.py
─────────────────────────
Datasource query rules (app/modules/query_rules/).

Properties tested hardest:
  1. NEUTRALITY — a datasource with no rules gets a BYTE-IDENTICAL SQL prompt
     (every model template) and critic prompt, the way test_value_grounding.py
     pins value grounding.
  2. DETERMINISM — selection is 'always' + trigger intersection, never
     similarity; ordering and the whole-rule budget are exact.
  3. REACH — the block is in every prompt the generator builds (first attempt,
     retries, non-streamed recovery) and in the critic, outside its cap.

Pure — no database, no LLM. Database and LLM seams are monkeypatched.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import settings
from app.modules.annotations.schemas import (
    ANNOTATION_EXPORT_FORMAT,
    ANNOTATION_EXPORT_VERSION,
    SUPPORTED_IMPORT_VERSIONS,
    AnnotationExport,
    ExportedQueryRule,
)
from app.modules.annotations import transfer_service
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.nodes import semantic_critic as sc_mod
from app.modules.nl_query.agent.nodes import sql_generator as gen_node
from app.modules.nl_query.agent.nodes import table_selector as ts_mod
from app.modules.nl_query.agent.state import NLQueryState
from app.modules.nl_query.hierarchical_retrieval import RetrievalOptions
from app.modules.query_rules import rendering, router as qr_router, service as qr_service
from app.modules.query_rules.rendering import (
    EXAMPLE_SQL_LABEL,
    QUERY_RULES_HEADING,
    QueryRuleInvalid,
    UnknownTriggerTables,
    render_query_rules,
    resolve_trigger_tables,
    select_applicable_rules,
    validate_rule_fields,
)
from app.modules.query_rules.schemas import QueryRuleCreate


def _rule(id_, title, *, scope="always", triggers=None, priority=100, enabled=True,
          text="Do the thing.", example=None):
    return {"id": id_, "title": title, "rule_text": text, "example_sql": example,
            "scope": scope, "trigger_tables": triggers, "enabled": enabled, "priority": priority}


# ── Validation ───────────────────────────────────────────────────────────────

def test_text_is_trimmed_and_example_blank_becomes_none():
    clean = validate_rule_fields({"title": "  Current employee  ", "rule_text": "  x  ",
                                  "example_sql": "   ", "scope": "always"})
    assert (clean["title"], clean["rule_text"], clean["example_sql"]) == ("Current employee", "x", None)
    assert clean["trigger_tables"] is None and clean["enabled"] is True and clean["priority"] == 100


@pytest.mark.parametrize("fields,fragment", [
    ({"title": "   ", "rule_text": "x"}, "Title must not be blank"),
    ({"title": "t", "rule_text": "  "}, "Rule text must not be blank"),
    ({"title": "t" * 121, "rule_text": "x"}, "limit is 120"),
    ({"title": "t", "rule_text": "x" * 2001}, "limit is 2000"),
    ({"title": "t", "rule_text": "x", "example_sql": "s" * 4001}, "limit is 4000"),
    ({"title": "t", "rule_text": "x", "scope": "sometimes"}, "Scope must be"),
    ({"title": "t", "rule_text": "x", "scope": "tables", "trigger_tables": []}, "at least one trigger"),
    ({"title": "t", "rule_text": "x", "scope": "tables", "trigger_tables": ["  "]}, "at least one trigger"),
    ({"title": "t", "rule_text": "x", "scope": "always", "trigger_tables": ["A"]}, "must not list trigger"),
])
def test_invalid_rules_are_rejected(fields, fragment):
    with pytest.raises(QueryRuleInvalid, match=fragment):
        validate_rule_fields(fields)


def test_limits_are_inclusive():
    clean = validate_rule_fields({"title": "t" * 120, "rule_text": "x" * 2000, "example_sql": "s" * 4000})
    assert len(clean["title"]) == 120


def test_triggers_dedupe_case_insensitively_keeping_first_spelling():
    clean = validate_rule_fields({"title": "t", "rule_text": "x", "scope": "tables",
                                  "trigger_tables": [" Emp ", "EMP", "dept", "emp"]})
    assert clean["trigger_tables"] == ["Emp", "dept"]


def test_trigger_resolution_returns_canonical_casing():
    assert resolve_trigger_tables(["emp", "Dept"], {"EMP", "DEPT", "OTHER"}) == ["EMP", "DEPT"]


def test_unknown_trigger_tables_are_listed():
    with pytest.raises(UnknownTriggerTables) as exc:
        resolve_trigger_tables(["EMP", "GHOST", "nope"], {"EMP"})
    assert exc.value.names == ["GHOST", "nope"]
    assert "GHOST" in str(exc.value) and "nope" in str(exc.value)
    assert isinstance(exc.value, QueryRuleInvalid)   # -> the router's 422 branch


def test_create_model_runs_the_shared_validator():
    with pytest.raises(ValidationError):
        QueryRuleCreate(title=" ", rule_text="x")
    with pytest.raises(ValidationError):
        QueryRuleCreate(title="t", rule_text="x", scope="tables")
    ok = QueryRuleCreate(title=" t ", rule_text=" x ", scope="tables", trigger_tables=["a", "A"])
    assert (ok.title, ok.trigger_tables) == ("t", ["a"])


# ── Selection ────────────────────────────────────────────────────────────────

def test_selection_always_plus_case_insensitive_trigger_intersection():
    rules = [
        _rule("1", "always rule"),
        _rule("2", "emp rule", scope="tables", triggers=["EMP"]),
        _rule("3", "dept rule", scope="tables", triggers=["DEPT"]),
        _rule("4", "disabled", enabled=False),
        _rule("5", "disabled tables", scope="tables", triggers=["EMP"], enabled=False),
    ]
    picked = select_applicable_rules(rules, ["emp", "PAYROLL"])
    assert [r["id"] for r in picked] == ["1", "2"]
    assert select_applicable_rules(rules, []) == [rules[0]]


def test_selection_orders_by_priority_then_title():
    rules = [_rule("a", "b-title", priority=50), _rule("b", "A-title", priority=50),
             _rule("c", "z", priority=10)]
    assert [r["id"] for r in select_applicable_rules(rules, [])] == ["c", "b", "a"]


# ── Rendering ────────────────────────────────────────────────────────────────

def test_render_heading_title_text_and_fenced_example():
    text, applied, dropped = render_query_rules(
        [_rule("1", "Current employee", text="Status = 'A'.", example="SELECT 1 FROM DUAL")], 8000)
    assert text.startswith(QUERY_RULES_HEADING + "\n")
    assert "-- [Current employee]\nStatus = 'A'.\n" + EXAMPLE_SQL_LABEL + "\n```sql\nSELECT 1 FROM DUAL\n```" in text
    assert applied == ["1"] and dropped == []
    assert "adapt, don't copy blindly" in EXAMPLE_SQL_LABEL


def test_render_without_example_has_no_fence():
    text, _, _ = render_query_rules([_rule("1", "t")], 8000)
    assert "```" not in text and EXAMPLE_SQL_LABEL not in text


def test_render_sorts_itself_by_priority():
    text, applied, _ = render_query_rules([_rule("late", "B", priority=200), _rule("early", "A", priority=1)], 8000)
    assert applied == ["early", "late"] and text.index("-- [A]") < text.index("-- [B]")


def test_budget_keeps_whole_rules_only_and_reports_dropped_ids():
    first = _rule("1", "first", priority=1, text="x" * 50)
    big = _rule("2", "big", priority=2, text="y" * 500)
    small = _rule("3", "small", priority=3, text="z" * 10)
    budget = rendering.rule_chars(first) + 2 + rendering.rule_chars(small)
    text, applied, dropped = render_query_rules([big, small, first], budget)
    assert applied == ["1", "3"] and dropped == ["2"]
    assert "y" * 10 not in text                 # nothing of the dropped rule leaks in
    assert "z" * 10 in text                     # a later, shorter rule still fits


def test_render_empty_is_the_empty_string():
    assert render_query_rules([], 8000) == ("", [], [])
    text, applied, dropped = render_query_rules([_rule("1", "t", text="x" * 100)], 10)
    assert (text, applied, dropped) == ("", [], ["1"])


def test_build_rules_block_is_select_then_render():
    rules = [_rule("1", "a"), _rule("2", "b", scope="tables", triggers=["EMP"])]
    out = qr_service.build_rules_block(rules, ["emp"], 8000)
    assert [r["title"] for r in out["applied"]] == ["a", "b"] and out["dropped"] == []
    assert out["block"].startswith(QUERY_RULES_HEADING)


# ── build_sql_prompt — placement and neutrality ─────────────────────────────

_MODELS = ["sqlcoder:7b", "codellama", "llama3.1:8b", "qwen2.5-coder", "z-ai/glm-5.3"]
_BLOCK = QUERY_RULES_HEADING + "\n-- [Current employee]\nUse status 'A'."


def _prompt(model, engine="oracle", **extra):
    return context_builder.build_sql_prompt(
        question="How many current employees?", schema_name="S",
        schema_context="CREATE TABLE S.EMP (\n    ID NUMBER\n);\n",
        join_paths=[{"from_table": "EMP", "from_column": "D", "to_table": "DEPT", "to_column": "D"}],
        sql_model=model, engine=engine, conversation_history="Earlier: a question", **extra)


@pytest.mark.parametrize("model", _MODELS)
@pytest.mark.parametrize("engine", ["oracle", "postgresql"])
def test_prompt_is_byte_identical_without_rules(model, engine):
    assert _prompt(model, engine) == _prompt(model, engine, query_rules_context="")
    assert _prompt(model, engine) == _prompt(model, engine, query_rules_context="   \n")


@pytest.mark.parametrize("model", _MODELS)
def test_rules_follow_schema_and_joins_and_precede_history_and_question(model):
    p = _prompt(model, query_rules_context=_BLOCK)
    assert p.count(QUERY_RULES_HEADING) == 1
    ddl, joins = p.index("CREATE TABLE S.EMP"), p.index("DEPT")
    rules, history = p.index(QUERY_RULES_HEADING), p.index("### Conversation So Far")
    assert ddl < joins < rules < history
    # Every template that restates the question at the end has the rules
    # before that restatement. (codellama states it only at the top, above
    # the schema — there the rules still sit after schema/joins, before history.)
    last_question = p.rindex("How many current employees?")
    if last_question > ddl:
        assert rules < last_question


@pytest.mark.parametrize("model", _MODELS)
def test_rules_are_not_in_the_dialect_rules_or_before_the_schema(model):
    p = _prompt(model, query_rules_context=_BLOCK)
    assert p.index(QUERY_RULES_HEADING) > p.index("RULES — follow these exactly")


# ── Generator: every prompt carries the block ───────────────────────────────

class _CompletionModel:
    temperature = 0

    def __init__(self, *, empty):
        self.empty = empty
        self.stream_prompts, self.retry_prompts = [], []

    async def astream(self, messages):
        self.stream_prompts.append(messages[-1].content)
        yield SimpleNamespace(content="" if self.empty else "SELECT ID FROM S.T")

    async def ainvoke(self, messages):
        self.retry_prompts.append(messages[-1].content)
        return SimpleNamespace(content="SELECT ID FROM S.T")


@pytest.mark.asyncio
@pytest.mark.parametrize("selective,empty,retry_state", [
    (False, False, {}),                                   # first attempt
    (False, False, {"retry_count": 1, "validation_error": "bad"}),       # syntax retry
    (False, False, {"execution_retry_count": 1, "execution_error": "x"}),  # execution retry
    (False, False, {"critic_retry_count": 1, "critic_feedback": "note"}),  # critic retry
    (False, True, {}),                                    # non-streamed recovery, prompt reused
    (True, True, {}),                                     # recovery that REBUILDS the prompt
])
async def test_generator_prompts_all_carry_the_rules_block(monkeypatch, selective, empty, retry_state):
    model = _CompletionModel(empty=empty)
    monkeypatch.setattr(gen_node, "get_chat", AsyncMock(return_value=model))
    monkeypatch.setattr(gen_node, "resolve_model_name", AsyncMock(return_value="z-ai/glm"))
    monkeypatch.setattr(gen_node, "fetch_few_shot_examples", AsyncMock(return_value=""))
    monkeypatch.setattr(gen_node, "fetch_known_mistakes", AsyncMock(return_value=""))
    monkeypatch.setattr(gen_node.code_grounding, "grounding_for_question", AsyncMock(return_value=""))

    async def render(**kwargs):
        return "CREATE TABLE S.T (\n    ID NUMBER\n);\n", []

    monkeypatch.setattr(gen_node.context_builder, "build_schema_context", render)
    state = {
        "datasource_id": "11111111-1111-1111-1111-111111111111",
        "schema_name": "S", "tenant_id": "t", "question": "Show employees",
        "selected_tables": ["T"], "db_config": {"engine": "oracle"},
        "retrieval_options": RetrievalOptions(selective_context=selective).state(),
        "column_evidence": {"columns": []}, "clearance": {},
        "query_rules_context": _BLOCK, **retry_state,
    }
    await gen_node.sql_generator_node(state, {"configurable": {"db": None}})
    prompts = model.stream_prompts + model.retry_prompts
    assert prompts and len(model.retry_prompts) == int(empty)
    for prompt in prompts:
        assert prompt.count('### Datasource Guidance') == 1
        assert QUERY_RULES_HEADING not in prompt
        assert _BLOCK.split('\n', 1)[1] in prompt


# ── Critic: own section, outside the cap, neutral without rules ─────────────

class _ReviewLLM:
    def __init__(self):
        self.prompt = ""

    async def ainvoke(self, messages):
        self.prompt = messages[-1].content
        return SimpleNamespace(content='{"verdict":"pass","issues":[]}')


def _critic_prompt(monkeypatch, **state_extra):
    llm = _ReviewLLM()

    async def fake_get_chat(**_kwargs):
        return llm

    monkeypatch.setattr(sc_mod, "get_chat", fake_get_chat)
    monkeypatch.setattr(settings, "semantic_critic_enabled", True)
    monkeypatch.setattr(settings, "critic_schema_context_chars", 60)   # a tiny cap
    ctx = '-- Table: S."A"\n-- Description: ' + "a" * 400 + '\nCREATE TABLE S."A" (\n    X NUMBER\n);\n'
    state = {"question": "late days per employee", "tenant_id": "t", "schema_context": ctx,
             "selected_tables": ["A"], "db_config": {"engine": "oracle"}, **state_extra}
    asyncio.run(sc_mod._review(state, None, 'SELECT a.X, COUNT(*) FROM S."A" a GROUP BY a.X'))
    return llm.prompt


def test_critic_receives_the_block_outside_its_schema_cap(monkeypatch):
    prompt = _critic_prompt(monkeypatch, query_rules_context=_BLOCK)
    assert QUERY_RULES_HEADING in prompt and "Use status 'A'." in prompt
    assert "DOCUMENTED RULES" in prompt and "ONLY by quoting the rule fragment" in prompt
    assert prompt.index(QUERY_RULES_HEADING) < prompt.index("WHAT COUNTS AS REQUESTED")


def test_critic_prompt_is_byte_identical_without_rules(monkeypatch):
    assert _critic_prompt(monkeypatch) == _critic_prompt(monkeypatch, query_rules_context="")
    assert sc_mod.critic_query_rules_section("") == ""


# ── State + table_selector hook ─────────────────────────────────────────────

def test_state_keys_are_declared():
    for key in ("query_rules_context", "query_rules_applied", "query_rules_dropped"):
        assert key in NLQueryState.__annotations__


def test_initial_state_seeds_the_keys_empty():
    from app.modules.nl_query.service import _initial_state
    state = _initial_state("11111111-1111-1111-1111-111111111111", "S", "q", "t", "u")
    assert (state["query_rules_context"], state["query_rules_applied"], state["query_rules_dropped"]) == ("", [], [])


class _FakeSession:
    def begin_nested(self):
        class _Ctx:
            async def __aenter__(self_inner):
                return None

            async def __aexit__(self_inner, *exc):
                return False
        return _Ctx()


def _hook(monkeypatch, rules=None, error=None, selected=("EMP",)):
    async def fake_load(*_a, **_k):
        if error:
            raise error
        return rules or []

    monkeypatch.setattr(qr_service, "load_enabled_rules", fake_load)
    state = {"datasource_id": "11111111-1111-1111-1111-111111111111", "tenant_id": "t", "schema_name": "S"}
    result = {"selected_tables": list(selected), "retrieval_trace": []}
    return asyncio.run(ts_mod._with_query_rules(state, _FakeSession(), result))


def test_hook_adds_text_only_never_tables(monkeypatch):
    out = _hook(monkeypatch, [_rule("1", "a"), _rule("2", "b", scope="tables", triggers=["emp"]),
                              _rule("3", "c", scope="tables", triggers=["DEPT"])])
    assert out["selected_tables"] == ["EMP"]
    assert [r["title"] for r in out["query_rules_applied"]] == ["a", "b"]
    assert out["query_rules_context"].startswith(QUERY_RULES_HEADING)


def test_hook_is_a_no_op_without_rules_and_fails_open(monkeypatch):
    assert _hook(monkeypatch, [])["query_rules_context"] == ""
    out = _hook(monkeypatch, error=RuntimeError("relation m3_query_rules does not exist"))
    assert (out["query_rules_context"], out["query_rules_applied"], out["selected_tables"]) == ("", [], ["EMP"])


def test_hook_records_dropped_rules(monkeypatch):
    monkeypatch.setattr(settings, "query_rules_max_chars", 40)
    out = _hook(monkeypatch, [_rule("1", "short", text="x"), _rule("2", "long", text="y" * 200)])
    assert [r["id"] for r in out["query_rules_dropped"]] == ["2"]


def test_question_triggers_do_not_expand_through_filler_or_rule_dependencies():
    rules = [_rule("a", "Scope"),
             {**_rule("b", "Calendar", scope="tables", triggers=["SCHEDULE"]), "required_tables": ["EMP"]},
             _rule("c", "Attendance", scope="tables", triggers=["PUNCH"]),
             _rule("d", "Employee population", scope="tables", triggers=["EMP"])]
    result = qr_service.compose_rules_for_selection(
        rules, ["SCHEDULE", "PUNCH"], None, 10000, 6, trigger_tables=["SCHEDULE"])
    assert [r["id"] for r in result["applied"]] == ["b", "a"]
    assert result["selected_tables"] == ["SCHEDULE", "PUNCH", "EMP"]
    assert result["added_in_second_pass"] == []


def test_hook_uses_model_choices_and_keeps_the_trigger_set_after_fill(monkeypatch):
    rules = [_rule("a", "Scope"), _rule("b", "Schedule", scope="tables", triggers=["SCHEDULE"]),
             _rule("c", "Attendance", scope="tables", triggers=["PUNCH"])]
    monkeypatch.setattr(qr_service, "load_enabled_rules", AsyncMock(return_value=rules))
    state = {"datasource_id": "11111111-1111-1111-1111-111111111111", "tenant_id": "t", "schema_name": "S"}
    initial = {"selected_tables": ["SCHEDULE", "PUNCH"],
               "reranker_diagnostics": {"used": True, "picked": ["SCHEDULE"], "selected_rule_ids": ["b"]}}
    out = asyncio.run(ts_mod._with_query_rules(state, _FakeSession(), initial))
    assert out["rule_trigger_tables"] == ["SCHEDULE"]
    out = asyncio.run(ts_mod._with_query_rules(state, _FakeSession(), out))
    assert {r["id"] for r in out["query_rules_applied"]} == {"a", "b"}


def test_semantically_selected_definition_can_restore_its_missed_source():
    rules = [{**_rule("late", "Late days", scope="tables", triggers=["PUNCH"]),
              "required_tables": ["EMP", "SCHEDULE"]},
             _rule("other", "Unrelated", scope="tables", triggers=["SUMMARY"])]
    out = qr_service.compose_rules_for_selection(
        rules, ["SUMMARY"], None, 10000, 6, trigger_tables=["SUMMARY"], selected_rule_ids=["late"])
    assert [r["id"] for r in out["applied"]] == ["late"]
    assert out["selected_tables"] == ["SUMMARY", "EMP", "SCHEDULE", "PUNCH"]
    denied = qr_service.compose_rules_for_selection(
        rules, ["SUMMARY"], set(), 10000, 6, trigger_tables=["SUMMARY"], selected_rule_ids=["late"])
    assert denied["selected_tables"] == ["SUMMARY"]


def test_older_model_output_keeps_conservative_rule_fallback(monkeypatch):
    monkeypatch.setattr(qr_service, "load_enabled_rules", AsyncMock(return_value=[
        _rule("late", "Late days", scope="tables", triggers=["PUNCH"])]))
    out = asyncio.run(ts_mod._with_query_rules(
        {"datasource_id": "11111111-1111-1111-1111-111111111111", "tenant_id": "t", "schema_name": "S"},
        _FakeSession(), {"selected_tables": ["SUMMARY", "PUNCH"],
                         "reranker_diagnostics": {"used": True, "picked": ["SUMMARY"]}}))
    assert [r["id"] for r in out["query_rules_applied"]] == ["late"]
    assert out["query_rules_omitted"] == []   # fallback ran: nothing suppressed


_STATE = {"datasource_id": "11111111-1111-1111-1111-111111111111", "tenant_id": "t", "schema_name": "S"}


def test_omitted_rules_report_question_evidence_but_never_filler(monkeypatch):
    # PUNCH is a model pick, CODES a grounded lookup, FILLER is RRF padding and
    # HOLIDAY is a rule-required append. Only the first two count as evidence.
    rules = [_rule("g", "General"),
             {**_rule("late", "Late days", scope="tables", triggers=["PUNCH"]), "required_tables": ["HOLIDAY"]},
             _rule("ot", "Overtime", scope="tables", triggers=["PUNCH"]),
             _rule("code", "Code meaning", scope="tables", triggers=["CODES"]),
             _rule("pad", "Filler rule", scope="tables", triggers=["FILLER"]),
             _rule("dep", "Holiday rule", scope="tables", triggers=["HOLIDAY"])]
    monkeypatch.setattr(qr_service, "load_enabled_rules", AsyncMock(return_value=rules))
    out = asyncio.run(ts_mod._with_query_rules(_STATE, _FakeSession(), {
        "selected_tables": ["PUNCH", "FILLER", "CODES"],
        "retrieval_trace": [{"table": "CODES", "reason": "code_row_append"}],
        "reranker_diagnostics": {"used": True, "picked": ["PUNCH"], "selected_rule_ids": ["late"],
                                 "offered_rule_ids": ["late", "ot", "pad"]}}))
    # Pure observability: the applied set is exactly what it was before.
    assert {r["id"] for r in out["query_rules_applied"]} == {"g", "late"}
    assert out["query_rules_omitted"] == [
        {"id": "ot", "title": "Overtime", "matched_tables": ["PUNCH"],
         "via": {"PUNCH": "model_pick"}, "offered": True},
        {"id": "code", "title": "Code meaning", "matched_tables": ["CODES"],
         "via": {"CODES": "lookup"}, "offered": False}]


def test_omitted_rules_follow_the_frozen_trigger_set_after_fill(monkeypatch):
    rules = [_rule("late", "Late days", scope="tables", triggers=["PUNCH"]),
             _rule("pad", "Filler rule", scope="tables", triggers=["FILLER"])]
    monkeypatch.setattr(qr_service, "load_enabled_rules", AsyncMock(return_value=rules))
    first = asyncio.run(ts_mod._with_query_rules(_STATE, _FakeSession(), {
        "selected_tables": ["PUNCH"],
        "reranker_diagnostics": {"used": True, "picked": ["PUNCH"], "selected_rule_ids": []}}))
    assert [r["id"] for r in first["query_rules_omitted"]] == ["late"]
    first["selected_tables"] = first["selected_tables"] + ["FILLER"]   # model-first RRF fill
    second = asyncio.run(ts_mod._with_query_rules(_STATE, _FakeSession(), first))
    assert [r["id"] for r in second["query_rules_omitted"]] == ["late"]
    assert second["query_rules_omitted"][0]["offered"] is None          # older trace: unknown


def test_default_budget_setting():
    """
    Raised 8000 -> 12000 on 2026-10-22, on request. Verified at the time that
    it binds: the ORBHRM rule set was dropping 2 whole rules at 8000 and drops
    0 at 12000. Whole rules only — the renderer never cuts one mid-text — so a
    budget change can only ever change HOW MANY rules reach the prompt.
    """
    from app.core.config import Settings
    assert Settings.model_fields["query_rules_max_chars"].default == 12000


# ── Export / import ──────────────────────────────────────────────────────────

def test_export_version_and_old_versions_still_import():
    assert ANNOTATION_EXPORT_VERSION == 7 and {1, 2, 3, 4, 5, 6, 7} <= SUPPORTED_IMPORT_VERSIONS
    old = AnnotationExport.model_validate({"format": ANNOTATION_EXPORT_FORMAT, "format_version": 3,
                                           "tables": [{"table_name": "t", "description": "d"}]})
    assert old.query_rules is None       # "says nothing about rules"


def test_export_envelope_round_trips_rules():
    row = SimpleNamespace(title="Current employee", rule_text="Status 'A'.", example_sql=None,
                          scope="tables", trigger_tables=["EMP"], enabled=False, priority=5)
    env = transfer_service.build_export_envelope(tables=[], columns=[], relationships=[],
                                                 datasource_name="X", engine="oracle", schema_name="S",
                                                 query_rules=[row])
    doc = AnnotationExport.model_validate(env)
    assert doc.counts.query_rules == 1 and doc.format_version == 7
    rule = doc.query_rules[0]
    assert (rule.title, rule.scope, rule.trigger_tables, rule.enabled, rule.priority) == \
        ("Current employee", "tables", ["EMP"], False, 5)


def test_export_without_readable_rules_says_nothing_about_them():
    env = transfer_service.build_export_envelope(tables=[], columns=[], relationships=[],
                                                 datasource_name="X", engine="oracle", schema_name="S")
    assert AnnotationExport.model_validate(env).query_rules is None


def test_plan_rule_import_drops_rules_with_unknown_triggers():
    rules = [ExportedQueryRule(title="ok", rule_text="x", scope="tables", trigger_tables=["emp"]),
             ExportedQueryRule(title="ghost", rule_text="x", scope="tables", trigger_tables=["GHOST"]),
             ExportedQueryRule(title="bad", rule_text=" ", scope="always"),
             ExportedQueryRule(title="ok", rule_text="dupe")]
    clean, skipped, _removed = transfer_service.plan_rule_import(rules, {"EMP"})
    assert [c["title"] for c in clean] == ["ok"] and clean[0]["trigger_tables"] == ["EMP"]
    assert any(s.startswith("ghost (trigger table") and "GHOST" in s for s in skipped)
    assert any(s.startswith("bad (invalid") for s in skipped)
    assert any("duplicate title" in s for s in skipped)


def test_plan_rule_import_respects_table_permissions():
    rules = [ExportedQueryRule(title="secret", rule_text="x", scope="tables", trigger_tables=["PAY"])]
    clean, skipped, _removed = transfer_service.plan_rule_import(rules, {"PAY"}, allowed_tables={"EMP"})
    assert clean == [] and "outside your table permissions" in skipped[0]


def test_merge_never_blanks_a_field():
    row = SimpleNamespace(rule_text="old", example_sql="SELECT 1", scope="always", trigger_tables=None,
                          enabled=True, priority=100)
    changed = transfer_service.merge_rule_into(row, {"rule_text": "new", "example_sql": None, "scope": "tables",
                                                     "trigger_tables": ["EMP"], "enabled": False, "priority": 7})
    assert changed and row.example_sql == "SELECT 1"            # blank in the file keeps the target's
    assert (row.rule_text, row.scope, row.trigger_tables, row.enabled, row.priority) == \
        ("new", "tables", ["EMP"], False, 7)
    assert not transfer_service.merge_rule_into(row, {"rule_text": "new", "example_sql": None, "scope": "tables",
                                                      "trigger_tables": ["EMP"], "enabled": False, "priority": 7})


class _ImportSession:
    """Just enough AsyncSession for _import_query_rules."""

    def __init__(self, existing):
        self.existing = list(existing)
        self.added, self.deleted = [], []

    async def execute(self, _stmt):
        rows = self.existing
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))

    def add(self, row):
        self.added.append(row)

    async def delete(self, row):
        self.deleted.append(row)

    async def flush(self):
        return None


def _import(monkeypatch, existing, rules, replace):
    async def fake_current_tables(*_a, **_k):
        return {"EMP"}

    import app.modules.nl_query.hierarchical_retrieval as hr
    monkeypatch.setattr(hr, "current_tables", fake_current_tables)
    db = _ImportSession(existing)
    counts, skipped, _removed = asyncio.run(transfer_service._import_query_rules(
        ds_uuid="u", datasource_id="11111111-1111-1111-1111-111111111111", schema_name="S",
        tenant_id="t", rules=rules, replace=replace, allowed_tables=None, db=db))
    return db, counts, skipped


def _row(title, **kw):
    base = dict(title=title, rule_text="old", example_sql=None, scope="always", trigger_tables=None,
                enabled=True, priority=100, updated_by=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_import_merge_upserts_by_title(monkeypatch):
    existing = [_row("Keep"), _row("Update")]
    rules = [ExportedQueryRule(title="Update", rule_text="new text"),
             ExportedQueryRule(title="Create", rule_text="x", scope="tables", trigger_tables=["emp"])]
    db, counts, skipped = _import(monkeypatch, existing, rules, replace=False)
    assert counts == {"query_rules_created": 1, "query_rules_updated": 1, "query_rules_deleted": 0}
    assert existing[1].rule_text == "new text" and existing[0].rule_text == "old" and db.deleted == []
    assert db.added[0].trigger_tables == ["EMP"] and skipped == []


def test_import_replace_replaces_the_schema_rules(monkeypatch):
    existing = [_row("Gone"), _row("Also gone")]
    db, counts, _ = _import(monkeypatch, existing, [ExportedQueryRule(title="New", rule_text="x")], replace=True)
    assert counts["query_rules_deleted"] == 2 and counts["query_rules_created"] == 1
    assert len(db.deleted) == 2


def test_import_of_a_file_without_rules_touches_nothing_even_in_replace(monkeypatch):
    db, counts, skipped = _import(monkeypatch, [_row("Keep")], None, replace=True)
    assert counts == {"query_rules_created": 0, "query_rules_updated": 0, "query_rules_deleted": 0}
    assert db.deleted == [] and db.added == [] and skipped == []


# ── Router auth ──────────────────────────────────────────────────────────────

def _client(monkeypatch, user, ds_name="HR"):
    from app.core.security import get_current_user
    from app.db.session import get_db

    class _DB:
        async def commit(self):
            return None

    app = FastAPI()
    app.include_router(qr_router.router, prefix="/api/v1/query-rules")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: _DB()
    monkeypatch.setattr(qr_router, "_datasource_name", AsyncMock(return_value=ds_name))
    monkeypatch.setattr(qr_service, "list_rules", AsyncMock(return_value={
        "rules": [], "budget_chars": 8000, "always_chars": 0, "trigger_table_options": []}))
    monkeypatch.setattr(qr_service, "invalidate_rules_cache", AsyncMock())
    monkeypatch.setattr(qr_service, "delete_rule", AsyncMock())
    return TestClient(app)


_DS = "11111111-1111-1111-1111-111111111111"


def _user(*client_roles):
    return {"id": "u", "tenant_id": "t", "roles": [], "client_roles": list(client_roles)}


def test_read_needs_the_read_role_and_datasource_scope(monkeypatch):
    c = _client(monkeypatch, _user("api:datasource:read", "feat:HR:read"))
    assert c.get(f"/api/v1/query-rules/{_DS}?schema_name=S").status_code == 200
    c = _client(monkeypatch, _user("feat:HR:read"))
    assert c.get(f"/api/v1/query-rules/{_DS}?schema_name=S").status_code == 403      # no read role
    c = _client(monkeypatch, _user("api:datasource:read", "feat:OTHER:read"))
    assert c.get(f"/api/v1/query-rules/{_DS}?schema_name=S").status_code == 403      # wrong datasource


def test_writes_need_the_annotation_edit_role(monkeypatch):
    c = _client(monkeypatch, _user("api:datasource:read", "feat:HR:read"))
    assert c.delete(f"/api/v1/query-rules/{_DS}/r1?schema_name=S").status_code == 403
    c = _client(monkeypatch, _user("api:datasource:read", "feat:HR:read", "feat:annotation:edit"))
    assert c.delete(f"/api/v1/query-rules/{_DS}/r1?schema_name=S").status_code == 204
    qr_service.invalidate_rules_cache.assert_awaited()      # a write invalidates cached results


def test_admin_bypasses_roles(monkeypatch):
    admin = {"id": "a", "tenant_id": "t", "roles": ["insightx-admin"], "client_roles": []}
    c = _client(monkeypatch, admin)
    assert c.get(f"/api/v1/query-rules/{_DS}?schema_name=S").status_code == 200


def test_service_errors_map_to_http_codes():
    assert qr_router._http_error(UnknownTriggerTables(["X"])).status_code == 422
    assert qr_router._http_error(QueryRuleInvalid("bad")).status_code == 422
    assert qr_router._http_error(qr_service.DuplicateRuleTitle("dup")).status_code == 409
    assert qr_router._http_error(LookupError("missing")).status_code == 404
    assert qr_router._http_error(ValueError("Invalid id")).status_code == 400


# ── Generic by construction ──────────────────────────────────────────────────

def test_rendering_names_no_schema_objects():
    import inspect
    src = inspect.getsource(rendering).upper() + inspect.getsource(qr_service).upper()
    for name in ("PYACSLOG", "PYEMPMAS", "PYHOLTAB", "PYWKNMAS", "ORBHRM"):
        assert name not in src
