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
from sqlalchemy import (
    delete as sa_delete,
    or_ as sa_or,
    select,
    text,
    update as sa_update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.llm_factory import get_chat
from app.db.models.annotation import ColumnAnnotation, TableAnnotation, TableRelationship
from app.modules.annotations.normalized import (
    TABLE_FIELDS, COLUMN_FIELDS, metadata_values, metadata_patch, apply_metadata,
)
from app.db.session import AsyncSessionLocal
from app.modules.annotations.schemas import (
    ColumnAnnotationItem,
    MarkReviewedPayload,
    RelationshipCreatePayload,
    TableAnnotationPutPayload,
)

logger = logging.getLogger(__name__)


def _parse_uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError):
        raise ValueError(f"Invalid UUID: {value!r}")


class AnnotationNotStaleError(Exception):
    """
    Raised by delete_stale_table_annotation()/delete_stale_column_annotation()
    when asked to hard-delete a row that isn't is_stale — i.e. it still
    exists in the live schema. Deleting annotation metadata is only ever
    offered in the UI for dropped tables/columns (US 116892); a live row's
    annotation is edited via the normal PUT save flow instead, never deleted
    outright. Router maps this to 409 Conflict, distinct from the plain
    ValueError -> 404 "not found" case.
    """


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
        **metadata_values(tbl_row, TABLE_FIELDS),
        "needs_review":       bool(tbl_row.needs_review) if tbl_row else False,
        "is_stale":           bool(tbl_row.is_stale) if tbl_row else False,
        "data_quality_flag":  tbl_row.data_quality_flag if tbl_row else None,
        "coverage_note":      tbl_row.coverage_note if tbl_row else None,
        "column_annotations": [
            {
                "column_name":      r.column_name,
                "annotation":       r.annotation,
                **metadata_values(r, COLUMN_FIELDS),
                "pii_flag":         bool(r.pii_flag),
                "sensitivity_tag":  r.sensitivity_tag,
                "data_quality_flag": r.data_quality_flag,
                "coverage_note":    r.coverage_note,
                # Schema deviation tracking (US 116892) — deliberately NOT
                # filtered by is_stale here: stale rows must keep appearing
                # so the UI can render them greyed out/struck through
                # instead of disappearing.
                "data_type":        r.data_type,
                "last_verified_at": r.last_verified_at.isoformat() if r.last_verified_at else None,
                "needs_review":     bool(r.needs_review),
                "is_stale":         bool(r.is_stale),
            }
            for r in col_rows
        ],
    }


async def get_schema_drift_summary(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    Per-table drift flags for a whole schema, in two queries (US 116892).

    Exists because the Data Source page's table grid is built from a LIVE
    schema browse. That has two consequences the story's acceptance criteria
    care about:

      1. A table marked is_stale no longer exists live, so it is absent from
         the browse and would vanish from the dictionary entirely — but the AC
         says stale items must be "shown greyed out / struck through rather
         than disappearing". The grid has to learn about them from somewhere,
         and this is that somewhere.

      2. The AC wants a drift banner "on any table with pending deviations".
         Opening all N tables to discover which ones need review is not a
         thing anyone will do, so the grid needs the flags up front.

    Column counts are aggregated in SQL rather than by fetching every column
    row: a wide banking schema has thousands of columns and the grid only ever
    renders the counts.
    """
    from sqlalchemy import func as sa_func

    ds_uuid = _parse_uuid(datasource_id)

    tbl_rows = (
        await db.execute(
            select(
                TableAnnotation.table_name,
                TableAnnotation.needs_review,
                TableAnnotation.is_stale,
                TableAnnotation.description,
            ).where(
                TableAnnotation.datasource_id == ds_uuid,
                TableAnnotation.schema_name   == schema_name,
                TableAnnotation.tenant_id     == tenant_id,
            )
        )
    ).all()

    col_rows = (
        await db.execute(
            select(
                ColumnAnnotation.table_name,
                sa_func.count().filter(ColumnAnnotation.is_stale.is_(True)).label("stale_count"),
                sa_func.count().filter(ColumnAnnotation.needs_review.is_(True)).label("review_count"),
                sa_func.count().filter(ColumnAnnotation.is_stale.is_(False)).label("live_count"),
            )
            .where(
                ColumnAnnotation.datasource_id == ds_uuid,
                ColumnAnnotation.schema_name   == schema_name,
                ColumnAnnotation.tenant_id     == tenant_id,
            )
            .group_by(ColumnAnnotation.table_name)
        )
    ).all()

    summary: dict[str, dict] = {}
    for name, needs_review, is_stale, description in tbl_rows:
        summary[name] = {
            "table_name":                name,
            "needs_review":              bool(needs_review),
            "is_stale":                  bool(is_stale),
            "stale_column_count":        0,
            "needs_review_column_count": 0,
            # US 116892 follow-up: distinct from needs_review, which is
            # reserved for GENUINE drift (dropped/retyped/revived items).
            # put_table_annotations() never creates a TableAnnotation row
            # without a description (see its own comment), so a row with
            # description IS NULL is reliably a stub reconcile just created
            # for a table nobody has ever annotated — a "go describe me"
            # nudge, not a "something changed, re-verify" alert.
            "is_undocumented":           not description or not description.strip(),
        }

    for name, stale_count, review_count, live_count in col_rows:
        entry = summary.setdefault(name, {
            "table_name":                name,
            "needs_review":              False,
            # A table with only ColumnAnnotation rows and no TableAnnotation
            # row is reachable (put_table_annotations only creates the parent
            # when a description is given). Treat it as stale when every one
            # of its columns is, so the same orphan case the detector now
            # handles is also visible here.
            "is_stale":                  int(live_count or 0) == 0,
            "stale_column_count":        0,
            "needs_review_column_count": 0,
            # No TableAnnotation row at all -> no description either.
            "is_undocumented":           True,
        })
        entry["stale_column_count"]        = int(stale_count or 0)
        entry["needs_review_column_count"] = int(review_count or 0)

    tables = sorted(summary.values(), key=lambda t: t["table_name"])
    drift_tables = [
        t for t in tables
        if t["is_stale"] or t["needs_review"]
        or t["stale_column_count"] > 0 or t["needs_review_column_count"] > 0
    ]

    return {
        "datasource_id":     datasource_id,
        "schema_name":       schema_name,
        "tables":            tables,
        "drift_table_count": len(drift_tables),
    }


async def clear_needs_review(
    datasource_id:  str,
    schema_name:    str,
    tenant_id:      str,
    payload:        MarkReviewedPayload,
    db:             AsyncSession,
    allowed_tables: set[str] | None = None,
) -> dict:
    """
    Clear pending review flags for a schema, or for specific tables in it.

    WHY THIS EXISTS. `needs_review` had exactly two clear sites, both inside
    put_table_annotations() — a manual per-table save. That is the right
    "I reviewed this" signal for one table and completely unworkable for a
    schema-wide flood: the pre-baseline detector flagged 485 of 494 EKYC
    column rows, i.e. every column of every table, and clearing them meant
    opening 44 tables and pressing Save on each.

    WHAT IT MUST NOT TOUCH, and why each one matters:
      - is_stale          structural fact — only a reconcile finding the item
                          live again may clear it (see put_table_annotations'
                          own comment). Clearing it here would resurrect
                          dropped tables into the M3 context.
      - data_type /       the baseline. Blanking these would make the very
        last_verified_at  next scan re-report the whole schema as drift — the
                          exact bug this endpoint exists to clean up after.
      - annotation /      a human's work.
        pii_flag /
        sensitivity_tag

    So this writes ONE boolean column on two tables and nothing else.

    Filtering on `needs_review == True` means rowcount reports rows genuinely
    changed rather than rows merely visited, which is what the caller reports
    back to the user.
    """
    ds_uuid = _parse_uuid(datasource_id)

    # Resolve the target set. `allowed_tables is None` is the unrestricted
    # sentinel used throughout this codebase (guards.py) — an empty SET means
    # "this user may see nothing", which is a real and different state.
    requested: set[str] | None = (
        {t for t in payload.table_names if t and t.strip()}
        if payload.table_names is not None else None
    )
    targets: set[str] | None
    if requested is not None and allowed_tables is not None:
        targets = requested & allowed_tables
    elif requested is not None:
        targets = requested
    elif allowed_tables is not None:
        # Whole-schema clear by a caller with only partial table grants: scope
        # to what they can actually see. Filtered IN the statement rather than
        # after it, so an ungranted table is never written in the first place.
        targets = set(allowed_tables)
    else:
        targets = None  # whole schema, unrestricted caller

    if targets is not None and not targets:
        # Nothing this caller may touch. Not an error — an empty result.
        return {
            "datasource_id": datasource_id, "schema_name": schema_name,
            "tables_cleared": 0, "columns_cleared": 0, "tables_targeted": 0,
        }

    def _scope(model):
        clauses = [
            model.datasource_id == ds_uuid,
            model.schema_name   == schema_name,
            model.tenant_id     == tenant_id,
            model.needs_review.is_(True),
        ]
        if targets is not None:
            clauses.append(model.table_name.in_(sorted(targets)))
        return clauses

    col_res = await db.execute(
        sa_update(ColumnAnnotation)
        .where(*_scope(ColumnAnnotation))
        .values(needs_review=False)
        .execution_options(synchronize_session=False)
    )
    columns_cleared = col_res.rowcount or 0

    tables_cleared = 0
    if payload.include_tables:
        tbl_res = await db.execute(
            sa_update(TableAnnotation)
            .where(*_scope(TableAnnotation))
            .values(needs_review=False)
            .execution_options(synchronize_session=False)
        )
        tables_cleared = tbl_res.rowcount or 0

    await db.flush()

    logger.info(
        "Cleared needs_review for ds=%s schema=%s scope=%s: %d column(s), %d table(s).",
        datasource_id, schema_name,
        "all tables" if targets is None else f"{len(targets)} table(s)",
        columns_cleared, tables_cleared,
    )

    return {
        "datasource_id":   datasource_id,
        "schema_name":     schema_name,
        "tables_cleared":  tables_cleared,
        "columns_cleared": columns_cleared,
        "tables_targeted": len(targets) if targets is not None else 0,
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

    desc = ((payload.description or "").strip() or None) if "description" in payload.model_fields_set else (tbl_row.description if tbl_row else None)
    table_metadata = metadata_patch(payload, TABLE_FIELDS)

    # Phase C1 — table-level data-quality flag, PRESENCE-AWARE: only a payload
    # that actually carries the key changes it (see TableAnnotationPutPayload).
    table_dq_sent = "data_quality_flag" in payload.model_fields_set
    table_note_sent = "coverage_note" in payload.model_fields_set
    table_dq = payload.data_quality_flag if table_dq_sent else None
    table_note = (payload.coverage_note or "").strip() or None if table_note_sent else None

    if tbl_row is None:
        # A flag alone is reason enough to create the row: "this table is
        # stale" is worth recording before anyone writes a description.
        if desc is not None or table_dq or table_note or any(table_metadata.values()):
            tbl_row = TableAnnotation(
                datasource_id=ds_uuid,
                tenant_id=tenant_id,
                schema_name=schema_name,
                table_name=table_name,
                description=desc,
                data_quality_flag=table_dq,
                coverage_note=table_note,
                **table_metadata,
            )
            db.add(tbl_row)
    else:
        if table_dq_sent:
            tbl_row.data_quality_flag = table_dq
        if table_note_sent:
            tbl_row.coverage_note = table_note
        tbl_row.description = desc
        apply_metadata(tbl_row, payload, TABLE_FIELDS)
        # A legacy/quality edit retains the existing review acknowledgement.
        # Structured curation alone preserves drift tracking (US 116892).
        # is_stale is only cleared by reconciliation reviving a live table.
        if payload.model_fields_set & {"description", "data_quality_flag", "coverage_note"}:
            tbl_row.needs_review = False

    # Flush here (not just at the end) so a freshly-created tbl_row's
    # id (a client-side Python default, only assigned back onto the
    # instance once flushed) is available below when stamping each
    # ColumnAnnotation's soft table_annotation_id link.
    await db.flush()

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
        text = ((item.annotation or "").strip() or None) if "annotation" in item.model_fields_set else (col_row.annotation if col_row else None)
        pii_flag = bool(item.pii_flag) if "pii_flag" in item.model_fields_set else bool(col_row.pii_flag if col_row else False)
        sensitivity_tag = item.sensitivity_tag if "sensitivity_tag" in item.model_fields_set else (col_row.sensitivity_tag if col_row else None)
        col_metadata = {**metadata_values(col_row, COLUMN_FIELDS), **metadata_patch(item, COLUMN_FIELDS)}

        # Phase C1 — data-quality fields are PRESENCE-AWARE: when the payload
        # omits them, the EFFECTIVE value is whatever is already stored, so a
        # client that does not know about these fields neither clears a flag
        # nor lets has_content (below) delete a flag-only row.
        dq_sent   = "data_quality_flag" in item.model_fields_set
        note_sent = "coverage_note" in item.model_fields_set
        dq_flag = item.data_quality_flag if dq_sent else (col_row.data_quality_flag if col_row else None)
        cov_note = (
            ((item.coverage_note or "").strip() or None) if note_sent
            else (col_row.coverage_note if col_row else None)
        )

        # A row is worth keeping if it carries ANY content — free-text
        # description, PII flag, or sensitivity classification. Older clients
        # send one row per column, even for columns whose textarea is empty
        # but whose PII checkbox is ticked — under a
        # text-only rule that row would be silently deleted, wiping out the
        # compliance tag along with it.
        has_content = bool(text) or pii_flag or bool(sensitivity_tag) or bool(dq_flag) or bool(cov_note) or any(col_metadata.values())

        # US 116892 — a row can ALSO be worth keeping purely for deviation
        # tracking, with no human content at all: the deviation detector
        # stubs in empty ColumnAnnotation rows (data_type + needs_review/
        # is_stale set) for new/retyped/dropped columns. Older clients
        # resend every visible column on every save, even ones whose text
        # is still empty — without this check, the very next manual save
        # would silently delete that stub via the has_content branch below
        # and destroy the tracking data. Checking all three tracking signals
        # (not just data_type is not None) matters because the dropped_table
        # cascade can mark is_stale=True on a row that a human annotated
        # BEFORE this feature ever scanned that table (data_type still NULL
        # on it) — that row must be protected too.
        has_tracking = col_row is not None and (
            col_row.data_type is not None or col_row.needs_review or col_row.is_stale
        )

        if has_content or has_tracking:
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
                    data_quality_flag=dq_flag,
                    coverage_note=cov_note,
                    **col_metadata,
                    # Soft link — tbl_row may be None (no table-level
                    # description was ever given) or freshly constructed
                    # just above in this same call; either way its .id is
                    # already set (client-side default, or a real loaded
                    # row), so no extra query is needed here.
                    table_annotation_id=tbl_row.id if tbl_row else None,
                ))
            else:
                col_row.annotation      = text
                col_row.pii_flag        = pii_flag
                col_row.sensitivity_tag = sensitivity_tag
                col_row.data_quality_flag = dq_flag
                col_row.coverage_note     = cov_note
                apply_metadata(col_row, item, COLUMN_FIELDS)
                # Legacy/governance/quality edits acknowledge review as before.
                # Structured-only saves preserve needs_review. Structural facts
                # remain exclusively owned by deviation detection/reconcile.
                if item.model_fields_set & {"annotation", "pii_flag", "sensitivity_tag", "data_quality_flag", "coverage_note"}:
                    col_row.needs_review = False
                # Self-heal the soft link: this save may be the one that
                # first supplies a table-level description for a column
                # that was previously tracked with no parent row.
                col_row.table_annotation_id = tbl_row.id if tbl_row else None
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


async def _table_annotation_ids_by_name(
    ds_uuid:     uuid.UUID,
    schema_name: str,
    tenant_id:   str,
    table_names: set[str],
    db:          AsyncSession,
) -> dict[str, uuid.UUID]:
    """
    Best-effort lookup of TableAnnotation.id for a set of table names, used
    to opportunistically populate the soft table_annotation_id link(s) on
    TableRelationship at write time. A table with no annotation row simply
    doesn't appear in the returned dict — callers must .get() rather than
    index, and treat a miss as "leave NULL", never as an error.
    """
    if not table_names:
        return {}
    rows = (await db.execute(
        select(TableAnnotation.table_name, TableAnnotation.id).where(
            TableAnnotation.datasource_id == ds_uuid,
            TableAnnotation.schema_name   == schema_name,
            TableAnnotation.tenant_id     == tenant_id,
            TableAnnotation.table_name.in_(table_names),
        )
    )).all()
    return {name: tid for name, tid in rows}


async def create_relationship(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    payload:       RelationshipCreatePayload,
    db:            AsyncSession,
) -> dict:
    ds_uuid = _parse_uuid(datasource_id)

    # Idempotence guard. This endpoint had none: POSTing the same body twice
    # stored the relationship twice, permanently, and because the duplicate is
    # is_discovered=False the FK sync's cleanup never removes it either.
    #
    # Returning the EXISTING row rather than raising is deliberate — the caller
    # asked for this relationship to exist, and it does. A 409 would make a
    # double-submit look like a failure when nothing is wrong.
    existing = (await db.execute(
        select(TableRelationship).where(
            TableRelationship.datasource_id == ds_uuid,
            TableRelationship.tenant_id     == tenant_id,
            TableRelationship.schema_name   == schema_name,
            TableRelationship.from_table    == payload.from_table,
            TableRelationship.from_column   == payload.from_column,
            TableRelationship.to_table      == payload.to_table,
            TableRelationship.to_column     == payload.to_column,
        )
    )).scalars().first()
    join_condition = (payload.join_condition or "").strip() or None
    if existing is not None:
        # Phase C2 — re-submitting an existing relationship WITH a join
        # condition is how the UI attaches one to it, so honour it rather than
        # silently returning the unchanged row.
        if "join_condition" in payload.model_fields_set and existing.join_condition != join_condition:
            existing.join_condition = join_condition
            await db.flush()
            await db.refresh(existing)
        return _rel_to_dict(existing)

    ids_by_name = await _table_annotation_ids_by_name(
        ds_uuid, schema_name, tenant_id, {payload.from_table, payload.to_table}, db,
    )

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
        # Stamp the real provenance. The column defaults to 'fk_constraint' at
        # the DB level, and until discovery_method was mapped on the ORM every
        # hand-created relationship silently claimed to have come from a
        # foreign key — the migration that added the column says as much.
        discovery_method="manual",
        join_condition=join_condition,
        from_table_annotation_id=ids_by_name.get(payload.from_table),
        to_table_annotation_id=ids_by_name.get(payload.to_table),
    )
    db.add(row)
    await db.flush()
    return _rel_to_dict(row)


async def update_relationship_join_rule(
    datasource_id:   str,
    schema_name:     str,
    relationship_id: str,
    tenant_id:       str,
    join_condition:  str | None,
    db:              AsyncSession,
) -> dict:
    """
    Phase C2 — set or clear the human-authored join condition on one
    relationship.

    Deliberately limited to the condition: the join COLUMNS are what Apache
    AGE and FK sync reason about, and changing them in place would
    desynchronise the graph. A blank value clears it. Flushes only.
    """
    ds_uuid  = _parse_uuid(datasource_id)
    rel_uuid = _parse_uuid(relationship_id)
    row = (await db.execute(select(TableRelationship).where(
        TableRelationship.id            == rel_uuid,
        TableRelationship.datasource_id == ds_uuid,
        TableRelationship.schema_name   == schema_name,
        TableRelationship.tenant_id     == tenant_id,
    ))).scalar_one_or_none()
    if row is None:
        raise ValueError(f"Relationship {relationship_id!r} not found")
    row.join_condition = (join_condition or "").strip() or None
    await db.flush()
    await db.refresh(row)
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

    # Serialise concurrent syncs for this (datasource, schema).
    #
    # This function is DELETE-then-INSERT and used to run with no lock at all,
    # from a fire-and-forget BackgroundTask. Two syncs firing together — which
    # React StrictMode's dev double-invoke produced on every mount of the table
    # browser — each opened their own session, and under READ COMMITTED neither
    # DELETE could see the other's uncommitted INSERTs, so BOTH batches
    # survived. That is the whole explanation for the duplicates found in
    # production: 74 rows for 48 relationships, every duplicate pair written
    # 10.2 ms apart.
    #
    # A transaction-scoped advisory lock is the right tool rather than a unique
    # constraint: the duplicates are a concurrency artefact, not a modelling
    # error, and this releases automatically on commit or rollback so a crashed
    # sync cannot wedge the next one. hashtext() collapses the key into the
    # int8 the lock API takes; a collision would only ever mean two unrelated
    # syncs briefly serialise.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
        {"lock_key": f"sync_relationships:{ds_uuid}:{schema_name}"},
    )

    discovered = await discover_schema_relationships(config, schema_name)

    # Delete the rows THIS function owns — foreign keys it discovered on a
    # previous run — and nothing else.
    #
    # The discovery_method filter is load-bearing, not tidiness. This used to
    # delete every is_discovered row, and knowledge_graph.approve_candidate
    # writes its human-approved relationships with is_discovered=true and
    # discovery_method='value_overlap_verified'. So every FK sync silently
    # destroyed every relationship a reviewer had approved through the Schema
    # Discovery queue — work that costs a containment run and a human decision
    # to produce, deleted by an unrelated button.
    await db.execute(
        sa_delete(TableRelationship).where(
            TableRelationship.datasource_id == ds_uuid,
            TableRelationship.schema_name   == schema_name,
            TableRelationship.tenant_id     == tenant_id,
            TableRelationship.is_discovered == True,  # noqa: E712
            # NULL is included deliberately: rows written before
            # discovery_method was mapped on the ORM took the column default
            # at the DB level, but any that predate migration 014 are NULL and
            # are FK-sync rows too.
            sa_or(
                TableRelationship.discovery_method == "fk_constraint",
                TableRelationship.discovery_method.is_(None),
            ),
        )
    )

    # Best-effort soft-link lookup, one query for the whole batch rather
    # than one per relationship — most of these tables will have no
    # annotation row yet (FK sync runs off live schema introspection, not
    # gated on annotation state), and that's an expected outcome, not a
    # problem to fix here.
    all_table_names = {rel["from_table"] for rel in discovered} | {rel["to_table"] for rel in discovered}
    ids_by_name = await _table_annotation_ids_by_name(
        ds_uuid, schema_name, tenant_id, all_table_names, db,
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
            discovery_method="fk_constraint",
            from_table_annotation_id=ids_by_name.get(rel["from_table"]),
            to_table_annotation_id=ids_by_name.get(rel["to_table"]),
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


async def delete_stale_column_annotation(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    column_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> None:
    """
    Hard-deletes ONE column's annotation row (US 116892 follow-up) — only
    ever offered in the UI on a column the deviation detector already marked
    is_stale=true (dropped from the live schema). Unlike reconcile's own
    is_stale soft-delete, this permanently removes the row: an admin has
    decided the tracking history for a column that no longer exists isn't
    worth keeping around.
    """
    ds_uuid = _parse_uuid(datasource_id)
    row = (await db.execute(
        select(ColumnAnnotation).where(
            ColumnAnnotation.datasource_id == ds_uuid,
            ColumnAnnotation.schema_name   == schema_name,
            ColumnAnnotation.table_name    == table_name,
            ColumnAnnotation.column_name   == column_name,
            ColumnAnnotation.tenant_id     == tenant_id,
        )
    )).scalar_one_or_none()
    if row is None:
        raise ValueError(f"Column annotation {table_name}.{column_name!r} not found")
    if not row.is_stale:
        raise AnnotationNotStaleError(
            f"Column {table_name}.{column_name!r} still exists in the live schema"
        )
    await db.delete(row)
    await db.flush()


async def delete_stale_table_annotation(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    tenant_id:     str,
    db:            AsyncSession,
) -> None:
    """
    Hard-deletes a whole table's annotation record — the TableAnnotation row
    (if one exists; per deviation_detector.py's orphan-column case a dropped
    table may only have ColumnAnnotation rows) plus every ColumnAnnotation
    row for that table, regardless of each column's individual is_stale
    value. Only ever offered in the UI once the table itself is is_stale, at
    which point reconcile's own cascade has already marked every one of its
    still-tracked columns is_stale too — this is a deliberate full purge of
    that table's history, not a per-column soft-delete.
    """
    ds_uuid = _parse_uuid(datasource_id)
    tbl_row = (await db.execute(
        select(TableAnnotation).where(
            TableAnnotation.datasource_id == ds_uuid,
            TableAnnotation.schema_name   == schema_name,
            TableAnnotation.table_name    == table_name,
            TableAnnotation.tenant_id     == tenant_id,
        )
    )).scalar_one_or_none()

    col_rows = (await db.execute(
        select(ColumnAnnotation).where(
            ColumnAnnotation.datasource_id == ds_uuid,
            ColumnAnnotation.schema_name   == schema_name,
            ColumnAnnotation.table_name    == table_name,
            ColumnAnnotation.tenant_id     == tenant_id,
        )
    )).scalars().all()

    if tbl_row is None and not col_rows:
        raise ValueError(f"No annotation record found for table {table_name!r}")
    if tbl_row is not None and not tbl_row.is_stale:
        raise AnnotationNotStaleError(f"Table {table_name!r} still exists in the live schema")
    # The column-only case needs its own guard. put_table_annotations() creates
    # the parent TableAnnotation row ONLY when a table-level description is
    # supplied, so a fully live table annotated column-by-column with the
    # description left blank has col_rows but no tbl_row — and the check above,
    # keyed on `tbl_row is not None`, simply did not run for it. This endpoint
    # then hard-deleted every column's annotation text, pii_flag and
    # sensitivity_tag and returned 204, instead of the intended 409. Losing the
    # PII/sensitivity tags also silently disables that table's column governance
    # on the next reindex, so the damage outlives the annotations themselves.
    if tbl_row is None and not any(c.is_stale for c in col_rows):
        raise AnnotationNotStaleError(f"Table {table_name!r} still exists in the live schema")

    if tbl_row is not None:
        await db.delete(tbl_row)
    for col_row in col_rows:
        await db.delete(col_row)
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
        "join_condition":    row.join_condition,
        "created_at":        row.created_at.isoformat(),
        "updated_at":        row.updated_at.isoformat(),
    }
