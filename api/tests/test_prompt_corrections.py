"""
tests/test_prompt_corrections.py
────────────────────────────────
Parts 0 and 4 (2026-10-18): generator prompt corrections and prompt
composition logging. Pure — no database, no LLM.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.nodes import sql_generator as gen_node
from app.modules.nl_query.hierarchical_retrieval import RetrievalOptions, configuration_fingerprint

_MODELS = ["sqlcoder:7b", "codellama", "llama3.1:8b", "qwen2.5-coder", "z-ai/glm-5.3"]


def _prompt(model="z-ai/glm", engine="oracle"):
    return context_builder.build_sql_prompt(
        question="q", schema_name="S", schema_context="CREATE TABLE S.T (\n    ID NUMBER\n);\n",
        join_paths=[], sql_model=model, engine=engine, conversation_history="")


# ── 4a — UPPER() for free text only; codes compared exactly ──────────────────

@pytest.mark.parametrize("engine", ["oracle", "postgresql", "mssql", "mysql"])
def test_upper_is_scoped_to_free_text_and_codes_are_exact(engine):
    p = " ".join(_prompt(engine=engine).split())
    assert "for FREE TEXT and LABELS" in p
    assert "CODES, STATUSES, FLAGS and IDENTIFIERS" in p and "compared EXACTLY, without UPPER" in p
    # The contradiction is gone: nothing tells the model to UPPER every comparison.
    assert "for ALL string comparisons" not in p
    assert "Apply this to ALL string equality/inequality checks" not in p


def test_person_name_like_exception_is_unchanged():
    p = _prompt()
    assert ("EXCEPTION — searching by a PERSON'S or ENTITY'S NAME, or any other free text the user "
            "typed") in p
    assert "WHERE UPPER(name_col) LIKE '%KARIM%' AND UPPER(name_col) LIKE '%HOSSAIN%'" in p


# ── 4b — Oracle-only conditional patterns ────────────────────────────────────

@pytest.mark.parametrize("model", _MODELS)
def test_oracle_pattern_block_is_present_for_oracle_only(model):
    oracle = _prompt(model, "oracle")
    assert "Oracle patterns (use only when equivalent):" in oracle
    assert "CONNECT BY LEVEL <= n" in oracle and "Never remove a condition to make a query faster." in oracle
    for engine in ("postgresql", "mssql", "mysql"):
        assert "Oracle patterns" not in _prompt(model, engine)


def test_oracle_pattern_block_is_short_and_names_no_schema_objects():
    p = _prompt()
    block = p[p.index("Oracle patterns"):].split("\n")
    lines = [line for line in block[:8] if line.strip().startswith(("Oracle patterns", "- "))]
    assert 1 < len(lines) <= 6
    for name in ("PYACSLOG", "PYEMPMAS", "PYHOLTAB", "ORBHRM"):
        assert name not in "\n".join(lines)


# ── Part 0 — prompt composition ──────────────────────────────────────────────

class _Completion:
    temperature = 0

    async def astream(self, messages):
        yield SimpleNamespace(content="SELECT ID FROM S.T")

    async def ainvoke(self, messages):
        return SimpleNamespace(content="SELECT ID FROM S.T")


def _generate(monkeypatch, **state_extra):
    monkeypatch.setattr(gen_node, "get_chat", AsyncMock(return_value=_Completion()))
    monkeypatch.setattr(gen_node, "resolve_model_name", AsyncMock(return_value="z-ai/glm"))
    few = AsyncMock(return_value="FEW SHOT BLOCK")
    mistakes = AsyncMock(return_value="KNOWN MISTAKES BLOCK")
    monkeypatch.setattr(gen_node, "fetch_few_shot_examples", few)
    monkeypatch.setattr(gen_node, "fetch_known_mistakes", mistakes)
    monkeypatch.setattr(gen_node.code_grounding, "grounding_for_question", AsyncMock(return_value="GROUND"))

    async def render(**_kwargs):
        return "CREATE TABLE S.T (\n    ID NUMBER\n);\n", [
            {"from_table": "T", "from_column": "ID", "to_table": "U", "to_column": "ID"}]

    monkeypatch.setattr(gen_node.context_builder, "build_schema_context", render)
    state = {"datasource_id": "11111111-1111-1111-1111-111111111111", "schema_name": "S",
             "tenant_id": "t", "question": "q", "selected_tables": ["T", "U"],
             "db_config": {"engine": "oracle"}, "clearance": {}, "column_evidence": {"columns": []},
             "retrieval_options": RetrievalOptions().state(), "glossary_context": "GLOSSARY",
             "query_rules_context": "### DATA SOURCE RULES\n-- [r]\nx", **state_extra}
    out = asyncio.run(gen_node.sql_generator_node(state, {"configurable": {"db": None}}))
    return out, few, mistakes


def test_composition_records_every_block(monkeypatch):
    out, _f, _m = _generate(monkeypatch, retry_count=1, syntax_error="bad",
                            critic_feedback="-- REVIEWER NOTES\n")
    comp = out["prompt_composition"]
    assert set(comp) == {"schema", "joins", "rules", "grounding", "few_shot", "known_mistakes",
                         "glossary", "history", "retry", "critic", "total", "context_mode",
                         "selected_tables", "system", "base", "dialect"}
    assert comp["few_shot"] == len("FEW SHOT BLOCK") and comp["glossary"] == len("GLOSSARY")
    assert comp["rules"] > 0 and comp["joins"] > 0 and comp["retry"] > 0 and comp["critic"] > 0
    assert comp["selected_tables"] == 2 and comp["context_mode"] == "full"
    assert comp["total"] == out["prompt_chars"]


def test_joins_figure_matches_the_rendered_block():
    paths = [{"from_table": "T", "from_column": "ID", "to_table": "U", "to_column": "ID"}]
    block = context_builder.render_join_block(paths, "S", "oracle")
    assert block in context_builder.build_sql_prompt(
        question="q", schema_name="S", schema_context="x", join_paths=paths,
        sql_model="z", engine="oracle")


# ── Part 6 — A/B switches ────────────────────────────────────────────────────

def test_switches_skip_the_blocks_entirely(monkeypatch):
    monkeypatch.setattr(settings, "few_shot_enabled", False)
    monkeypatch.setattr(settings, "known_mistakes_enabled", False)
    out, few, mistakes = _generate(monkeypatch)
    few.assert_not_awaited()
    mistakes.assert_not_awaited()
    assert out["prompt_composition"]["few_shot"] == 0 and out["prompt_composition"]["known_mistakes"] == 0


def test_switch_defaults_and_fingerprint(monkeypatch):
    from app.core.config import Settings
    for name in ("few_shot_enabled", "known_mistakes_enabled"):
        assert Settings.model_fields[name].default is True
    assert Settings.model_fields["query_rules_max_required_tables"].default == 8
    base = configuration_fingerprint()
    for name, value in (("few_shot_enabled", False), ("known_mistakes_enabled", False),
                        ("query_rules_max_required_tables", 0)):
        monkeypatch.setattr(settings, name, value)
        assert configuration_fingerprint() != base
        base = configuration_fingerprint()
