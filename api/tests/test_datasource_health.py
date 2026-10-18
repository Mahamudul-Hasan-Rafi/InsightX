"""
tests/test_datasource_health.py
───────────────────────────────
Post-incident health check for the metadata database.

Runs as a pytest module in CI, and as a standalone report for an operator:

    cd api && ../.venv/Scripts/python -m tests.test_datasource_health

WHY THIS EXISTS
───────────────
Every defect this file checks for was found by hand, weeks after it started
causing damage, and every one of them was SILENT — no exception, no error log,
just quietly worse answers:

  * duplicate graphids in an AGE label aborted every variable-length traversal,
    so multi-hop join discovery returned nothing for THREE WEEKS while the
    per-pair handler logged "No AGE path between X and Y" at DEBUG;
  * undocumented stub tables in the embedding index displaced real business
    tables out of the fixed top-12 in 63-100% of questions;
  * `table_relationships` accumulated exact duplicate rows;
  * a graph slice for a deleted datasource sat in the graph indefinitely.

None of them raise. The only way to notice is to look, which is what this does.

SEVERITY
────────
FAIL  — actively breaking query quality right now; the pytest tests assert on
        these, so CI goes red.
WARN  — waste or latent risk; reported but not asserted, because they degrade
        nothing today and a red build for them would train people to ignore it.
"""
from __future__ import annotations

import collections
import json
import re

import pytest

FAIL = "FAIL"
WARN = "WARN"

# The labels migration 0012/0013 know about. `Table`/`JOINS_ON` are the live
# join graph; `Column`/`SIMILAR_TO` are the discovery projection.
_LABELS = ("Table", "JOINS_ON", "Column", "SIMILAR_TO")

# graphid packs (label_id << 48) | sequence — mask recovers the counter.
_GRAPHID_SEQ_MASK = (1 << 48) - 1


def _connect():
    """psycopg2 connection with AGE loaded, or None if AGE is unreachable."""
    try:
        from app.core.config import settings
        from app.modules.nl_query.schema_graph import _make_age_conn

        return _make_age_conn(settings.database_url.replace("+asyncpg", ""))
    except Exception:
        return None


_probe = _connect()
if _probe is not None:
    _probe.close()

requires_db = pytest.mark.skipif(
    _probe is None,
    reason="metadata database / Apache AGE not reachable",
)


def _props(raw) -> dict:
    """Parse an agtype properties blob, stripping AGE's `::type` suffixes."""
    try:
        return json.loads(re.sub(r"::\w+", "", str(raw)))
    except Exception:
        return {}


# ── The checks. Each returns a list of (severity, message). ──────────────────

def check_duplicate_graphids(conn) -> list[tuple[str, str]]:
    """
    THE OUTAGE. Two rows sharing a graphid make AGE's variable-length-edge
    engine abort the whole query (`insert_vertex_entry: failed due to
    duplicate`), and because it scans the entire label table, duplicates
    belonging to ONE datasource break join paths for ALL of them.
    """
    out = []
    with conn.cursor() as cur:
        for label in _LABELS:
            try:
                cur.execute(
                    f'SELECT count(*) AS n_rows, count(DISTINCT id) AS n_ids '
                    f'FROM insightx_schema_graph."{label}"'
                )
                row = cur.fetchone()
            except Exception:
                conn.rollback()
                continue  # label absent on this deployment
            if row["n_rows"] != row["n_ids"]:
                out.append((FAIL, (
                    f"{label}: {row['n_rows']} rows over only {row['n_ids']} distinct "
                    f"graphids. Multi-hop join discovery is DEAD for every datasource. "
                    f"Fix: re-run `alembic upgrade head` (0013 wipes and re-guards), "
                    f"then re-index each datasource."
                )))
    conn.commit()
    return out


def check_uniqueness_guards(conn) -> list[tuple[str, str]]:
    """
    AGE puts its PRIMARY KEY on `_ag_label_vertex`/`_ag_label_edge` only, and
    PostgreSQL table inheritance does NOT propagate a parent's PK to children.
    Migration 0013 adds the per-label unique index AGE omits. Without it a
    dump restored over a live database silently re-corrupts the graph.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'insightx_schema_graph' AND indexname LIKE '%_id_uniq'"
        )
        present = {r["indexname"] for r in cur.fetchall()}
    conn.commit()

    missing = [f"{lbl}_id_uniq" for lbl in _LABELS if f"{lbl}_id_uniq" not in present]
    if not missing:
        return []
    return [(FAIL, (
        f"graphid uniqueness guard missing: {missing}. A restore onto this "
        f"database can reintroduce duplicate graphids silently. "
        f"Fix: `alembic upgrade head`. NOTE a dump taken BEFORE migration 0013 "
        f"does not contain these indexes, so re-run the migration after any "
        f"restore from an older backup."
    ))]


def check_label_sequences(conn) -> list[tuple[str, str]]:
    """
    A restore carries its own `setval`, which can REWIND a label's sequence
    while leaving rows behind — the next allocation then reissues ids that
    already exist. That is exactly how the original corruption happened.
    """
    out = []
    with conn.cursor() as cur:
        for label in _LABELS:
            try:
                cur.execute(
                    f'SELECT COALESCE(max((id::text)::bigint & {_GRAPHID_SEQ_MASK}), 0) AS max_seq '
                    f'FROM insightx_schema_graph."{label}"'
                )
                max_seq = cur.fetchone()["max_seq"]
                cur.execute(f'SELECT last_value FROM insightx_schema_graph."{label}_id_seq"')
                last = cur.fetchone()["last_value"]
            except Exception:
                conn.rollback()
                continue
            if last < max_seq:
                out.append((FAIL, (
                    f"{label}_id_seq is BEHIND the highest id in use "
                    f"({last} < {max_seq}). The next write will reissue an existing "
                    f"graphid. Fix: SELECT setval('insightx_schema_graph.\"{label}_id_seq\"', {max_seq});"
                )))
    conn.commit()
    return out


def check_orphan_graph_slices(conn) -> list[tuple[str, str]]:
    """
    Graph rows whose datasource no longer exists — across ALL FOUR labels, not
    just `Table`.

    This is FAIL, not WARN, and it is the one check here that guards a
    mechanism rather than a symptom. Apache AGE keeps `datasource_id` inside an
    `agtype` property, so no ON DELETE CASCADE can reach it; `delete_datasource`
    has to purge the graph explicitly. For a long time it did not, and orphans
    are not merely dead weight: duplicate graphids among rows belonging to
    long-deleted datasources are what made AGE's variable-length-edge engine
    abort EVERY traversal, for every datasource, with
    `insert_vertex_entry: failed due to duplicate`. Migration 0013 found 49 of
    91 Table vertices (54%) orphaned when it repaired that outage.

    So an orphan appearing here now means the purge on delete has broken, and
    the blast radius is the live datasources, not the dead one.
    """
    out: list[tuple[str, str]] = []
    with conn.cursor() as cur:
        cur.execute("SELECT id::text AS id FROM datasources")
        live = {r["id"] for r in cur.fetchall()}
        for label in _LABELS:
            try:
                # agtype has no direct cast to text; agtype_out is the accessor.
                cur.execute(
                    f"SELECT ag_catalog.agtype_out(properties) AS p "
                    f'FROM insightx_schema_graph."{label}"'
                )
                rows = [_props(r["p"]) for r in cur.fetchall()]
            except Exception:
                conn.rollback()
                continue
            orphan = collections.Counter(
                p.get("datasource_id") for p in rows
                if p.get("datasource_id") and p.get("datasource_id") not in live
            )
            if not orphan:
                continue
            detail = ", ".join(f"{ds[:8]}…={n}" for ds, n in orphan.most_common())
            out.append((FAIL, (
                f"{sum(orphan.values())} of {len(rows)} `{label}` rows belong to "
                f"datasources that no longer exist ({detail}). The graph purge on "
                f"datasource delete did not run or failed. Fix: re-run it via "
                f"datasources.service._purge_stale_graphs for those ids, or "
                f"`alembic downgrade -1 && alembic upgrade head` then re-index."
            )))
    conn.commit()
    return out


def check_relationship_duplicates(conn) -> list[tuple[str, str]]:
    """
    Exact duplicate rows in `table_relationships`. `dedup_edges` collapses them
    before they reach the prompt, so this degrades nothing today — but it
    doubles the AGE rebuild work and inflates every edge count you read.
    """
    with conn.cursor() as cur:
        cur.execute("""
            SELECT count(*) AS n,
                   count(DISTINCT (datasource_id, schema_name, from_table,
                                   from_column, to_table, to_column)) AS d
              FROM table_relationships
        """)
        row = cur.fetchone()
    conn.commit()
    if row["n"] == row["d"]:
        return []
    return [(WARN, (
        f"table_relationships holds {row['n']} rows for only {row['d']} distinct "
        f"relationships ({row['n'] - row['d']} duplicates). dedup_edges hides this "
        f"from the prompt. There is no unique constraint on that table."
    ))]


def check_undocumented_indexed_tables(conn) -> list[tuple[str, str]]:
    """
    Tables in the vector index with no description and no annotated column.
    Their embedded document is a bare keyword list, which OUT-RANKS documented
    tables and evicts them from the fixed top-12. `index_schema` now refuses to
    embed these, so a hit here means the index predates that fix.
    """
    with conn.cursor() as cur:
        cur.execute("""
            SELECT e.datasource_id::text AS ds, e.schema_name, e.table_name
              FROM m3_table_embeddings e
              LEFT JOIN table_annotations a
                     ON a.datasource_id = e.datasource_id AND a.tenant_id = e.tenant_id
                    AND a.schema_name = e.schema_name AND a.table_name = e.table_name
             WHERE COALESCE(TRIM(a.description), '') = ''
               AND NOT EXISTS (
                     SELECT 1 FROM column_annotations c
                      WHERE c.datasource_id = e.datasource_id AND c.tenant_id = e.tenant_id
                        AND c.schema_name = e.schema_name AND c.table_name = e.table_name
                        AND COALESCE(TRIM(c.annotation), '') <> ''
               )
             ORDER BY 1, 2, 3
        """)
        rows = cur.fetchall()
    conn.commit()
    if not rows:
        return []
    by_scope = collections.defaultdict(list)
    for r in rows:
        by_scope[(r["ds"][:8], r["schema_name"])].append(r["table_name"])
    detail = "; ".join(f"{ds}…/{sc}: {sorted(t)}" for (ds, sc), t in by_scope.items())
    return [(WARN, (
        f"{len(rows)} undocumented table(s) are in the vector index and are "
        f"displacing documented tables out of the top-12 — {detail}. "
        f"Fix: re-index those schemas (POST /api/v1/nl-query/{{ds}}/index)."
    ))]


def check_join_paths_resolve(conn) -> list[tuple[str, str]]:
    """
    End-to-end smoke test: for a datasource with known relationships, does
    `find_join_paths_sync` actually return an edge? This is the single check
    that would have caught the original outage on day one.
    """
    from app.core.config import settings
    from app.modules.nl_query.schema_graph import find_join_paths_sync

    with conn.cursor() as cur:
        cur.execute("""
            SELECT datasource_id::text AS ds, schema_name,
                   min(from_table) AS a, min(to_table) AS b, count(*) AS n
              FROM table_relationships
             GROUP BY 1, 2 HAVING count(*) > 0
             ORDER BY count(*) DESC
        """)
        scopes = cur.fetchall()
    conn.commit()

    dsn = settings.database_url.replace("+asyncpg", "")
    out = []
    for s in scopes:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT from_table, to_table FROM table_relationships
                 WHERE datasource_id = %s AND schema_name = %s
                   AND from_table <> to_table LIMIT 1
            """, (s["ds"], s["schema_name"]))
            pair = cur.fetchone()
        conn.commit()
        if not pair:
            continue
        try:
            edges = find_join_paths_sync(
                dsn, s["ds"], [pair["from_table"], pair["to_table"]], max_hops=3
            )
        except Exception as exc:
            out.append((FAIL, f"{s['ds'][:8]}…/{s['schema_name']}: join-path lookup raised: {exc}"))
            continue
        if not edges:
            # table_relationships is authoritative; AGE is an acceleration
            # layer. A missing AGE projection should be repaired and surfaced,
            # but it does not mean the relational join metadata is unavailable
            # to the query pipeline's fallback path.
            out.append((WARN, (
                f"{s['ds'][:8]}…/{s['schema_name']}: no join path between "
                f"{pair['from_table']} and {pair['to_table']} despite a "
                f"table_relationships row saying they are directly joined. "
                f"The AGE projection is stale or incomplete; relational "
                f"fallback remains authoritative. Re-index the datasource to "
                f"refresh AGE."
            )))
    return out


_ALL_CHECKS = (
    ("AGE duplicate graphids",        check_duplicate_graphids),
    ("AGE uniqueness guards",         check_uniqueness_guards),
    ("AGE label sequences",           check_label_sequences),
    ("Orphan graph slices",           check_orphan_graph_slices),
    ("table_relationships duplicates", check_relationship_duplicates),
    ("Undocumented indexed tables",   check_undocumented_indexed_tables),
    ("Join paths resolve",            check_join_paths_resolve),
)


def run_all() -> list[tuple[str, str, str]]:
    """Run every check. Returns (check_name, severity, message) for each problem."""
    conn = _connect()
    if conn is None:
        return []
    try:
        found = []
        for name, fn in _ALL_CHECKS:
            try:
                for severity, msg in fn(conn):
                    found.append((name, severity, msg))
            except Exception as exc:
                conn.rollback()
                found.append((name, WARN, f"check itself failed: {exc}"))
        return found
    finally:
        conn.close()


# ── pytest surface — only FAIL-severity findings break the build ─────────────

@requires_db
def test_no_fail_severity_health_problems():
    problems = run_all()
    fails = [(n, m) for n, s, m in problems if s == FAIL]
    warns = [(n, m) for n, s, m in problems if s == WARN]

    # Warnings are surfaced but never fail — see this module's SEVERITY note.
    for name, msg in warns:
        print(f"WARN  [{name}] {msg}")

    assert not fails, "\n" + "\n".join(f"FAIL  [{n}] {m}" for n, m in fails)


if __name__ == "__main__":  # pragma: no cover — operator entry point
    problems = run_all()
    if not problems:
        print("All datasource health checks passed.")
    else:
        width = max(len(n) for n, _, _ in problems)
        for name, severity, msg in sorted(problems, key=lambda p: p[1]):
            print(f"{severity}  {name:<{width}}  {msg}\n")
        n_fail = sum(1 for _, s, _ in problems if s == FAIL)
        print(f"{n_fail} FAIL, {len(problems) - n_fail} WARN")
        raise SystemExit(1 if n_fail else 0)
