"""
api/app/modules/knowledge_graph/candidate_generator.py
───────────────────────────────────────────────────────
Stage 1 of the pipeline: semantic candidate generation.

For every Column node, find its top-K nearest neighbours by embedding
cosine similarity (excluding columns on the same table — a table can't
usefully "join" to itself) and record a SIMILAR_TO edge with the raw
similarity score.

IMPORTANT — these edges are candidates only. Nothing downstream treats
SIMILAR_TO as a confirmed relationship. That distinction is the entire
point of this pipeline: semantic similarity tells you two columns are
plausibly about the same thing, never that they actually share values.
containment_verifier.py is what earns a candidate the right to be
reviewed by a human at all.

EXCLUSION — WHY WE QUERY table_relationships AT THE START:
  A column pair that already has a confirmed relationship — whether
  from FK-constraint discovery, manual M2 annotation, OR a previous
  approval through this very pipeline (those become plain
  table_relationships rows too, so this same exclusion naturally covers
  them without any special-case logic) — should not resurface in the
  review queue. Re-asking a reviewer to approve something already
  established wastes their time and undermines trust in the queue.
  So before the neighbour loop starts, we build a direction-agnostic
  set of every (from_table, from_column, to_table, to_column) pair
  currently in table_relationships for this datasource+schema, and
  skip the MERGE for any candidate pair that matches — in EITHER
  direction. Query is issued exactly ONCE per discovery run.
"""

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge_graph.neo4j_client import run_query, run_write

logger = logging.getLogger(__name__)

# Minimum cosine similarity to even bother recording a candidate edge.
# Deliberately permissive here — precision is enforced later by data
# verification and human review, not at this stage. Setting this too high
# risks silently excluding a real match with unusual wording; setting it
# too low just means more (cheap) rows for the verification stage to filter.
SIMILARITY_THRESHOLD = 0.70

# How many nearest neighbours to consider per column.
TOP_K_NEIGHBOURS = 10


async def _load_known_pairs(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> set[frozenset[tuple[str, str]]]:
    """
    Fetch every column-pair currently in table_relationships for this
    datasource+schema and return it as a set of direction-agnostic
    frozenset entries.

    Each entry is `frozenset({(table_a, col_a), (table_b, col_b)})` —
    frozenset makes the pair unordered, so a candidate (X, Y) matches
    regardless of whether the stored row was inserted as (X, Y) or (Y, X)
    (the direction can differ between an FK constraint's declared
    direction, a manual annotation's declared direction, and this
    pipeline's suggested_from-based direction).

    Includes rows regardless of `discovery_method` — an approved
    knowledge-graph row looks exactly like an FK-discovered or
    hand-authored row from the exclusion check's point of view.
    Includes rows regardless of tenant scoping filter WITHIN the query:
    the query is already tenant-scoped, so no separate filter needed here.
    """
    result = await db.execute(
        text("""
            SELECT from_table, from_column, to_table, to_column
            FROM table_relationships
            WHERE datasource_id = :ds_id
              AND tenant_id     = :tid
              AND schema_name   = :schema
        """),
        {"ds_id": datasource_id, "tid": tenant_id, "schema": schema_name},
    )
    known: set[frozenset[tuple[str, str]]] = set()
    for row in result.mappings().all():
        known.add(frozenset({
            (row["from_table"], row["from_column"]),
            (row["to_table"],   row["to_column"]),
        }))
    return known


async def generate_candidates(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> int:
    """
    Populate SIMILAR_TO edges between semantically similar columns from
    different tables, for all Column nodes belonging to this datasource
    and schema.

    Any column pair that already has a confirmed relationship in
    table_relationships (either direction) is skipped — see the module
    docstring for why.

    Returns the number of candidate edges created (excluding skips).
    """
    known_pairs = await _load_known_pairs(datasource_id, schema_name, tenant_id, db)
    logger.info(
        "generate_candidates: loaded %d already-known relationship(s) to exclude",
        len(known_pairs),
    )

    # Fetch all column nodes for this datasource/schema — we need their
    # ids and embeddings to drive queryNodes() per-column.
    columns = await run_query(
        """
        MATCH (c:Column {datasource_id: $ds_id, schema_name: $schema})
        RETURN elementId(c) AS id, c.table_name AS table_name,
               c.column_name AS column_name, c.embedding AS embedding
        """,
        ds_id=datasource_id, schema=schema_name,
    )

    if not columns:
        logger.warning(
            "generate_candidates: no Column nodes for ds=%s schema=%s — "
            "run embed_and_load_columns first.",
            datasource_id, schema_name,
        )
        return 0

    created = 0
    skipped_known = 0
    for col in columns:
        neighbours = await run_query(
            """
            CALL db.index.vector.queryNodes('column_embeddings', $k, $embedding)
            YIELD node, score
            WHERE node.datasource_id = $ds_id
              AND node.schema_name = $schema
              AND node.table_name <> $source_table
              AND score >= $threshold
            RETURN elementId(node) AS id, node.table_name AS table_name,
                   node.column_name AS column_name, score
            """,
            k=TOP_K_NEIGHBOURS + 1,  # +1 headroom since same-table hits get filtered above
            embedding=col["embedding"],
            ds_id=datasource_id,
            schema=schema_name,
            source_table=col["table_name"],
            threshold=SIMILARITY_THRESHOLD,
        )

        for n in neighbours:
            # Exclusion — skip if this pair is already a confirmed
            # relationship in table_relationships (in either direction —
            # frozenset comparison is unordered).
            pair_key = frozenset({
                (col["table_name"], col["column_name"]),
                (n["table_name"],   n["column_name"]),
            })
            if pair_key in known_pairs:
                skipped_known += 1
                continue

            # MERGE on an unordered pair key so (A,B) and (B,A) collapse to
            # one edge instead of being recorded twice as the outer loop
            # visits both columns.
            await run_write(
                """
                MATCH (a:Column) WHERE elementId(a) = $id_a
                MATCH (b:Column) WHERE elementId(b) = $id_b
                MERGE (a)-[r:SIMILAR_TO]-(b)
                SET r.score = $score, r.status = coalesce(r.status, 'candidate')
                """,
                id_a=col["id"], id_b=n["id"], score=n["score"],
            )
            created += 1

    logger.info(
        "generate_candidates: %d SIMILAR_TO edges created/updated for ds=%s schema=%s "
        "(before dedup — MERGE collapses A-B/B-A pairs) | skipped %d neighbour hit(s) "
        "already present in table_relationships.",
        created, datasource_id, schema_name, skipped_known,
    )
    return created
