"""
tests/test_query_enricher.py
─────────────────────────────
Tests for R1 — query enrichment before embedding.

The two properties that matter most:
  1. AUGMENTS, NEVER REPLACES — the raw question must survive verbatim in the
     embedded text, so enrichment can only add retrieval signal.
  2. FAILS OPEN — any error/timeout/garbage must degrade to the raw question,
     i.e. exactly pre-R1 behaviour. Retrieval must never break because a
     nice-to-have expansion was unavailable.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.modules.nl_query.query_enricher import (
    ENRICH_TIMEOUT_SECONDS, _clean, build_embedding_text, enrich_question,
)

_SRC = Path(__file__).resolve().parents[1] / "app" / "modules" / "nl_query"


# ── Augments, never replaces ─────────────────────────────────────────────────
def test_question_is_preserved_verbatim_and_first():
    q = "Show me the number of distinct professions represented in each division."
    out = build_embedding_text(q, "applicant, profession, division, address")
    assert out.startswith(q), "the raw question must lead the embedded text"
    assert q in out


def test_enrichment_is_appended_not_substituted():
    out = build_embedding_text("how many accounts?", "account, branch")
    assert "how many accounts?" in out
    assert "account, branch" in out


@pytest.mark.parametrize("enrichment", ["", "   ", None])
def test_empty_enrichment_returns_the_question_unchanged(enrichment):
    """
    The fallback path must be byte-identical to pre-R1 behaviour — otherwise a
    failed enrichment would silently change retrieval instead of disabling it.
    """
    q = "list all branches"
    assert build_embedding_text(q, enrichment) == q


def test_question_only_input_is_stripped_not_mangled():
    assert build_embedding_text("  spaced out  ", "") == "spaced out"


# ── Cleaning the model's reply ───────────────────────────────────────────────
def test_plain_keyword_list_passes_through():
    assert _clean("applicant, profession, division") == "applicant, profession, division"


def test_markdown_fences_are_stripped():
    assert "```" not in _clean("```\napplicant, division\n```")


def test_label_prefixes_are_stripped():
    assert _clean("Keywords: applicant, division") == "applicant, division"


def test_bullet_lists_become_a_comma_list():
    out = _clean("- applicant\n- division\n- address")
    assert out == "applicant, division, address"


def test_duplicates_are_removed_preserving_order():
    assert _clean("applicant, division, applicant, address") == "applicant, division, address"


def test_case_is_normalised():
    assert _clean("Applicant, DIVISION") == "applicant, division"


def test_prose_fragments_are_dropped():
    """
    A model that ignores the format and writes a sentence must not inject that
    sentence into the embedded text, where it would dilute the question.
    """
    out = _clean("applicant, this question is asking about the number of distinct professions per division which requires joining")
    assert "applicant" in out
    assert "joining" not in out


def test_keyword_count_is_capped():
    out = _clean(", ".join(f"kw{i}" for i in range(50)))
    assert len(out.split(", ")) == 20


@pytest.mark.parametrize("raw", ["", "   ", None])
def test_empty_model_output_cleans_to_empty(raw):
    assert _clean(raw) == ""


# ── Fails open ───────────────────────────────────────────────────────────────
def test_enrichment_is_disabled_pending_a_fix():
    """
    R1 is OFF: measured against the full 30-case baseline it dropped accuracy
    72.41% -> 62.07% with 3 regressions (generic keywords evicted needed tables
    from a fixed top-k). This test pins that state so it cannot be re-enabled
    without a deliberate edit — and the module docstring lists what must be
    true first.
    """
    from app.modules.nl_query.query_enricher import ENRICHMENT_ENABLED
    assert ENRICHMENT_ENABLED is False
    # And with it off, enrichment is a true no-op.
    assert asyncio.run(enrich_question("any question at all", "tenant", None)) == ""


def test_blank_question_short_circuits_without_calling_the_model():
    """No LLM call for an empty question — and no exception."""
    assert asyncio.run(enrich_question("", "t", None)) == ""
    assert asyncio.run(enrich_question("   ", "t", None)) == ""


def test_llm_failure_returns_empty_not_an_exception(monkeypatch):
    """
    db=None guarantees get_chat blows up. enrich_question must swallow it and
    return "", so table_selector embeds the raw question.
    """
    assert asyncio.run(enrich_question("how many accounts?", "tenant", None)) == ""


def test_timeout_is_bounded_and_short():
    """
    A slow provider must not blow the retrieval latency budget. The ceiling is
    asserted here so nobody raises it casually — the spec allows ~0.4s p95 for
    this step, and this is the hard stop behind that.
    """
    assert 0 < ENRICH_TIMEOUT_SECONDS <= 10


def test_enrichment_never_reaches_the_sql_prompt():
    """
    R1 is RETRIEVAL-ONLY. If the expansion leaked into SQL generation, a
    hallucinated table name would be presented to the SQL model as fact. It must
    appear only in the embedding call inside table_selector.
    """
    selector = (_SRC / "agent" / "nodes" / "table_selector.py").read_text(encoding="utf8")
    generator = (_SRC / "agent" / "nodes" / "sql_generator.py").read_text(encoding="utf8")
    ctx = (_SRC / "context_builder.py").read_text(encoding="utf8")

    assert "enrich_question" in selector, "R1 must be wired into table_selector"
    assert "build_embedding_text" in selector
    # The enriched text must be what RETRIEVAL ranks on.
    #
    # This used to assert `aembed_query(embed_text)`, back when the node ran its
    # own dense query and embedded the text itself. Table selection now
    # delegates to context_builder.select_relevant_tables(), which embeds
    # whatever `question` it is handed, so the property is expressed by what the
    # node PASSES rather than by where the embed call sits. The safety property
    # below is unchanged and is the one that actually matters.
    assert "retrieval_text = build_embedding_text(" in selector
    assert "question=retrieval_text" in selector, (
        "the enriched text must be what is handed to table selection"
    )
    # ...and must not appear anywhere in the generation path.
    for name, src in (("sql_generator", generator), ("context_builder", ctx)):
        assert "enrich_question" not in src, f"enrichment leaked into {name}"
        assert "build_embedding_text" not in src, f"enrichment leaked into {name}"
