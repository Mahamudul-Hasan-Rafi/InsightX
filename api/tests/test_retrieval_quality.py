"""
tests/test_retrieval_quality.py
───────────────────────────────
Pins the two defects that degraded NL-to-SQL accuracy, both found by comparing
`nl_query_history.tables_selected` across three weeks of real queries.

1. CONTENT-FREE TABLES WON RETRIEVAL.
   `reconcile_deviations` creates a stub `table_annotations` row — description
   NULL, columns with `annotation` NULL — for every live table and view, with
   no name filtering, and the same request fires a full reindex. `index_schema`
   indexed all of them, and `_build_table_document` renders such a table as a
   bare identifier list:

       TABLE: TEMP_NRB_TO_RB / SCHEMA: EKYC / COLUMNS:
         - ACCOUNT_NUMBER  - ACCOUNT_OPEN_DATE  - DISTRICT  - GENDER ...

   That is not a weak match but a dangerously strong one — every token is a
   query term with nothing diluting it, while a documented table spreads its
   signal over kilobytes of prose. Measured on the EKYC datasource, 6 such
   tables were displacing real business tables out of the fixed top-12 in
   63-100% of questions; `applicant` and `account` were being evicted from
   questions that needed exactly them.

2. AGE SHORT-CIRCUITED THE FLAT FALLBACK.
   `_get_join_paths` ended its AGE branch with `return in_scope`, so the flat
   `table_relationships` query ran only when AGE came back empty. The two are
   complementary, not alternatives: AGE contributes multi-hop bridges a
   one-hop SQL query cannot see, the flat query contributes every direct FK.
   Preferring one discarded real join hints from the other.

Pure fixtures — no AGE instance, no database. The AGE-backed half of this
investigation lives in `test_age_graph_integrity.py`.
"""
from __future__ import annotations

import inspect

from app.modules.nl_query.context_builder import is_indexable_table
from app.modules.nl_query.schema_graph import dedup_edges, edge_key


def _edge(ft, fc, tt, tc, rel="many-to-one"):
    return {"from_table": ft, "from_column": fc,
            "to_table": tt, "to_column": tc, "relationship_type": rel}


# ── 1. Content filter ────────────────────────────────────────────────────────

def test_table_with_a_description_is_indexable():
    assert is_indexable_table("Bank accounts opened via the eKYC flow.", False)


def test_table_with_an_annotated_column_is_indexable():
    """A described column is curated signal even with no table-level prose."""
    assert is_indexable_table(None, True)


def test_reconcile_stub_is_not_indexable():
    """
    The exact shape reconcile_deviations produces: no description, and column
    rows that exist but carry no annotation text. This is the case the old
    `if not tdesc and not cols:` guard missed — `cols` was non-empty, so the
    table was indexed.
    """
    assert not is_indexable_table(None, False)


def test_whitespace_only_description_is_not_indexable():
    """`'   '` is not a description. Guards against a `if description:` regression."""
    assert not is_indexable_table("   \n\t ", False)
    assert not is_indexable_table("", False)


def test_every_index_path_shares_the_predicate():
    """
    All THREE paths must agree on what "indexable" means. If a full reindex
    evicts a table but a single-table annotation save re-adds it, the junk
    comes back silently — which is how this survived unnoticed for three
    weeks.

    reconcile_index_membership joined the list later, and it raises the stakes:
    it runs on every question and DELETES what it considers unindexable, so a
    disagreement with index_schema would have the two fight each other on
    every chat message — one evicting exactly what the other re-embeds.
    """
    from app.modules.nl_query import context_builder

    for fn in (
        context_builder.index_schema,
        context_builder.index_single_table,
        context_builder.reconcile_index_membership,
    ):
        assert "is_indexable_table" in inspect.getsource(fn), (
            f"{fn.__name__} no longer uses the shared indexability predicate"
        )


# ── 2. Join-path union ───────────────────────────────────────────────────────

def test_union_keeps_edges_unique_to_each_source():
    """
    AGE's multi-hop bridge and the flat query's direct FKs must BOTH survive.
    Measured on a live 12-table selection, AGE alone returned 4 edges where the
    union returns 6 — the two extra being real FKs (`applicant.permanentAddressId`,
    `verification_depository.permanentAddressId`) that AGE's shortest-path-per-pair
    selection had dropped.
    """
    age_only  = [_edge("applicant", "accountId", "account", "id")]
    flat_only = [_edge("applicant", "permanentAddressId", "applicant_address", "id")]

    union = dedup_edges(age_only + flat_only)
    assert len(union) == 2
    assert set(map(edge_key, union)) == set(map(edge_key, age_only + flat_only))


def test_union_collapses_the_overlap():
    """
    The sources overlap heavily — a direct FK is both a 1-hop AGE path and a
    flat row. Without dedup the prompt would carry each twice, which is the
    duplicate spam that made pre-dedup logs report 54 edges for a handful of
    real ones.
    """
    shared = _edge("applicant", "accountId", "account", "id")
    union = dedup_edges([shared] + [dict(shared)])
    assert len(union) == 1


def test_union_survives_duplicate_rows_in_table_relationships():
    """
    `table_relationships` genuinely contains duplicates — measured 38 rows for
    19 distinct relationships on the EKYC datasource. The union must not
    multiply the prompt by that.
    """
    e = _edge("nominee", "applicantId", "applicant", "id")
    assert len(dedup_edges([e, dict(e), dict(e), dict(e)])) == 1


def test_get_join_paths_unions_rather_than_short_circuiting():
    """
    Guards the actual fix. `_get_join_paths` used to `return in_scope` the
    moment AGE produced anything, skipping the flat fallback entirely. A
    source-level check because the function is async and reaches out to AGE —
    the behavioural half is covered end-to-end in the verification run.
    """
    from app.modules.nl_query import context_builder

    src = inspect.getsource(context_builder._get_join_paths)
    # Comments are stripped first: the fix's own explanatory comment quotes the
    # old `return in_scope` line, so a naive substring check matches the prose
    # that documents the fix and fails on correct code.
    code = "\n".join(
        line for line in src.splitlines()
        if not line.lstrip().startswith("#")
    )
    assert "dedup_edges(age_edges + fallback_edges)" in code, (
        "_get_join_paths no longer unions the AGE and table_relationships results"
    )
    assert "return in_scope" not in code, (
        "_get_join_paths still short-circuits on the AGE result, which discards "
        "every direct FK the flat query would have contributed"
    )
