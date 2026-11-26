"""
api/app/modules/knowledge_graph/service.py
──────────────────────────────────────────────
Orchestrates the full schema-matching pipeline and handles the human
review workflow's terminal actions (approve -> materialize, reject ->
discard). This is the only module in the package that touches
table_relationships; every other module works through `graph_store`.
"""

import logging
import uuid
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import AsyncSessionLocal
from app.modules.knowledge_graph import (
    age_mirror,
    candidate_generator,
    column_embedder,
    containment_verifier,
    graph_store,
)

logger = logging.getLogger(__name__)


async def run_discovery(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
    progress:      Optional[Callable[[str], Awaitable[Any]]] = None,
) -> dict:
    """
    Run the full pipeline end to end: embed columns -> generate candidates
    -> verify against live data. Stops short of materialization — nothing
    written here reaches table_relationships until a human approves it via
    approve_candidate() below.

    Safe to re-run: column embeddings and candidate rows are both written with
    `INSERT ... ON CONFLICT DO UPDATE`, and verification overwrites
    status/containment on existing rows rather than duplicating them. Crucially
    the candidate upsert does NOT reset `status`, so re-running never
    resurrects a pair a human already decided on.
    """
    # `progress` is optional so this stays callable without a job row behind
    # it (tests, scripts). When the router passes async_jobs.set_progress, each
    # message lands in its own committed session and becomes visible to the
    # poller immediately -- this run holds one long transaction, so a progress
    # write inside it would not surface until the run was already over.
    async def _say(message: str) -> None:
        if progress is not None:
            await progress(message)

    await _say(f"Embedding annotated columns in {schema_name}")
    columns_embedded = await column_embedder.embed_and_load_columns(
        datasource_id, schema_name, tenant_id, db,
    )
    if columns_embedded == 0:
        return {
            "datasource_id": datasource_id, "schema_name": schema_name,
            "columns_embedded": 0, "candidates_found": 0,
            "checked": 0, "promoted": 0, "rejected": 0, "errors": 0,
        }

    await _say(f"Generating candidates from {columns_embedded} embedded column(s)")
    candidates_found = await candidate_generator.generate_candidates(
        datasource_id, schema_name, tenant_id, db,
    )

    await _say(f"Verifying {candidates_found} candidate(s) against live data")
    verify_result = await containment_verifier.verify_all_candidates(
        datasource_id, schema_name, tenant_id, db,
    )

    await _say("Refreshing the graph projection")
    await _sync_age_projection(datasource_id, tenant_id, schema_name, db)

    return {
        "datasource_id":    datasource_id,
        "schema_name":      schema_name,
        "columns_embedded": columns_embedded,
        "candidates_found": candidates_found,
        **verify_result,
    }


async def _sync_age_projection(
    datasource_id: str,
    tenant_id:     str,
    schema_name:   str,
    db:            AsyncSession,
) -> None:
    """
    Rebuild the Apache AGE `(:Column)-[:SIMILAR_TO]-(:Column)` projection from
    the relational rows this run just wrote.

    Reads through the SAME session so it sees this run's uncommitted work, then
    hands plain dicts to `age_mirror`, which talks to AGE over its own
    synchronous psycopg2 connection (AGE returns `agtype`, which asyncpg cannot
    deserialise — the same reason `schema_graph.py` is sync). That does mean
    the projection can be written before the relational transaction commits; it
    is a cache, it is rebuilt wholesale on every run, and a rolled-back
    discovery would simply leave a projection of data that the next run
    overwrites. Making it transactional would mean coordinating two connections
    for no benefit.

    Entirely best-effort — `age_mirror` never raises.
    """
    columns = (await db.execute(
        text("""
            SELECT table_name, column_name
              FROM kg_column_embeddings
             WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
        """),
        {"ds_id": datasource_id, "tid": tenant_id, "schema": schema_name},
    )).mappings().all()

    candidates = (await db.execute(
        text("""
            SELECT id, a_table, a_column, b_table, b_column,
                   similarity_score, status, containment_ab, containment_ba
              FROM kg_relationship_candidates
             WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
        """),
        {"ds_id": datasource_id, "tid": tenant_id, "schema": schema_name},
    )).mappings().all()

    await age_mirror.sync_discovery_graph(
        datasource_id=datasource_id,
        tenant_id=tenant_id,
        schema_name=schema_name,
        columns=[dict(r) for r in columns],
        candidates=[dict(r) for r in candidates],
    )


async def list_review_queue(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
    limit:         int = 10,
    offset:        int = 0,
    search:        str | None = None,
) -> tuple[list[dict], int]:
    """
    Return one page of 'verified' (containment-passed, awaiting human
    decision) candidates, ranked by containment then similarity —
    strongest evidence first, so a reviewer working top-down sees the
    easiest calls early.

    Server-side paginated (LIMIT/OFFSET) rather than fetching the whole queue
    and slicing client-side — a schema with hundreds of verified candidates
    would otherwise transfer the full JSON payload on every SWR re-fetch
    (e.g. after each approve/reject), even though only one page is ever
    rendered at once.

    `search` narrows the queue to candidates naming a matching table/column,
    applied to both the page and the count — see `graph_store.list_review_queue`.

    Now takes `tenant_id` and a session, which the Neo4j version could not:
    `:Column` nodes carried no tenant property at all, so tenancy could only be
    enforced at the HTTP boundary. It is a real filter here.

    Returns (items_for_this_page, total_count_across_all_pages).
    """
    rows, total = await graph_store.list_review_queue(
        datasource_id=datasource_id,
        tenant_id=tenant_id,
        schema_name=schema_name,
        limit=limit,
        offset=offset,
        search=search,
        db=db,
    )

    items = []
    for r in rows:
        # Attribute from/to annotations by full (table, column) identity,
        # NOT by column name alone. Two different tables can share a
        # column name (e.g. both have `id` or `code`), and a name-only
        # comparison would silently swap the annotation blocks in those
        # cases — always the wrong direction, easy to miss in review.
        a_is_from = (r["a_table"] == r["from_table"] and r["a_column"] == r["from_column"])
        from_annot = r["a_annotation"] if a_is_from else r["b_annotation"]
        to_annot   = r["b_annotation"] if a_is_from else r["a_annotation"]
        items.append({
            # UUID -> str. The frontend has always treated candidate_id as an
            # opaque string (it was a Neo4j elementId), so this is not an API
            # shape change — but it MUST be stringified here or the Pydantic
            # `candidate_id: str` field would reject a raw UUID object.
            "candidate_id":         str(r["candidate_id"]),
            "from_table":           r["from_table"],
            "from_column":          r["from_column"],
            "to_table":             r["to_table"],
            "to_column":            r["to_column"],
            "from_annotation":      from_annot,
            "to_annotation":        to_annot,
            "similarity_score":     r["similarity_score"],
            # Raw a↔b direction — the row's canonical storage order, not the
            # semantic from→to. The UI labels these literally as
            # "Contains A→B" / "Contains B→A" pills for exactly that reason.
            # All of these are nullable in the schema (they are only written
            # by verification), and the frontend already treats a null
            # is_exact as "exact" — behaviour kept from when v1 Neo4j edges
            # predated the sampling upgrade.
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

    Refuses to approve a candidate whose status is not 'verified' — a client
    passing a candidate_id for a 'candidate' (never verified) or
    'rejected_low_containment' row gets a ValueError, mapped to HTTP 404
    by the router. Prevents an accidental approval from silently writing
    NULLs into table_relationships when suggested_from_table/column are
    unset on a still-unverified row.

    'approved' is accepted TOO, and that is what makes a retry idempotent —
    see the note further down about the old cross-store split-brain.

    Also refuses to approve a candidate that doesn't belong to
    `datasource_id`/`tenant_id`/`schema_name`. Without that check, any
    authenticated user could approve — and, because the INSERT below uses the
    URL's datasource_id/schema_name rather than anything derived from the row,
    actually mismaterialize — a candidate belonging to a datasource they have
    no access to. The tenant half of that scoping is NEW: Neo4j element ids
    were scoped to nothing at all and `:Column` nodes carried no tenant
    property, so the old code could only check datasource and schema.
    """
    c = await graph_store.get_candidate_scoped(
        candidate_id=candidate_id,
        datasource_id=datasource_id,
        tenant_id=tenant_id,
        schema_name=schema_name,
        statuses=("verified", "approved"),
        db=db,
    )
    if c is None:
        raise ValueError(
            f"Candidate {candidate_id} not found for datasource {datasource_id} "
            f"schema {schema_name}, or not in 'verified' status "
            "(only value-overlap-verified candidates can be approved)."
        )
    c = {
        "from_table":  c["suggested_from_table"],
        "from_column": c["suggested_from_column"],
        "to_table":    c["suggested_to_table"],
        "to_column":   c["suggested_to_column"],
    }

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
        # Idempotent re-approve: still flip the candidate to 'approved' so
        # it stays out of the review queue, but don't add another row.
        await graph_store.set_candidate_status(
            candidate_id=candidate_id, status="approved", db=db,
        )
        await age_mirror.set_edge_status(candidate_id=candidate_id, status="approved")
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

    # THE CROSS-STORE SPLIT-BRAIN THIS USED TO HAVE IS GONE.
    #
    # When the status lived in Neo4j, this write committed IMMEDIATELY while
    # the Postgres INSERT above was only FLUSHED (the router owns the commit,
    # per this codebase's services-flush/routers-commit convention). A later
    # failed commit therefore left Neo4j saying 'approved' with no matching
    # row in table_relationships — and 'approved' matched none of the queries
    # that could resurface the candidate, so it was stranded until someone
    # hand-edited Neo4j.
    #
    # Both writes are now rows in the SAME transaction: either the approval
    # and the status change both land, or neither does. The idempotent
    # 'approved' lookup above is kept anyway — it costs nothing, and it still
    # makes a retried request converge rather than 404.
    await graph_store.set_candidate_status(
        candidate_id=candidate_id, status="approved", db=db,
    )
    # The AGE projection is deliberately OUTSIDE that guarantee: it is a cache,
    # it never raises, and it is rebuilt wholesale on the next discovery run.
    await age_mirror.set_edge_status(candidate_id=candidate_id, status="approved")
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


async def reject_candidate(
    candidate_id:  str,
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> None:
    """
    Mark a candidate rejected. Never written to table_relationships.

    Verifies the candidate belongs to `datasource_id`/`tenant_id`/`schema_name`
    before flipping its status — the same ownership check approve_candidate
    applies. Without it, any authenticated user could reject (discard) another
    datasource's candidate purely by guessing an id. Raises ValueError (mapped
    to 404 by the router) if no matching, still-decidable candidate is found.

    Accepts any of the DECIDABLE statuses, not just 'verified': re-rejecting an
    already-rejected candidate is a harmless no-op that should report success,
    and rejecting one that has since been approved is a legitimate reversal.
    A `candidate`/`rejected_low_containment` row is deliberately NOT in the
    list — those have never been offered to a reviewer, so a request naming one
    is a client bug, not a decision.
    """
    row = await graph_store.get_candidate_scoped(
        candidate_id=candidate_id,
        datasource_id=datasource_id,
        tenant_id=tenant_id,
        schema_name=schema_name,
        statuses=("verified", "approved", "rejected_by_reviewer"),
        db=db,
    )
    if row is None:
        raise ValueError(
            f"Candidate {candidate_id} not found for datasource {datasource_id} "
            f"schema {schema_name}."
        )
    await graph_store.set_candidate_status(
        candidate_id=candidate_id, status="rejected_by_reviewer", db=db,
    )
    await age_mirror.set_edge_status(
        candidate_id=candidate_id, status="rejected_by_reviewer",
    )
    logger.info("Rejected candidate %s", candidate_id)
