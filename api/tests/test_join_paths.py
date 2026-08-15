"""
tests/test_join_paths.py
─────────────────────────
Tests for B1 (deduplicate AGE join edges) and B2 (never emit a join to a table
outside the current selection).

Pure fixtures — no AGE instance, no database. The functions under test are
deliberately side-effect-free so this class of bug is pinned cheaply.
"""
from __future__ import annotations

from app.modules.nl_query.schema_graph import dedup_edges, edge_key


def _edge(ft, fc, tt, tc, rel="many-to-one"):
    return {"from_table": ft, "from_column": fc,
            "to_table": tt, "to_column": tc, "relationship_type": rel}


# ── B1: deduplication ────────────────────────────────────────────────────────
def test_identical_edges_collapse_to_one():
    """The all-pairs union emits the same edge repeatedly (the reported bug)."""
    edges = [
        _edge("account", "branchCode", "loan_branch", "code"),
        _edge("account", "branchCode", "loan_branch", "code"),
        _edge("account", "branchCode", "loan_branch", "code"),
    ]
    assert len(dedup_edges(edges)) == 1


def test_reverse_direction_is_the_same_edge():
    """`a.x = b.y` and `b.y = a.x` are one join condition, not two."""
    edges = [
        _edge("account", "branchCode", "loan_branch", "code"),
        _edge("loan_branch", "code", "account", "branchCode"),
    ]
    assert len(dedup_edges(edges)) == 1


def test_distinct_foreign_keys_between_same_tables_are_preserved():
    """
    CRITICAL: two different FK columns pointing at the same table are two real
    relationships. Collapsing them would delete a valid join path — the
    opposite of the bug being fixed.
    """
    edges = [
        _edge("account", "createdBy",  "user", "id"),
        _edge("account", "approvedBy", "user", "id"),
    ]
    assert len(dedup_edges(edges)) == 2


def test_dedup_preserves_first_seen_order():
    edges = [
        _edge("a", "x", "b", "y"),
        _edge("c", "p", "d", "q"),
        _edge("a", "x", "b", "y"),      # dup of the first
    ]
    out = dedup_edges(edges)
    assert [e["from_table"] for e in out] == ["a", "c"]


def test_dedup_on_empty_and_single():
    assert dedup_edges([]) == []
    assert len(dedup_edges([_edge("a", "x", "b", "y")])) == 1


def test_edge_key_is_symmetric():
    a = _edge("account", "branchCode", "loan_branch", "code")
    b = _edge("loan_branch", "code", "account", "branchCode")
    assert edge_key(a) == edge_key(b)


def test_edge_key_differs_when_columns_differ():
    a = _edge("account", "createdBy",  "user", "id")
    b = _edge("account", "approvedBy", "user", "id")
    assert edge_key(a) != edge_key(b)


def test_realistic_all_pairs_union_collapses_to_spanning_tree_size():
    """
    Reproduces the baseline's own numbers: an A-B-C chain walked all-pairs
    yields 4 edges where only 2 are distinct. The production logs show 36-54
    edges for 12 tables where a spanning tree needs 11.
    """
    ab = _edge("A", "b_id", "B", "id")
    bc = _edge("B", "c_id", "C", "id")
    all_pairs_union = [ab, ab, bc, bc]        # (A,B) + (A,C) + (B,C)
    assert len(dedup_edges(all_pairs_union)) == 2


# ── B2: scope filtering (the predicate applied in _get_join_paths) ───────────
def _in_scope(edges, selected):
    """Mirrors the filter in context_builder._get_join_paths."""
    s = set(selected)
    return [e for e in edges if e["from_table"] in s and e["to_table"] in s]


def test_edge_through_unselected_bridge_table_is_dropped():
    """
    A 2-hop path A -> bridge -> C where `bridge` was not selected. Neither edge
    may survive: the prompt has no CREATE TABLE for `bridge`, so a join
    referencing it would point at a table the model cannot see.
    """
    edges = [_edge("A", "b_id", "bridge", "id"), _edge("bridge", "c_id", "C", "id")]
    assert _in_scope(edges, {"A", "C"}) == []


def test_in_scope_edges_survive_the_filter():
    edges = [_edge("A", "b_id", "B", "id"), _edge("B", "c_id", "C", "id")]
    assert len(_in_scope(edges, {"A", "B", "C"})) == 2


def test_mixed_scope_keeps_only_fully_in_scope_edges():
    edges = [
        _edge("A", "b_id", "B", "id"),          # both selected  -> keep
        _edge("B", "z_id", "Z", "id"),          # Z not selected -> drop
    ]
    out = _in_scope(edges, {"A", "B"})
    assert len(out) == 1
    assert out[0]["to_table"] == "B"
