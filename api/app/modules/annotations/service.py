# api/app/modules/annotations/service.py
#
# Business logic for M2 data annotation.
# No HTTP awareness — raises ValueError for not-found cases.
# All DB writes use db.flush(), never db.commit().
# Every query filters by tenant_id for isolation.

import json
import logging
import uuid
from typing import Any, AsyncGenerator

from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import delete as sa_delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.llm_factory import get_chat
from app.db.models.annotation import ColumnAnnotation, TableAnnotation, TableRelationship
from app.db.session import AsyncSessionLocal
from app.modules.annotations.schemas import (
    ColumnAnnotationItem,
    RelationshipCreatePayload,
    TableAnnotationPutPayload,
)

logger = logging.getLogger(__name__)


def _parse_uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError):
        raise ValueError(f"Invalid UUID: {value!r}")


async def get_table_annotations(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    ds_uuid = _parse_uuid(datasource_id)

    tbl_stmt = select(TableAnnotation).where(
        TableAnnotation.datasource_id == ds_uuid,
        TableAnnotation.schema_name   == schema_name,
        TableAnnotation.table_name    == table_name,
        TableAnnotation.tenant_id     == tenant_id,
    )
    tbl_row = (await db.execute(tbl_stmt)).scalar_one_or_none()

    col_stmt = select(ColumnAnnotation).where(
        ColumnAnnotation.datasource_id == ds_uuid,
        ColumnAnnotation.schema_name   == schema_name,
        ColumnAnnotation.table_name    == table_name,
        ColumnAnnotation.tenant_id     == tenant_id,
    ).order_by(ColumnAnnotation.column_name)
    col_rows = (await db.execute(col_stmt)).scalars().all()

    return {
        "datasource_id":      datasource_id,
        "schema_name":        schema_name,
        "table_name":         table_name,
        "description":        tbl_row.description if tbl_row else None,
        "column_annotations": [
            {
                "column_name":     r.column_name,
                "annotation":      r.annotation,
                "pii_flag":        bool(r.pii_flag),
                "sensitivity_tag": r.sensitivity_tag,
            }
            for r in col_rows
        ],
    }


async def put_table_annotations(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    tenant_id:     str,
    payload:       TableAnnotationPutPayload,
    db:            AsyncSession,
) -> dict:
    ds_uuid = _parse_uuid(datasource_id)

    # Upsert table description
    tbl_stmt = select(TableAnnotation).where(
        TableAnnotation.datasource_id == ds_uuid,
        TableAnnotation.schema_name   == schema_name,
        TableAnnotation.table_name    == table_name,
        TableAnnotation.tenant_id     == tenant_id,
    )
    tbl_row = (await db.execute(tbl_stmt)).scalar_one_or_none()

    desc = payload.description.strip() if payload.description else None

    if tbl_row is None:
        if desc is not None:
            tbl_row = TableAnnotation(
                datasource_id=ds_uuid,
                tenant_id=tenant_id,
                schema_name=schema_name,
                table_name=table_name,
                description=desc,
            )
            db.add(tbl_row)
    else:
        tbl_row.description = desc

    # Upsert / delete column annotations
    for item in payload.annotations:
        col_stmt = select(ColumnAnnotation).where(
            ColumnAnnotation.datasource_id == ds_uuid,
            ColumnAnnotation.schema_name   == schema_name,
            ColumnAnnotation.table_name    == table_name,
            ColumnAnnotation.column_name   == item.column_name,
            ColumnAnnotation.tenant_id     == tenant_id,
        )
        col_row = (await db.execute(col_stmt)).scalar_one_or_none()
        text            = item.annotation.strip() if item.annotation else None
        pii_flag        = bool(item.pii_flag)
        sensitivity_tag = item.sensitivity_tag or None

        # A row is worth keeping if it carries ANY content — free-text
        # description, PII flag, or sensitivity classification. The frontend
        # sends one row per column on every save, even for columns whose
        # textarea is empty but whose PII checkbox is ticked — under a
        # text-only rule that row would be silently deleted, wiping out the
        # compliance tag along with it.
        has_content = bool(text) or pii_flag or bool(sensitivity_tag)

        if has_content:
            if col_row is None:
                db.add(ColumnAnnotation(
                    datasource_id=ds_uuid,
                    tenant_id=tenant_id,
                    schema_name=schema_name,
                    table_name=table_name,
                    column_name=item.column_name,
                    annotation=text,
                    pii_flag=pii_flag,
                    sensitivity_tag=sensitivity_tag,
                ))
            else:
                col_row.annotation      = text
                col_row.pii_flag        = pii_flag
                col_row.sensitivity_tag = sensitivity_tag
        elif col_row is not None:
            await db.delete(col_row)

    await db.flush()

    return await get_table_annotations(
        datasource_id, schema_name, table_name, tenant_id, db
    )


_ANNOTATION_SYSTEM_PROMPT = """\
You are a senior data engineer writing precise documentation for a database \
schema that feeds an AI-powered natural-language-to-SQL system.

CRITICAL RULE — avoid collisions with other tables:
The "Other tables already documented in this schema" section below lists \
tables that already have descriptions. If this table's purpose could be \
confused with any of them (similar name, overlapping subject matter), your \
description MUST explicitly state what makes THIS table different and when \
to use it instead of the similar one. A vague or generic description that \
could equally apply to more than one table is a failure: the downstream \
system uses these exact descriptions to pick the RIGHT table for a user's \
question, and ambiguous wording makes it pick the wrong one.

Write descriptions that are:
  - Specific about what real-world entity or event this table/column represents.
  - Explicit about scale or frequency where it disambiguates (e.g. "one row \
per customer" vs. "a log of every API call, much higher volume than X").
  - Free of restating the column list in the table description (columns are \
documented separately).
  - Concise: 1-3 sentences for the table, 1 short sentence per column.

Respond with ONLY valid JSON, no markdown fences, no prose outside the JSON, \
in exactly this shape:
{"table_description": "...", "columns": {"column_name": "description", ...}}
"""


def _build_annotation_prompt(
    table_name:        str,
    schema_name:       str,
    columns_needed:    list[dict],
    other_tables:      list[dict],
    existing_table_desc: str | None,
) -> str:
    other_block = (
        "\n".join(f'- {t["table_name"]}: {t["description"]}' for t in other_tables)
        if other_tables else "(none documented yet)"
    )

    col_lines = []
    for col in columns_needed:
        flags = []
        if col.get("is_primary_key"):
            flags.append("primary key")
        if col.get("is_foreign_key"):
            fk = f'{col.get("fk_table")}.{col.get("fk_column")}' if col.get("fk_table") else "another table"
            flags.append(f"foreign key -> {fk}")
        flag_str = f" ({', '.join(flags)})" if flags else ""
        col_lines.append(f'- {col["name"]}: {col["type"]}{flag_str}')
    col_block = "\n".join(col_lines) if col_lines else "(none — table description only)"

    existing_block = (
        f"\nExisting draft description to refine (keep if already good): {existing_table_desc}\n"
        if existing_table_desc else ""
    )

    return (
        f"Table: {table_name}\n"
        f"Schema: {schema_name}\n\n"
        f"Other tables already documented in this schema (avoid collisions with these):\n"
        f"{other_block}\n"
        f"{existing_block}\n"
        f"Columns needing descriptions:\n"
        f"{col_block}\n"
    )


async def generate_annotations(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    tenant_id:     str,
    overwrite:     bool,
    column_name:   str | None = None,
) -> AsyncGenerator[tuple[str, dict], None]:
    """
    AI-generates a table description + per-column annotations via a bigger,
    general-purpose model (routed through app/core/llm_factory.get_chat with
    purpose="annotation" — Ollama by default, OpenRouter if this tenant has
    enabled cloud for the annotation task), explicitly steered to avoid wording that could be
    confused with OTHER tables already documented in the same schema (the
    exact ambiguity that caused table_selector to pick the wrong table in
    past runs — see nl_query's fetch_few_shot_examples/table_selector work).

    Columns that already have a manual annotation are skipped unless
    overwrite=True. Persists via put_table_annotations() (the same function
    the manual "Save annotations" PUT endpoint uses) so there is exactly one
    write path, then re-embeds the table for M3 exactly like a manual save does.

    column_name: scopes generation to exactly this one column (the per-row
    "regenerate" icon in the UI) instead of every empty column on the table.
    Always regenerates it regardless of `overwrite` — clicking a specific
    column's icon IS the overwrite signal — and never touches the table
    description or any other column's text.

    Yields (event_name, data) tuples — transport-agnostic, same pattern as
    chat's run_message_pipeline() — the router formats these as SSE.
      ("table_description", {"description": str})
      ("column",            {"column_name": str, "annotation": str})
      ("skipped",           {"column_name": str})
      ("done",              {"generated_count": int, "skipped_count": int})
      ("error",             {"message": str})
    """
    from app.modules.datasources.service import get_table_columns
    from app.modules.nl_query.context_builder import index_single_table

    async with AsyncSessionLocal() as db:
        try:
            cols_result = await get_table_columns(
                datasource_id=datasource_id,
                schema_name=schema_name,
                table_name=table_name,
                tenant_id=tenant_id,
                db=db,
            )
            column_meta: list[dict] = cols_result["columns"]

            existing = await get_table_annotations(
                datasource_id=datasource_id,
                schema_name=schema_name,
                table_name=table_name,
                tenant_id=tenant_id,
                db=db,
            )
            existing_col_text = {
                c["column_name"]: (c["annotation"] or "").strip()
                for c in existing["column_annotations"]
            }
            # AI-generated description text is the only thing this function
            # produces — it has no opinion on PII/sensitivity classification.
            # Capture whatever a human already set for each column here so
            # the re-save below (which rewrites every column row, for BOTH
            # the whole-table and single-column-regenerate paths) carries
            # these governance fields forward unchanged.
            existing_col_governance = {
                c["column_name"]: {
                    "pii_flag":        bool(c.get("pii_flag", False)),
                    "sensitivity_tag": c.get("sensitivity_tag"),
                }
                for c in existing["column_annotations"]
            }
            existing_table_desc = (existing["description"] or "").strip()

            ds_uuid = _parse_uuid(datasource_id)
            other_result = await db.execute(
                select(TableAnnotation.table_name, TableAnnotation.description).where(
                    TableAnnotation.datasource_id == ds_uuid,
                    TableAnnotation.schema_name   == schema_name,
                    TableAnnotation.tenant_id     == tenant_id,
                    TableAnnotation.table_name    != table_name,
                    TableAnnotation.description.is_not(None),
                )
            )
            other_tables = [
                {"table_name": r[0], "description": r[1]}
                for r in other_result.all() if r[1] and r[1].strip()
            ]

            # ── Decide what actually needs generation ──────────────────────────
            final_col_text: dict[str, str] = dict(existing_col_text)
            generated_count = 0
            skipped_count = 0

            if column_name is not None:
                need_table_desc = False
                target = next((c for c in column_meta if c["name"] == column_name), None)
                if target is None:
                    yield ("error", {"message": f"Column '{column_name}' not found on this table."})
                    return
                columns_needed = [target]
            else:
                need_table_desc = overwrite or not existing_table_desc
                columns_needed = []
                for col in column_meta:
                    name = col["name"]
                    if existing_col_text.get(name) and not overwrite:
                        skipped_count += 1
                        yield ("skipped", {"column_name": name})
                    else:
                        columns_needed.append(col)

            if not need_table_desc and not columns_needed:
                yield ("done", {"generated_count": 0, "skipped_count": skipped_count})
                return

            # ── Call the LLM once for everything that needs generating ─────────
            prompt = _build_annotation_prompt(
                table_name=table_name,
                schema_name=schema_name,
                columns_needed=columns_needed,
                other_tables=other_tables,
                existing_table_desc=existing_table_desc if not need_table_desc else None,
            )

            llm = await get_chat(
                purpose="annotation",
                tenant_id=tenant_id,
                db=db,
                temperature=0.3,
                format="json",
            )
            response = await llm.ainvoke([
                SystemMessage(content=_ANNOTATION_SYSTEM_PROMPT),
                HumanMessage(content=prompt),
            ])
            parsed: dict[str, Any] = json.loads(response.content.strip())

            final_table_desc = existing_table_desc
            if need_table_desc:
                final_table_desc = str(parsed.get("table_description", "")).strip() or existing_table_desc
                yield ("table_description", {"description": final_table_desc})
                generated_count += 1

            generated_cols: dict[str, str] = parsed.get("columns") or {}
            for col in columns_needed:
                name = col["name"]
                text = str(generated_cols.get(name, "")).strip()
                if text:
                    final_col_text[name] = text
                    generated_count += 1
                    yield ("column", {"column_name": name, "annotation": text})
                else:
                    logger.warning("Annotation model returned nothing for column %s.%s", table_name, name)

            # ── Persist via the SAME upsert path manual saves use ───────────────
            await put_table_annotations(
                datasource_id=datasource_id,
                schema_name=schema_name,
                table_name=table_name,
                tenant_id=tenant_id,
                payload=TableAnnotationPutPayload(
                    description=final_table_desc or None,
                    annotations=[
                        ColumnAnnotationItem(
                            column_name=c["name"],
                            annotation=final_col_text.get(c["name"]),
                            pii_flag=existing_col_governance.get(c["name"], {}).get("pii_flag", False),
                            sensitivity_tag=existing_col_governance.get(c["name"], {}).get("sensitivity_tag"),
                        )
                        for c in column_meta
                    ],
                ),
                db=db,
            )

            # Re-embed, matching what the manual-save background task does.
            try:
                if await index_single_table(
                    datasource_id=datasource_id, schema_name=schema_name,
                    table_name=table_name, tenant_id=tenant_id, db=db,
                ):
                    logger.info("Re-indexed %s.%s after AI annotation generation.", schema_name, table_name)
            except Exception as exc:
                logger.warning("Re-index after AI generation failed (non-fatal): %s", exc)

            await db.commit()
            yield ("done", {"generated_count": generated_count, "skipped_count": skipped_count})

        except Exception as exc:
            await db.rollback()
            logger.exception("AI annotation generation failed for %s.%s", schema_name, table_name)
            yield ("error", {"message": str(exc)})


async def get_schema_relationships(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    ds_uuid = _parse_uuid(datasource_id)

    stmt = select(TableRelationship).where(
        TableRelationship.datasource_id == ds_uuid,
        TableRelationship.schema_name   == schema_name,
        TableRelationship.tenant_id     == tenant_id,
    ).order_by(TableRelationship.is_discovered.desc(), TableRelationship.from_table, TableRelationship.from_column)
    rows = (await db.execute(stmt)).scalars().all()

    return {
        "datasource_id": datasource_id,
        "schema_name":   schema_name,
        "relationships": [_rel_to_dict(r) for r in rows],
        "count":         len(rows),
    }


async def create_relationship(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    payload:       RelationshipCreatePayload,
    db:            AsyncSession,
) -> dict:
    ds_uuid = _parse_uuid(datasource_id)

    row = TableRelationship(
        datasource_id=ds_uuid,
        tenant_id=tenant_id,
        schema_name=schema_name,
        from_table=payload.from_table,
        from_column=payload.from_column,
        to_table=payload.to_table,
        to_column=payload.to_column,
        relationship_type=payload.relationship_type,
        is_discovered=False,
    )
    db.add(row)
    await db.flush()
    return _rel_to_dict(row)


async def delete_relationship(
    datasource_id:   str,
    schema_name:     str,
    relationship_id: str,
    tenant_id:       str,
    db:              AsyncSession,
) -> None:
    ds_uuid  = _parse_uuid(datasource_id)
    rel_uuid = _parse_uuid(relationship_id)

    stmt = select(TableRelationship).where(
        TableRelationship.id            == rel_uuid,
        TableRelationship.datasource_id == ds_uuid,
        TableRelationship.schema_name   == schema_name,
        TableRelationship.tenant_id     == tenant_id,
    )
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise ValueError(f"Relationship {relationship_id!r} not found")

    await db.delete(row)
    await db.flush()


async def sync_discovered_relationships(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    config:        dict,
    db:            AsyncSession,
) -> None:
    """
    Discovers FK relationships from the live target DB and persists them.

    Strategy:
      1. Fetch all FK relationships from the target DB (fast, schema-level query).
      2. Delete all rows where is_discovered=True for this datasource+schema.
      3. Re-insert the freshly discovered rows.

    User-added rows (is_discovered=False) are never touched by this function.
    """
    from app.modules.datasources.schema_inspector import discover_schema_relationships

    ds_uuid = _parse_uuid(datasource_id)

    discovered = await discover_schema_relationships(config, schema_name)

    # Delete all previously auto-discovered rows for this schema in one shot.
    await db.execute(
        sa_delete(TableRelationship).where(
            TableRelationship.datasource_id == ds_uuid,
            TableRelationship.schema_name   == schema_name,
            TableRelationship.tenant_id     == tenant_id,
            TableRelationship.is_discovered == True,  # noqa: E712
        )
    )

    # Insert freshly discovered relationships.
    for rel in discovered:
        db.add(TableRelationship(
            datasource_id=ds_uuid,
            tenant_id=tenant_id,
            schema_name=schema_name,
            from_table=rel["from_table"],
            from_column=rel["from_column"],
            to_table=rel["to_table"],
            to_column=rel["to_column"],
            relationship_type="many-to-one",
            is_discovered=True,
        ))

    await db.flush()


async def delete_datasource_annotations(
    datasource_id: str,
    db:            AsyncSession,
) -> None:
    """
    Removes all annotation data for a datasource.
    Called by the datasource delete handler to keep annotation tables clean.
    """
    ds_uuid = _parse_uuid(datasource_id)
    await db.execute(sa_delete(TableAnnotation).where(TableAnnotation.datasource_id == ds_uuid))
    await db.execute(sa_delete(ColumnAnnotation).where(ColumnAnnotation.datasource_id == ds_uuid))
    await db.execute(sa_delete(TableRelationship).where(TableRelationship.datasource_id == ds_uuid))
    await db.flush()


async def run_sync_in_background(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    config:        dict,
) -> None:
    """
    Entry point for FastAPI BackgroundTasks.
    Opens its own DB session so the request session can close immediately.
    Errors are logged but never propagated — the background task must not crash.
    """
    from app.db.session import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        try:
            await sync_discovered_relationships(datasource_id, schema_name, tenant_id, config, db)
            await db.commit()
            logger.info(
                "FK sync complete: datasource=%s schema=%s", datasource_id, schema_name
            )
        except Exception:
            logger.exception(
                "FK sync failed: datasource=%s schema=%s", datasource_id, schema_name
            )


def _rel_to_dict(row: TableRelationship) -> dict:
    return {
        "id":                str(row.id),
        "datasource_id":     str(row.datasource_id),
        "schema_name":       row.schema_name,
        "from_table":        row.from_table,
        "from_column":       row.from_column,
        "to_table":          row.to_table,
        "to_column":         row.to_column,
        "relationship_type": row.relationship_type,
        "is_discovered":     bool(row.is_discovered),
        "created_at":        row.created_at.isoformat(),
        "updated_at":        row.updated_at.isoformat(),
    }
