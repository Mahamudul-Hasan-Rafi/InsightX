"""
api/app/modules/knowledge_graph/column_embedder.py
──────────────────────────────────────────────────────
Stage 0: build one Column node per annotated column, with its embedding
stored as a Neo4j node property, indexed via Neo4j's native vector index.

WHY COLUMN-LEVEL, NOT TABLE-LEVEL:
  m3_table_embeddings (in nl_query) embeds whole tables — right for
  "which tables are relevant to this question." Discovering shared
  attributes (account.productCode <-> product.code) needs finer
  granularity: each COLUMN gets its own embedding, so cosine similarity
  can surface individual attribute matches that a table-level embedding
  would average away.

WHY WE ROUTE THROUGH app/core/llm_factory.get_embeddings:
  Since M9 (Model Configuration), llm_factory is the ONLY place in the
  backend that instantiates an Embeddings client — it reads the tenant's
  effective embed-model choice from tenant_model_config on each call and
  returns a correctly-configured OllamaEmbeddings. Bypassing it here would
  reintroduce the exact drift M9 eliminated: this pipeline would keep
  using the .env default even after an admin has switched the tenant to
  a different embed model in the Settings modal. Do NOT reintroduce a
  direct langchain_ollama.OllamaEmbeddings(...) construction here.
"""

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import get_embeddings
from app.modules.knowledge_graph.neo4j_client import run_query, run_write

logger = logging.getLogger(__name__)

# The Neo4j native vector index needs a fixed dimension declared at
# creation time. This must match whatever the tenant's effective embed
# model actually produces at inference time.
#
# 1024 is enforced ELSEWHERE in the codebase:
#   - app/core/model_allowlist.EMBED_MODELS_1024D restricts which embed
#     models a tenant can pick via the Settings modal (both frontend
#     picker filter and backend `PUT /model-config/` validator).
#   - m3_table_embeddings.embedding column in migration 003 is vector(1024).
# So every tenant is guaranteed to be on a 1024-dim embedder, and this
# constant stays safe. If the allow-list is ever expanded to a different
# dimension, THIS constant must be updated in lockstep and the Neo4j
# `column_embeddings` index must be dropped and rebuilt (via a one-time
# admin operation, not a silent runtime switch).
EMBEDDING_DIMENSIONS = 1024


async def ensure_vector_index() -> None:
    """
    Create the Neo4j native vector index if it doesn't already exist.
    Idempotent — safe to call at the start of every discovery run.
    """
    await run_write(f"""
        CREATE VECTOR INDEX column_embeddings IF NOT EXISTS
        FOR (c:Column) ON (c.embedding)
        OPTIONS {{indexConfig: {{
            `vector.dimensions`: {EMBEDDING_DIMENSIONS},
            `vector.similarity_function`: 'cosine'
        }}}}
    """)


async def embed_and_load_columns(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> int:
    """
    Build one Column node per annotated column and store its embedding.

    Document format per column (deliberately short — this is a single
    attribute, not a whole table):
        "{table_name}.{column_name}: {annotation}"

    Only columns WITH an annotation are embedded. An unannotated column
    has no text to embed meaningfully, and — more importantly — has no
    curated signal to match against; it would just add noise to the
    candidate-generation step.

    Returns the number of columns embedded and loaded.
    """
    result = await db.execute(
        text("""
            SELECT table_name, column_name, annotation
            FROM column_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
              AND annotation IS NOT NULL AND annotation <> ''
            ORDER BY table_name, column_name
        """),
        {"ds_id": datasource_id, "tid": tenant_id, "schema": schema_name},
    )
    rows = result.mappings().all()
    if not rows:
        logger.warning(
            "embed_and_load_columns: no annotated columns for ds=%s schema=%s",
            datasource_id, schema_name,
        )
        return 0

    docs = [f"{r['table_name']}.{r['column_name']}: {r['annotation']}" for r in rows]

    # M9 seam — factory reads the tenant's chosen embed model from
    # tenant_model_config and returns a correctly-configured client.
    embedder = await get_embeddings(tenant_id=tenant_id, db=db)
    try:
        vectors = await embedder.aembed_documents(docs)
    except Exception as exc:
        logger.error("Column batch embedding failed: %s", exc)
        return 0

    await ensure_vector_index()

    loaded = 0
    for row, doc, vector in zip(rows, docs, vectors):
        try:
            # MERGE keyed on the natural identity of a column within a
            # datasource — re-running this is safe and idempotent, matching
            # ON CONFLICT DO UPDATE semantics already used elsewhere in
            # this project for the same reason (annotations get edited).
            await run_write(
                """
                MERGE (c:Column {
                    datasource_id: $ds_id,
                    schema_name:   $schema,
                    table_name:    $table_name,
                    column_name:   $column_name
                })
                SET c.annotation = $annotation,
                    c.embedded_text = $doc,
                    c.embedding = $embedding
                """,
                ds_id=datasource_id,
                schema=schema_name,
                table_name=row["table_name"],
                column_name=row["column_name"],
                annotation=row["annotation"],
                doc=doc,
                embedding=vector,
            )
            loaded += 1
        except Exception as exc:
            logger.warning(
                "Failed to load column node %s.%s: %s",
                row["table_name"], row["column_name"], exc,
            )

    logger.info(
        "Loaded %d/%d column nodes into Neo4j for ds=%s schema=%s",
        loaded, len(rows), datasource_id, schema_name,
    )
    return loaded
