"""
api/app/modules/knowledge_graph/column_embedder.py
──────────────────────────────────────────────────────
Stage 0: build one `kg_column_embeddings` row per annotated column, with its
embedding stored as a pgvector value and searched via an HNSW cosine index.

WHY COLUMN-LEVEL, NOT TABLE-LEVEL:
  m3_table_embeddings (in nl_query) embeds whole tables — right for
  "which tables are relevant to this question." Discovering shared
  attributes (account.productCode <-> product.code) needs finer
  granularity: each COLUMN gets its own embedding, so cosine similarity
  can surface individual attribute matches that a table-level embedding
  would average away.

WHY POSTGRES AND NOT NEO4J (this stage used to write a `:Column` node with
its embedding as a node property, indexed by Neo4j's native vector index):
  The vector index was the only genuinely Neo4j-specific thing the whole
  pipeline used, and pgvector provides the same capability natively in the
  database this application already required. Removing Neo4j removed a hard
  startup dependency on a second database. See `graph_store.py`.

WHY WE ROUTE THROUGH app/core/llm_factory.get_embeddings:
  Since M9 (Model Configuration), llm_factory is the ONLY place in the
  backend that instantiates an Embeddings client — it reads the tenant's
  effective embed-model choice from tenant_model_config on each call and
  returns a correctly-configured client (Ollama, or OpenRouter for a tenant
  that has switched embedding to cloud). Bypassing it here would
  reintroduce the exact drift M9 eliminated: this pipeline would keep
  using the .env default even after an admin has switched the tenant to
  a different embed model in the Settings modal. Do NOT reintroduce a
  direct langchain_ollama.OllamaEmbeddings(...) construction here.
"""

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import embed_documents_batched, get_embeddings
from app.modules.knowledge_graph import graph_store

logger = logging.getLogger(__name__)

# The pgvector column is declared `vector(1024)` and REJECTS a wrong-sized
# write outright, so this constant documents an invariant rather than
# enforcing one.
#
# 1024 is enforced in three places, none of them here:
#   - app/core/model_allowlist.OLLAMA_EMBED_MODELS_1024D restricts which
#     Ollama embed models a tenant can pick via the Settings modal (both the
#     frontend picker filter and the backend `PUT /model-config/` validator).
#   - For OpenRouter, model_config/service.py::_verify_openrouter_embed_dimension
#     makes a real embedding call at SAVE time and measures the vector — a
#     stronger guarantee than a static list, and the reason cloud embedding
#     could be allowed at all.
#   - kg_column_embeddings.embedding and m3_table_embeddings.embedding are both
#     vector(1024) in the schema.
# If that allow-list is ever widened to a different dimension, BOTH pgvector
# columns must be altered and every row re-embedded — a deliberate admin
# operation, never a silent runtime switch.
EMBEDDING_DIMENSIONS = 1024


async def embed_and_load_columns(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> int:
    """
    Build one kg_column_embeddings row per annotated column.

    Document format per column (deliberately short — this is a single
    attribute, not a whole table):
        "{table_name}.{column_name}: {annotation}"

    Only columns WITH an annotation are embedded. An unannotated column
    has no text to embed meaningfully and — more importantly — has no
    curated signal to match against; it would just add noise to the
    candidate-generation step.

    Returns the number of columns embedded and loaded.
    """
    result = await db.execute(
        text("""
            SELECT table_name, column_name, annotation, business_description, synonyms
            FROM column_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
              -- Legacy annotation OR a structured business description
              -- (2026-10-27): a column documented only through structured
              -- metadata must reach discovery too.
              AND ((annotation IS NOT NULL AND annotation <> '')
                   OR COALESCE(TRIM(business_description), '') <> '')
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
        # Nothing annotated any more, but rows may exist from a previous run
        # when something WAS annotated. Evict them: a column whose annotation
        # was cleared must stop generating candidates, and the old Neo4j MERGE
        # had no delete path at all so it never did. Same class of staleness
        # bug context_builder had to fix for dropped tables.
        evicted = await graph_store.purge_columns_for_schema(
            datasource_id=datasource_id, tenant_id=tenant_id,
            schema_name=schema_name, db=db,
        )
        if evicted:
            logger.info(
                "embed_and_load_columns: evicted %d stale column embedding(s) "
                "for ds=%s schema=%s (no annotated columns remain).",
                evicted, datasource_id, schema_name,
            )
        return 0

    # The text each column is embedded under. The legacy annotation is used
    # VERBATIM when present (unchanged from before, so existing vectors stay
    # comparable); otherwise the structured business description plus its
    # synonyms, built by the same helper the M3 table document uses.
    from app.modules.nl_query.context_builder import column_document_text
    texts = [
        r["annotation"] if (r["annotation"] or "").strip() else column_document_text(r)
        for r in rows
    ]
    docs = [f"{r['table_name']}.{r['column_name']}: {t}" for r, t in zip(rows, texts)]

    # M9 seam — factory reads the tenant's chosen embed provider/model from
    # tenant_model_config and returns a correctly-configured client.
    embedder = await get_embeddings(tenant_id=tenant_id, db=db)
    try:
        # Batched — see llm_factory.embed_documents_batched(). This embeds one
        # document per ANNOTATED COLUMN in the whole schema, so on a wide
        # schema (ORBHRM) it is easily the largest embed call in the product.
        # Sending it as one request meant it had to finish inside
        # settings.embed_timeout_seconds, which is why Schema Discovery timed
        # out on big schemas exactly the way code-domain indexing did.
        vectors = await embed_documents_batched(embedder, docs)
    except Exception as exc:
        logger.error("Column batch embedding failed: %s", exc)
        return 0

    loaded = 0
    embedded_keys: list[tuple[str, str]] = []
    for row, doc, text_, vector in zip(rows, docs, texts, vectors):
        # SAVEPOINT per row. The old Neo4j version could swallow a per-row
        # failure freely because each write was its own session; here every
        # write shares one transaction, and a single failed statement poisons
        # it — every subsequent statement would raise
        # "current transaction is aborted" and the real cause would be buried
        # under a cascade of unrelated errors. `begin_nested()` rolls back
        # just this row and leaves the transaction usable, which is exactly
        # the fix context_builder.py already applies to its own per-table
        # embedding upserts (and which is what made a pgvector dimension
        # mismatch visible there instead of masked).
        try:
            async with db.begin_nested():
                await graph_store.upsert_column_embedding(
                    datasource_id=datasource_id,
                    tenant_id=tenant_id,
                    schema_name=schema_name,
                    table_name=row["table_name"],
                    column_name=row["column_name"],
                    # What the review queue shows as this column's meaning.
                    annotation=text_,
                    embedded_text=doc,
                    embedding=vector,
                    db=db,
                )
            embedded_keys.append((row["table_name"], row["column_name"]))
            loaded += 1
        except Exception as exc:
            logger.warning(
                "Failed to load column embedding %s.%s: %s",
                row["table_name"], row["column_name"], exc,
            )

    # Evict any column of this schema that used to be annotated and no longer
    # is. Runs against what was ACTUALLY embedded, not what was selected, so a
    # row whose upsert failed above is left alone rather than deleted.
    evicted = await graph_store.delete_columns_not_in(
        datasource_id=datasource_id, tenant_id=tenant_id,
        schema_name=schema_name, keep=embedded_keys, db=db,
    )

    await db.flush()

    logger.info(
        "Loaded %d/%d column embeddings for ds=%s schema=%s (evicted %d stale).",
        loaded, len(rows), datasource_id, schema_name, evicted,
    )
    return loaded
