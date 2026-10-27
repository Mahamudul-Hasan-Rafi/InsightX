"""
tests/test_knowledge_block_hygiene.py
──────────────────────────────────────
Contract tests for the two retrieval blocks that sit closest to the question
in the SQL prompt: few-shot examples and known mistakes.

Both were found, in captured production traces, to be injecting content that
actively worked against the rest of the prompt:

  * a worked example repeated VERBATIM twice in one six-example block;
  * examples naming tables the SAME prompt had just told the model not to use;
  * a "known mistake" whose recorded error was the pipeline's own user-facing
    apology ("I wasn't able to build a valid query... Try rephrasing");
  * three mistakes about employees, names and statuses shown under a header
    promising mistakes "on a SIMILAR question", for a question about HOLIDAYS.

These are pure unit tests — no database, no model. They pin the filters, not
the retrieval SQL around them.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.knowledge_base.few_shot import _tables_in
from app.modules.nl_query.knowledge_base.known_mistakes import (
    _NON_DIAGNOSTIC,
    _topic_terms,
)


# ── few_shot._tables_in — drives the manifest filter ─────────────────────────
@pytest.mark.parametrize("sql,expected", [
    ("SELECT 1 FROM PYLEVDTL", {"PYLEVDTL"}),
    ("SELECT * FROM ORBHRM.PYEMPMAS e", {"PYEMPMAS"}),
    ('SELECT * FROM "ORBHRM"."PYCODMAS" c', {"PYCODMAS"}),
    ("SELECT * FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS c ON 1=1",
     {"PYEMPMAS", "PYCODMAS"}),
    # Nested sources must be seen too, or an example could smuggle an
    # out-of-manifest table inside a subquery.
    ("SELECT 1 FROM (SELECT 1 FROM PYATNYER) x JOIN PYEMPMAS y ON 1=1",
     {"PYEMPMAS", "PYATNYER"}),
    ("", set()),
])
def test_table_extraction(sql, expected):
    assert _tables_in(sql) == expected


def test_extraction_is_case_insensitive_and_normalises_upward():
    """Oracle folds unquoted identifiers upward, so the manifest comparison
    must too — otherwise a lower-case example is wrongly judged out-of-scope."""
    assert _tables_in("select * from orbhrm.pyempmas") == {"PYEMPMAS"}


def test_manifest_subset_logic_is_what_the_filter_relies_on():
    """The filter keeps an example only when its tables are a SUBSET of the
    manifest. Pinned here because the comparison direction is easy to invert
    and inverting it would keep exactly the wrong examples."""
    manifest = {"PYEMPMAS", "PYCODMAS", "PYLEVDTL"}
    inside = _tables_in("SELECT 1 FROM PYEMPMAS JOIN PYCODMAS ON 1=1")
    outside = _tables_in("SELECT 1 FROM PYEMPMAS JOIN PYGRWHDR ON 1=1")
    assert inside <= manifest
    assert not (outside <= manifest)


# ── known_mistakes._NON_DIAGNOSTIC — drops the pipeline's own apologies ──────
@pytest.mark.parametrize("text", [
    "I wasn't able to build a valid query for that. Try rephrasing your question.",
    "I was unable to generate SQL for this request",
    "Could not build a query",
    "No SQL was generated.",
    "I'm sorry, please rephrase",
])
def test_user_facing_apologies_are_rejected(text):
    assert _NON_DIAGNOSTIC.search(text)


@pytest.mark.parametrize("text", [
    "ORA-00904: \"PYDESCDE\": invalid identifier",
    "ORA-00942: table or view does not exist",
    "ORA-01791: not a SELECTed expression",
    "division by zero",
])
def test_real_database_errors_are_kept(text):
    """These are the whole point of the block — a mistake with a diagnosis."""
    assert not _NON_DIAGNOSTIC.search(text)


# ── known_mistakes._topic_terms — drives the relevance filter ────────────────
def test_topic_terms_drop_question_scaffolding():
    """"How many ... are there" carries no topic. Without stripping it, every
    counting question overlaps every other counting question and the relevance
    filter admits everything — which is the behaviour it exists to replace."""
    terms = _topic_terms("How many holidays were there in March 2023?")
    assert terms == {"holiday", "march"}
    assert "many" not in terms and "there" not in terms


def test_the_observed_mismatch_is_now_rejected():
    """The captured trace: a HOLIDAYS question was shown three mistakes about
    employees, names and statuses, under a header claiming similarity."""
    question = _topic_terms("How many holidays were there in March 2023?")
    unrelated = _topic_terms("Which employee had the most approved leave applications in 2022?")
    assert not (question & unrelated)


def test_a_genuinely_similar_mistake_still_matches():
    """The filter must not be so strict that it empties the block."""
    question = _topic_terms("How many holidays were there in April 2023?")
    related = _topic_terms("How many holidays were there in March 2023?")
    assert question & related == {"holiday"}


def test_short_tokens_are_ignored():
    """Two-character fragments overlap by accident across unrelated text."""
    assert _topic_terms("in an of") == set()
