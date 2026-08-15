"""
api/app/modules/knowledge_graph/neo4j_client.py
─────────────────────────────────────────────────
Async Neo4j driver singleton for the schema-matching knowledge graph.

This graph is SEPARATE from the Apache AGE schema graph used at live SQL-
generation time (app/modules/nl_query/schema_graph.py). That graph holds
confirmed FK relationships and is queried on every NL question. This one
is a batch-discovery workspace — populated offline, reviewed by a human,
and only its APPROVED output (written into table_relationships) ever
reaches the live query path. Nothing here runs in the request hot path.

Requires: pip install neo4j
Requires: NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD in Settings (see
app/core/config.py).
"""

import logging
from typing import Any, Optional

from neo4j import AsyncDriver, AsyncGraphDatabase

from app.core.config import settings

logger = logging.getLogger(__name__)

_driver: Optional[AsyncDriver] = None


def get_driver() -> AsyncDriver:
    """
    Return the shared async Neo4j driver, creating it on first use.

    The driver itself manages a connection pool internally — there is no
    need to open/close a connection per call the way psycopg2 does for
    AGE. Call close_driver() once at application shutdown (see main.py).
    """
    global _driver
    if _driver is None:
        _driver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
        )
        logger.info("Neo4j driver initialised for %s", settings.neo4j_uri)
    return _driver


async def close_driver() -> None:
    """Close the shared driver. Called from main.py's lifespan shutdown block."""
    global _driver
    if _driver is not None:
        await _driver.close()
        _driver = None
        logger.info("Neo4j driver closed.")


async def verify_connectivity() -> bool:
    """
    Health check — used by the /health route and by /discover as a pre-flight.
    Never raises; returns False on any failure so callers can degrade gracefully.
    """
    try:
        driver = get_driver()
        await driver.verify_connectivity()
        return True
    except Exception as e:
        logger.warning("Neo4j connectivity check failed: %s", e)
        return False


async def run_query(cypher: str, **params: Any) -> list[dict]:
    """
    Run a Cypher query and return all records as plain dicts.

    Thin wrapper — every call site in this module goes through this
    function rather than opening its own session, so retry/logging
    behaviour can be added in exactly one place later if needed.
    """
    driver = get_driver()
    async with driver.session() as session:
        result = await session.run(cypher, **params)
        records = await result.data()
        return records


async def run_write(cypher: str, **params: Any) -> None:
    """
    Run a Cypher write query (MERGE/CREATE/SET) without needing the result.
    Separated from run_query for call-site clarity — writes and reads are
    semantically different even though the driver doesn't require it.
    """
    driver = get_driver()
    async with driver.session() as session:
        await session.run(cypher, **params)


async def purge_datasource_columns(datasource_id: str) -> int:
    """
    Delete every Column node (and its SIMILAR_TO edges, via DETACH) for one
    datasource.

    Called when a datasource is repointed at a different database
    (datasources.service._purge_stale_graphs). The discovery pipeline is
    MERGE-only and has no other delete path, so without this the nodes keep:

      - embeddings generated from the OLD database's column annotations, and
      - containment ratios that were measured by sampling the OLD database's
        actual data (containment_verifier queries live rows).

    That second one matters most: a reviewer would see "97% containment,
    exact" on a candidate whose numbers came from a database this datasource
    no longer points at. Stale is one thing; confidently wrong is worse.

    Returns the number of nodes deleted. Never raises — Neo4j is optional
    infrastructure and a deployment without it must not fail a datasource
    update.
    """
    try:
        driver = get_driver()
        async with driver.session() as session:
            result = await session.run(
                "MATCH (c:Column {datasource_id: $ds_id}) "
                "DETACH DELETE c "
                "RETURN count(c) AS deleted",
                ds_id=str(datasource_id),
            )
            record = await result.single()
            deleted = int(record["deleted"]) if record else 0

        if deleted:
            logger.info(
                "Neo4j: purged %d Column node(s) for datasource=%s",
                deleted, datasource_id,
            )
        return deleted
    except Exception:
        logger.warning(
            "Neo4j: column purge failed for datasource=%s (non-fatal)",
            datasource_id, exc_info=True,
        )
        return 0
