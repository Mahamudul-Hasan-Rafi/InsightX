"""
app/modules/code_domains/row_annotations.py
───────────────────────────────────────────
Row-level annotations on declared lookup tables (0026). Services FLUSH; the
router commits.

    upsert_row_annotation   save / edit one row's meaning (re-reads the row live)
    delete_row_annotation   remove one
    list_row_annotations    all annotations of one source (stale ones included)
    annotations_by_hash     merge stored annotations into a data-grid page
    refresh_source_rows     indexer hook: re-resolve every annotation against
                            the live table, flag stale ones, re-embed changes

The stored snapshot and the embedded document only ever contain STRICTLY
ungoverned columns (data_browser.TableShape.storable) — see that module.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.code_domain import CodeRowAnnotation
from app.modules.code_domains import data_browser
from app.modules.code_domains.rendering import build_row_document

logger = logging.getLogger(__name__)


def _item(r: CodeRowAnnotation) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "source_id": str(r.source_id),
        "table_name": r.table_name,
        "row_key": r.row_key or {},
        "row_key_hash": r.row_key_hash,
        "key_kind": r.key_kind,
        "row_snapshot": r.row_snapshot or {},
        "annotation": r.annotation,
        "synonyms": r.synonyms,
        "is_stale": bool(r.is_stale),
        "updated_by": r.updated_by,
        "updated_at": r.updated_at.isoformat() if r.updated_at else "",
    }


def _vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(str(v) for v in vec) + "]"


def document_for(source: dict[str, Any], row_key: dict, key_kind: str,
                 snapshot: dict, annotation: str, synonyms: Optional[list[str]]) -> str:
    return build_row_document(
        table=source["table_name"], row_key=row_key, key_kind=key_kind,
        code_column=source.get("code_column"), label_column=source.get("label_column"),
        snapshot=snapshot, annotation=annotation, synonyms=synonyms,
    )


async def list_row_annotations(source_id: str, tenant_id: str, db: AsyncSession) -> list[dict[str, Any]]:
    rows = (await db.execute(
        select(CodeRowAnnotation)
        .where(CodeRowAnnotation.source_id == uuid.UUID(str(source_id)),
               CodeRowAnnotation.tenant_id == tenant_id)
        .order_by(CodeRowAnnotation.is_stale.desc(), CodeRowAnnotation.updated_at.desc())
    )).scalars().all()
    return [_item(r) for r in rows]


async def annotations_by_hash(source_id: str, hashes: list[str], db: AsyncSession) -> dict[str, dict]:
    if not hashes:
        return {}
    rows = (await db.execute(
        select(CodeRowAnnotation).where(
            CodeRowAnnotation.source_id == uuid.UUID(str(source_id)),
            CodeRowAnnotation.row_key_hash.in_(hashes),
        )
    )).scalars().all()
    return {r.row_key_hash: _item(r) for r in rows}


async def upsert_row_annotation(
    *,
    datasource_id: str,
    source: dict[str, Any],
    tenant_id: str,
    user_id: str,
    row_key: dict[str, Optional[str]],
    annotation: str,
    synonyms: Optional[list[str]],
    db: AsyncSession,
) -> dict[str, Any]:
    """
    Store one row's annotation. The row is re-read LIVE by its key first: a
    stale grid (the row changed or vanished since the page loaded) must not
    attach a note to a row that is no longer there, and the snapshot that gets
    embedded must come from the database, never from the client.
    """
    from app.core.llm_factory import get_embed_fingerprint, get_embeddings
    from app.modules.datasources.service import get_datasource_runtime_config

    config = await get_datasource_runtime_config(datasource_id, tenant_id, db)
    config["schema_name"] = source["schema_name"]
    shape = await data_browser.load_shape(config, source["schema_name"], source, tenant_id, db)

    sent = {k.upper() for k in row_key}
    if sent != {c.upper() for c in shape.key_columns}:
        # The key changed under the grid (re-declared key columns, a newly
        # governed column…). Refuse rather than guess which row was meant.
        raise LookupError("This table's row key has changed since the grid was loaded — reload and try again.")

    row = await data_browser.find_row(config, shape, row_key)
    if row is None:
        raise LookupError("That row could not be found in the database any more (it may have changed). Reload the grid.")

    key = data_browser.extract_key(row, shape.key_columns)
    key_hash = data_browser.row_key_hash(key)
    snapshot = data_browser.snapshot_of(row, shape.storable)
    doc = document_for(source, key, shape.key_kind, snapshot, annotation, synonyms)
    embedder = await get_embeddings(tenant_id=tenant_id, db=db)
    vec = await embedder.aembed_query(doc)
    model = await get_embed_fingerprint(tenant_id=tenant_id, db=db)

    await db.execute(
        text("""
            INSERT INTO m3_code_row_annotations (
                source_id, datasource_id, tenant_id, schema_name, table_name,
                row_key, row_key_hash, key_kind, row_snapshot, annotation, synonyms,
                is_stale, embedded_text, embedding, embed_model, created_by, updated_by
            ) VALUES (
                :sid, :ds, :tid, :schema, :tbl,
                CAST(:key AS jsonb), :hash, :kind, CAST(:snap AS jsonb), :ann, CAST(:syn AS jsonb),
                false, :doc, CAST(:vec AS vector), :model, :uid, :uid
            )
            ON CONFLICT (source_id, row_key_hash) DO UPDATE SET
                row_key = EXCLUDED.row_key, key_kind = EXCLUDED.key_kind,
                row_snapshot = EXCLUDED.row_snapshot, annotation = EXCLUDED.annotation,
                synonyms = EXCLUDED.synonyms, is_stale = false,
                embedded_text = EXCLUDED.embedded_text, embedding = EXCLUDED.embedding,
                embed_model = EXCLUDED.embed_model, updated_by = EXCLUDED.updated_by,
                updated_at = NOW()
        """),
        {
            "sid": source["id"], "ds": str(uuid.UUID(str(datasource_id))), "tid": tenant_id,
            "schema": source["schema_name"], "tbl": source["table_name"],
            "key": json.dumps(key), "hash": key_hash, "kind": shape.key_kind,
            "snap": json.dumps(snapshot), "ann": annotation,
            "syn": json.dumps(synonyms) if synonyms else None,
            "doc": doc, "vec": _vec_literal(vec), "model": model, "uid": user_id,
        },
    )
    await db.flush()
    stored = (await db.execute(
        select(CodeRowAnnotation).where(
            CodeRowAnnotation.source_id == uuid.UUID(source["id"]),
            CodeRowAnnotation.row_key_hash == key_hash,
        )
    )).scalar_one()
    await db.refresh(stored)
    return _item(stored)


async def delete_row_annotation(source_id: str, row_key_hash: str, tenant_id: str, db: AsyncSession) -> bool:
    res = await db.execute(
        text("""
            DELETE FROM m3_code_row_annotations
            WHERE source_id = :sid AND row_key_hash = :hash AND tenant_id = :tid
        """),
        {"sid": str(uuid.UUID(str(source_id))), "hash": row_key_hash, "tid": tenant_id},
    )
    return (res.rowcount or 0) > 0


async def refresh_source_rows(
    *,
    config: dict,
    source: dict[str, Any],
    tenant_id: str,
    db: AsyncSession,
) -> dict[str, Any]:
    """
    Indexer hook for ONE source: re-resolve every annotation against the live
    table. Returns {checked, stale, embedded, notes} where `notes` maps
    (group value, code) to its annotation, for folding into domain values —
    group being the discriminator (category) or parent (hierarchy) value.

    One read of the table (the annotations' rows are matched in Python by key
    hash); then, per annotation:
      * found     -> refresh the snapshot, clear is_stale, re-embed only if the
                     document or the embed model changed (incremental);
      * not found -> is_stale = true (kept for the annotator, never retrieved).
    """
    from app.core.llm_factory import (
        embed_documents_batched,
        get_embed_fingerprint,
        get_embeddings,
    )

    out: dict[str, Any] = {"checked": 0, "stale": 0, "embedded": 0, "notes": {}}
    stored = (await db.execute(
        select(CodeRowAnnotation).where(CodeRowAnnotation.source_id == uuid.UUID(source["id"]))
    )).scalars().all()
    if not stored:
        return out

    shape = await data_browser.load_shape(config, source["schema_name"], source, tenant_id, db)
    live = {}
    for r in await data_browser.read_all_rows(config, shape):
        live.setdefault(data_browser.row_key_hash(data_browser.extract_key(r, shape.key_columns)), r)

    model = await get_embed_fingerprint(tenant_id=tenant_id, db=db)
    pending: list[tuple[CodeRowAnnotation, str]] = []
    code_col = source.get("code_column")
    group_col = source.get("discriminator_column") or source.get("parent_column")
    for ann in stored:
        out["checked"] += 1
        row = live.get(ann.row_key_hash)
        if row is None:
            if not ann.is_stale:
                ann.is_stale = True
            out["stale"] += 1
            continue
        ann.is_stale = False
        ann.row_snapshot = data_browser.snapshot_of(row, shape.storable)
        doc = document_for(source, ann.row_key or {}, ann.key_kind, ann.row_snapshot, ann.annotation, ann.synonyms)
        if doc != ann.embedded_text or ann.embed_model != model or ann.embedding is None:
            pending.append((ann, doc))
        if code_col:
            # Keyed on (group, code): codes repeat across domains ('001' is a
            # leave type AND an employee category), so a bare code would put
            # one row's note on every domain sharing that code.
            upper = {k.upper(): v for k, v in row.items()}
            code = data_browser.norm_value(upper.get(code_col.upper()))
            group = data_browser.norm_value(upper.get(group_col.upper())) if group_col else None
            if code is not None:
                out["notes"][(group, code)] = ann.annotation.strip()

    if pending:
        embedder = await get_embeddings(tenant_id=tenant_id, db=db)
        # Batched for the same reason as the domain embed in indexer.py: one
        # source can carry hundreds of annotated rows, and embedding them in a
        # single request has to finish inside settings.embed_timeout_seconds.
        # This runs in the SAME endpoint as that call, so leaving it unbatched
        # would just move the timeout a few lines earlier.
        vectors = await embed_documents_batched(embedder, [d for _, d in pending])
        for (ann, doc), vec in zip(pending, vectors):
            await db.execute(
                text("""
                    UPDATE m3_code_row_annotations
                       SET embedded_text = :doc, embedding = CAST(:vec AS vector),
                           embed_model = :model, updated_at = NOW()
                     WHERE id = :id
                """),
                {"doc": doc, "vec": _vec_literal(vec), "model": model, "id": str(ann.id)},
            )
        out["embedded"] = len(pending)
    await db.flush()
    return out
