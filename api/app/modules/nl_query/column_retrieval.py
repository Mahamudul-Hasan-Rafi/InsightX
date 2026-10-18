"""Independent M3-owned column evidence for the guarded retrieval orchestrator.

The shared identity index contains no restricted columns. Current metadata is
joined again BEFORE each channel ranks/limits, closing stale-index and newly
restricted-column exposure. Details are fetched only after permitted matches.
"""
from __future__ import annotations

import json
import re
import uuid

from sqlalchemy import text

from app.core.config import settings
from app.core.llm_factory import get_embed_fingerprint, get_embeddings
from app.modules.nl_query.retrieval_errors import metadata_savepoint, RetrievalIndexUnavailable

_BATCH_SIZE = 64
_SOURCE_SCOPE = """
    c.datasource_id=:ds AND c.tenant_id=:tenant AND c.schema_name=:schema
    AND NOT coalesce(c.is_stale, false)
    AND lower(coalesce(c.sensitivity_tag, '')) <> 'restricted'
    AND NOT EXISTS (SELECT 1 FROM table_annotations t
        WHERE t.datasource_id=c.datasource_id AND t.tenant_id=c.tenant_id
          AND t.schema_name=c.schema_name AND t.table_name=c.table_name AND t.is_stale)
"""
_LIVE_JOIN = """
    JOIN column_annotations c ON c.datasource_id=e.datasource_id AND c.tenant_id=e.tenant_id
        AND c.schema_name=e.schema_name AND c.table_name=e.table_name AND c.column_name=e.column_name
        AND c.id=e.column_annotation_id
"""


def column_identity(row: dict) -> str:
    from app.modules.nl_query.context_builder import strip_runtime_instructions
    lines = [f"TABLE: {row['table_name']}", f"SCHEMA: {row['schema_name']}",
             f"COLUMN: {row['column_name']}"]
    desc = row.get("business_description")
    if not desc or not desc.strip():
        # A deterministic fallback, not an inferred business fact. Full legacy
        # prose remains available at the detail layer rather than in this vector.
        legacy = strip_runtime_instructions(row.get("annotation") or "")
        desc = re.split(r"(?<=[.!?])\s+|\n", legacy, maxsplit=1)[0][:240]
    desc = strip_runtime_instructions(desc or "")
    if desc:
        lines.append(f"BUSINESS DESCRIPTION: {desc}")
    synonyms = sorted({x.strip() for x in row.get("synonyms") or [] if x.strip()},
                      key=lambda x: (x.casefold(), x))
    if synonyms:
        lines.append("SYNONYMS: " + "\n".join(synonyms))
    for field, title in (("semantic_role", "ROLE"), ("data_type", "TYPE"),
                         ("unit", "UNIT"), ("temporal_role", "TEMPORAL ROLE")):
        value = strip_runtime_instructions(row.get(field) or "")
        if value:
            lines.append(f"{title}: {value}")
    domain = (row.get("value_semantics") or {}).get("code_domain")
    if domain:
        lines.append(f"CODE DOMAIN: {domain}")
    return "\n".join(lines)


async def index_columns(datasource_id, schema_name, tenant_id, db, *, table_name=None, force=False):
    """Incrementally refresh one table or all known columns, never on a question."""
    if not settings.m3_column_index_enabled:
        return {"enabled": False}
    params = {"ds": str(uuid.UUID(datasource_id)), "schema": schema_name, "tenant": tenant_id}
    extra = " AND c.table_name=:table" if table_name is not None else ""
    if table_name is not None:
        params["table"] = table_name
    sources = [dict(r) for r in (await db.execute(text(
        f"SELECT c.* FROM column_annotations c WHERE {_SOURCE_SCOPE}{extra} ORDER BY c.table_name,c.column_name"
    ), params)).mappings().all()]
    fingerprint = await get_embed_fingerprint(tenant_id=tenant_id, db=db)
    old = {(r["table_name"], r["column_name"]): dict(r) for r in (await db.execute(text(
        "SELECT table_name,column_name,identity_text,embed_model FROM m3_column_embeddings "
        "WHERE datasource_id=:ds AND tenant_id=:tenant AND schema_name=:schema" +
        (" AND table_name=:table" if table_name is not None else "")
    ), params)).mappings().all()}
    cards = [(r, column_identity(r)) for r in sources]
    pending = [(r, card) for r, card in cards if force or
        old.get((r["table_name"],r["column_name"]), {}).get("identity_text") != card or
        old.get((r["table_name"],r["column_name"]), {}).get("embed_model") != fingerprint]
    # Evict by current source membership, not by the set of changed cards.
    evicted = await db.execute(text(f"""
        DELETE FROM m3_column_embeddings e
        WHERE e.datasource_id=:ds AND e.tenant_id=:tenant AND e.schema_name=:schema
          {"AND e.table_name=:table" if table_name is not None else ""}
          AND NOT EXISTS (SELECT 1 FROM column_annotations c
              WHERE c.table_name=e.table_name AND c.column_name=e.column_name AND {_SOURCE_SCOPE})
    """), params)
    embedder = await get_embeddings(tenant_id=tenant_id, db=db) if pending else None
    for start in range(0, len(pending), _BATCH_SIZE):
        batch = pending[start:start + _BATCH_SIZE]
        vectors = await embedder.aembed_documents([card for _, card in batch])
        if len(vectors) != len(batch) or any(len(v) != 1024 for v in vectors):
            raise ValueError("column embedding provider returned invalid dimensions/count")
        for (row, card), vector in zip(batch, vectors):
            await db.execute(text("""
                INSERT INTO m3_column_embeddings
                    (datasource_id,tenant_id,schema_name,table_name,column_name,column_annotation_id,identity_text,embedding,embed_model)
                VALUES (:ds,:tenant,:schema,:table,:column,:annotation_id,:card,CAST(:vector AS vector),:model)
                ON CONFLICT (datasource_id,tenant_id,schema_name,table_name,column_name)
                DO UPDATE SET identity_text=EXCLUDED.identity_text, embedding=EXCLUDED.embedding,
                              column_annotation_id=EXCLUDED.column_annotation_id,
                              embed_model=EXCLUDED.embed_model,indexed_at=NOW()
            """), {**params, "table":row["table_name"], "column":row["column_name"],
                    "annotation_id":row["id"], "card":card, "vector":json.dumps(vector), "model":fingerprint})
    await db.flush()
    return {"enabled": True, "indexed_columns":len(cards), "reembedded_columns":len(pending),
            "unchanged_columns":len(cards)-len(pending), "evicted_columns":evicted.rowcount,
            "embed_model":fingerprint}


def exact_identifiers(question: str, schema_name: str | None = None) -> tuple[list[str], list[str], list[str]]:
    """Physical identifiers only: no substring matching, no SQL interpolation."""
    identifier = r'[A-Za-z_][A-Za-z0-9_$#]*'
    qualified = re.findall(rf'(?<![\w$#])(?:"?({identifier})"?\.)?"?({identifier})"?\."?({identifier})"?(?![\w$#])', question)
    tables, columns = [], []
    for schema, table, column in qualified:
        if schema_name is not None and schema and schema.casefold() != schema_name.casefold():
            continue
        tables.append(table.upper()); columns.append(column.upper())
    # Qualified tokens must not also become bare-column matches on another table.
    remainder = re.sub(rf'(?:"?{identifier}"?\.){{1,2}}"?{identifier}"?', ' ', question)
    bare = [x.upper() for x in re.findall(rf'(?<![\w$#])({identifier})(?![\w$#])', remainder)]
    return bare, tables, columns


def fuse_columns(channels: dict, top_k: int) -> list[dict]:
    from app.modules.nl_query.context_builder import _RRF_K
    candidates = {}
    for channel, hits in channels.items():
        for rank, hit in enumerate(hits, 1):
            key = (hit["table_name"],hit["column_name"])
            candidate = candidates.setdefault(key, {**hit, "rrf_score":0.0,
                "exact_match":False, "document_dense_rank":None,
                "identity_dense_rank":None, "lexical_rank":None, "exact_rank":None})
            field = {"dense":"identity_dense_rank", "lexical":"lexical_rank", "exact":"exact_rank"}[channel]
            candidate[field] = rank
            if channel == "exact":
                candidate["exact_match"] = True
            else:
                candidate["rrf_score"] += 1.0 / (_RRF_K + rank)
    ranked = sorted(candidates.values(), key=lambda c:(not c["exact_match"], -c["rrf_score"],
        c["schema_name"], c["table_name"], c["column_name"]))[:top_k]
    for rank, hit in enumerate(ranked, 1):
        hit["fused_rank"] = rank
        hit["id"] = str(hit["id"])
        hit["qualified_name"] = f"{hit['schema_name']}.{hit['table_name']}.{hit['column_name']}"
    return ranked


async def retrieve_columns(datasource_id, schema_name, tenant_id, question, db, *,
                           allowed_tables=None, top_k=20, include_details=False,
                           q_vec_str=None, q_embed_model=None, skip_dense=False):
    # Exact/FTS/model/detail SQL is isolated as well as the dense statement.
    # A metadata failure is operational; provider-only failures still degrade
    # inside the implementation and return usable exact/lexical evidence.
    async with metadata_savepoint(db):
        return await _retrieve_columns(datasource_id, schema_name, tenant_id, question, db,
            allowed_tables=allowed_tables, top_k=top_k, include_details=include_details,
            q_vec_str=q_vec_str, q_embed_model=q_embed_model, skip_dense=skip_dense)


async def _retrieve_columns(datasource_id, schema_name, tenant_id, question, db, *,
                            allowed_tables=None, top_k=20, include_details=False,
                            q_vec_str=None, q_embed_model=None, skip_dense=False):
    if not settings.m3_column_index_enabled:
        raise ValueError("M3 column index is disabled")
    if not 1 <= top_k <= 100:
        raise ValueError("top_k must be between 1 and 100")
    params = {"ds":str(uuid.UUID(datasource_id)), "schema":schema_name, "tenant":tenant_id,
              "question":question, "depth":max(20,top_k)}
    scope = _SOURCE_SCOPE
    if allowed_tables is not None:
        params["allowed"] = sorted(allowed_tables)
        scope += " AND c.table_name=ANY(:allowed)"
    base = f"SELECT e.id,e.schema_name,e.table_name,e.column_name,e.embed_model FROM m3_column_embeddings e {_LIVE_JOIN} WHERE {scope}"
    availability = (await db.execute(text(f"""
        SELECT EXISTS(SELECT 1 FROM m3_column_embeddings e {_LIVE_JOIN} WHERE {scope}) AS has_index,
               EXISTS(SELECT 1 FROM column_annotations c WHERE {scope}) AS has_source
    """), params)).mappings().first()
    if not availability["has_source"]:
        return {"columns": [], "parent_table_best_rank": {}, "best_parent_table_hit": None,
                "embed_model": None, "degraded": []}
    if not availability["has_index"]:
        raise RetrievalIndexUnavailable("The permitted M3 column retrieval index is unavailable. Run an authorized index pass before column retrieval.")
    bare, tables, columns = exact_identifiers(question, schema_name)
    params.update(bare=bare, exact_tables=tables, exact_columns=columns)
    # Parallel arrays preserve table-column pairs; separate ANY predicates
    # would silently match the Cartesian product of qualified identifiers.
    exact = (await db.execute(text(base + """
        AND (upper(c.column_name)=ANY(:bare) OR EXISTS (
            SELECT 1 FROM unnest(CAST(:exact_tables AS text[]),CAST(:exact_columns AS text[])) x(t,col)
            WHERE upper(c.table_name)=x.t AND upper(c.column_name)=x.col))
        ORDER BY e.schema_name,e.table_name,e.column_name LIMIT :depth
    """),params)).mappings().all()
    from app.modules.nl_query.context_builder import _TSQUERY_OR
    lexical = (await db.execute(text(base + f"""
        AND to_tsvector('english',e.identity_text) @@ {_TSQUERY_OR}
        ORDER BY ts_rank_cd(to_tsvector('english',e.identity_text),{_TSQUERY_OR}) DESC,
                 e.table_name,e.column_name LIMIT :depth
    """),{**params,"q_text":question})).mappings().all()
    fingerprint = None
    degraded = []
    dense = []
    try:
        # A failed shared question embedding is not another provider attempt.
        # Exact/FTS remain available, with an explicit degraded diagnostic.
        if skip_dense:
            raise ValueError("Shared question embedding unavailable")
        async with metadata_savepoint(db):
            fingerprint = await get_embed_fingerprint(tenant_id=tenant_id, db=db)
        if q_vec_str is not None and q_embed_model != fingerprint:
            raise ValueError("reused question vector has different model provenance")
        if q_vec_str is None:
            async with metadata_savepoint(db):
                embedder = await get_embeddings(tenant_id=tenant_id, db=db)
            vector = await embedder.aembed_query(question)
            if len(vector) != 1024:
                raise ValueError("question vector dimension mismatch")
            q_vec_str = json.dumps(vector)
        # A failing vector query rolls back only its savepoint; exact and
        # lexical results remain usable rather than leaving the session failed.
        async with db.begin_nested():
            dense = (await db.execute(text(base + """
                AND e.embed_model=:model ORDER BY e.embedding <=> CAST(:q_vec AS vector),
                    e.table_name,e.column_name LIMIT :depth
            """),{**params,"model":fingerprint,"q_vec":q_vec_str})).mappings().all()
    except RetrievalIndexUnavailable:
        raise
    except Exception as exc:
        degraded.append("dense_unavailable:" + type(exc).__name__)
    hits = fuse_columns({"dense":dense,"lexical":lexical,"exact":exact},top_k)
    qualified_pairs = set(zip(tables,columns))
    for hit in hits:
        hit["exact_match_evidence"] = []
        if hit["exact_match"]:
            if (hit["table_name"].upper(),hit["column_name"].upper()) in qualified_pairs:
                hit["exact_match_evidence"].append(hit["qualified_name"])
            if hit["column_name"].upper() in bare:
                hit["exact_match_evidence"].append(hit["column_name"])
    if include_details and hits:
        details = await fetch_column_details([h["id"] for h in hits], params, scope, db)
        for hit in hits:
            hit["details"] = details.get(hit["id"],{})
    parent_best = {}
    for hit in hits:
        parent_best.setdefault(hit["table_name"],hit["fused_rank"])
    return {"columns":hits, "parent_table_best_rank":parent_best,
            "best_parent_table_hit":hits[0]["table_name"] if hits else None,
            "embed_model":fingerprint,"degraded":degraded}


async def fetch_column_details(ids, params, scope, db):
    # Reapply visibility when fetching details. Never return samples or raw
    # join templates that might mention an unauthorized third-party column.
    rows = (await db.execute(text(f"""
        SELECT e.id,coalesce(c.extended_annotation,c.annotation) AS extended_annotation,
               c.unit,c.temporal_role,c.value_semantics,
               c.data_quality_flag,c.coverage_note,c.is_primary_key,c.is_foreign_key
        FROM m3_column_embeddings e {_LIVE_JOIN}
        WHERE {scope} AND e.id=ANY(CAST(:ids AS uuid[]))
    """),{**params,"ids":ids})).mappings().all()
    result = {str(r["id"]):{k:v for k,v in dict(r).items() if k != "id"} for r in rows}
    roles = (await db.execute(text(f"""
        SELECT e.id,r.from_table,r.from_column,r.to_table,r.to_column,r.relationship_type
        FROM m3_column_embeddings e {_LIVE_JOIN}
        JOIN table_relationships r ON r.datasource_id=e.datasource_id AND r.tenant_id=e.tenant_id
          AND r.schema_name=e.schema_name AND
          ((r.from_table=e.table_name AND r.from_column=e.column_name) OR
           (r.to_table=e.table_name AND r.to_column=e.column_name))
        JOIN column_annotations a ON a.datasource_id=r.datasource_id AND a.tenant_id=r.tenant_id
          AND a.schema_name=r.schema_name AND a.table_name=r.from_table AND a.column_name=r.from_column
        JOIN column_annotations b ON b.datasource_id=r.datasource_id AND b.tenant_id=r.tenant_id
          AND b.schema_name=r.schema_name AND b.table_name=r.to_table AND b.column_name=r.to_column
        WHERE {scope} AND e.id=ANY(CAST(:ids AS uuid[]))
          AND r.discovery_method IN ('manual','fk_constraint','value_overlap_verified')
          AND NOT coalesce(a.is_stale,false) AND NOT coalesce(b.is_stale,false)
          AND lower(coalesce(a.sensitivity_tag,'')) <> 'restricted'
          AND lower(coalesce(b.sensitivity_tag,'')) <> 'restricted'
          AND NOT EXISTS (SELECT 1 FROM table_annotations t
              WHERE t.datasource_id=a.datasource_id AND t.tenant_id=a.tenant_id
                AND t.schema_name=a.schema_name AND t.table_name=a.table_name AND t.is_stale)
          AND NOT EXISTS (SELECT 1 FROM table_annotations t
              WHERE t.datasource_id=b.datasource_id AND t.tenant_id=b.tenant_id
                AND t.schema_name=b.schema_name AND t.table_name=b.table_name AND t.is_stale)
          {"AND r.from_table=ANY(:allowed) AND r.to_table=ANY(:allowed)" if "allowed" in params else ""}
        ORDER BY r.from_table,r.from_column,r.to_table,r.to_column
    """),{**params,"ids":ids})).mappings().all()
    for row in roles:
        result[str(row["id"])].setdefault("relationship_roles",[]).append(
            {k:v for k,v in dict(row).items() if k != "id"})
    return result
