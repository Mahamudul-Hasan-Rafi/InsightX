"""
tests/test_age_graph_integrity.py
─────────────────────────────────
Pins the duplicate-graphid failure that silently disabled Apache AGE join-path
lookup for weeks, and the guard that now prevents it.

THE BUG
───────
`insightx_schema_graph."Table"` held 145 rows over only 91 distinct `id`s (and
`JOINS_ON` 146 over 99). AGE's variable-length-edge engine builds a
graphid-keyed hash of the label it walks, so a repeated id makes
`insert_vertex_entry` fail and AGE aborts the ENTIRE query:

    insert_vertex_entry: failed due to duplicate

`find_join_paths_sync` caught that per pair, logged it at DEBUG as "No AGE path
between X and Y" — a message asserting the opposite of what happened — and
returned `[]`. Every join lookup fell back to flat SQL, so multi-hop join
discovery was dead and nothing said so.

It was possible at all because AGE creates each label as a child table
inheriting from `_ag_label_vertex`, and PostgreSQL does NOT propagate a
parent's PRIMARY KEY to inherited children. Migration
`0013_repair_age_join_graph` wipes the derived join graph and adds a unique
index on `(id)` per label so it cannot recur.

WHY THE AGE-BACKED TESTS ARE SKIPPED WHEN AGE IS ABSENT
───────────────────────────────────────────────────────
The rest of this suite is deliberately database-free (see
`test_alembic_migrations.py`'s header) because the real schema needs pgcrypto,
pgvector and Apache AGE, which a throwaway database cannot be assumed to have.
The same reasoning applies here — but this particular bug is ONLY observable
against a real AGE instance, which is precisely why nothing caught it. So these
run when AGE is reachable and skip cleanly when it is not, rather than not
existing at all.
"""
from __future__ import annotations

import pytest


# ── Pure: the detection query's shape ────────────────────────────────────────

DUPLICATE_GRAPHID_SQL = """
    SELECT count(*) AS rows, count(DISTINCT id) AS distinct_ids
      FROM insightx_schema_graph."{label}"
"""


def test_duplicate_detection_is_a_row_vs_distinct_id_comparison():
    """
    The check that would have caught this in one line, kept executable.

    Guards against someone "simplifying" it to compare against the SEQUENCE or
    to a `GROUP BY properties` — neither of which detects this bug. Two rows
    with the same id and identical properties are the failure mode; two rows
    with different ids and identical properties are harmless (AGE walks those
    fine, verified during the investigation).
    """
    sql = DUPLICATE_GRAPHID_SQL.format(label="Table")
    assert "count(*)" in sql and "count(DISTINCT id)" in sql


def _age_connection():
    """A psycopg2 connection with AGE loaded, or None if AGE is unusable here."""
    try:
        from app.core.config import settings
        from app.modules.nl_query.schema_graph import _make_age_conn

        return _make_age_conn(settings.database_url.replace("+asyncpg", ""))
    except Exception:
        return None


_conn = _age_connection()
if _conn is not None:
    _conn.close()

requires_age = pytest.mark.skipif(
    _conn is None,
    reason="Apache AGE not reachable — see this module's docstring.",
)


# ── AGE-backed: the exact reproduction from the investigation ────────────────

@requires_age
def test_duplicate_graphid_breaks_variable_length_match_and_removing_it_recovers():
    """
    The whole bug, end to end, on a throwaway graph:

      1. a clean two-vertex graph resolves a variable-length path;
      2. inserting ONE row that shares an existing graphid makes the identical
         query abort with AGE's duplicate error;
      3. deleting that row restores the query.

    Step 2 is what production looked like for weeks. Step 3 is what migration
    0013 does (by wiping and rebuilding rather than surgically deleting).

    Note the row is inserted with a DUPLICATE ID deliberately — creating a
    second vertex through Cypher would allocate a NEW id from the sequence and
    would NOT reproduce this. That distinction is the crux of the diagnosis.
    """
    from app.core.config import settings
    from app.modules.nl_query.schema_graph import _make_age_conn

    graph = "kg_integrity_test"
    conn = _make_age_conn(settings.database_url.replace("+asyncpg", ""))

    def cypher(query, columns="r agtype"):
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT * FROM ag_catalog.cypher('{graph}', $cypher${query}$cypher$) "
                f"AS ({columns});"
            )
            return cur.fetchall()

    def reset_session():
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("LOAD '$libdir/plugins/age';")
            cur.execute('SET search_path = ag_catalog, "$user", public;')
        conn.commit()

    vle = (
        "MATCH p = (a:Table {datasource_id: 'DS1'})-[:JOINS_ON*1..3]-"
        "(b:Table {datasource_id: 'DS1'}) "
        "WHERE toLower(a.name) = toLower('applicant') "
        "AND toLower(b.name) = toLower('risk_grading') "
        "RETURN nodes(p), relationships(p) LIMIT 20"
    )

    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT ag_catalog.create_graph('{graph}')")
        conn.commit()

        for name in ("applicant", "risk_grading"):
            cypher(f"CREATE (:Table {{name: '{name}', datasource_id: 'DS1'}})")
        cypher(
            "MATCH (a:Table {name: 'applicant'}), (b:Table {name: 'risk_grading'}) "
            "CREATE (a)-[:JOINS_ON {from_column: 'riskGradingId', to_column: 'id'}]->(b)"
        )
        conn.commit()

        # 1. Clean graph — the traversal works.
        assert len(cypher(vle, "n agtype, r agtype")) == 1

        # 2. One row sharing an existing graphid breaks it.
        with conn.cursor() as cur:
            cur.execute(
                f'INSERT INTO {graph}."Table" (id, properties) '
                f'SELECT id, properties FROM {graph}."Table" '
                f'WHERE ctid = (SELECT min(ctid) FROM {graph}."Table")'
            )
            # Columns MUST be aliased: _make_age_conn uses a RealDictCursor,
            # so two columns both named `count` collapse into a single dict key.
            cur.execute(
                f'SELECT count(*) AS n_rows, count(DISTINCT id) AS n_ids '
                f'FROM {graph}."Table"'
            )
            counts = cur.fetchone()
        conn.commit()
        assert counts["n_rows"] == 3 and counts["n_ids"] == 2, (
            "the duplicate id was not created"
        )

        with pytest.raises(Exception) as excinfo:
            cypher(vle, "n agtype, r agtype")
        assert "duplicate" in str(excinfo.value).lower(), (
            f"expected AGE's duplicate-vertex abort, got: {excinfo.value}"
        )
        reset_session()

        # 3. Removing it recovers — the repair is sufficient, not just necessary.
        with conn.cursor() as cur:
            cur.execute(
                f'DELETE FROM {graph}."Table" '
                f'WHERE ctid = (SELECT max(ctid) FROM {graph}."Table")'
            )
        conn.commit()
        assert len(cypher(vle, "n agtype, r agtype")) == 1
    finally:
        try:
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute("LOAD '$libdir/plugins/age';")
                cur.execute('SET search_path = ag_catalog, "$user", public;')
                cur.execute(f"SELECT ag_catalog.drop_graph('{graph}', true)")
            conn.commit()
        except Exception:
            pass
        conn.close()


@requires_age
def test_live_join_graph_has_no_duplicate_graphids():
    """
    The standing invariant, checked against the REAL graph.

    This is the assertion whose absence let the corruption sit undetected. If
    it fails, join-path lookup is broken for every datasource — not only the
    one whose rows are duplicated, because AGE's traversal walks the whole
    label table.
    """
    from app.core.config import settings
    from app.modules.nl_query.schema_graph import _make_age_conn

    conn = _make_age_conn(settings.database_url.replace("+asyncpg", ""))
    offenders = []
    try:
        with conn.cursor() as cur:
            for label in ("Table", "JOINS_ON", "Column", "SIMILAR_TO"):
                try:
                    # Aliased for the RealDictCursor reason noted above.
                    cur.execute(
                        f'SELECT count(*) AS n_rows, count(DISTINCT id) AS n_ids '
                        f'FROM insightx_schema_graph."{label}"'
                    )
                    row = cur.fetchone()
                except Exception:
                    conn.rollback()
                    continue  # label absent on this deployment
                if row["n_rows"] != row["n_ids"]:
                    offenders.append(
                        f"{label}: {row['n_rows']} rows / {row['n_ids']} distinct ids"
                    )
        conn.commit()
    finally:
        conn.close()

    assert not offenders, (
        "AGE labels contain rows sharing a graphid, which aborts every "
        "variable-length traversal: " + "; ".join(offenders)
    )


@requires_age
def test_graphid_uniqueness_guard_is_installed():
    """
    Migration 0013 adds a unique index on (id) per label. Without it the
    corruption can be reintroduced silently by any id-preserving bulk restore,
    because AGE's label tables inherit from `_ag_label_vertex` and PostgreSQL
    does not propagate the parent's PRIMARY KEY to children.
    """
    from app.core.config import settings
    from app.modules.nl_query.schema_graph import _make_age_conn

    conn = _make_age_conn(settings.database_url.replace("+asyncpg", ""))
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT indexname FROM pg_indexes "
                "WHERE schemaname = 'insightx_schema_graph' "
                "AND indexname LIKE '%_id_uniq'"
            )
            present = {r["indexname"] for r in cur.fetchall()}
        conn.commit()
    finally:
        conn.close()

    assert "Table_id_uniq" in present and "JOINS_ON_id_uniq" in present, (
        f"graphid uniqueness guard missing (found: {sorted(present)}) — "
        "run `alembic upgrade head`."
    )


@requires_age
def test_age_returns_variable_length_paths_in_ascending_hop_order():
    """
    Pins the property that makes `_PATH_ROW_LIMIT` safe.

    The per-pair path query cannot `ORDER BY` (ordering on a path variable is
    AGE issue #1045), so in principle the rows returned once the limit binds
    are an arbitrary subset and the caller's `min()` could miss a genuinely
    shorter path. In practice AGE expands breadth-first and emits paths in
    ASCENDING hop order, so the shortest is always among the first rows.

    This test exists so that assumption is checked rather than believed. If a
    future AGE version stops ordering this way it fails here — loudly — instead
    of silently degrading every multi-hop join hint in the product, which is
    exactly how the duplicate-graphid bug in this same module went unnoticed
    for weeks. `_shortest_path_rows` already carries the guard for that case.

    Fixture: 32 paths between `a` and `b` — one 1-hop, thirty 2-hop, one 3-hop
    — with the direct edge created LAST so insertion order cannot be what puts
    it first.
    """
    import collections

    from app.core.config import settings
    from app.modules.nl_query import schema_graph
    from app.modules.nl_query.schema_graph import (
        _PATH_ROW_LIMIT, _count_path_edges, _cypher, _make_age_conn, _path_query,
        _shortest_path_rows,
    )

    graph = "kg_pathorder_test"
    hubs = 30
    # `_cypher` and `_path_query` read the module-level GRAPH_NAME, so without
    # this the functions under test would query the LIVE graph for these
    # fixture tables and find nothing.
    original_graph_name = schema_graph.GRAPH_NAME
    schema_graph.GRAPH_NAME = graph
    conn = _make_age_conn(settings.database_url.replace("+asyncpg", ""))

    def cypher(query):
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT * FROM ag_catalog.cypher('{graph}', $cypher${query}$cypher$) "
                f"AS (r agtype);"
            )
            return cur.fetchall()

    def link(src, dst, col):
        cypher(f"MATCH (x:Table {{name:'{src}'}}), (y:Table {{name:'{dst}'}}) "
               f"CREATE (x)-[:JOINS_ON {{from_column:'{col}', to_column:'id'}}]->(y)")

    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT ag_catalog.create_graph('{graph}')")
        conn.commit()

        for name in ["a", "b", "m1", "m2"] + [f"h{i}" for i in range(hubs)]:
            cypher(f"CREATE (:Table {{name: '{name}', datasource_id: 'DS1'}})")
        # one 3-hop route a -> m1 -> m2 -> b
        link("a", "m1", "c"); link("m1", "m2", "c"); link("m2", "b", "c")
        # thirty 2-hop routes a -> hN -> b
        for i in range(hubs):
            link("a", f"h{i}", "c"); link(f"h{i}", "b", "c")
        # the single 1-hop route, created LAST
        link("a", "b", "direct")
        conn.commit()

        with conn.cursor() as cur:
            cur.execute(_cypher(_path_query("DS1", "a", "b", 3),
                                "path_nodes agtype, path_rels agtype"))
            capped = [_count_path_edges(r.get("path_rels") or "") for r in cur.fetchall()]
            cur.execute(_cypher(
                _path_query("DS1", "a", "b", 3).replace(f"LIMIT {_PATH_ROW_LIMIT}", ""),
                "path_nodes agtype, path_rels agtype"))
            uncapped = [_count_path_edges(r.get("path_rels") or "") for r in cur.fetchall()]
        conn.commit()

        # The fixture must actually exceed the limit, or this proves nothing.
        assert len(uncapped) > _PATH_ROW_LIMIT, (
            f"fixture produced only {len(uncapped)} paths — it must exceed "
            f"{_PATH_ROW_LIMIT} for this test to be meaningful"
        )
        assert collections.Counter(uncapped) == {1: 1, 2: hubs, 3: 1}

        assert capped == sorted(capped), (
            f"AGE no longer returns variable-length paths in ascending hop order "
            f"({capped}). _PATH_ROW_LIMIT can now truncate away the shortest path; "
            f"_shortest_path_rows' guard is what keeps that correct — verify it "
            f"still fires and update its docstring, which currently records this "
            f"ordering as measured behaviour."
        )
        assert min(capped) == min(uncapped) == 1, "truncation lost the 1-hop path"

        # And the function actually used in production agrees.
        with conn.cursor() as cur:
            rows = _shortest_path_rows(cur, "DS1", "a", "b", 3)
        conn.commit()
        assert min(_count_path_edges(r.get("path_rels") or "") for r in rows) == 1
    finally:
        schema_graph.GRAPH_NAME = original_graph_name
        try:
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute("LOAD '$libdir/plugins/age';")
                cur.execute('SET search_path = ag_catalog, "$user", public;')
                cur.execute(f"SELECT ag_catalog.drop_graph('{graph}', true)")
            conn.commit()
        except Exception:
            pass
        conn.close()
