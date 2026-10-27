"""
tests/test_datasource_dialect.py
─────────────────────────────────
Contract tests for the per-datasource SQL dialect (Alembic 0025).

These are pure unit tests: no database, no LLM. They cover the two properties
that make this feature safe to deploy and that nothing else checks —

  1. ZERO EFFECT when no dialect exists. A datasource with no curated row must
     produce the byte-identical prompt it produced before 0025. This is the
     promise the migration makes, and it is the one a future refactor is most
     likely to break silently (an unconditional heading, a stray newline).

  2. THE TWO FIELDS LAND IN DIFFERENT PLACES. `syntax_notes` appends to the
     engine block; `business_rules` gets its own section. Merging them would
     file business vocabulary under a heading that says "SQL Dialect Notes",
     where neither a reader nor the model looks for the definition of
     "approved".

Plus the loader's fail-open behaviour, because a metadata read must never be
able to cost a user their answer.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query import context_builder
from app.modules.nl_query.dialect import EMPTY, DialectNotes

_COMMON = dict(
    question="How many employees are there?",
    schema_name="ORBHRM",
    schema_context='CREATE TABLE ORBHRM."PYEMPMAS" ( "PYEMPCDE" VARCHAR2(6) );\n',
    join_paths=[],
    sql_model="qwen3-coder:30b",
)

# The model-specific branches in build_sql_prompt are genuinely different
# templates, and a render slot added to one is easy to forget in the others —
# which is exactly how a dialect could be live for Oracle and silently absent
# for a tenant whose model happens to be sqlcoder.
_MODELS = ["qwen3-coder:30b", "sqlcoder:15b", "codellama:13b", "llama3.1:8b",
           "openai/gpt-oss-120b"]


def _prompt(model: str, **kw) -> str:
    return context_builder.build_sql_prompt(**{**_COMMON, "sql_model": model}, **kw)


# ─────────────────────────────────────────────────────────────────────────────
# 1. Zero effect without a dialect
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("model", _MODELS)
@pytest.mark.parametrize("engine", ["oracle", "postgresql", "mssql"])
def test_absent_dialect_changes_nothing(model, engine):
    """No dialect must be byte-identical to not passing the arguments at all."""
    without = _prompt(model, engine=engine)
    explicit_empty = _prompt(model, engine=engine, dialect_syntax="", dialect_rules="")
    assert without == explicit_empty


@pytest.mark.parametrize("model", _MODELS)
def test_absent_dialect_emits_no_heading(model):
    """An empty dialect must not leave an orphan section header behind."""
    assert "Datasource Rules" not in _prompt(model, engine="oracle")


# ─────────────────────────────────────────────────────────────────────────────
# 2. The two fields land in different places — on every model branch
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("model", _MODELS)
def test_business_rules_reach_every_model_branch(model):
    rendered = _prompt(model, engine="oracle",
                       dialect_rules="HEADCOUNT\nFilter PYSTATUS = 'ST001'.")
    assert "Datasource Rules" in rendered, f"missing on {model}"
    assert "PYSTATUS = 'ST001'" in rendered, f"missing on {model}"


@pytest.mark.parametrize("model", _MODELS)
def test_syntax_notes_reach_every_model_branch(model):
    rendered = _prompt(model, engine="oracle",
                       dialect_syntax="  - ORBHRM identifiers are UPPERCASE.")
    assert "ORBHRM identifiers are UPPERCASE" in rendered, f"missing on {model}"


def test_syntax_appends_to_the_engine_block_rather_than_replacing_it():
    """
    A datasource must not be able to lose the engine's own rules by supplying
    its own. The engine block is the floor; the dialect adds to it.
    """
    engine_only = _prompt("qwen3-coder:30b", engine="oracle")
    assert "FETCH FIRST" in engine_only           # guard: the fixture is meaningful

    with_syntax = _prompt("qwen3-coder:30b", engine="oracle",
                          dialect_syntax="  - ORBHRM identifiers are UPPERCASE.")
    assert "FETCH FIRST" in with_syntax
    assert "ORBHRM identifiers are UPPERCASE" in with_syntax


def test_syntax_and_rules_are_not_merged_into_one_section():
    """
    Business vocabulary must not be filed under the syntax heading. Asserted by
    position: the rules section has to start AFTER the syntax heading's own
    content, not inside it.
    """
    rendered = _prompt("qwen3-coder:30b", engine="oracle",
                       dialect_syntax="  - SYNTAX MARKER",
                       dialect_rules="RULES MARKER")
    assert rendered.index("SYNTAX MARKER") < rendered.index("Datasource Rules")
    assert rendered.index("Datasource Rules") < rendered.index("RULES MARKER")


def test_rules_section_names_the_schema():
    """The heading must say WHICH database these facts belong to — the whole
    point of the feature is that they are not universal."""
    rendered = _prompt("qwen3-coder:30b", engine="oracle", dialect_rules="X")
    assert "Datasource Rules — ORBHRM" in rendered


# ─────────────────────────────────────────────────────────────────────────────
# 3. The loader's fail-open contract
# ─────────────────────────────────────────────────────────────────────────────
def test_empty_dialect_is_falsy():
    assert not EMPTY
    assert not DialectNotes("", "")
    assert DialectNotes("syntax", "")
    assert DialectNotes("", "rules")


@pytest.mark.parametrize("bad_id", ["", None, "not-a-uuid", "12345"])
def test_loader_rejects_a_non_uuid_without_raising(bad_id):
    """
    A malformed datasource id must return EMPTY, never propagate. The loader
    runs on the critical path of every question; raising here would turn a
    metadata problem into a failed answer.
    """
    import asyncio
    from app.modules.nl_query.dialect import load_dialect

    async def go():
        # db is never touched: the guards short-circuit before any query, which
        # is itself the assertion — passing None would raise if they did not.
        return await load_dialect(datasource_id=bad_id, schema_name="ORBHRM",
                                  tenant_id="InsightX", db=None)

    assert asyncio.run(go()) is EMPTY


def test_loader_returns_empty_for_a_missing_schema_name():
    import asyncio
    from app.modules.nl_query.dialect import load_dialect

    async def go():
        return await load_dialect(datasource_id="4a969ece-60be-44fd-a011-3d388d3dabc5",
                                  schema_name="", tenant_id="InsightX", db=None)

    assert asyncio.run(go()) is EMPTY
