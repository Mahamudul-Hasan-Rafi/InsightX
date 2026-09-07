"""
api/app/modules/knowledge_graph/candidate_generator.py
───────────────────────────────────────────────────────
Stage 1 of the pipeline: semantic candidate generation.

For every embedded column, find its top-K nearest neighbours by embedding
cosine similarity (excluding columns on the same table — a table can't
usefully "join" to itself) and record a `kg_relationship_candidates` row
with the raw similarity score.

IMPORTANT — these rows are candidates only. Nothing downstream treats a
`status='candidate'` row as a confirmed relationship. That distinction is
the entire point of this pipeline: semantic similarity tells you two
columns are plausibly about the same thing, never that they actually share
values. containment_verifier.py is what earns a candidate the right to be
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
  skip any candidate pair that matches — in EITHER direction. Query is
  issued exactly ONCE per discovery run.

ONE DELIBERATE BEHAVIOUR CHANGE vs the Neo4j implementation, worth knowing
before comparing a run's `candidates_found` against an older number:
  Neo4j's `db.index.vector.queryNodes` returned the global top-K and only
  THEN applied the same-table filter — hence the old `TOP_K_NEIGHBOURS + 1`
  "headroom" hack, and hence a column whose nearest neighbours happened to
  be mostly its own table's columns could silently contribute far fewer
  than K candidates. The SQL in graph_store.find_similar_columns applies
  that filter INSIDE the ranking, so K genuinely means K. Expect
  equal-or-slightly-MORE candidates than the equivalent Neo4j run.
"""

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge_graph import graph_store

logger = logging.getLogger(__name__)

# Minimum cosine similarity to even bother recording a candidate row.
# Deliberately permissive here — precision is enforced later by data
# verification and human review, not at this stage. Setting this too high
# risks silently excluding a real match with unusual wording; setting it
# too low just means more (cheap) rows for the verification stage to filter.
SIMILARITY_THRESHOLD = 0.70

# How many nearest neighbours to consider per column. No `+ 1` headroom any
# more — see the module docstring.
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
    Populate candidate rows between semantically similar columns from
    different tables, for every embedded column belonging to this datasource
    and schema.

    Any column pair that already has a confirmed relationship in
    table_relationships (either direction) is skipped — see the module
    docstring for why.

    Returns the number of DISTINCT candidate pairs written.
    """
    known_pairs = await _load_known_pairs(datasource_id, schema_name, tenant_id, db)
    logger.info(
        "generate_candidates: loaded %d already-known relationship(s) to exclude",
        len(known_pairs),
    )

    # One set-based query for the whole schema, replacing the old
    # one-vector-query-per-column loop.
    neighbours = await graph_store.find_similar_columns(
        datasource_id=datasource_id,
        tenant_id=tenant_id,
        schema_name=schema_name,
        top_k=TOP_K_NEIGHBOURS,
        threshold=SIMILARITY_THRESHOLD,
        db=db,
    )

    if not neighbours:
        logger.warning(
            "generate_candidates: no neighbour pairs for ds=%s schema=%s — "
            "either nothing is embedded (run embed_and_load_columns first) or "
            "no cross-table pair reached the %.2f similarity threshold.",
            datasource_id, schema_name, SIMILARITY_THRESHOLD,
        )
        return 0

    # Collapse to one entry per unordered pair BEFORE writing. The query
    # returns each pair twice — once from each column's own top-K list — and
    # the two rows can carry very slightly different scores only through
    # float rounding, never meaningfully. This is what Neo4j's undirected
    # `MERGE (a)-[r]-(b)` did implicitly; here it is explicit, keyed on the
    # canonical order, so the write loop below issues one statement per real
    # pair instead of two racing upserts.
    best_by_pair: dict[tuple[str, str, str, str], float] = {}
    skipped_known = 0

    for n in neighbours:
        pair_key = frozenset({
            (n["src_table"], n["src_column"]),
            (n["nb_table"],  n["nb_column"]),
        })
        if pair_key in known_pairs:
            skipped_known += 1
            continue

        canonical = graph_store.canonical_pair(
            n["src_table"], n["src_column"], n["nb_table"], n["nb_column"],
        )
        score = float(n["score"])
        if canonical not in best_by_pair or score > best_by_pair[canonical]:
            best_by_pair[canonical] = score

    for (a_table, a_column, b_table, b_column), score in best_by_pair.items():
        await graph_store.upsert_candidate(
            datasource_id=datasource_id,
            tenant_id=tenant_id,
            schema_name=schema_name,
            a_table=a_table, a_column=a_column,
            b_table=b_table, b_column=b_column,
            similarity=score,
            db=db,
        )

    await db.flush()

    logger.info(
        "generate_candidates: %d distinct candidate pair(s) written for ds=%s "
        "schema=%s (from %d neighbour hits; skipped %d already present in "
        "table_relationships).",
        len(best_by_pair), datasource_id, schema_name, len(neighbours), skipped_known,
    )
    return len(best_by_pair)
