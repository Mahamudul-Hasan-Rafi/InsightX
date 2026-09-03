"""
api/app/modules/knowledge_graph/service.py
──────────────────────────────────────────────
Orchestrates the full schema-matching pipeline and handles the human
review workflow's terminal actions (approve -> materialize, reject ->
discard). This is the only module in the package that touches
table_relationships — every other module works exclusively in Neo4j.
"""

import logging
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import AsyncSessionLocal
from app.modules.knowledge_graph import candidate_generator, column_embedder, containment_verifier
from app.modules.knowledge_graph.neo4j_client import run_query, run_write

logger = logging.getLogger(__name__)


async def run_discovery(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    Run the full pipeline end to end: embed columns -> generate candidates
    -> verify against live data. Stops short of materialization — nothing
    written here reaches table_relationships until a human approves it via
    approve_candidate() below.

    Safe to re-run: column embedding upserts (MERGE), candidate generation
    upserts (MERGE), and verification overwrites status/containment on
    existing edges rather than duplicating them.
    """
    columns_embedded = await column_embedder.embed_and_load_columns(
        datasource_id, schema_name, tenant_id, db,
    )
    if columns_embedded == 0:
        return {
            "datasource_id": datasource_id, "schema_name": schema_name,
            "columns_embedded": 0, "candidates_found": 0,
            "checked": 0, "promoted": 0, "rejected": 0, "errors": 0,
        }

    candidates_found = await candidate_generator.generate_candidates(
        datasource_id, schema_name, tenant_id, db,
    )

    verify_result = await containment_verifier.verify_all_candidates(
        datasource_id, schema_name, tenant_id, db,
    )

    return {
        "datasource_id":    datasource_id,
        "schema_name":      schema_name,
        "columns_embedded": columns_embedded,
        "candidates_found": candidates_found,
        **verify_result,
    }


async def list_review_queue(
    datasource_id: str,
    schema_name:   str,
    limit:         int = 10,
    offset:        int = 0,
) -> tuple[list[dict], int]:
    """
    Return one page of 'verified' (containment-passed, awaiting human
    decision) candidates, ranked by containment then similarity —
    strongest evidence first, so a reviewer working top-down sees the
    easiest calls early.

    Server-side paginated via Cypher SKIP/LIMIT rather than fetching the
    whole queue and slicing client-side — a schema with hundreds of
    verified candidates would otherwise transfer the full JSON payload on
    every SWR re-fetch (e.g. after each approve/reject), even though only
    one page is ever rendered at once.

    Returns (items_for_this_page, total_count_across_all_pages) — the
    total is a separate COUNT query so the caller can compute page count
    without pulling every row.
    """
    count_rows = await run_query(
        """
        MATCH (a:Column {datasource_id: $ds_id, schema_name: $schema})
              -[r:SIMILAR_TO {status: 'verified'}]-(b:Column)
        WHERE elementId(a) < elementId(b)
        RETURN count(r) AS total
        """,
        ds_id=datasource_id, schema=schema_name,
    )
    total = count_rows[0]["total"] if count_rows else 0

    rows = await run_query(
        """
        MATCH (a:Column {datasource_id: $ds_id, schema_name: $schema})
              -[r:SIMILAR_TO {status: 'verified'}]-(b:Column)
        WHERE elementId(a) < elementId(b)
        RETURN elementId(r) AS candidate_id,
               r.suggested_from_table  AS from_table,
               r.suggested_from_column AS from_column,
               r.suggested_to_table    AS to_table,
               r.suggested_to_column   AS to_column,
               a.table_name AS a_table, a.column_name AS a_col, a.annotation AS a_annotation,
               b.table_name AS b_table, b.column_name AS b_col, b.annotation AS b_annotation,
               r.score AS similarity_score,
               r.containment_ab       AS containment_ab,
               r.containment_ba       AS containment_ba,
               r.containment_ab_lower AS containment_ab_lower,
               r.containment_ba_lower AS containment_ba_lower,
               r.is_exact_ab          AS is_exact_ab,
               r.is_exact_ba          AS is_exact_ba,
               r.population_size_ab   AS population_size_ab,
               r.population_size_ba   AS population_size_ba
        ORDER BY (r.containment_ab + r.containment_ba) DESC, r.score DESC
        SKIP $offset LIMIT $limit
        """,
        ds_id=datasource_id, schema=schema_name, offset=offset, limit=limit,
    )

    items = []
    for r in rows:
        # Attribute from/to annotations by full (table, column) identity,
        # NOT by column name alone. Two different tables can share a
        # column name (e.g. both have `id` or `code`), and a name-only
        # comparison would silently swap the annotation blocks in those
        # cases — always the wrong direction, easy to miss in review.
        a_is_from = (r["a_table"] == r["from_table"] and r["a_col"] == r["from_column"])
        from_annot = r["a_annotation"] if a_is_from else r["b_annotation"]
        to_annot   = r["b_annotation"] if a_is_from else r["a_annotation"]
        items.append({
            "candidate_id":         r["candidate_id"],
            "from_table":           r["from_table"],
            "from_column":          r["from_column"],
            "to_table":             r["to_table"],
            "to_column":            r["to_column"],
            "from_annotation":      from_annot,
            "to_annotation":        to_annot,
            "similarity_score":     r["similarity_score"],
            # Raw a↔b direction stored on the Neo4j edge — the UI labels
            # these literally as "Contains A→B" / "Contains B→A" pills,
            # not "from→to" / "to→from". *_lower / is_exact_* / population
            # fields default to None on edges written by v1 (pre-sampling
            # upgrade) — the frontend treats a null is_exact as "exact"
            # for backward compatibility so those old edges still render.
            "containment_ab":       r["containment_ab"],
            "containment_ba":       r["containment_ba"],
            "containment_ab_lower": r.get("containment_ab_lower"),
            "containment_ba_lower": r.get("containment_ba_lower"),
            "is_exact_ab":          r.get("is_exact_ab"),
            "is_exact_ba":          r.get("is_exact_ba"),
            "population_size_ab":   r.get("population_size_ab"),
            "population_size_ba":   r.get("population_size_ba"),
        })
    return items, total


async def approve_candidate(
    candidate_id:  str,
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> tuple[str, bool]:
    """
    Materialize an approved candidate into table_relationships, exactly as
    a manually-added M2 relationship would be — the existing pipeline
    (AGE graph rebuild scheduled by the router as a BackgroundTask after
    this returns, plus SQL-generation join hints picked up on the next
    context build) sees it as identical to any other row in that table
    except for its provenance marker.

    Returns a tuple of (detail, inserted):
      - detail    — short human-readable string for the API response
                    ("Written to table_relationships." on first approval,
                    "Already promoted — no duplicate row created." on
                    re-approval).
      - inserted  — True iff a NEW row was written into
                    table_relationships. The router uses this to decide
                    whether to fire the background AGE-graph rebuild —
                    skipping it on re-approvals avoids piling up
                    redundant no-op rebuilds when a reviewer clicks
                    Approve on something already materialized.

    Refuses to approve edges whose status is not 'verified' — a client
    passing a candidate_id for a 'candidate' (never verified) or
    'rejected_low_containment' edge gets a ValueError, mapped to HTTP 404
    by the router. Prevents an accidental approval from silently writing
    NULLs into table_relationships when suggested_from_table/column are
    unset on a still-candidate edge.

    Also refuses to approve an edge whose Column endpoints don't belong to
    `datasource_id`/`schema_name` — the MATCH below constrains on the `a`
    endpoint's datasource_id/schema_name, which candidate_generator only
    ever creates edges within (both endpoints of a SIMILAR_TO edge always
    share the same datasource+schema), so this is equivalent to checking
    both. Without this, any authenticated user could approve — and,
    because the INSERT below uses the URL's datasource_id/schema_name
    rather than anything derived from the edge, actually mismaterialize —
    a candidate belonging to a datasource they have no access to.
    """
    rows = await run_query(
        """
        MATCH (a:Column {datasource_id: $ds_id, schema_name: $schema})-[r:SIMILAR_TO]-(b:Column)
        WHERE elementId(r) = $id
          AND r.status IN ['verified', 'approved']
        RETURN r.suggested_from_table AS from_table, r.suggested_from_column AS from_column,
               r.suggested_to_table AS to_table, r.suggested_to_column AS to_column
        """,
        id=candidate_id, ds_id=datasource_id, schema=schema_name,
    )
    if not rows:
        raise ValueError(
            f"Candidate {candidate_id} not found for datasource {datasource_id} "
            f"schema {schema_name}, or not in 'verified' status "
            "(only value-overlap-verified candidates can be approved)."
        )
    c = rows[0]

    # Duplicate-safety pre-check. The table_relationships schema (migration
    # 002) has no unique constraint on (datasource_id, schema, from_table,
    # from_column, to_table, to_column), so an unqualified ON CONFLICT DO
    # NOTHING would only trigger on the PK — a fresh UUID — and never
    # actually prevent duplicates from re-approvals. Explicit SELECT first.
    exists = await db.execute(
        text("""
            SELECT 1 FROM table_relationships
            WHERE datasource_id = :ds_id AND tenant_id = :tid
              AND schema_name = :schema
              AND from_table  = :ft AND from_column = :fc
              AND to_table    = :tt AND to_column   = :tc
            LIMIT 1
        """),
        {
            "ds_id": datasource_id, "tid": tenant_id, "schema": schema_name,
            "ft": c["from_table"], "fc": c["from_column"],
            "tt": c["to_table"],   "tc": c["to_column"],
        },
    )

    if exists.first() is not None:
        # Idempotent re-approve: still flip the Neo4j edge to 'approved' so
        # it stays out of the review queue, but don't add another row.
        await run_write(
            "MATCH ()-[r:SIMILAR_TO]-() WHERE elementId(r) = $id SET r.status = 'approved'",
            id=candidate_id,
        )
        logger.info(
            "Approve candidate %s: row already exists in table_relationships (%s.%s = %s.%s); "
            "skipping insert.",
            candidate_id, c["from_table"], c["from_column"], c["to_table"], c["to_column"],
        )
        return "Already promoted — no duplicate row created.", False

    # Best-effort soft-link lookup — a table_annotations row may or may not
    # exist yet for either side; a miss is left NULL, never an error (see
    # 0010_add_datasource_foreign_keys.py's docstring for why this is
    # deliberately non-enforced).
    annotation_ids = await db.execute(
        text("""
            SELECT table_name, id FROM table_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
              AND table_name IN (:from_table, :to_table)
        """),
        {
            "ds_id": datasource_id, "tid": tenant_id, "schema": schema_name,
            "from_table": c["from_table"], "to_table": c["to_table"],
        },
    )
    ids_by_name = {row.table_name: row.id for row in annotation_ids}

    await db.execute(
        text("""
            INSERT INTO table_relationships
                (id, datasource_id, tenant_id, schema_name,
                 from_table, from_column, to_table, to_column,
                 relationship_type, is_discovered, discovery_method,
                 from_table_annotation_id, to_table_annotation_id)
            VALUES
                (:id, :ds_id, :tid, :schema,
                 :from_table, :from_column, :to_table, :to_column,
                 'many-to-one', true, 'value_overlap_verified',
                 :from_table_annotation_id, :to_table_annotation_id)
        """),
        {
            "id": str(uuid.uuid4()), "ds_id": datasource_id, "tid": tenant_id,
            "schema": schema_name,
            "from_table": c["from_table"], "from_column": c["from_column"],
            "to_table":   c["to_table"],   "to_column":   c["to_column"],
            "from_table_annotation_id": ids_by_name.get(c["from_table"]),
            "to_table_annotation_id":   ids_by_name.get(c["to_table"]),
        },
    )
    await db.flush()

    # NOTE ON ORDERING — this write commits to Neo4j immediately, while the
    # Postgres INSERT above is only FLUSHED (the router owns the commit, per
    # this codebase's services-flush/routers-commit convention). So if the
    # request's commit later fails, Neo4j says 'approved' while
    # table_relationships has no row.
    #
    # That used to strand the candidate permanently: 'approved' matches none of
    # the queries that could resurface it — list_review_queue needs 'verified',
    # verify_all_candidates needs 'candidate', and this function's own lookup
    # needed 'verified' — so a retry 404'd and only hand-editing Neo4j could
    # recover it. The lookup above now also accepts 'approved', which makes
    # approve idempotent and self-healing: a retry re-runs the INSERT (the
    # duplicate pre-check above returns "Already promoted" if the row did land)
    # and converges. Deliberately fixed by making the operation replayable
    # rather than by committing here, which would break the transaction
    # convention and take the commit decision away from the router.
    await run_write(
        "MATCH ()-[r:SIMILAR_TO]-() WHERE elementId(r) = $id SET r.status = 'approved'",
        id=candidate_id,
    )
    logger.info(
        "Approved candidate %s -> materialized %s.%s = %s.%s into table_relationships",
        candidate_id, c["from_table"], c["from_column"], c["to_table"], c["to_column"],
    )
    return "Written to table_relationships.", True


async def rebuild_age_graph_after_approve(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
) -> None:
    """
    Fire-and-forget BackgroundTask registered by the router after each
    successful approve. Rebuilds the Apache AGE live-path schema graph
    from the current contents of table_relationships (which now includes
    the just-approved row) so the M3 SQL-generation pipeline picks up
    the new relationship on its next `/index` or auto-index.

    Rebuild vs. surgical add-edge:
      The AGE rebuild logic (context_builder._build_age_graph) is
      MERGE-based and re-runs against every row currently in
      table_relationships for this datasource+schema. That's more work
      than a single-edge INSERT would be, but the rebuild path is:
        (a) the ONLY place AGE state is derived from table_relationships,
            so there's no risk of the two graphs drifting apart, and
        (b) fast enough that we don't need a specialised add-edge path —
            the graph per datasource+schema is small (tens of tables,
            hundreds of edges), MERGE on a warm graph is a no-op for
            unchanged edges.

    Same pattern as annotations/router.py::_reindex_table_after_annotation_save:
    fresh AsyncSessionLocal() because the request session was already
    closed when the response returned. Failure is logged and swallowed
    — the approve DB row is already committed; a broken AGE rebuild is
    a stale-cache issue that resolves itself on the next explicit
    /index or the next successful approve.
    """
    from app.modules.nl_query.context_builder import _build_age_graph

    async with AsyncSessionLocal() as db:
        try:
            ds_uuid = uuid.UUID(datasource_id)
            status = await _build_age_graph(ds_uuid, tenant_id, schema_name, db)
            logger.info(
                "AGE graph auto-rebuilt after approve — ds=%s schema=%s: %s",
                datasource_id, schema_name, status,
            )
        except Exception as exc:
            # Non-fatal — the DB row is already committed. Log and move on;
            # the next explicit /index rebuild will re-sync AGE.
            logger.warning(
                "AGE graph auto-rebuild after approve failed (non-fatal) — "
                "ds=%s schema=%s: %s",
                datasource_id, schema_name, exc,
            )


async def reject_candidate(candidate_id: str, datasource_id: str, schema_name: str) -> None:
    """
    Mark a candidate rejected. Never written to table_relationships.

    Verifies the candidate's Column endpoints belong to `datasource_id`/
    `schema_name` before flipping its status — the same ownership check
    approve_candidate applies. Without it, any authenticated user could
    reject (discard) another datasource's candidate purely by guessing/
    enumerating Neo4j element ids, since element ids aren't scoped to a
    tenant or datasource. Raises ValueError (mapped to 404 by the router)
    if no matching, still-decidable edge is found.
    """
    rows = await run_query(
        """
        MATCH (a:Column {datasource_id: $ds_id, schema_name: $schema})-[r:SIMILAR_TO]-(b:Column)
        WHERE elementId(r) = $id
        RETURN elementId(r) AS id
        """,
        id=candidate_id, ds_id=datasource_id, schema=schema_name,
    )
    if not rows:
        raise ValueError(
            f"Candidate {candidate_id} not found for datasource {datasource_id} "
            f"schema {schema_name}."
        )
    await run_write(
        "MATCH ()-[r:SIMILAR_TO]-() WHERE elementId(r) = $id SET r.status = 'rejected_by_reviewer'",
        id=candidate_id,
    )
    logger.info("Rejected candidate %s", candidate_id)
