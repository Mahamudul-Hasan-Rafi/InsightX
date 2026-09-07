"""
api/app/modules/knowledge_graph/graph_store.py
──────────────────────────────────────────────
The single persistence seam for the schema-matching discovery pipeline.

REPLACES `neo4j_client.py`. Every stage of the pipeline used to reach Neo4j
through that module's `run_query`/`run_write`; they now reach Postgres through
this one. Keeping one seam is deliberate and unchanged in spirit — retry,
logging or instrumentation still has exactly one place to go.

WHY POSTGRES AT ALL — the short version
───────────────────────────────────────
Neo4j was the only reason this deployment needed a second database, and it was
a HARD requirement (`settings.neo4j_password` had no default). Nothing the
pipeline does actually needs a graph database: every operation here is a
filtered list or a property update, and the one genuinely graph-shaped feature
it used — `db.index.vector.queryNodes` — is a vector index, which pgvector
provides natively and which Apache AGE cannot provide at all.

The tables are `kg_column_embeddings` and `kg_relationship_candidates` (see
`app/db/models/knowledge_graph.py` for the full rationale and
`0012_knowledge_graph_postgres.py` for the DDL). `age_mirror.py` additionally
projects the same data into the Apache AGE graph so the graph SHAPE stays
queryable, but that projection is a cache — never read back by this module.

THREE THINGS THIS FIXES FOR FREE
────────────────────────────────
  1. **Tenant scoping.** Neo4j `:Column` nodes carried no `tenant_id` at all
     (their MERGE key was datasource/schema/table/column), which is why
     `router.py`'s docstring calls the module "tenant-blind by construction"
     and scopes everything at the HTTP boundary. Every query here filters on
     tenant_id as well.
  2. **The cross-store split-brain.** `approve_candidate` used to commit the
     Neo4j status flip immediately while the Postgres INSERT was only
     flushed, so a later failed commit left the two stores disagreeing. Both
     writes are now in the same transaction, committed together by the router.
  3. **Orphan cleanup.** `datasource_id` is a real FK with ON DELETE CASCADE,
     so deleting a datasource can no longer strand discovery rows the way it
     stranded Neo4j nodes.

CONVENTIONS
───────────
* Services flush, routers commit. Nothing here calls `db.commit()`.
* All SQL is raw `text()`, matching how the rest of this package already talks
  to Postgres.
* pgvector literals are bound with `CAST(:vec AS vector)`, never `:vec::vector`
  — see the comment on `_vector_literal`.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Optional, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────
# Canonical pair ordering
# ──────────────────────────────────────────────────────────────────────────

def canonical_pair(
    table_1: str, column_1: str, table_2: str, column_2: str,
) -> tuple[str, str, str, str]:
    """
    Order a column pair so that `(a_table, a_column)` is always the
    lexicographically smaller `(table, column)` tuple.

    This one convention replaces three separate Neo4j idioms:

      * the undirected `MERGE (a)-[r:SIMILAR_TO]-(b)` that collapsed A-B and
        B-A into a single edge — Apache AGE has no undirected MERGE, so this
        had to be solved rather than translated;
      * the `elementId(a) < elementId(b)` filter that the verifier and the
        review queue each had to remember to apply, and that silently
        double-counted if forgotten; and
      * `candidate_generator._load_known_pairs`' direction-agnostic
        `frozenset` key.

    With the order fixed at write time, the UNIQUE constraint on
    `kg_relationship_candidates` enforces one-row-per-pair in the database
    itself, so no query downstream has to think about direction at all.

    Note this is purely a STORAGE order. The verifier's semantic direction —
    which side is the foreign key — is carried separately in the
    `suggested_from_*` / `suggested_to_*` columns and is unaffected.
    """
    if (table_1, column_1) <= (table_2, column_2):
        return table_1, column_1, table_2, column_2
    return table_2, column_2, table_1, column_1


def _vector_literal(vector: Sequence[float]) -> str:
    """
    Render an embedding as the pgvector text literal `"[0.1,0.2,...]"`.

    Same format `context_builder.py` builds for `m3_table_embeddings`. It is
    always bound through `CAST(:param AS vector)` rather than `:param::vector`
    — asyncpg parses `::` casts itself and mis-infers the parameter type,
    which is a trap this codebase has already hit once on the M3 side.
    """
    return "[" + ",".join(str(v) for v in vector) + "]"


# ──────────────────────────────────────────────────────────────────────────
# Health
# ──────────────────────────────────────────────────────────────────────────

async def backend_available(db: AsyncSession) -> bool:
    """
    Whether the discovery backend can actually serve a request: pgvector
    installed and both tables present.

    Replaces `neo4j_client.verify_connectivity()`. Never raises — callers
    (the public `/health` route) degrade gracefully.

    Deliberately does NOT check Apache AGE. The AGE projection is a cache; a
    deployment without it runs discovery, review and approval perfectly well.
    Reporting the pipeline as unhealthy because an optional projection is
    missing would be a false alarm.
    """
    try:
        row = await db.execute(text("""
            SELECT
                (SELECT COUNT(*) FROM pg_extension WHERE extname = 'vector')     AS has_vector,
                (SELECT COUNT(*) FROM information_schema.tables
                  WHERE table_name IN ('kg_column_embeddings',
                                       'kg_relationship_candidates'))            AS has_tables
        """))
        rec = row.mappings().first()
        return bool(rec) and rec["has_vector"] >= 1 and rec["has_tables"] == 2
    except Exception:
        logger.warning("Knowledge-graph backend health check failed", exc_info=True)
        return False


# ──────────────────────────────────────────────────────────────────────────
# Stage 0 — column embeddings
# ──────────────────────────────────────────────────────────────────────────

async def upsert_column_embedding(
    *,
    datasource_id: str,
    tenant_id:     str,
    schema_name:   str,
    table_name:    str,
    column_name:   str,
    annotation:    Optional[str],
    embedded_text: str,
    embedding:     Sequence[float],
    db:            AsyncSession,
) -> None:
    """
    Insert-or-update one column's embedding.

    The ON CONFLICT target is the natural identity of a column within a
    datasource+tenant+schema — the same key the Neo4j `MERGE (c:Column {...})`
    used, plus tenant_id. Re-running discovery after annotations were edited
    must refresh the row, not duplicate it.

    `column_annotation_id` is resolved by sub-select rather than passed in: it
    is an opportunistic soft link (migration 0010's convention) and a miss is
    a normal state, not an error, so there is nothing for the caller to handle.
    """
    await db.execute(
        text("""
            INSERT INTO kg_column_embeddings
                (datasource_id, tenant_id, schema_name, table_name, column_name,
                 annotation, embedded_text, embedding, column_annotation_id)
            VALUES
                (:ds_id, :tid, :schema, :tname, :cname,
                 :annotation, :etext, CAST(:vec AS vector),
                 (SELECT id FROM column_annotations
                   WHERE datasource_id = :ds_id_lookup
                     AND tenant_id     = :tid_lookup
                     AND schema_name   = :schema_lookup
                     AND table_name    = :tname_lookup
                     AND column_name   = :cname_lookup
                   LIMIT 1))
            ON CONFLICT (datasource_id, tenant_id, schema_name, table_name, column_name)
            DO UPDATE SET
                annotation           = EXCLUDED.annotation,
                embedded_text        = EXCLUDED.embedded_text,
                embedding            = EXCLUDED.embedding,
                column_annotation_id = EXCLUDED.column_annotation_id,
                indexed_at           = NOW()
        """),
        {
            "ds_id": datasource_id, "tid": tenant_id, "schema": schema_name,
            "tname": table_name, "cname": column_name,
            "annotation": annotation,
            "etext": embedded_text,
            "vec": _vector_literal(embedding),
            # The same five values again under DIFFERENT names. asyncpg infers
            # a type per parameter from where it appears; the INSERT column
            # list and the sub-select's WHERE can infer different types for the
            # same placeholder (varchar vs text), and asyncpg then fails rather
            # than picking one. Duplicating under separate names is the fix
            # already applied for the same reason in context_builder.py.
            "ds_id_lookup": datasource_id, "tid_lookup": tenant_id,
            "schema_lookup": schema_name, "tname_lookup": table_name,
            "cname_lookup": column_name,
        },
    )


async def purge_columns_for_schema(
    *, datasource_id: str, tenant_id: str, schema_name: str, db: AsyncSession,
) -> int:
    """
    Delete embeddings for columns that are no longer annotated.

    Called at the end of an embedding pass with the set of columns that WERE
    embedded, so a column whose annotation was cleared stops influencing
    candidate generation. Neo4j had no equivalent — its `MERGE` had no delete
    path at all, which is the same class of staleness bug
    `context_builder.index_schema` had to fix with explicit eviction.
    """
    result = await db.execute(
        text("""
            DELETE FROM kg_column_embeddings
             WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
        """),
        {"ds_id": datasource_id, "tid": tenant_id, "schema": schema_name},
    )
    return result.rowcount or 0


async def delete_columns_not_in(
    *,
    datasource_id: str,
    tenant_id:     str,
    schema_name:   str,
    keep:          Sequence[tuple[str, str]],
    db:            AsyncSession,
) -> int:
    """
    Evict embeddings for any column of this schema that is NOT in `keep`
    (a list of `(table_name, column_name)` tuples that were just embedded).

    Without this, un-annotating a column would leave its embedding behind and
    it would keep generating candidates forever — exactly the stale-embedding
    problem `context_builder` hit with `m3_table_embeddings` for dropped
    tables. `keep` empty means "nothing survived", and every row for the
    schema is removed.
    """
    if not keep:
        return await purge_columns_for_schema(
            datasource_id=datasource_id, tenant_id=tenant_id,
            schema_name=schema_name, db=db,
        )

    # The pair is matched as TWO PARALLEL ARRAYS zipped by `unnest`, not as a
    # concatenated "table<sep>column" key.
    #
    # An earlier version joined the two names with a NUL byte and compared
    # against `table_name || chr(0) || column_name`. That cannot work:
    # PostgreSQL text can hold any byte EXCEPT NUL, so both the literal in the
    # bound array and `chr(0)` itself are rejected with
    # 'invalid byte sequence for encoding "UTF8": 0x00'. It failed on the first
    # real discovery run.
    #
    # Picking a different separator (chr(1), say) would work but would still be
    # a guess about which characters cannot appear in a customer's identifier —
    # and quoted identifiers can contain very nearly anything. Zipping two
    # arrays compares the two names as two values, so no character is special
    # and no escaping question arises. The statement stays fixed-shape and
    # fully bound, which is what ruled out a per-call `VALUES` list.
    keep_tables  = [t for t, _ in keep]
    keep_columns = [c for _, c in keep]
    result = await db.execute(
        text("""
            DELETE FROM kg_column_embeddings k
             WHERE k.datasource_id = :ds_id
               AND k.tenant_id     = :tid
               AND k.schema_name   = :schema
               AND NOT EXISTS (
                     SELECT 1
                       FROM unnest(CAST(:keep_tables AS text[]),
                                   CAST(:keep_columns AS text[])) AS kept(t_name, c_name)
                      WHERE kept.t_name = k.table_name
                        AND kept.c_name = k.column_name
               )
        """),
        {
            "ds_id": datasource_id, "tid": tenant_id, "schema": schema_name,
            "keep_tables": keep_tables, "keep_columns": keep_columns,
        },
    )
    return result.rowcount or 0


# ──────────────────────────────────────────────────────────────────────────
# Stage 1 — nearest-neighbour search
# ──────────────────────────────────────────────────────────────────────────

async def find_similar_columns(
    *,
    datasource_id: str,
    tenant_id:     str,
    schema_name:   str,
    top_k:         int,
    threshold:     float,
    db:            AsyncSession,
) -> list[dict[str, Any]]:
    """
    For every embedded column in this datasource+schema, return its top-`top_k`
    nearest neighbours on OTHER tables scoring at least `threshold`.

    Replaces the per-column
    `CALL db.index.vector.queryNodes('column_embeddings', $k, $embedding)` loop
    — one round trip instead of one per column, via `CROSS JOIN LATERAL`.

    ONE DELIBERATE SEMANTIC CHANGE, worth knowing before comparing run
    statistics against an old Neo4j run: Neo4j's vector index took the global
    top-K and only THEN filtered out same-table hits (hence the old `k + 1`
    "headroom" hack), so a column whose nearest neighbours were mostly its own
    table's columns could silently yield far fewer than K usable candidates.
    The LATERAL below applies `c.table_name <> src.table_name` INSIDE the
    ranking, so K genuinely means K. Expect the same columns embedded and
    equal-or-slightly-MORE candidates than the equivalent Neo4j run; a large
    divergence means something else is wrong.

    On index usage: with the scoping predicates in the WHERE clause, Postgres
    may choose a sequential scan over the HNSW index. That is fine and in fact
    preferable here — HNSW is approximate, a seq scan is exact, and one
    datasource+schema holds hundreds to a few thousand annotated columns, not
    millions. The index exists for headroom, not because this query needs it.
    """
    result = await db.execute(
        text("""
            SELECT src.table_name  AS src_table,
                   src.column_name AS src_column,
                   nb.table_name   AS nb_table,
                   nb.column_name  AS nb_column,
                   nb.score        AS score
              FROM kg_column_embeddings src
              CROSS JOIN LATERAL (
                    SELECT c.table_name,
                           c.column_name,
                           1 - (c.embedding <=> src.embedding) AS score
                      FROM kg_column_embeddings c
                     WHERE c.datasource_id = src.datasource_id
                       AND c.tenant_id     = src.tenant_id
                       AND c.schema_name   = src.schema_name
                       AND c.table_name   <> src.table_name
                     ORDER BY c.embedding <=> src.embedding
                     LIMIT :k
              ) nb
             WHERE src.datasource_id = :ds_id
               AND src.tenant_id     = :tid
               AND src.schema_name   = :schema
               AND nb.score >= :threshold
        """),
        {
            "ds_id": datasource_id, "tid": tenant_id, "schema": schema_name,
            "k": top_k, "threshold": threshold,
        },
    )
    return [dict(r) for r in result.mappings().all()]


async def upsert_candidate(
    *,
    datasource_id: str,
    tenant_id:     str,
    schema_name:   str,
    a_table:       str,
    a_column:      str,
    b_table:       str,
    b_column:      str,
    similarity:    float,
    db:            AsyncSession,
) -> None:
    """
    Insert-or-update one candidate pair. Endpoints must already be in
    canonical order (see `canonical_pair`).

    THE ON CONFLICT CLAUSE MUST NOT TOUCH `status`. That is the direct
    translation of Neo4j's `SET r.score = $score, r.status = coalesce(r.status,
    'candidate')`: re-running discovery refreshes the similarity score but must
    never resurrect a pair a human already rejected, or reset a verified pair
    back to unverified. Adding `status = 'candidate'` here would silently
    re-queue every previously-decided pair on the next run.
    """
    await db.execute(
        text("""
            INSERT INTO kg_relationship_candidates
                (datasource_id, tenant_id, schema_name,
                 a_table, a_column, b_table, b_column,
                 similarity_score, status)
            VALUES
                (:ds_id, :tid, :schema, :at, :ac, :bt, :bc, :score, 'candidate')
            ON CONFLICT (datasource_id, tenant_id, schema_name,
                         a_table, a_column, b_table, b_column)
            DO UPDATE SET
                similarity_score = EXCLUDED.similarity_score,
                updated_at       = NOW()
        """),
        {
            "ds_id": datasource_id, "tid": tenant_id, "schema": schema_name,
            "at": a_table, "ac": a_column, "bt": b_table, "bc": b_column,
            "score": similarity,
        },
    )


# ──────────────────────────────────────────────────────────────────────────
# Stage 2 — containment verification
# ──────────────────────────────────────────────────────────────────────────

async def list_unverified_candidates(
    *, datasource_id: str, tenant_id: str, schema_name: str, db: AsyncSession,
) -> list[dict[str, Any]]:
    """
    Every pair still awaiting containment verification.

    The Neo4j equivalent needed `WHERE ... AND elementId(a) < elementId(b)` to
    avoid seeing each undirected edge twice; canonical storage order makes that
    filter unnecessary here — one row IS one pair.
    """
    result = await db.execute(
        text("""
            SELECT id, a_table, a_column, b_table, b_column
              FROM kg_relationship_candidates
             WHERE datasource_id = :ds_id AND tenant_id = :tid
               AND schema_name = :schema AND status = 'candidate'
             ORDER BY similarity_score DESC
        """),
        {"ds_id": datasource_id, "tid": tenant_id, "schema": schema_name},
    )
    return [dict(r) for r in result.mappings().all()]


async def record_verification(
    *,
    candidate_id: uuid.UUID | str,
    containment_ab: float,
    containment_ba: float,
    containment_ab_lower: float,
    containment_ba_lower: float,
    is_exact_ab: bool,
    is_exact_ba: bool,
    population_size_ab: Optional[int],
    population_size_ba: Optional[int],
    status: str,
    suggested_from_table: str,
    suggested_from_column: str,
    suggested_to_table: str,
    suggested_to_column: str,
    db: AsyncSession,
) -> None:
    """Write one pair's full containment result and resulting status."""
    await db.execute(
        text("""
            UPDATE kg_relationship_candidates
               SET containment_ab        = :c_ab,
                   containment_ba        = :c_ba,
                   containment_ab_lower  = :c_ab_lower,
                   containment_ba_lower  = :c_ba_lower,
                   is_exact_ab           = :exact_ab,
                   is_exact_ba           = :exact_ba,
                   population_size_ab    = :pop_ab,
                   population_size_ba    = :pop_ba,
                   status                = :status,
                   suggested_from_table  = :ft,
                   suggested_from_column = :fc,
                   suggested_to_table    = :tt,
                   suggested_to_column   = :tc,
                   updated_at            = NOW()
             WHERE id = :id
        """),
        {
            "id": str(candidate_id),
            "c_ab": containment_ab, "c_ba": containment_ba,
            "c_ab_lower": containment_ab_lower, "c_ba_lower": containment_ba_lower,
            "exact_ab": is_exact_ab, "exact_ba": is_exact_ba,
            "pop_ab": population_size_ab, "pop_ba": population_size_ba,
            "status": status,
            "ft": suggested_from_table, "fc": suggested_from_column,
            "tt": suggested_to_table,   "tc": suggested_to_column,
        },
    )


async def mark_lob_incompatible(
    *, candidate_id: uuid.UUID | str, reason: str, db: AsyncSession,
) -> None:
    """
    Permanently rule a pair out because its column type cannot support
    `DISTINCT` at all (Oracle CLOB/BLOB, PostgreSQL `json`).

    A separate status from `rejected_low_containment` because it is a
    structural fact about the type, not a measurement — future runs skip it
    instead of re-issuing the same permanently-broken query. The status name
    is carried over verbatim from the Neo4j edge property for continuity with
    the existing logs and docs.
    """
    await db.execute(
        text("""
            UPDATE kg_relationship_candidates
               SET status           = 'rejected_lob_incompatible',
                   rejection_reason = :reason,
                   updated_at       = NOW()
             WHERE id = :id
        """),
        {"id": str(candidate_id), "reason": reason[:250]},
    )


# ──────────────────────────────────────────────────────────────────────────
# Review queue
# ──────────────────────────────────────────────────────────────────────────

def _search_clause(search: Optional[str]) -> str:
    """
    SQL fragment restricting the queue to candidates whose table/column names
    match `search`, case-insensitively. Empty string when there is no term, so
    the unfiltered query is unchanged.

    Scoped to the four `suggested_*` identifier columns ONLY — deliberately
    not the annotation prose. A reviewer searching this queue has a specific
    table or column in mind; matching descriptions would surface rows whose
    visible identifiers don't contain the term, which reads as a bug.
    """
    if not search or not search.strip():
        return ""
    return """
       AND (c.suggested_from_table  ILIKE :search
         OR c.suggested_from_column ILIKE :search
         OR c.suggested_to_table    ILIKE :search
         OR c.suggested_to_column   ILIKE :search)
    """


async def list_review_queue(
    *,
    datasource_id: str,
    tenant_id:     str,
    schema_name:   str,
    limit:         int,
    offset:        int,
    search:        Optional[str],
    db:            AsyncSession,
) -> tuple[list[dict[str, Any]], int]:
    """
    One page of `verified` candidates plus the TOTAL matching count.

    Ranked by combined containment then similarity — strongest evidence first,
    so a reviewer working top-down meets the easiest calls early.

    `search` is applied to BOTH queries, not just the page: filtering only the
    page would leave the total reporting the unfiltered count, so the pager
    would offer pages that render empty and "Showing X-Y of Z" would contradict
    what is on screen.

    The two LEFT JOINs pull each side's annotation text. LEFT, not INNER: an
    embedding row could have been evicted between verification and review (the
    annotation was cleared), and losing the whole candidate from the queue
    because its description is missing would be the wrong trade — the reviewer
    can still judge it from the identifiers and the containment figures.
    """
    where_search = _search_clause(search)
    params: dict[str, Any] = {
        "ds_id": datasource_id, "tid": tenant_id, "schema": schema_name,
    }
    if where_search:
        params["search"] = f"%{search.strip()}%"

    count_row = await db.execute(
        text(f"""
            SELECT COUNT(*) AS total
              FROM kg_relationship_candidates c
             WHERE c.datasource_id = :ds_id AND c.tenant_id = :tid
               AND c.schema_name = :schema AND c.status = 'verified'
               {where_search}
        """),
        params,
    )
    total = int(count_row.scalar() or 0)

    page_params = dict(params, limit=limit, offset=offset)
    result = await db.execute(
        text(f"""
            SELECT c.id                    AS candidate_id,
                   c.suggested_from_table  AS from_table,
                   c.suggested_from_column AS from_column,
                   c.suggested_to_table    AS to_table,
                   c.suggested_to_column   AS to_column,
                   c.a_table, c.a_column, ea.annotation AS a_annotation,
                   c.b_table, c.b_column, eb.annotation AS b_annotation,
                   c.similarity_score,
                   c.containment_ab, c.containment_ba,
                   c.containment_ab_lower, c.containment_ba_lower,
                   c.is_exact_ab, c.is_exact_ba,
                   c.population_size_ab, c.population_size_ba
              FROM kg_relationship_candidates c
              LEFT JOIN kg_column_embeddings ea
                     ON ea.datasource_id = c.datasource_id
                    AND ea.tenant_id     = c.tenant_id
                    AND ea.schema_name   = c.schema_name
                    AND ea.table_name    = c.a_table
                    AND ea.column_name   = c.a_column
              LEFT JOIN kg_column_embeddings eb
                     ON eb.datasource_id = c.datasource_id
                    AND eb.tenant_id     = c.tenant_id
                    AND eb.schema_name   = c.schema_name
                    AND eb.table_name    = c.b_table
                    AND eb.column_name   = c.b_column
             WHERE c.datasource_id = :ds_id AND c.tenant_id = :tid
               AND c.schema_name = :schema AND c.status = 'verified'
               {where_search}
             ORDER BY (COALESCE(c.containment_ab, 0) + COALESCE(c.containment_ba, 0)) DESC,
                      c.similarity_score DESC,
                      c.id
             LIMIT :limit OFFSET :offset
        """),
        page_params,
    )
    return [dict(r) for r in result.mappings().all()], total


# ──────────────────────────────────────────────────────────────────────────
# Review decisions
# ──────────────────────────────────────────────────────────────────────────

async def get_candidate_scoped(
    *,
    candidate_id:  str,
    datasource_id: str,
    tenant_id:     str,
    schema_name:   str,
    statuses:      Sequence[str],
    db:            AsyncSession,
) -> Optional[dict[str, Any]]:
    """
    Fetch one candidate, but ONLY if it belongs to this datasource, tenant and
    schema and currently holds one of `statuses`. Returns None otherwise.

    The scoping is the security check, not a convenience: without it any
    authenticated caller could approve or reject another datasource's candidate
    by guessing an id, and — because the approve INSERT uses the URL's
    datasource_id rather than anything derived from the row — actually
    mis-materialize it into their own tenant's `table_relationships`. Neo4j
    element ids were not scoped to anything, which is precisely why the old
    code had to bolt this check onto every query by hand.

    A malformed (non-UUID) id returns None rather than raising, so a stale or
    hand-typed id 404s like any other miss instead of 500ing.
    """
    try:
        parsed = uuid.UUID(str(candidate_id))
    except (ValueError, AttributeError, TypeError):
        return None

    result = await db.execute(
        text("""
            SELECT id, status,
                   a_table, a_column, b_table, b_column,
                   suggested_from_table, suggested_from_column,
                   suggested_to_table, suggested_to_column
              FROM kg_relationship_candidates
             WHERE id = :id
               AND datasource_id = :ds_id
               AND tenant_id     = :tid
               AND schema_name   = :schema
               AND status = ANY(:statuses)
        """),
        {
            "id": str(parsed), "ds_id": datasource_id, "tid": tenant_id,
            "schema": schema_name, "statuses": list(statuses),
        },
    )
    row = result.mappings().first()
    return dict(row) if row else None


async def set_candidate_status(
    *, candidate_id: uuid.UUID | str, status: str, db: AsyncSession,
) -> None:
    """Flip one candidate's review status."""
    await db.execute(
        text("""
            UPDATE kg_relationship_candidates
               SET status = :status, updated_at = NOW()
             WHERE id = :id
        """),
        {"id": str(candidate_id), "status": status},
    )


# ──────────────────────────────────────────────────────────────────────────
# Purge
# ──────────────────────────────────────────────────────────────────────────

async def purge_datasource(*, datasource_id: str, db: AsyncSession) -> int:
    """
    Delete every embedding and candidate for one datasource.

    Called when a datasource is REPOINTED at a different database
    (`datasources.service._purge_stale_graphs`). A repoint is not a delete, so
    the ON DELETE CASCADE FKs never fire and this has to be explicit.

    The reasoning is the same one `neo4j_client.purge_datasource_columns`
    documented, and it is the stronger half of the argument: the embeddings
    were generated from the OLD database's annotations, and the containment
    ratios were MEASURED against the old database's actual rows. A reviewer
    would see "97% containment, exact" on a candidate whose numbers came from
    a database this datasource no longer points at. Stale is one thing;
    confidently wrong is worse.

    Returns the number of embedding rows removed. Candidates are deleted too;
    the count is reported for the embeddings because that is the figure the
    old Neo4j purge returned and the log line callers already expect.
    """
    await db.execute(
        text("DELETE FROM kg_relationship_candidates WHERE datasource_id = :ds_id"),
        {"ds_id": datasource_id},
    )
    result = await db.execute(
        text("DELETE FROM kg_column_embeddings WHERE datasource_id = :ds_id"),
        {"ds_id": datasource_id},
    )
    return result.rowcount or 0
