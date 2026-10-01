"""
tests/test_composite_join_paths.py
───────────────────────────────────
ORBHRM's lookup table stores a code WITHOUT its type prefix ('310') while the
fact tables store it WITH one ('DV0310'), and the same table serves divisions
('DV'), designations ('DG') and grades ('GR'). The real join is therefore

    PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = PYATNYER.PYDIVCDE
    AND PYCODMAS.PYHDRCDE = 'DV'

A relationship row can only say "A.col = B.col", which for this pair renders a
join that matches NOTHING — worse than no hint. Migration 025 adds an optional
verbatim join_condition, and it must WIN over the column pair.
"""
from __future__ import annotations

import asyncio

import pytest

from app.modules.nl_query import context_builder as cb

COMPOSITE = ('ORBHRM."PYCODMAS"."PYHDRCDE" || ORBHRM."PYCODMAS"."PYSOFCDE" '
             '= ORBHRM."PYATNYER"."PYDIVCDE" AND ORBHRM."PYCODMAS"."PYHDRCDE" = \'DV\'')

PAIR = {"from_table": "PYATNYER", "from_column": "PYEMPCDE",
        "to_table": "PYEMPMAS", "to_column": "PYEMPCDE"}
DERIVED = {"from_table": "PYATNYER", "from_column": "PYDIVCDE",
           "to_table": "PYCODMAS", "to_column": "PYSOFCDE", "join_condition": COMPOSITE}


def _join_block(paths, engine="oracle"):
    """The whole prompt: the join section's header varies by prompt template,
    and the assertions below are about what does and does not appear in it."""
    return cb.build_sql_prompt(
        question="late arrivals by division name", schema_name="ORBHRM",
        schema_context='CREATE TABLE ORBHRM."PYATNYER" ("PYDIVCDE" VARCHAR2);',
        join_paths=paths, sql_model="m", engine=engine,
    )


def test_a_composite_join_is_rendered_verbatim():
    block = _join_block([DERIVED])
    assert COMPOSITE in block


def test_the_misleading_column_equality_is_not_rendered():
    """Rendering the pair as well would hand the model a join matching nothing."""
    block = _join_block([DERIVED])
    assert 'ORBHRM."PYATNYER"."PYDIVCDE" = ORBHRM."PYCODMAS"."PYSOFCDE"' not in block


def test_an_ordinary_foreign_key_still_renders_as_an_equality():
    block = _join_block([PAIR])
    assert 'ORBHRM."PYATNYER"."PYEMPCDE" = ORBHRM."PYEMPMAS"."PYEMPCDE"' in block


def test_both_kinds_coexist():
    block = _join_block([PAIR, DERIVED])
    assert COMPOSITE in block
    assert 'ORBHRM."PYATNYER"."PYEMPCDE" = ORBHRM."PYEMPMAS"."PYEMPCDE"' in block


def test_postgres_pairs_are_unquoted():
    block = _join_block([{**PAIR, "from_table": "orders", "from_column": "cust_id",
                          "to_table": "customers", "to_column": "id"}], engine="postgresql")
    assert "ORBHRM.orders.cust_id = ORBHRM.customers.id" in block


# ── The AGE overlay ──────────────────────────────────────────────────────────
def _paths_with_age(monkeypatch, age_edges, fallback):
    monkeypatch.setattr(cb, "find_join_paths_sync", lambda *_a, **_k: age_edges)
    return asyncio.run(cb._get_join_paths(
        ["PYATNYER", "PYCODMAS"], "11111111-1111-1111-1111-111111111111", fallback))


def test_an_age_edge_inherits_the_condition_it_cannot_know(monkeypatch):
    """
    The graph stores only (table, column) pairs, so a composite join arriving
    from AGE would otherwise render as the equality it explicitly is not.
    """
    age_edge = {k: v for k, v in DERIVED.items() if k != "join_condition"}
    paths = _paths_with_age(monkeypatch, [age_edge], [DERIVED])
    assert paths, "the edge should survive"
    assert all(p.get("join_condition") == COMPOSITE for p in paths)


def test_a_plain_edge_gains_nothing(monkeypatch):
    paths = _paths_with_age(monkeypatch, [PAIR], [PAIR])
    assert [p.get("join_condition") for p in paths] == [None] or \
           all(not p.get("join_condition") for p in paths)


def test_the_relationship_query_selects_the_condition():
    import inspect
    src = inspect.getsource(cb.build_schema_context)
    assert "join_condition" in src


def test_the_prompt_demands_names_when_names_are_asked_for():
    """Measured: "by division NAME" grouped by the raw code and answered "DV0310"."""
    prompt = _join_block([DERIVED])
    assert "NAMES, NOT CODES" in prompt
    assert "never return the code alone when a name was asked for" in prompt
