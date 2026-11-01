"""
tests/test_schema_exploration_graph.py
───────────────────────────────────────
The bounded, access-aware BFS over table_relationships: depth cap, node cap,
cycles, disconnected tables, shortest join paths, duplicate collapse, and the
declared/inferred source mapping. Pure Python — no database.
"""
from __future__ import annotations

from app.modules.nl_query.schema_exploration import graph
from app.modules.nl_query.schema_exploration.graph import Edge

from schema_exploration_fakes import scope_for, user_with


def e(a, b, *, method="fk_constraint", rtype="many-to-one"):
    return Edge(from_table=a, from_column=f"{b}_ID", to_table=b, to_column="ID",
                relationship_type=rtype, source=graph.source_of(method),
                discovery_method=method, join_condition=None)


# A chain A-B-C-D-E plus a cycle A-B-X-A and an island P-Q.
EDGES = [e("A", "B"), e("B", "C"), e("C", "D"), e("D", "E"), e("B", "X"), e("X", "A"), e("P", "Q")]


def test_depth_cap_limits_reach():
    ex = graph.expand(["A"], EDGES, max_depth=2, max_nodes=50)
    assert set(ex.tables) == {"A", "B", "X", "C"}          # D is 3 hops away
    assert ex.depth["C"] == 2 and "D" not in ex.depth
    assert not ex.truncated


def test_node_cap_truncates_farthest_first_and_never_evicts_seeds():
    ex = graph.expand(["A", "E"], EDGES, max_depth=5, max_nodes=3)
    assert ex.tables[:2] == ["A", "E"]                     # seeds first
    assert len(ex.tables) == 3 and ex.truncated


def test_cycles_terminate_and_disconnected_tables_are_unreached():
    ex = graph.expand(["A"], EDGES, max_depth=10, max_nodes=100)
    assert "P" not in ex.depth and "Q" not in ex.depth
    assert set(ex.tables) == {"A", "B", "X", "C", "D", "E"}
    # Only edges with BOTH endpoints inside the expansion are kept.
    assert all(ed.from_table in ex.tables and ed.to_table in ex.tables for ed in ex.edges)


def test_shortest_path_is_shortest_and_respects_hop_limit():
    adj = graph.build_adjacency(EDGES)
    assert graph.shortest_path("A", "C", adj, max_hops=5) == ["A", "B", "C"]
    assert graph.shortest_path("A", "E", adj, max_hops=5) == ["A", "B", "C", "D", "E"]
    assert graph.shortest_path("A", "E", adj, max_hops=2) is None
    assert graph.shortest_path("A", "Q", adj, max_hops=10) is None
    assert graph.shortest_path("a", "A", adj, max_hops=1) == ["A"]


def test_pairwise_paths_between_seeds():
    paths = graph.shortest_paths(["A", "D", "Q"], EDGES, max_hops=4)
    assert ["A", "B", "C", "D"] in paths
    assert not any("Q" in p for p in paths)                # island: no path


def test_duplicate_rows_collapse_and_case_is_folded():
    scope = scope_for(user_with(admin=True))
    dup = [e("A", "B"), Edge("a", "b_id", "b", "id", "many-to-one", "declared", "fk_constraint", None)]
    kept = graph.filter_edges(dup, scope=scope, known_upper={"A", "B"})
    assert len(kept) == 1


def test_filter_drops_edges_touching_unpermitted_or_unknown_tables():
    scope = scope_for(user_with(["A", "B", "C"]))
    kept = graph.filter_edges(EDGES, scope=scope, known_upper={"A", "B", "C", "D", "X"})
    pairs = {(k.from_table, k.to_table) for k in kept}
    assert pairs == {("A", "B"), ("B", "C")}               # B-X (X not granted), C-D (D not granted) gone
    # Known-table filter: an edge to a table with no metadata is dropped even for admin.
    admin = scope_for(user_with(admin=True))
    kept = graph.filter_edges(EDGES, scope=admin, known_upper={"A", "B"})
    assert {(k.from_table, k.to_table) for k in kept} == {("A", "B")}


def test_bfs_never_traverses_through_an_inaccessible_table():
    # A-B-C where B is not granted: expansion from A must not reach C, and no path A..C.
    scope = scope_for(user_with(["A", "C"]))
    kept = graph.filter_edges([e("A", "B"), e("B", "C")], scope=scope, known_upper={"A", "B", "C"})
    assert kept == []
    ex = graph.expand(["A"], kept, max_depth=3, max_nodes=10)
    assert ex.tables == ["A"]
    assert graph.shortest_paths(["A", "C"], kept, max_hops=4) == []


def test_source_mapping_and_unknown_cardinality():
    assert graph.source_of("fk_constraint") == "declared"
    assert graph.source_of("manual") == "declared"
    assert graph.source_of(None) == "declared"
    assert graph.source_of("value_overlap_verified") == "inferred"
    row = {"from_table": "A", "from_column": "x", "to_table": "B", "to_column": "y",
           "relationship_type": "weird", "discovery_method": "value_overlap_verified", "join_condition": "A.x = 'DV' || B.y"}
    ed = graph._edge_from_row(row)
    assert ed.relationship_type == "unknown" and ed.source == "inferred" and ed.join_condition


def test_hops_along_path():
    hops = graph.hops_along(["A", "B", "C"], EDGES)
    assert [[j.condition for j in joins] for joins in hops] == [["A.B_ID = B.ID"], ["B.C_ID = C.ID"]]
    assert graph.hops_along(["A", "C"], EDGES) == []          # no direct edge


def rel(a, ca, b, cb, *, method="fk_constraint", condition=None):
    return Edge(from_table=a, from_column=ca, to_table=b, to_column=cb, relationship_type="many-to-one",
                source=graph.source_of(method), discovery_method=method, join_condition=condition)


def test_different_relationships_to_one_lookup_are_alternatives_not_one_join():
    """Measured shape: PYEMPMAS -> PYCODMAS by category, division and grade."""
    edges = [rel("EMP", c, "CODES", "CODE") for c in ("CATCD", "DIVCD", "GRDCD")]
    joins = graph.joins_between("EMP", "CODES", edges)
    assert [j.condition for j in joins] == [
        "EMP.CATCD = CODES.CODE", "EMP.DIVCD = CODES.CODE", "EMP.GRDCD = CODES.CODE",
    ]


def test_a_composite_key_is_one_join_with_every_column_pair():
    edges = [rel("A", "COMPANY", "B", "COMPANY"), rel("A", "EMP_NO", "B", "EMP_NO")]
    joins = graph.joins_between("A", "B", edges)
    assert len(joins) == 1
    assert joins[0].condition == "A.COMPANY = B.COMPANY AND A.EMP_NO = B.EMP_NO"


def test_a_composite_key_is_found_whichever_way_its_rows_are_stored_or_asked():
    edges = [rel("A", "COMPANY", "B", "COMPANY"), rel("B", "EMP_NO", "A", "EMP_NO")]
    assert len(graph.joins_between("B", "A", edges)) == 1


def test_value_overlap_edges_are_never_merged_into_a_key():
    """Each was approved on its own evidence; AND-ing them is an unproven claim."""
    edges = [rel("A", "X", "B", "P", method="value_overlap_verified"), rel("A", "Y", "B", "Q")]
    assert len(graph.joins_between("A", "B", edges)) == 2


def test_a_curated_condition_is_a_complete_join_of_its_own():
    edges = [rel("A", "X", "B", "P", condition="'DV' || A.X = B.P"), rel("A", "Y", "B", "Q")]
    assert [j.condition for j in graph.joins_between("A", "B", edges)] == ["'DV' || A.X = B.P", "A.Y = B.Q"]


def test_the_same_column_pair_in_both_directions_is_one_relationship():
    edges = [rel("A", "X", "B", "P"), rel("B", "P", "A", "X")]
    assert len(graph.joins_between("A", "B", edges)) == 1
