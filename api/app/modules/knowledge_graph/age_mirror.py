"""
api/app/modules/knowledge_graph/age_mirror.py
─────────────────────────────────────────────
Projects the schema-discovery data into the Apache AGE property graph as
`(:Column)-[:SIMILAR_TO]-(:Column)`.

THIS IS A CACHE, NOT A STORE. `kg_column_embeddings` and
`kg_relationship_candidates` are the source of truth; nothing in the pipeline
ever reads back from here. The projection exists so the discovery data keeps a
genuine graph shape — the thing Neo4j was originally chosen for, and the
foundation any future GDS-style work (community detection, centrality-based
review prioritisation) would build on — without the pipeline's correctness
depending on a graph engine.

Every function is BEST-EFFORT: failures are logged and swallowed, exactly like
`service.rebuild_age_graph_after_approve`. A deployment where Apache AGE is
absent, or where the runtime role can't `LOAD` it, runs discovery, review and
approval perfectly well; only the projection is missing.

WHY THE PROPERTIES HERE ARE SO SPARSE
─────────────────────────────────────
`ag_catalog.cypher()` accepts NO bind parameters — `schema_graph.py` builds
every query by f-string interpolation behind an identifier regex, because
that is the only option AGE gives. So the only values written here are ones
that can be proven safe by construction: identifiers that pass `_safe`, UUIDs
that parse as UUIDs, statuses drawn from a closed vocabulary, and floats.

`annotation` and `embedded_text` are deliberately NOT projected. They are
free-form user prose containing quotes and newlines, they cannot be safely
interpolated, and they are already one indexed lookup away in the relational
row. The embedding is not projected either — `agtype` has no vector type.

WHY IT SHARES `insightx_schema_graph` WITH THE JOIN GRAPH
─────────────────────────────────────────────────────────
AGE stores ONE PHYSICAL TABLE PER LABEL inside the graph's schema. Adding
`Column` and `SIMILAR_TO` therefore creates two new tables and leaves the
`Table` / `JOINS_ON` tables that `find_join_paths_sync` scans completely
untouched — the live join-path lookup is not slowed by a single row of this.
A second graph would mean a second Postgres schema whose tables the non-
superuser runtime role has no grants on, for no benefit. Both labels are
created by migration `0012`, not lazily at runtime, because creating a label
is DDL and the runtime role should only ever need DML.

None of the constructs that Apache AGE is known to get wrong are used here:
no `shortestPath()` (apache/age#2162), and no `WHERE`/`ORDER BY` on a path
variable (apache/age#1045). Writes are `DETACH DELETE` + `CREATE`, reads (if
any are ever added) are plain single-hop `MATCH` — the most heavily-tested
part of AGE's Cypher surface. `MERGE` on a relationship is avoided entirely,
which also sidesteps the fact that AGE has no undirected `MERGE`: the
projection is rebuilt wholesale from the relational rows, so it never needs
upsert semantics.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Optional, Sequence

from app.core.config import settings
from app.db.models.knowledge_graph import CANDIDATE_STATUSES
from app.modules.nl_query.schema_graph import _cypher, _make_age_conn, _safe

logger = logging.getLogger(__name__)


def _sync_dsn() -> str:
    """The psycopg2 DSN, derived the same way every other AGE caller does."""
    return settings.database_url.replace("+asyncpg", "")


def _uuid_str(value: Any) -> str:
    """
    Validate a value as a UUID and return its canonical string form.

    Every UUID that reaches a Cypher string goes through this. `uuid.UUID`
    rejects anything that isn't one, which is what makes interpolating the
    result safe in a query language that offers no parameter binding.
    """
    return str(uuid.UUID(str(value)))


def _status(value: str) -> str:
    """Only a status from the closed vocabulary may be interpolated."""
    if value not in CANDIDATE_STATUSES:
        raise ValueError(f"Refusing to write unknown candidate status: {value!r}")
    return value


def _num(value: Optional[float]) -> str:
    """Render a float for Cypher, or the literal `null`."""
    return "null" if value is None else repr(float(value))


def _safe_value(value: str) -> str:
    """
    Guard for a non-identifier scalar that still has to be interpolated —
    currently only `tenant_id`.

    Tenant ids are Keycloak realm/organisation identifiers, not free text, so
    they should already be simple tokens; this refuses anything containing a
    quote, backslash, newline or `$` rather than trying to escape it (`$` also
    matters because `_cypher` wraps the query in a `$cypher$` dollar-quoted
    string). Refusing is the right failure mode for a best-effort projection:
    the caller logs and moves on, and nothing about the pipeline breaks.
    """
    if any(ch in value for ch in ("'", "\\", "\n", "\r", "$")):
        raise ValueError(f"Refusing to interpolate unsafe value into AGE Cypher: {value!r}")
    return value


# ──────────────────────────────────────────────────────────────────────────
# Full rebuild
# ──────────────────────────────────────────────────────────────────────────

def _sync_discovery_graph_sync(
    *,
    datasource_id: str,
    tenant_id:     str,
    schema_name:   str,
    columns:       Sequence[dict[str, Any]],
    candidates:    Sequence[dict[str, Any]],
) -> dict[str, int]:
    """
    Rebuild this datasource+schema's slice of the discovery graph from
    scratch: purge, then CREATE every vertex and edge.

    Purge-then-create rather than upsert, because the relational rows are the
    source of truth and a wholesale rebuild is the only projection semantics
    that cannot drift. It also means no `MERGE` on a relationship, which AGE
    supports poorly and only in a directed form.
    """
    ds_id = _uuid_str(datasource_id)
    schema = _safe(schema_name)
    conn = _make_age_conn(_sync_dsn())

    vertices = 0
    edges = 0
    skipped = 0

    try:
        with conn.cursor() as cur:
            # Scoped purge — label-qualified, so the join graph's `Table`
            # vertices in this same AGE graph are untouched.
            cur.execute(_cypher(f"""
                MATCH (c:Column {{
                    datasource_id: '{ds_id}',
                    schema_name:   '{schema}'
                }})
                DETACH DELETE c
            """))

            for col in columns:
                try:
                    table = _safe(col["table_name"])
                    column = _safe(col["column_name"])
                except (ValueError, KeyError):
                    # A quoted identifier that isn't a bare word (spaces, a
                    # leading digit). Skipped rather than escaped: this is a
                    # projection, the relational row is unaffected, and
                    # inventing an escaping scheme for a query language with
                    # no parameter binding is how injection bugs happen.
                    skipped += 1
                    continue
                cur.execute(_cypher(f"""
                    CREATE (:Column {{
                        datasource_id: '{ds_id}',
                        tenant_id:     '{_safe_value(tenant_id)}',
                        schema_name:   '{schema}',
                        table_name:    '{table}',
                        column_name:   '{column}'
                    }})
                """))
                vertices += 1

            for cand in candidates:
                try:
                    a_table = _safe(cand["a_table"])
                    a_column = _safe(cand["a_column"])
                    b_table = _safe(cand["b_table"])
                    b_column = _safe(cand["b_column"])
                    cand_id = _uuid_str(cand["id"])
                    status = _status(cand["status"])
                except (ValueError, KeyError):
                    skipped += 1
                    continue

                # Direction follows the canonical storage order (a -> b). It
                # carries no meaning — the semantic FK direction lives in the
                # relational suggested_from_*/suggested_to_* columns — but AGE
                # requires SOME direction, and a deterministic one keeps the
                # projection reproducible.
                cur.execute(_cypher(f"""
                    MATCH (a:Column {{
                        datasource_id: '{ds_id}', schema_name: '{schema}',
                        table_name: '{a_table}', column_name: '{a_column}'
                    }}),
                    (b:Column {{
                        datasource_id: '{ds_id}', schema_name: '{schema}',
                        table_name: '{b_table}', column_name: '{b_column}'
                    }})
                    CREATE (a)-[:SIMILAR_TO {{
                        candidate_id:   '{cand_id}',
                        status:         '{status}',
                        score:          {_num(cand.get("similarity_score"))},
                        containment_ab: {_num(cand.get("containment_ab"))},
                        containment_ba: {_num(cand.get("containment_ba"))}
                    }}]->(b)
                """))
                edges += 1

        conn.commit()
        return {"vertices": vertices, "edges": edges, "skipped": skipped}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


async def sync_discovery_graph(
    *,
    datasource_id: str,
    tenant_id:     str,
    schema_name:   str,
    columns:       Sequence[dict[str, Any]],
    candidates:    Sequence[dict[str, Any]],
) -> None:
    """
    Rebuild the projection, off the event loop. Never raises.

    Cost note: this issues roughly one statement per column plus one per
    candidate — a few thousand round trips on a large schema, a handful of
    seconds. That is acceptable because it runs ONCE at the end of a discovery
    pass that already took minutes (it embeds every column and value-verifies
    every candidate against the live database), and because nothing waits on
    the result.
    """
    try:
        stats = await asyncio.to_thread(
            _sync_discovery_graph_sync,
            datasource_id=datasource_id,
            tenant_id=tenant_id,
            schema_name=schema_name,
            columns=columns,
            candidates=candidates,
        )
        logger.info(
            "AGE discovery graph synced for ds=%s schema=%s: %s",
            datasource_id, schema_name, stats,
        )
    except Exception as exc:
        logger.warning(
            "AGE discovery graph sync failed (non-fatal — the projection is a "
            "cache, the relational tables are unaffected) for ds=%s schema=%s: %s",
            datasource_id, schema_name, exc,
        )


# ──────────────────────────────────────────────────────────────────────────
# Targeted status update
# ──────────────────────────────────────────────────────────────────────────

def _set_edge_status_sync(*, candidate_id: str, status: str) -> None:
    cand_id = _uuid_str(candidate_id)
    new_status = _status(status)
    conn = _make_age_conn(_sync_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute(_cypher(f"""
                MATCH ()-[r:SIMILAR_TO {{candidate_id: '{cand_id}'}}]-()
                SET r.status = '{new_status}'
            """))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


async def set_edge_status(*, candidate_id: str, status: str) -> None:
    """
    Update one projected edge's status after an approve/reject. Never raises.

    A targeted update rather than a full rebuild: a reviewer clicking through
    a queue would otherwise trigger a whole-schema re-projection per click.
    The projection converges anyway on the next discovery run, so a missed
    update here costs nothing that matters.
    """
    try:
        await asyncio.to_thread(
            _set_edge_status_sync, candidate_id=candidate_id, status=status,
        )
    except Exception as exc:
        logger.warning(
            "AGE discovery edge status update failed (non-fatal) for candidate=%s: %s",
            candidate_id, exc,
        )


# ──────────────────────────────────────────────────────────────────────────
# Purge
# ──────────────────────────────────────────────────────────────────────────

def _purge_discovery_graph_sync(*, datasource_id: str) -> None:
    ds_id = _uuid_str(datasource_id)
    conn = _make_age_conn(_sync_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute(_cypher(f"""
                MATCH (c:Column {{datasource_id: '{ds_id}'}})
                DETACH DELETE c
            """))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


async def purge_discovery_graph(*, datasource_id: str) -> None:
    """
    Drop every projected `Column` vertex (and, via DETACH, its `SIMILAR_TO`
    edges) for one datasource, across all schemas. Never raises.

    Called on a connection repoint alongside the relational purge. Label- and
    datasource-scoped, so the join graph's `Table` vertices — which
    `purge_schema_graph_sync` handles separately — are untouched.
    """
    try:
        await asyncio.to_thread(_purge_discovery_graph_sync, datasource_id=datasource_id)
        logger.info("AGE discovery graph purged for ds=%s", datasource_id)
    except Exception as exc:
        logger.warning(
            "AGE discovery graph purge failed (non-fatal) for ds=%s: %s",
            datasource_id, exc,
        )
