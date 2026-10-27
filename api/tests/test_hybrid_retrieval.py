"""
tests/test_hybrid_retrieval.py
───────────────────────────────
Table selection scored ONE vector per table document — identity, description
and every column's prose averaged together. Document length then decided the
ranking: 427 chars (PYADDMAS) versus 17,514 (PYCODMAS).

Measured on ORBHRM, asking "How many employees are there in the employee
master?" — a question naming the table, whose document opens "DESCRIPTION: The
Employee Master table: one row per employee":

    whole-document vector   PYEMPMAS rank 24 of 29   (never selected)
    title+description       PYEMPMAS rank  1
    lexical overlap         PYEMPMAS rank  6

and for "late arrivals by division name", where the match is in column detail:

    whole-document vector   PYCODMAS rank  5
    title+description       PYCODMAS rank  9

Neither channel wins everywhere, so they are fused by reciprocal rank.
Benchmarked over 12 questions with Oracle-verified required tables:
recall@12 83.3% -> 100%, mean rank 6.2 -> 3.4.
"""
from __future__ import annotations

import inspect

import pytest

from app.core.config import settings
from app.modules.nl_query import context_builder as cb


# ── Fusion ───────────────────────────────────────────────────────────────────
def test_a_table_strong_in_two_channels_beats_one_strong_in_one():
    """The core property: agreement across channels outweighs a single first place."""
    order = cb.rank_fusion(
        {"document": ["A", "B", "C"], "heading": ["C", "A"], "lexical": ["C"]}, top_k=3)
    assert order[0] == "C"        # 2nd, 1st, 1st
    assert order == ["C", "A", "B"]


def test_the_measured_case():
    """PYEMPMAS: document 24th, heading 1st, lexical 6th — it must surface."""
    document = [f"T{i}" for i in range(1, 30)]
    document[23] = "PYEMPMAS"
    heading = ["PYEMPMAS"] + [f"T{i}" for i in range(1, 29)]
    lexical = [f"T{i}" for i in range(1, 6)] + ["PYEMPMAS"]
    fused = cb.rank_fusion({"document": document, "heading": heading, "lexical": lexical}, top_k=12)
    assert "PYEMPMAS" in fused


def test_one_channel_alone_still_works():
    """Pre-migration rows have no heading vector; the lexical channel can be empty."""
    assert cb.rank_fusion({"document": ["A", "B"], "heading": [], "lexical": []}, top_k=5) == ["A", "B"]


def test_every_channel_empty_is_empty():
    assert cb.rank_fusion({"document": [], "heading": [], "lexical": []}, top_k=5) == []


def test_top_k_is_respected():
    assert len(cb.rank_fusion({"document": [f"T{i}" for i in range(50)]}, top_k=12)) == 12


def test_ties_break_on_the_document_channel_so_results_are_deterministic():
    """Two tables with identical fused scores must not depend on dict ordering."""
    channels = {"document": ["A", "B"], "heading": ["B", "A"], "lexical": []}
    first = cb.rank_fusion(channels, top_k=2)
    assert first == cb.rank_fusion(channels, top_k=2)
    assert set(first) == {"A", "B"}


def test_the_rrf_constant_is_the_published_default():
    assert cb._RRF_K == 60
    # Channels look deeper than the final cut, or a table ranked 20th in one
    # channel and 1st in another could never be rescued.
    assert cb._CHANNEL_DEPTH > cb.MAX_TABLES_IN_CONTEXT


# ── What gets embedded ───────────────────────────────────────────────────────
def test_the_heading_is_identity_plus_description_only():
    heading = cb.table_heading("ORBHRM", "PYEMPMAS",
                               "The Employee Master table: one row per employee.")
    assert heading == ("TABLE: PYEMPMAS\nSCHEMA: ORBHRM\n"
                       "DESCRIPTION: The Employee Master table: one row per employee.")


def test_a_table_with_no_description_still_has_a_heading():
    assert cb.table_heading("S", "T", "") == "TABLE: T\nSCHEMA: S"


@pytest.mark.parametrize("annotation, expected", [
    # The flag ends at a real sentence boundary — not at the dot inside "8.6%".
    ("SPARSELY POPULATED: only 8.6% of rows have a value — do not filter or group by it. "
     "Joining date.", "Joining date."),
    # ...nor at the dots inside a quoted, schema-qualified column name.
    ('SPARSELY POPULATED: only 8.6% of rows have a value — use ORBHRM."PYEMPMAS"."PYJOINDT" '
     "instead, joined on PYEMPCDE. Employee date of joining.", "Employee date of joining."),
    ("SPARSELY POPULATED: only 0.0% of rows have a value — do not filter or group by it.", ""),
    ("Attendance date. The calendar day this row represents.",
     "Attendance date. The calendar day this row represents."),
    ("", ""),
])
def test_runtime_instructions_are_stripped_before_embedding(annotation, expected):
    assert cb.strip_runtime_instructions(annotation) == expected


def test_the_document_excludes_runtime_instructions():
    """They are for the SQL model reading the DDL; in a vector they are noise —
    identical across tables, pulling every vector toward one centroid."""
    # The column text is built by column_document_text (2026-10-27: legacy
    # annotation, else the structured business description), which strips the
    # markers from both sources.
    assert "column_document_text(col" in inspect.getsource(cb._build_table_document)
    helper = inspect.getsource(cb.column_document_text)
    assert helper.count("strip_runtime_instructions(") >= 2


def test_the_ddl_still_shows_them():
    """The flag must keep reaching the SQL model — only the EMBEDDING drops it."""
    src = inspect.getsource(cb.build_schema_context)
    assert "strip_runtime_instructions" not in src


# ── Wiring ───────────────────────────────────────────────────────────────────
def test_all_three_channels_are_queried():
    src = inspect.getsource(cb.select_relevant_tables)
    assert 'heading_embedding <=> CAST(:q_vec AS vector)' in src
    assert "ts_rank_cd" in src
    assert "rank_fusion(" in src


def test_the_lexical_channel_cannot_be_injected():
    """
    The question is raw user text and must never be parsed as tsquery syntax.

    Asserted against the two query CONSTANTS, not against the function's source
    text. The earlier version searched select_relevant_tables() for the literal
    "plainto_tsquery" — which, once the SQL moved behind a named constant, was
    satisfied by a COMMENT mentioning it rather than by any code. A test that a
    comment can satisfy is not a test.
    """
    import re
    for expr in (cb._TSQUERY_AND, cb._TSQUERY_OR):
        # A BARE to_tsquery would parse the user's words as query operators.
        assert re.search(r"(?<!plain)to_tsquery\(", expr) is None
    # Both forms derive their lexemes from a parser, never from the raw string.
    assert "plainto_tsquery(" in cb._TSQUERY_AND
    assert "to_tsvector(" in cb._TSQUERY_OR
    # And the channel uses one of exactly those two, chosen by the flag.
    src = inspect.getsource(cb.select_relevant_tables)
    assert "_TSQUERY_OR if settings.retrieval_lexical_or_enabled else _TSQUERY_AND" in src


def test_the_lexical_terms_are_ored_not_anded():
    """
    plainto_tsquery ANDs every term, so a table document had to contain ALL of
    them; measured, that returned nothing for 11 of the 20 ORBHRM golden
    questions. The OR form combines the same lexemes with '|'.
    """
    assert "' | '" in cb._TSQUERY_OR
    assert "string_agg" in cb._TSQUERY_OR


def test_every_lexeme_is_quoted_so_a_colon_is_not_read_as_a_weight_label():
    """
    to_tsvector legitimately emits url/email tokens containing ':'. Unquoted,
    tsquery reads that as a weight label: 'http://evil.com/a:b' was measured
    becoming "'/a':B" — no exception, just a different query. quote_literal per
    lexeme is what prevents it, so the naive array_to_string form must not come
    back.
    """
    assert "quote_literal(" in cb._TSQUERY_OR
    assert "array_to_string(" not in cb._TSQUERY_OR


def test_the_lexical_depth_is_smaller_than_the_channel_depth():
    """
    A channel that returns nearly every table conveys no ordering information:
    every table earns a vote and RRF's corroboration signal flattens. Measured
    on a 5..30 sweep, depth 30 (>= the 29 indexed tables) gave 33/34 while
    8/10/12 gave 34/34. This inequality is the property, not the exact number.
    """
    assert cb._LEXICAL_DEPTH < cb._CHANNEL_DEPTH


def test_the_and_form_stays_reachable_so_the_change_can_be_reverted():
    assert settings.retrieval_lexical_or_enabled is True
    src = inspect.getsource(cb.select_relevant_tables)
    assert "settings.retrieval_lexical_or_enabled" in src
    assert ":lex_k" in src and "_LEXICAL_DEPTH" in src


def test_rows_without_a_heading_vector_are_excluded_not_sorted_last():
    src = inspect.getsource(cb.select_relevant_tables)
    assert "heading_embedding IS NOT NULL" in src


def test_a_failing_channel_does_not_fail_the_turn():
    src = inspect.getsource(cb.select_relevant_tables)
    assert "Retrieval channel %s unavailable" in src


def test_hybrid_can_be_switched_off():
    assert settings.retrieval_hybrid_enabled is True
    src = inspect.getsource(cb.select_relevant_tables)
    assert "settings.retrieval_hybrid_enabled" in src


def test_the_heading_vector_is_written_at_index_time():
    src = inspect.getsource(cb.index_schema)
    assert "heading_embedding" in src and "table_heading(" in src
    # One batch call, documents then headings — not a second round trip.
    assert '"document"' in src and '"identity"' in src and "aembed_documents" in src


def test_the_single_table_path_writes_the_heading_too():
    """
    The bug this file's sibling test could not catch.

    index_single_table is the path fired by EVERY annotation save (the
    BackgroundTask in annotations/router.py). It wrote embedded_text/embedding
    and nothing else, so a table first indexed that way carried a NULL
    heading_embedding permanently — and the heading channel EXCLUDES NULL rows
    rather than ranking them last, so the table silently competed on fewer
    channels than its neighbours until somebody ran a full index_schema.

    Measured before the fix: ORBHRM 29/29 heading vectors (full reindex),
    EKYC 0/39 and public 0/25 (never had one).

    The test above asserted the property on index_schema only, which was never
    the broken path. Asserting it on BOTH is the actual invariant.
    """
    src = inspect.getsource(cb.index_single_table)
    assert "table_heading(" in src, "heading text is never built"
    assert "heading_embedding" in src, "heading vector never reaches the INSERT"
    # ON CONFLICT must refresh it too, or a re-save leaves a stale heading.
    assert src.count("heading_embedding") >= 2, "heading not in the DO UPDATE SET"
    # Both vectors in ONE embedder call, as index_schema does.
    assert "doc_dirty" in src and "head_dirty" in src and "aembed_documents(texts)" in src


# ── needs_reembed() must compare the MODEL, not just the document ────────────
#
# Its docstring used to justify document-only comparison as authoritative
# "because the vector is a pure function of the document". A vector is a pure
# function of (document, MODEL). M9 lets an admin change the embed model from
# the Settings modal; that changes no document, so every table reads as
# unchanged and every stored vector survives — one index holding vectors from
# two models whose cosine distances are not comparable. Silent: no error, no
# log, just worse retrieval. See migration 027.

def test_an_unchanged_document_under_the_same_model_is_not_reembedded():
    assert cb.needs_reembed("doc", "doc", "ollama:m", "ollama:m") is False


def test_a_changed_document_is_reembedded():
    assert cb.needs_reembed("new", "old", "ollama:m", "ollama:m") is True


def test_a_changed_model_is_reembedded_even_though_the_document_is_identical():
    assert cb.needs_reembed("doc", "doc", "ollama:bge-large",
                            "ollama:snowflake-arctic-embed2") is True


def test_the_provider_is_part_of_the_fingerprint():
    """The same model name served by two providers is not guaranteed to
    produce identical vectors, so provider changes must re-embed."""
    assert cb.needs_reembed("doc", "doc", "openrouter:bge-large",
                            "ollama:bge-large") is True


def test_an_unknown_stored_model_is_treated_as_stale():
    """NULL embed_model = a row written before migration 027, so its
    provenance is unknown. Deliberately not backfilled with the CURRENT model,
    which would assert something unverifiable about old rows."""
    assert cb.needs_reembed("doc", "doc", "ollama:m", None) is True


def test_omitting_the_model_preserves_the_old_document_only_behaviour():
    """Callers that genuinely cannot know the model must not be forced to
    re-embed on every run."""
    assert cb.needs_reembed("doc", "doc") is False
    assert cb.needs_reembed("new", "old") is True


def test_both_index_paths_record_the_model_they_used():
    for fn in (cb.index_schema, cb.index_single_table):
        src = inspect.getsource(fn)
        assert "embed_model" in src, f"{fn.__name__} does not write embed_model"
        assert "get_embed_fingerprint" in src, f"{fn.__name__} invents its own name"


# ── ORA-00937: an ORDER BY on a one-row aggregate ────────────────────────────
#
# qwen3-coder:30b appends ORDER BY to bare aggregates. TEN of the ten Oracle
# errors in a benchmark run were this, each burning the retry budget and
# ending as "I wasn't able to get a working query" — for SQL whose WHERE
# clause was entirely correct.
from app.modules.nl_query.sql_validator import validate_sql


def _validated(sql):
    return validate_sql(sql, engine="oracle").sql or ""


def test_the_measured_break_is_repaired():
    sql = ('SELECT COUNT(*) AS "present_days" FROM ORBHRM."PYATNYER" '
           'WHERE "PYEMPCDE" = \'000323\' AND "PYPRESEN" = 1 ORDER BY "PYATNDTE"')
    out = _validated(sql)
    assert "ORDER BY" not in out.upper()
    assert "COUNT(*)" in out.upper() and "PYPRESEN" in out      # nothing else lost


@pytest.mark.parametrize("sql", [
    # A GROUP BY means many rows — the ordering is meaningful.
    'SELECT x, COUNT(*) FROM t GROUP BY x ORDER BY x',
    'SELECT x, COUNT(*) FROM t GROUP BY x ORDER BY COUNT(*) DESC',
    # No aggregate at all.
    'SELECT name FROM emp ORDER BY name',
    # Ordering by the aggregate itself is legal.
    'SELECT COUNT(*) FROM t ORDER BY COUNT(*)',
])
def test_a_legitimate_order_by_is_never_removed(sql):
    assert "ORDER BY" in _validated(sql).upper()


def test_a_mixed_projection_is_left_alone():
    """One bare column among the aggregates means it is not a single-row query
    (it would be a different error), so this is not ours to repair."""
    out = _validated('SELECT x, COUNT(*) FROM t ORDER BY x')
    assert "ORDER BY" in out.upper()


# ── R3 — a dependent turn must retrieve against its TOPIC ────────────────────
#
# table_selector_node embedded state["question"] alone: the current message,
# no history, despite the classifier having already labelled `relation`. On a
# refinement like "and in April?" the retrieval text IS that fragment, so the
# topic's table can fall out of the top-12. Measured on ORBHRM: recall@12 was
# 7/11 for follow-ups as typed vs 11/11 with the topic question prepended
# (PYHOLTAB rank 22 -> 2, PYATNYER 26 -> 2).
#
# It hid because the turn usually still ANSWERS: the previous turn's SQL is in
# the generation prompt and the model copies the table name. It is then writing
# SQL against a table with no DDL in context, and find_hallucinated_columns()
# skips tables it has no columns for — so column validation is off for exactly
# that table.
from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402

from app.modules.nl_query.agent.nodes.table_selector import (  # noqa: E402
    _topic_aware_question,
)

_TOPIC = "How many holidays were there in March 2023?"
_FOLLOWUP = "and in April?"


def _conversation():
    """A topic opened by _TOPIC, answered, then followed up."""
    return [
        HumanMessage(content=_TOPIC),
        AIMessage(content="3 holidays.", additional_kwargs={"relation": "new_topic"}),
        HumanMessage(content=_FOLLOWUP),
    ]


@pytest.mark.parametrize("relation", ["continuation", "refinement", "correction"])
def test_a_dependent_turn_is_prefixed_with_the_topic_question(relation):
    out = _topic_aware_question(
        {"question": _FOLLOWUP, "relation": relation, "messages": _conversation()}
    )
    assert out.startswith(_TOPIC), "the topic question must lead the retrieval text"
    assert out.endswith(_FOLLOWUP), "the actual question must survive"


@pytest.mark.parametrize("relation", ["new_topic", "topic_switch"])
def test_an_independent_turn_is_left_alone(relation):
    """A new topic must not drag the previous one's tables into retrieval."""
    out = _topic_aware_question(
        {"question": _FOLLOWUP, "relation": relation, "messages": _conversation()}
    )
    assert out == _FOLLOWUP


def test_shadow_mode_is_unaffected():
    """INTENT_CLASSIFIER_MODE=shadow leaves `relation` empty; behaviour must be
    byte-identical to before this change, not a guess."""
    assert _topic_aware_question(
        {"question": _FOLLOWUP, "relation": "", "messages": _conversation()}
    ) == _FOLLOWUP
    assert _topic_aware_question({"question": _FOLLOWUP}) == _FOLLOWUP


def test_a_historyless_caller_is_unaffected():
    """REST /{ds}/query and the external API carry no conversation."""
    assert _topic_aware_question(
        {"question": _FOLLOWUP, "relation": "refinement", "messages": []}
    ) == _FOLLOWUP


def test_the_turn_that_opened_the_topic_is_not_duplicated():
    assert _topic_aware_question(
        {"question": _TOPIC, "relation": "refinement", "messages": _conversation()}
    ) == _TOPIC


def test_the_topic_boundary_is_not_redefined_here():
    """segment_current_topic() owns that rule; a second copy would drift from
    it exactly as the two table-selection implementations did."""
    src = inspect.getsource(_topic_aware_question)
    assert "segment_current_topic" in src
    assert "INDEPENDENT_RELATIONS" not in src, "boundary logic re-implemented"
