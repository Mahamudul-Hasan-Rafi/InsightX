"""
tests/test_index_freshness.py
─────────────────────────────
Guards the incremental / self-maintaining M3 retrieval index.

TWO PROBLEMS THIS CODE SOLVES, both measured on the live deployment:

1. RE-EMBEDDING WORK THAT WAS ALREADY DONE. `index_schema` re-embedded every
   table on every call, and the chat page calls it on every datasource+schema
   selection — ~13s of work against an Ollama host this deployment shares
   across models from 3B to 120B parameters, to produce vectors byte-identical
   to the stored ones.

2. AN INDEX THAT COULD NEVER SELF-CORRECT. `context_loader` auto-indexed only
   when `COUNT(*) == 0`, so a single row suppressed it forever. 89 undocumented
   ORBHRM tables sat in the index competing for the fixed 12 retrieval slots
   until an admin manually POSTed /index.

The most dangerous line in the whole change is the eviction keep-set: it must
stay the FULL indexable list, never the incremental `pending` subset. Swapping
them deletes every unchanged table's embedding on every run — so the better
the optimisation works, the more of the index it destroys. That has its own
test below.

Pure — no database, no embedding model. Same style as test_retrieval_quality.py.
"""
from __future__ import annotations

import inspect

from app.modules.nl_query import context_builder
from app.modules.nl_query.context_builder import needs_reembed
from app.modules.nl_query.schemas import IndexSchemaRequest, IndexSchemaResponse


def _strip_comments(src: str) -> str:
    """Comments quote the code they replaced, so guards must ignore them."""
    return "\n".join(
        line for line in src.splitlines() if not line.lstrip().startswith("#")
    )


# ── The re-embed predicate ───────────────────────────────────────────────────

def test_identical_document_is_not_reembedded():
    doc = "TABLE: account\nSCHEMA: EKYC\nDESCRIPTION: Customer accounts."
    assert not needs_reembed(doc, doc)


def test_never_indexed_table_is_embedded():
    assert needs_reembed("TABLE: account", None)


def test_changed_description_is_reembedded():
    assert needs_reembed("TABLE: account\nDESCRIPTION: New.",
                         "TABLE: account\nDESCRIPTION: Old.")


def test_a_removed_line_is_reembedded():
    """
    The case a timestamp comparison cannot see: deleting a column annotation
    or a table_relationships row shortens the document but bumps no
    `updated_at` anywhere. Comparing the document itself catches it.
    """
    assert needs_reembed("TABLE: account\nCOLUMNS:\n  - id",
                         "TABLE: account\nCOLUMNS:\n  - id\n  - ssn")


# ── The eviction keep-set: the one that must never regress ───────────────────

def test_eviction_keeps_the_full_table_set_not_just_the_reembedded_ones():
    src = _strip_comments(inspect.getsource(context_builder.index_schema))
    assert '"keep": table_names' in src, (
        "index_schema's eviction no longer binds the FULL indexable set. If it "
        "now binds `pending`, every table whose document was UNCHANGED is "
        "deleted from the index on each run — the incremental skip would "
        "silently destroy the index it was meant to preserve."
    )
    assert '"keep": pending' not in src


# ── Incremental behaviour ────────────────────────────────────────────────────

def test_index_schema_skips_embedding_when_nothing_changed():
    src = _strip_comments(inspect.getsource(context_builder.index_schema))
    assert "needs_reembed(" in src, "index_schema no longer compares documents"
    assert "if pending:" in src, (
        "index_schema calls the embedder unconditionally again — an unchanged "
        "schema must not reach Ollama at all"
    )


def test_index_schema_reports_work_separately_from_coverage():
    """
    `indexed_tables` answers "how much of the schema is queryable" and must not
    collapse to 0 on a run that correctly did nothing.
    """
    src = _strip_comments(inspect.getsource(context_builder.index_schema))
    assert '"indexed_tables":    indexed + skipped_unchanged' in src
    assert '"reembedded_tables": indexed' in src


def test_age_rebuild_is_gated_on_real_work():
    """
    _build_age_graph purges the datasource+schema slice before rebuilding, and
    its documented failure mode leaves the slice EMPTY. Acceptable for a
    deliberate admin reindex; not something to risk on every chat message.
    """
    src = _strip_comments(inspect.getsource(context_builder.index_schema))
    assert "if force or document_dirty or evicted:" in src, (
        "the AGE join-graph purge/rebuild is no longer gated on something "
        "having actually changed"
    )


def test_relationship_query_is_deterministic_and_deduped():
    """
    BOTH index paths, not just the full-schema one.

    Without ORDER BY, the FK lines render in arbitrary order and every
    multi-FK table looks changed on every run, silently defeating the whole
    optimisation. Without DISTINCT, real duplicate rows in table_relationships
    (measured 38 rows for 19 relationships on EKYC) repeat in the document.

    This originally checked only index_schema, which is how index_single_table
    kept the unordered, undeduped query — and that is the path that runs on
    every annotation save, so it was the one re-embedding needlessly.
    """
    for fn in (context_builder.index_schema, context_builder.index_single_table):
        src = inspect.getsource(fn)
        assert "SELECT DISTINCT from_table" in src, (
            f"{fn.__name__}'s relationship query is no longer deduped"
        )
        assert "ORDER BY from_table, from_column, to_table, to_column" in src, (
            f"{fn.__name__}'s relationship query is no longer deterministically "
            f"ordered, so its document changes between identical runs"
        )


def test_force_bypasses_the_incremental_skip():
    """The escape hatch for suspect VECTORS, which no document diff can see."""
    assert IndexSchemaRequest(schema_name="EKYC").force is False
    src = _strip_comments(inspect.getsource(context_builder.index_schema))
    assert "if force or needs_reembed(" in src


# ── The cheap membership reconcile ───────────────────────────────────────────

def test_membership_reconcile_never_embeds():
    """
    This runs inline on every question. If it ever reaches the embedding model
    or the live datasource it stops being safe there.
    """
    src = inspect.getsource(context_builder.reconcile_index_membership)
    for forbidden in ("get_embeddings", "aembed", "_build_age_graph",
                      "get_datasource_runtime_config", "discover_schema"):
        assert forbidden not in src, (
            f"reconcile_index_membership now calls {forbidden} — it is on the "
            f"latency path of every chat message and must stay metadata-only"
        )


def test_membership_reconcile_only_deletes_when_there_is_something_to_delete():
    """
    An unconditional DELETE takes row locks on m3_table_embeddings that are
    then held across several multi-second LLM calls, on every question, to
    accomplish nothing.
    """
    src = _strip_comments(inspect.getsource(context_builder.reconcile_index_membership))
    assert "if to_evict:" in src


def test_membership_reconcile_shares_the_indexability_predicate():
    """
    If this path and index_schema disagreed about what belongs in the index,
    one would evict exactly what the other re-adds, forever.
    """
    src = inspect.getsource(context_builder.reconcile_index_membership)
    assert "is_indexable_table(" in src
    assert "_ANNOTATION_ROWS_SQL" in src


# ── The shared entry point ───────────────────────────────────────────────────

def test_ensure_index_fresh_blocks_only_when_there_is_nothing_to_retrieve_with():
    src = _strip_comments(inspect.getsource(context_builder.ensure_index_fresh))
    assert 'if membership["embedded_count"] == 0 and membership["missing"]:' in src, (
        "ensure_index_fresh no longer restricts inline indexing to the "
        "genuinely-empty case — a partial index must not block the user's "
        "question on a full re-embed"
    )


def test_ensure_index_fresh_never_raises():
    """table_selector degrades to an alphabetical listing; a failure here must
    cost retrieval quality, not the user's question."""
    src = inspect.getsource(context_builder.ensure_index_fresh)
    assert src.count("except Exception") >= 2


def test_ensure_index_fresh_reports_the_nothing_indexable_case():
    """A bare silence reads as a broken product; the cause is actionable."""
    src = inspect.getsource(context_builder.ensure_index_fresh)
    assert "nothing-indexable" in src
    assert "Annotate at least one table" in src


def test_query_paths_share_one_freshness_helper():
    """
    context_loader and generate_sql_preview each used to keep their own copy of
    the `COUNT(*) == 0` gate. Two copies is how they drift.
    """
    from app.modules.nl_query import service
    from app.modules.nl_query.agent.nodes import context_loader

    loader = _strip_comments(inspect.getsource(context_loader.context_loader_node))
    assert "ensure_index_fresh(" in loader
    assert "emb_count" not in loader, (
        "context_loader still gates on a bare embedding count, which one stale "
        "row suppresses forever"
    )

    preview = _strip_comments(inspect.getsource(service.generate_sql_preview))
    assert "ensure_index_fresh(" in preview
    assert "_count_embeddings(" not in preview


# ── Response contract ────────────────────────────────────────────────────────

def test_new_response_fields_are_additive_with_defaults():
    """Older clients (and index_schema's early-return branches) omit them."""
    resp = IndexSchemaResponse(
        datasource_id="d", schema_name="EKYC", indexed_tables=39, age_graph="ok"
    )
    assert resp.reembedded_tables == 0
    assert resp.skipped_unchanged == 0
    assert resp.evicted_tables == 0
