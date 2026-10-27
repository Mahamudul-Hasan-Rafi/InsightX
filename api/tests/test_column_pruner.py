"""
tests/test_column_pruner.py
────────────────────────────
Phase 3's safety properties. The retrieval benefit is measured live
(eval/phase3_shadow.py); these are the invariants that hold with no database.

The asymmetry that shapes all of it: a missing TABLE errors or returns an
obviously empty result, while a missing COLUMN makes the model substitute a
different column that IS present and return a confident wrong number, with
nothing raising.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest

from app.core.config import Settings, settings
from app.modules.nl_query import column_pruner as cp
from app.modules.nl_query import context_builder as cb


def test_it_is_on_by_default():
    """
    Turned ON 2026-10-23. The earlier "off" default was correct for its
    evidence: shadow mode could show pruning was SAFE but not that it HELPED.

    What changed is the measurement. The DDL was quantified at 69% of the
    generation prompt with only 2.3% of shown columns used by the reference,
    and the selector gained a rule-named-column floor that took needed-column
    recall to parity with the full DDL at 60% fewer tokens.

    This asserts the shipped default only. It is not an accuracy claim; see the
    dev comparison for that.
    """
    assert Settings.model_fields["ddl_column_pruning_enabled"].default is True


def _select(**kw):
    base = dict(datasource_id="d", schema_name="s", tenant_id="t",
                table_names=["T"], question="q", db=None)
    base.update(kw)
    return asyncio.run(cp.select_ddl_columns(**base))


def test_disabled_shows_everything():
    assert _select() is None


def test_no_question_shows_everything():
    """A retry passes question=None, so the full DDL comes back and a pruned
    column cannot cause the same failure twice."""
    settings.ddl_column_pruning_enabled = True
    try:
        assert _select(question=None) is None
    finally:
        settings.ddl_column_pruning_enabled = False


def test_a_metadata_failure_shows_everything():
    """db=None makes the metadata query raise. Failing open costs nothing;
    failing closed would silently narrow what the model can see."""
    settings.ddl_column_pruning_enabled = True
    try:
        assert _select() is None
    finally:
        settings.ddl_column_pruning_enabled = False


def test_no_tables_shows_everything():
    settings.ddl_column_pruning_enabled = True
    try:
        assert _select(table_names=[]) is None
    finally:
        settings.ddl_column_pruning_enabled = False


# ── the parity invariant ─────────────────────────────────────────────────────

def test_both_sides_call_the_same_selector():
    """
    build_schema_context decides what the model is SHOWN; get_known_columns
    decides what find_hallucinated_columns accepts as legitimate. If pruning
    applied to one and not the other, a valid column reference would be
    reported as a hallucination. One function called twice is the only version
    of this that cannot rot.
    """
    for fn in (cb.build_schema_context, cb.get_known_columns):
        src = inspect.getsource(fn)
        assert "column_pruner.select_ddl_columns" in src, f"{fn.__name__} bypasses the selector"
        assert "question=question" in src, f"{fn.__name__} does not pass the question through"


def test_both_sides_accept_a_question():
    for fn in (cb.build_schema_context, cb.get_known_columns):
        assert "question" in inspect.signature(fn).parameters


def test_the_two_callers_make_the_same_retry_decision():
    """sql_generator and syntax_validator must prune on the same attempts, or
    the two sets diverge exactly when a retry is in flight."""
    from app.modules.nl_query.agent.nodes import sql_generator, syntax_validator
    import ast
    # Both callers share the broader retry policy, including execution/critic
    # recovery. Checking the call avoids depending on whitespace or a local
    # retry_count expression that no longer covers every regeneration path.
    for module in (sql_generator, syntax_validator):
        calls = [node for node in ast.walk(ast.parse(inspect.getsource(module)))
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)]
        assert any(call.func.id == "any_generation_retry" for call in calls)


# ── the matcher ──────────────────────────────────────────────────────────────

def test_a_five_char_prefix_reaches_an_abbreviation():
    """"absences" must reach PYABSENT; the column names here are 8-character
    abbreviations, so exact substring matching alone is not enough."""
    assert cp._matches("absences", "pyabsent employee absence flag")


def test_matching_cannot_reach_pyempnam_and_that_is_the_point():
    """
    THE reason migration 028 exists, pinned as a test.

    "employees"[:5] is "emplo", which does not occur in "pyempnam" — so no
    amount of lexical matching reaches the employee-name column from a question
    saying "which employees". 3- and 4-character prefixes were measured too and
    recovered nothing while admitting more noise into a fixed budget.

    The column survives pruning only because table_annotations
    .display_label_column DECLARES it. If someone later "simplifies" that away,
    this test says why it was there.
    """
    assert not cp._matches("employees", "pyempnam")
    assert not cp._matches("employee", "pyempnam")
    # and a term that genuinely does occur still matches
    assert cp._matches("division", "pydivcde division code")


def test_question_terms_drop_stopwords():
    t = cp._terms("How many employees are there in the employee master?")
    assert "employees" in t and "master" in t
    assert not {"how", "many", "are", "there", "the", "in"} & t


def test_the_budget_bounds_the_matched_set_only():
    """An earlier version computed room = CAP - len(must_keeps), which starved
    matching whenever the must-keeps already filled the cap — PYEMPMAS has 116
    columns with many keys and dates — and made shadow mode report 7/19 unsafe.
    That was a defect in the selector, not evidence about pruning."""
    src = inspect.getsource(cp.select_ddl_columns)
    # The budget slices the SCORED list (matched candidates) and nothing else.
    # The constant moved to settings.ddl_column_match_budget when the budget
    # became configurable; the invariant under test is unchanged.
    assert "scored[:budget]" in src
    assert "budget - len" not in src and "_MATCH_BUDGET - len" not in src


def test_narrow_tables_are_left_alone():
    """
    Pruning relieves attention pressure; a very narrow table contributes none,
    so it is exempt. The threshold moved 20 -> 8 on 2026-10-23: at 20 most of
    this schema was exempt and the lever barely applied.
    """
    assert Settings().ddl_column_min_table_columns >= 8


def test_the_generator_actually_calls_build_schema_context_correctly():
    """
    REGRESSION. The first wiring of this passed `question` to
    Clearance.from_state() instead of build_schema_context():

        clearance=Clearance.from_state(state,
        question=_prune_question,
        ),

    That is valid Python, so ast.parse was happy and the source-text tests
    above — which only check that the right names APPEAR — passed too. The
    gate caught it: 18 of 20 cases returned FAIL_NO_SQL and accuracy was 0.0%.

    Binding the call signature is what those tests were missing: a name being
    present in a file says nothing about which function receives it.
    """
    import inspect
    from app.modules.nl_query.agent.nodes import sql_generator

    import ast
    src = ast.parse(inspect.getsource(sql_generator))
    call = next(node for node in ast.walk(src) if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute) and node.func.attr == "build_schema_context")
    keywords = {keyword.arg: keyword.value for keyword in call.keywords}
    assert isinstance(keywords["question"], ast.Name) and keywords["question"].id == "_prune_question"
    clearance_call = keywords["clearance"]
    assert isinstance(clearance_call, ast.Call) and clearance_call.func.attr == "from_state"
    assert not clearance_call.keywords and len(clearance_call.args) == 1
    # And prove it against the real signature rather than the text.
    from app.modules.nl_query.context_builder import build_schema_context
    from app.core.clearance import Clearance
    assert "question" in inspect.signature(build_schema_context).parameters
    assert "question" not in inspect.signature(Clearance.from_state).parameters
