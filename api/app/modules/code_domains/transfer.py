"""
app/modules/code_domains/transfer.py
────────────────────────────────────
Declared lookup tables + their row annotations in the annotation export file
(format v7, annotations/transfer_service.py). Kept here, next to the module
that owns the tables, so the transfer service only orchestrates.

WHAT CROSSES: the declaration's structure hints and each row annotation's
key + text + synonyms. WHAT DOES NOT: ids, snapshots, embedded documents and
vectors — all describe the SOURCE database's rows and are rebuilt from the
TARGET's rows on its next "Index code domains" (row_annotations.
refresh_source_rows), which also marks any annotation whose row the target
does not have as stale. Until that index runs, imported rows are stored but
not retrievable (no document, no vector) — the import says so in a warning.

The same rules as the rest of the importer apply: a table absent from the
target or outside the caller's grants is skipped and NAMED, never written.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Optional

from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.code_domain import CodeLookupSource, CodeRowAnnotation
from app.modules.code_domains.data_browser import effective_row_filters, row_key_hash
from app.modules.code_domains.schemas import CodeLookupStructure

logger = logging.getLogger(__name__)


def _visible(table: str, allowed_tables: Optional[set[str]]) -> bool:
    return allowed_tables is None or table.upper() in {t.upper() for t in allowed_tables}


async def export_code_lookups(
    *, ds_uuid: uuid.UUID, tenant_id: str, schema_name: str,
    allowed_tables: Optional[set[str]], db: AsyncSession,
) -> Optional[list[dict[str, Any]]]:
    """
    The schema's declarations the caller may see, each with its NON-stale row
    annotations. None when the tables cannot be read (a database without 0026)
    — "this file says nothing about lookups", so a later `replace` cannot wipe
    the target's. Savepointed so a failure never aborts the export.
    """
    try:
        async with db.begin_nested():
            sources = list((await db.execute(
                select(CodeLookupSource).where(
                    CodeLookupSource.datasource_id == ds_uuid, CodeLookupSource.tenant_id == tenant_id,
                    CodeLookupSource.schema_name == schema_name,
                ).order_by(CodeLookupSource.table_name)
            )).scalars().all())
            rows = list((await db.execute(
                select(CodeRowAnnotation).where(
                    CodeRowAnnotation.source_id.in_([s.id for s in sources] or [uuid.uuid4()]),
                    CodeRowAnnotation.is_stale.is_(False),
                ).order_by(CodeRowAnnotation.row_key_hash)
            )).scalars().all())
    except Exception as exc:  # noqa: BLE001 — lookups are optional in an export
        logger.warning("Annotation export: code lookups could not be read (%s); exported without them.", exc)
        return None

    by_source: dict[uuid.UUID, list[CodeRowAnnotation]] = {}
    for r in rows:
        by_source.setdefault(r.source_id, []).append(r)
    out: list[dict[str, Any]] = []
    for s in sources:
        if not _visible(s.table_name, allowed_tables):
            continue
        view = {"row_filters": s.row_filters, "filter_column": s.filter_column, "filter_value": s.filter_value}
        out.append({
            "table_name": s.table_name,
            "key_columns": s.key_columns, "code_column": s.code_column,
            "label_column": s.label_column, "discriminator_column": s.discriminator_column,
            "parent_column": s.parent_column, "root_markers": s.root_markers,
            "row_filters": effective_row_filters(view) or None,
            "reference_format": s.reference_format,
            "row_annotations": [
                {"row_key": r.row_key, "key_kind": r.key_kind, "annotation": r.annotation,
                 "synonyms": r.synonyms}
                for r in by_source.get(s.id, [])
            ],
        })
    return out


def _canonical(name: Optional[str], cols: Optional[set[str]]) -> Optional[str]:
    """Live casing for a column name, or raise when the target lacks it."""
    if not name or cols is None:
        return name
    hit = {c.upper(): c for c in cols}.get(name.upper())
    if hit is None:
        raise ValueError(f"column {name} is not in this database")
    return hit


async def import_code_lookups(
    *,
    ds_uuid: uuid.UUID,
    tenant_id: str,
    schema_name: str,
    lookups: Optional[list[Any]],
    replace: bool,
    allowed_tables: Optional[set[str]],
    live_tables: Optional[set[str]],
    live_columns: Optional[dict[str, set[str]]],
    db: AsyncSession,
) -> tuple[dict[str, int], list[str], list[str]]:
    """
    Write a file's lookup declarations and row annotations. Returns
    (counts, skipped "TABLE (reason)" list, warnings).

      * lookups is None (v1-v6 file) -> nothing happens, even in replace.
      * replace -> the schema's declarations the caller may see are deleted
        first (CASCADE removes their domains and row annotations).
      * merge   -> an existing declaration keeps its structure unless it is
        flat and the file declares one (merge never erases); row annotations
        upsert by key hash, the file's text winning for the same row.
      * a table the TARGET lacks — or cannot be checked because the database
        was unreachable — is skipped: a declaration exists to be read live,
        so one that cannot be validated is not written.
    """
    counts = {"code_lookups_created": 0, "code_lookups_updated": 0,
              "code_lookups_deleted": 0, "code_row_annotations_imported": 0}
    skipped: list[str] = []
    warnings: list[str] = []
    if lookups is None:
        return counts, skipped, warnings

    scope = (CodeLookupSource.datasource_id == ds_uuid, CodeLookupSource.tenant_id == tenant_id,
             CodeLookupSource.schema_name == schema_name)
    existing = list((await db.execute(select(CodeLookupSource).where(*scope))).scalars().all())
    if replace:
        for s in existing:
            if _visible(s.table_name, allowed_tables):
                await db.delete(s)
                counts["code_lookups_deleted"] += 1
        await db.flush()
        existing = [s for s in existing if not _visible(s.table_name, allowed_tables)]
    by_table = {s.table_name.upper(): s for s in existing}
    live_by_upper = {t.upper(): t for t in (live_tables or set())}

    for item in lookups:
        name = item.table_name
        if not _visible(name, allowed_tables):
            skipped.append(f"{name} (outside your permissions)")
            continue
        if live_tables is None:
            skipped.append(f"{name} (the database could not be checked)")
            continue
        canon = live_by_upper.get(name.upper())
        if canon is None:
            skipped.append(f"{name} (not present in this database)")
            continue
        cols = (live_columns or {}).get(canon)
        try:
            structure = CodeLookupStructure(
                key_columns=item.key_columns, code_column=item.code_column,
                label_column=item.label_column, discriminator_column=item.discriminator_column,
                parent_column=item.parent_column, root_markers=item.root_markers,
                row_filters=item.row_filters, reference_format=item.reference_format,
            )
            structure.key_columns = [_canonical(c, cols) for c in structure.key_columns] if structure.key_columns else None
            for field in ("code_column", "label_column", "discriminator_column", "parent_column"):
                setattr(structure, field, _canonical(getattr(structure, field), cols))
            for f in structure.row_filters or []:
                f.column = _canonical(f.column, cols)
        except (ValidationError, ValueError) as exc:
            skipped.append(f"{name} ({str(exc).splitlines()[0][:120]})")
            continue

        src = by_table.get(canon.upper())
        if src is None:
            src = CodeLookupSource(datasource_id=ds_uuid, tenant_id=tenant_id, schema_name=schema_name,
                                   table_name=canon, created_by="annotation-import")
            _apply(src, structure)
            db.add(src)
            await db.flush()
            by_table[canon.upper()] = src
            counts["code_lookups_created"] += 1
        elif structure.structure_kind() != "flat" and not (src.discriminator_column or src.parent_column):
            _apply(src, structure)
            counts["code_lookups_updated"] += 1

        for ann in item.row_annotations:
            key = {k: (None if v is None else str(v)) for k, v in (ann.row_key or {}).items()}
            if not key:
                continue
            await db.execute(text("""
                INSERT INTO m3_code_row_annotations (
                    source_id, datasource_id, tenant_id, schema_name, table_name,
                    row_key, row_key_hash, key_kind, annotation, synonyms, created_by, updated_by
                ) VALUES (
                    :sid, :ds, :tid, :schema, :tbl,
                    CAST(:key AS jsonb), :hash, :kind, :ann, CAST(:syn AS jsonb), 'annotation-import', 'annotation-import'
                )
                ON CONFLICT (source_id, row_key_hash) DO UPDATE SET
                    annotation = EXCLUDED.annotation,
                    synonyms   = COALESCE(EXCLUDED.synonyms, m3_code_row_annotations.synonyms),
                    updated_by = 'annotation-import', updated_at = NOW()
            """), {
                "sid": str(src.id), "ds": str(ds_uuid), "tid": tenant_id, "schema": schema_name,
                "tbl": canon, "key": json.dumps(key), "hash": row_key_hash(key), "kind": ann.key_kind,
                "ann": ann.annotation.strip(), "syn": json.dumps(ann.synonyms) if ann.synonyms else None,
            })
            counts["code_row_annotations_imported"] += 1

    await db.flush()
    if counts["code_row_annotations_imported"]:
        warnings.append(
            f"{counts['code_row_annotations_imported']} lookup row annotation(s) were imported. Run "
            "\"Index code domains\" on the Code Domains tab to match them to this database's rows "
            "and make them searchable — until then they are stored but not used."
        )
    return counts, skipped, warnings


def _apply(src: CodeLookupSource, structure: CodeLookupStructure) -> None:
    src.key_columns = structure.key_columns
    src.code_column = structure.code_column
    src.label_column = structure.label_column
    src.discriminator_column = structure.discriminator_column
    src.parent_column = structure.parent_column
    src.root_markers = structure.root_markers
    src.row_filters = [f.model_dump() for f in structure.row_filters] if structure.row_filters else None
    src.reference_format = structure.reference_format
    src.filter_column = None
    src.filter_value = None
