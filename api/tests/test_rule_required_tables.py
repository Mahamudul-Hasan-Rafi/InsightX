"""
tests/test_rule_required_tables.py
──────────────────────────────────
Part 1 (2026-10-18): a query rule can declare the tables its conditions need.

Measured: when a rule's table was listed in the prompt the model applied the
rule's clause every time; when it was not, in 1 of 15 cases. Pure — database
seams stubbed, no LLM.
"""
from __future__ import annotations

import asyncio

import pytest

from app.core.config import settings
from app.modules.annotations import transfer_service
from app.modules.annotations.schemas import AnnotationExport, ExportedQueryRule, ANNOTATION_EXPORT_FORMAT
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.nodes import table_selector as ts_mod
from app.modules.nl_query.agent.state import NLQueryState
from app.modules.query_rules import service as qr_service
from app.modules.query_rules.rendering import (
    QUERY_RULES_HEADING,
    QueryRuleInvalid,
    UnknownTriggerTables,
    plan_required_tables,
    resolve_required_tables,
    validate_rule_fields,
)


def _rule(id_, title, *, scope="always", triggers=None, required=None, priority=100, text="Do it."):
    return {"id": id_, "title": title, "rule_text": text, "example_sql": None, "scope": scope,
            "trigger_tables": triggers, "required_tables": required, "enabled": True,
            "priority": priority}


# ── Validation ───────────────────────────────────────────────────────────────

def test_required_tables_allowed_for_both_scopes_and_none_when_empty():
    assert validate_rule_fields({"title": "t", "rule_text": "x", "required_tables": ["H", "h"]})[
        "required_tables"] == ["H"]
    assert validate_rule_fields({"title": "t", "rule_text": "x", "required_tables": []})[
        "required_tables"] is None
    clean = validate_rule_fields({"title": "t", "rule_text": "x", "scope": "tables",
                                  "trigger_tables": ["A"], "required_tables": ["A", "B"]})
    assert clean["required_tables"] == ["A", "B"]          # overlap with triggers is harmless


def test_at_most_eight_required_tables():
    with pytest.raises(QueryRuleInvalid, match="at most 8"):
        validate_rule_fields({"title": "t", "rule_text": "x",
                              "required_tables": [f"T{i}" for i in range(9)]})


def test_required_tables_resolve_to_canonical_casing_and_list_unknowns():
    assert resolve_required_tables(["hol", "Mov"], {"HOL", "MOV"}) == ["HOL", "MOV"]
    assert resolve_required_tables([], {"HOL"}) is None
    with pytest.raises(UnknownTriggerTables) as exc:
        resolve_required_tables(["HOL", "GHOST"], {"HOL"})
    assert exc.value.names == ["GHOST"] and "Unknown required table" in str(exc.value)


# ── Planning: order, cap, permissions ────────────────────────────────────────

def test_plan_walks_applied_rules_in_order_and_skips_selected():
    applied = [{"title": "A", "required_tables": ["HOL", "EMP"]},
               {"title": "B", "required_tables": ["MOV", "HOL"]}]
    plan = plan_required_tables(applied, ["emp"], None, 8)
    assert plan["appended"] == ["HOL", "MOV"]
    assert plan["by_rule"] == {"A": ["HOL"], "B": ["MOV"]}


def test_plan_cap_and_zero_disables():
    applied = [{"title": "A", "required_tables": ["T1", "T2", "T3"]}]
    plan = plan_required_tables(applied, [], None, 2)
    assert plan["appended"] == ["T1", "T2"] and plan["skipped_cap"] == ["T3"]
    assert plan_required_tables(applied, [], None, 0)["appended"] == []


def test_plan_filters_unreadable_tables_case_insensitively():
    applied = [{"title": "A", "required_tables": ["HOL", "SECRET"]}]
    plan = plan_required_tables(applied, [], {"hol"}, 8)
    assert plan["appended"] == ["HOL"] and plan["skipped_permission"] == ["SECRET"]


# ── Composition: second pass, dropped rules ──────────────────────────────────

def test_second_pass_applies_a_rule_triggered_by_an_added_table():
    rules = [_rule("1", "working day", required=["HOL"]),
             _rule("2", "holiday detail", scope="tables", triggers=["HOL"], required=["MOV"])]
    out = qr_service.compose_rules_for_selection(rules, ["PUNCH"], None, 8000, 8)
    assert out["selected_tables"] == ["PUNCH", "HOL"]
    assert out["rule_required_tables"] == ["HOL"]            # ONE pass: MOV is not added
    assert [r["title"] for r in out["applied"]] == ["holiday detail", "working day"]
    assert out["added_in_second_pass"] == ["holiday detail"]


def test_rule_dropped_over_budget_contributes_no_tables():
    rules = [_rule("1", "short", priority=1, text="x"),
             _rule("2", "long", priority=2, text="y" * 500, required=["HOL"])]
    out = qr_service.compose_rules_for_selection(rules, ["PUNCH"], None, 60, 8)
    assert [r["title"] for r in out["dropped"]] == ["long"]
    assert out["rule_required_tables"] == [] and out["selected_tables"] == ["PUNCH"]


def test_applied_entries_carry_required_tables():
    out = qr_service.build_rules_block([_rule("1", "a", required=["HOL"])], [], 8000)
    assert out["applied"] == [{"id": "1", "title": "a", "required_tables": ["HOL"]}]


# ── table_selector hook ──────────────────────────────────────────────────────

class _FakeSession:
    def begin_nested(self):
        class _Ctx:
            async def __aenter__(self_inner):
                return None

            async def __aexit__(self_inner, *exc):
                return False
        return _Ctx()


def _hook(monkeypatch, rules, allowed=None, cap=8):
    async def fake_load(*_a, **_k):
        return rules

    monkeypatch.setattr(qr_service, "load_enabled_rules", fake_load)
    monkeypatch.setattr(settings, "query_rules_max_required_tables", cap)
    state = {"datasource_id": "11111111-1111-1111-1111-111111111111", "tenant_id": "t",
             "schema_name": "S", "allowed_tables": allowed}
    result = {"selected_tables": ["PUNCH"], "retrieval_trace": []}
    return asyncio.run(ts_mod._with_query_rules(state, _FakeSession(), result))


def test_hook_appends_required_tables_with_a_trace(monkeypatch):
    out = _hook(monkeypatch, [_rule("1", "working day", required=["HOL", "MOV"])])
    assert out["selected_tables"] == ["PUNCH", "HOL", "MOV"]
    assert out["rule_required_tables"] == ["HOL", "MOV"]
    assert [(t["table"], t["reason"], t["final_rank"]) for t in out["retrieval_trace"]] == [
        ("HOL", "rule_required_append", 2), ("MOV", "rule_required_append", 3)]
    assert out["query_rules_applied"][0]["required_tables"] == ["HOL", "MOV"]


def test_hook_respects_permissions_and_the_off_switch(monkeypatch):
    out = _hook(monkeypatch, [_rule("1", "w", required=["HOL", "SECRET"])], allowed={"PUNCH", "HOL"})
    assert out["selected_tables"] == ["PUNCH", "HOL"]
    out = _hook(monkeypatch, [_rule("1", "w", required=["HOL"])], cap=0)
    assert out["selected_tables"] == ["PUNCH"] and out["rule_required_tables"] == []


def test_hook_without_rules_leaves_selection_alone(monkeypatch):
    out = _hook(monkeypatch, [])
    assert out["selected_tables"] == ["PUNCH"] and out["rule_required_tables"] == []


def test_state_keys_are_declared_and_seeded():
    from app.modules.nl_query.service import _initial_state
    for key in ("rule_required_tables", "prompt_composition"):
        assert key in NLQueryState.__annotations__
    state = _initial_state("11111111-1111-1111-1111-111111111111", "S", "q", "t", "u")
    assert state["rule_required_tables"] == [] and state["prompt_composition"] == {}


# ── Prompt wording (1d) ──────────────────────────────────────────────────────

_MODELS = ["sqlcoder:7b", "codellama", "llama3.1:8b", "qwen2.5-coder", "z-ai/glm-5.3"]
_BLOCK = QUERY_RULES_HEADING + "\n-- [Working day]\nExclude holidays."
_OLD_RULE3 = "3. Join tables ONLY using the relationships under 'Join Relationships'.\n"


def _prompt(model, engine="oracle", rules=""):
    return context_builder.build_sql_prompt(
        question="late days?", schema_name="S", schema_context="CREATE TABLE S.T (\n    ID NUMBER\n);\n",
        join_paths=[], sql_model=model, engine=engine, conversation_history="",
        query_rules_context=rules)


@pytest.mark.parametrize("model", _MODELS)
def test_rule3_and_requirement_sentence_only_with_rules(model):
    plain = _prompt(model)
    assert "or an explicit JOIN PATTERN documented on a schema column." in plain
    assert _OLD_RULE3 not in plain
    assert "DATA SOURCE RULE below" not in plain and "all of its conditions are required" not in plain
    ruled = _prompt(model, rules=_BLOCK)
    assert "or with a condition an applicable datasource query rule gives (for example EXISTS / NOT EXISTS" in ruled
    assert ruled.index(QUERY_RULES_HEADING) < ruled.index(
        "Every table a rule needs is listed in the schema above. When a rule bears on the "
        "question, all of its conditions are required, not optional.")


@pytest.mark.parametrize("model", _MODELS)
@pytest.mark.parametrize("engine", ["oracle", "postgresql"])
def test_no_rules_is_byte_identical(model, engine):
    assert _prompt(model, engine) == _prompt(model, engine, rules="   ")


# ── Export / import (1f) ─────────────────────────────────────────────────────

def test_export_round_trips_required_tables():
    from types import SimpleNamespace
    row = SimpleNamespace(title="w", rule_text="x", example_sql=None, scope="always",
                          trigger_tables=None, required_tables=["HOL"], enabled=True, priority=1)
    env = transfer_service.build_export_envelope(tables=[], columns=[], relationships=[],
                                                 datasource_name="X", engine="oracle", schema_name="S",
                                                 query_rules=[row])
    doc = AnnotationExport.model_validate(env)
    assert doc.format_version == 7 and doc.query_rules[0].required_tables == ["HOL"]


def test_import_removes_unknown_required_tables_but_keeps_the_rule():
    rules = [ExportedQueryRule(title="w", rule_text="x", required_tables=["hol", "GHOST"])]
    clean, skipped, removed = transfer_service.plan_rule_import(rules, {"HOL"})
    assert [c["title"] for c in clean] == ["w"] and clean[0]["required_tables"] == ["HOL"]
    assert skipped == [] and removed == ["w: GHOST"]


def test_unknown_trigger_still_drops_the_rule():
    rules = [ExportedQueryRule(title="w", rule_text="x", scope="tables", trigger_tables=["GHOST"],
                               required_tables=["HOL"])]
    clean, skipped, _removed = transfer_service.plan_rule_import(rules, {"HOL"})
    assert clean == [] and skipped[0].startswith("w (trigger table")


def test_old_file_without_the_key_keeps_the_stored_list_on_merge():
    from types import SimpleNamespace
    old = AnnotationExport.model_validate({"format": ANNOTATION_EXPORT_FORMAT, "format_version": 5,
                                           "query_rules": [{"title": "w", "rule_text": "x"}]})
    clean, _s, _r = transfer_service.plan_rule_import(old.query_rules, {"HOL"})
    assert clean[0]["_required_present"] is False
    row = SimpleNamespace(rule_text="x", example_sql=None, scope="always", trigger_tables=None,
                          enabled=True, priority=100, required_tables=["HOL"])
    transfer_service.merge_rule_into(row, clean[0])
    assert row.required_tables == ["HOL"]


def test_file_with_the_key_replaces_the_stored_list_on_merge():
    from types import SimpleNamespace
    rules = [ExportedQueryRule(title="w", rule_text="x", required_tables=[])]
    clean, _s, _r = transfer_service.plan_rule_import(rules, {"HOL"})
    row = SimpleNamespace(rule_text="x", example_sql=None, scope="always", trigger_tables=None,
                          enabled=True, priority=100, required_tables=["HOL"])
    assert transfer_service.merge_rule_into(row, clean[0]) is True
    assert row.required_tables is None
