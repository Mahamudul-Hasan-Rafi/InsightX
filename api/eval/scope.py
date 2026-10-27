"""Read-only evaluation scope and freshness checks; never repairs an index.

Only fingerprints and counts leave this module. Annotation cards, vectors,
credentials and provider keys are deliberately absent from scorecard identity.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict

from sqlalchemy import text


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str,
                                    separators=(",", ":")).encode()).hexdigest()


def validate_table_index(sources, columns, relationships, index, schema, model,
                         *, normalized: bool, hide_restricted: bool) -> dict:
    """Validate exact current membership, both vector channels and source text."""
    from app.modules.nl_query.context_builder import (
        _build_table_document, column_has_description, effective_table_description,
        is_indexable_table, table_heading,
    )
    by_table, rels = defaultdict(list), defaultdict(list)
    for col in columns:
        if not col.get("is_stale") and not (hide_restricted and col.get("sensitivity_tag") == "restricted"):
            by_table[col["table_name"]].append(col)
    # Match the existing index renderer's DISTINCT and stable ordering exactly.
    # Inputs already use the indexer's PostgreSQL ORDER BY. Python lexical
    # sorting differs from database collation (especially '_' identifiers), so
    # a Python re-sort would falsely mark byte-identical documents stale.
    edges = list(dict.fromkeys((r["from_table"], r["from_column"], r["to_table"], r["to_column"])
                               for r in relationships))
    for ft, fc, tt, tc in edges:
        rels[ft].append(dict(from_column=fc, to_table=tt, to_column=tc))
    expected = {r["table_name"]: r for r in sources if not r.get("is_stale") and
                is_indexable_table(effective_table_description(r), any(
                    column_has_description(c) and not c.get("is_stale")
                    for c in columns if c["table_name"] == r["table_name"]))}
    stored = {r["table_name"]: r for r in index}
    if not expected:
        raise ValueError("Evaluation table index is empty: no current indexable source tables")
    if set(stored) != set(expected):
        raise ValueError("Evaluation table index membership is incomplete or stale")
    text_mismatches = []
    for name, source in expected.items():
        row = stored[name]
        if row.get("embed_model") != model or not row.get("document_vector") or not row.get("identity_vector"):
            raise ValueError("Evaluation table vectors are missing or have stale model provenance")
        metadata = dict(source) if normalized else None
        # Same effective description the indexer uses (legacy text, else the
        # structured business description).
        heading = table_heading(schema, name, effective_table_description(source), metadata)
        document = _build_table_document(schema, name, effective_table_description(source),
                                         by_table[name], rels[name])
        channels = []
        if row.get("heading_text") != heading:
            channels.append("heading")
        if row.get("embedded_text") != document:
            channels.append("document")
        if channels:
            # Current physical names and channel labels are safe scope evidence;
            # neither indexed text nor actual annotation content enters errors.
            text_mismatches.append(f"{name}({'+'.join(channels)})")
    if text_mismatches:
        raise ValueError(f"Evaluation table index text differs for {len(text_mismatches)} table(s): "
                         + ", ".join(text_mismatches) + "; run an explicit index pass")
    return {"tables": len(stored), "headings": len(stored), "model_current": True}


def validate_column_index(columns, tables, index, model) -> dict:
    from app.modules.nl_query.column_retrieval import column_identity
    stale_tables = {t["table_name"] for t in tables if t.get("is_stale")}
    expected = {(r["table_name"], r["column_name"]): r for r in columns
                if not r.get("is_stale") and r["table_name"] not in stale_tables
                and (r.get("sensitivity_tag") or "").lower() != "restricted"}
    stored = {(r["table_name"], r["column_name"]): r for r in index}
    if not expected:
        raise ValueError("Evaluation column index is empty: no current indexable source columns")
    if set(stored) != set(expected):
        raise ValueError("Evaluation column index membership is incomplete or stale")
    for key, source in expected.items():
        row = stored[key]
        if (row.get("embed_model") != model or not row.get("vector_digest") or
            str(row.get("column_annotation_id")) != str(source.get("id")) or
            row.get("identity_text") != column_identity(source)):
            raise ValueError("Evaluation column index text, source identity, vector, or model is stale")
    normalized = sum(bool((r.get("business_description") or "").strip()) for r in expected.values())
    physical = sum(not (r.get("business_description") or "").strip() and
                   not (r.get("annotation") or "").strip() for r in expected.values())
    return {"columns": len(stored), "normalized_descriptions": normalized,
            "legacy_description_fallback": len(stored) - normalized - physical,
            "physical_identity_fallback": physical, "model_current": True}


async def evaluation_snapshot(suite, db, *, require_columns=True,
                              require_indexes=True, require_tables=True) -> dict:
    """Freeze exact registration/schema/configuration and reject stale indexes.

    The target database is never opened: all statements read the metadata DB.
    A legitimate name fallback can select a re-registration, but its actual
    name and ID are recorded rather than copying the dataset's old label.
    """
    from app.core.config import settings
    from app.core.llm_factory import get_embed_fingerprint, resolve_model_name
    from app.modules.model_config.service import get_effective_config
    from app.modules.nl_query.column_governance import hide_restricted_columns
    params = {"ds": suite.datasource_id, "tenant": suite.tenant, "schema": suite.schema}
    target = (await db.execute(text("""
        SELECT id::text AS datasource_id,name,tenant_id,engine,is_active
        FROM datasources WHERE id=CAST(:ds AS uuid) AND tenant_id=:tenant
    """), params)).mappings().first()
    if not target or not target["is_active"]:
        raise ValueError("Evaluation target is absent, inactive, or outside the selected tenant")
    if require_indexes and not (await db.execute(text(
        "SELECT 1 FROM tenant_model_config WHERE tenant_id=:tenant"), params)).scalar():
        # Factory configuration reads bootstrap unconfigured tenants. Rejecting
        # here keeps the evaluation preflight itself strictly read-only.
        raise ValueError("Evaluation requires an existing tenant model configuration")
    model = await get_embed_fingerprint(tenant_id=suite.tenant, db=db)
    sql_model = await resolve_model_name(purpose="sql", tenant_id=suite.tenant, db=db)
    config = await get_effective_config(tenant_id=suite.tenant, db=db)
    # Explicit allowlist: never serialize a config object containing credentials.
    model_config = {key: getattr(config, key, None) for key in (
        "use_cloud", "provider_sql", "provider_embed", "ollama_base_url",
        "ollama_sql_model", "ollama_embed_model", "openrouter_endpoint",
        "openrouter_sql_model", "openrouter_embed_model", "updated_at")}
    metadata = {}
    for name in ("table_annotations", "column_annotations", "table_relationships"):
        ordering = {"table_annotations": "table_name,id",
                    "column_annotations": "table_name,column_name,id",
                    "table_relationships": "from_table,from_column,to_table,to_column,id"}[name]
        rows = (await db.execute(text(f"SELECT to_jsonb(a) AS row FROM {name} a "
            "WHERE datasource_id=CAST(:ds AS uuid) AND tenant_id=:tenant AND schema_name=:schema "
            f"ORDER BY {ordering}"), params)).scalars().all()
        metadata[name] = [dict(r) for r in rows]
    table_index = (await db.execute(text("""
        SELECT table_name,embedded_text,heading_text,embed_model,
               md5(embedding::text) AS document_vector,
               md5(heading_embedding::text) AS identity_vector
        FROM m3_table_embeddings WHERE datasource_id=CAST(:ds AS uuid)
          AND tenant_id=:tenant AND schema_name=:schema ORDER BY table_name
    """), params)).mappings().all()
    column_index = (await db.execute(text("""
        SELECT table_name,column_name,column_annotation_id,identity_text,embed_model,
               md5(embedding::text) AS vector_digest
        FROM m3_column_embeddings WHERE datasource_id=CAST(:ds AS uuid)
          AND tenant_id=:tenant AND schema_name=:schema ORDER BY table_name,column_name
    """), params)).mappings().all() if require_columns else []
    tables = metadata["table_annotations"]
    columns = metadata["column_annotations"]
    coverage = {}
    if require_indexes:
        if require_tables:
            coverage["table"] = validate_table_index(tables, columns, metadata["table_relationships"],
                table_index, suite.schema, model,
                normalized=settings.retrieval_normalized_table_identity_enabled,
                hide_restricted=hide_restricted_columns())
        if require_columns:
            if not settings.m3_column_index_enabled:
                raise ValueError("Independent M3 column index must be enabled for this evaluation")
            coverage["column"] = validate_column_index(columns, tables, column_index, model)
    return {"datasource_id": str(target["datasource_id"]), "datasource_name": target["name"],
            "tenant": suite.tenant, "schema": suite.schema, "engine": target["engine"],
            "embedding_model": model, "sql_model": sql_model,
            "model_config_fingerprint": digest(model_config), "metadata_fingerprint": digest(metadata),
            "table_index_fingerprint": digest([dict(r) for r in table_index]),
            "column_index_fingerprint": digest([dict(r) for r in column_index]) if require_columns else None,
            "representation_config": {"normalized_table_identity": settings.retrieval_normalized_table_identity_enabled,
                "m3_column_index": settings.m3_column_index_enabled,
                "hybrid": settings.retrieval_hybrid_enabled, "lexical_or": settings.retrieval_lexical_or_enabled,
                "column_pruning": settings.ddl_column_pruning_enabled},
            "coverage": coverage}


def assert_same_snapshot(before, after) -> None:
    keys = ("datasource_id", "tenant", "schema", "embedding_model", "sql_model",
            "model_config_fingerprint", "metadata_fingerprint", "table_index_fingerprint",
            "column_index_fingerprint", "representation_config")
    if any(before.get(key) != after.get(key) for key in keys):
        raise ValueError("Evaluation metadata, index, scope, or effective model configuration changed during comparison")
