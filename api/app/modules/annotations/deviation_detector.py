# api/app/modules/annotations/deviation_detector.py
#
# M2 — Data Deviation Detection, User Story 116892.
#
# Diffs the LIVE target-database schema (via the existing schema_inspector.py
# Strategy-pattern drivers) against the stored TableAnnotation/ColumnAnnotation
# rows, and reconciles the two without ever hard-deleting annotation history.
#
# Design notes (see CLAUDE.local.md / the implementation plan for the full
# rationale — summarised here for anyone reading just this file):
#
#   - There is no pre-existing "baseline snapshot" anywhere in this codebase —
#     TableAnnotation/ColumnAnnotation rows only ever exist once a human gave
#     them content. So the VERY FIRST scan on any schema will flag every live
#     table/column that lacks a row as new_table/new_column. This is
#     deliberate: it doubles as a "here's what's undocumented" nudge, not a
#     bug. The same treatment applies to legacy rows created before this
#     feature shipped (data_type IS NULL on them) — they get re-baselined
#     the same way rather than silently skipped forever.
#
#   - Reconcile is one atomic apply, not a per-item review queue (unlike the
#     Knowledge Graph "Schema Discovery" candidate approve/reject flow) —
#     schema drift is a structural fact, not a judgment call. reconcile_
#     deviations() re-scans fresh and applies everything found in one commit.
#
#   - A previously-dropped (is_stale=True) table/column that reappears live
#     must be REVIVED (UPDATE the existing row) rather than re-inserted,
#     because uq_table_annotation / uq_column_annotation would reject a
#     duplicate insert.
#
#   - Dropping a table cascades is_stale=True onto all of its still-live
#     ColumnAnnotation rows too — otherwise its columns would still look
#     live to context_builder.py and to the UI's per-column stale rendering
#     even though the table itself is gone.
#
#   - "Undocumented" is not the same thing as "drift", and only the latter
#     sets needs_review=True. The first-scan nudge above means new_table/
#     new_column can legitimately include tables/columns nobody has ever
#     annotated — that's not a schema change to review, it's simply never
#     having been looked at. reconcile_deviations() still creates a stub
#     row for these (so they're visible/editable), but only flags
#     needs_review=True for GENUINE drift: dropped/retyped items, and
#     tables/columns that were previously is_stale and came back. This same
#     "genuine" definition also gates the US 116898 schema_drift
#     notification's fire/count — see the `genuine`-tagging in _scan() and
#     genuine_count in reconcile_deviations().
#
#     "Drift" is measured against a BASELINE, and a table has one only once a
#     scan has run for it — recorded by ColumnAnnotation.last_verified_at,
#     whose sole writer is this module. See is_genuine_new_column() for why
#     the earlier signal ("does a TableAnnotation row exist?") was wrong and
#     what it cost: it flagged every column of every table on any schema that
#     was annotated before drift detection was first run.
#
# Services only db.flush() here, never db.commit() — matches get_db()'s
# auto-commit-on-clean-return convention already used by every route in
# this module's router.

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.annotation import ColumnAnnotation, TableAnnotation
from app.modules.annotations import service
from app.modules.datasources.schema_inspector import (
    discover_key_columns,
    discover_schema_columns,
)
from app.modules.datasources.service import get_datasource_runtime_config

logger = logging.getLogger(__name__)


def baselined_table_names(
    cols_by_table: dict[str, dict[str, Any]],
) -> set[str]:
    """
    Which tables has a previous scan already established a baseline for?

    `last_verified_at` is the ONLY field in this schema whose sole writer is
    reconcile_deviations itself (three sites: the new-column insert, the
    revive/re-baseline branch, and type_changed). put_table_annotations
    explicitly refuses to touch it ("Never touch is_stale/data_type/
    last_verified_at here"), scripts/backfill_column_types.py deliberately
    doesn't either, and generate_annotations goes through
    put_table_annotations. So this bit cannot be forged by documentation work
    or by the type backfill — it means exactly "a scan has run here", which is
    the only thing that makes a later diff meaningful.

    Pure function over already-loaded rows so it costs no extra query and can
    be unit-tested without a database (same reason context_builder.py extracts
    is_indexable_table).
    """
    return {
        tname
        for tname, cols in cols_by_table.items()
        if any(getattr(c, "last_verified_at", None) is not None for c in cols.values())
    }


def is_genuine_new_column(
    *,
    row_exists: bool,
    row_is_stale: bool,
    table_is_baselined: bool,
) -> bool:
    """
    Is this new_column entry real DRIFT, or just a baseline being established?

    A column that has never been baselined is not drift — there was nothing to
    change against. Only once a scan has run for that table does a subsequently
    missing row mean "someone added a column".

    THE BUG THIS REPLACES, because the old expression looked reasonable:

        "genuine": (row is not None) or not table_is_undocumented

    where `table_is_undocumented` meant "has no TableAnnotation row". Both
    halves were wrong, and together they flagged 485 of 494 EKYC column
    annotations — every column of every table, which is what the Schema Drift
    tab rendered as "44 tables need review".

      - `row is not None` fired for every column annotated BEFORE migration 019
        added `data_type` (nullable, with no backfill). Such a row has
        data_type IS NULL, so it reaches this classification via the
        `row.data_type is None` disjunct and is then declared genuine. That is
        a one-time baseline backfill reported as a schema change: measured, 432
        of the 485 EKYC flags, all carrying real human annotation text, all
        stamped in a single reconcile run.

      - `not table_is_undocumented` fired because reconcile CREATES a
        description-less TableAnnotation stub for a new table. On the next run
        that table has a row, so it self-certifies as "documented" and every
        one of its columns becomes genuine drift. The remaining 53 EKYC flags
        were exactly this, all on six scratch tables whose stubs a previous
        reconcile had created.

    Keying on last_verified_at fixes both, plus the latent third case: a table
    a human described but only partly annotated column-by-column, whose
    remaining columns would otherwise be reported as newly added.

    This restores what this module's own docstring has always claimed —
    "'Undocumented' is not the same thing as 'drift', and only the latter sets
    needs_review=True".
    """
    if not table_is_baselined:
        # First scan of this table, however well documented it is. Reconcile
        # still creates the stub rows (so the columns are visible and
        # editable), but nothing is flagged: this is a baseline, not a change.
        return False
    # A baseline exists, so a missing or revived row is a genuine difference
    # against it. A row that merely lacks data_type at this point was created
    # by a human between scans — documentation, not drift.
    return (not row_exists) or row_is_stale


async def _scan(
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    db: AsyncSession,
) -> dict[str, Any]:
    """
    Shared live-vs-stored diff, used by both detect_deviations() and
    reconcile_deviations() so the live target DB is only queried once.
    """
    ds_uuid = service._parse_uuid(datasource_id)

    config = await get_datasource_runtime_config(datasource_id, tenant_id, db)
    # ONE query for the whole schema: every table/view plus its columns.
    #
    # This used to be discover_schema() followed by inspect_table_columns()
    # once per live table. That is a round trip per table, and each Oracle
    # columns() call carries four correlated ALL_CONSTRAINTS subqueries drift
    # never reads — on a 239-table ORBHRM schema it ran well past the browser's
    # 20s request ceiling, so the UI reported "signal is aborted without
    # reason" while the backend carried on. Drift only compares column NAME and
    # TYPE, so the snapshot omits the key-role work entirely. Its type strings
    # are byte-identical to columns() (see EngineDriver.schema_columns), so the
    # stored data_type baselines still compare cleanly.
    live_columns = await discover_schema_columns(config, schema_name)
    if not live_columns:
        # Fail loudly. If this silently returned an empty table set instead,
        # every currently-tracked table would look "dropped" and reconcile
        # would mass-mark the entire schema stale on the next call.
        raise ValueError(
            f"Schema '{schema_name}' was not found on the live datasource "
            f"(check connectivity, credentials, and that the schema still exists)."
        )

    # TableAnnotation doesn't distinguish tables from views — TableCard and
    # TableAnnotationView already treat both identically — so both are
    # annotatable "table_name" candidates here.
    live_table_names: set[str] = set(live_columns)

    tbl_rows = (
        (
            await db.execute(
                select(TableAnnotation).where(
                    TableAnnotation.datasource_id == ds_uuid,
                    TableAnnotation.schema_name == schema_name,
                    TableAnnotation.tenant_id == tenant_id,
                )
            )
        )
        .scalars()
        .all()
    )
    tbl_by_name: dict[str, TableAnnotation] = {r.table_name: r for r in tbl_rows}

    col_rows = (
        (
            await db.execute(
                select(ColumnAnnotation).where(
                    ColumnAnnotation.datasource_id == ds_uuid,
                    ColumnAnnotation.schema_name == schema_name,
                    ColumnAnnotation.tenant_id == tenant_id,
                )
            )
        )
        .scalars()
        .all()
    )
    cols_by_table: dict[str, dict[str, ColumnAnnotation]] = {}
    for r in col_rows:
        cols_by_table.setdefault(r.table_name, {})[r.column_name] = r

    # ── Tables ─────────────────────────────────────────────────────────────
    new_table_names = sorted(
        n for n in live_table_names if n not in tbl_by_name or tbl_by_name[n].is_stale
    )
    # Used only by reconcile_deviations() to decide needs_review, never
    # exposed on the public DeviationReport shape.
    #
    # This used to be `{n for n in new_table_names if n not in tbl_by_name}` —
    # "undocumented" meaning "has no TableAnnotation row". That signal is
    # self-erasing: reconcile creates that very row for a new table, so on the
    # next run the table certifies itself as documented and every one of its
    # columns is reported as newly added. See is_genuine_new_column() for the
    # full measurement. What actually matters is whether a SCAN has run here,
    # which is what last_verified_at records.
    baselined_tables = baselined_table_names(cols_by_table)
    # A table counts as dropped if we track ANY non-stale annotation for it —
    # a TableAnnotation row, or only ColumnAnnotation rows — and it is no
    # longer live.
    #
    # The column-only case is genuinely reachable, not theoretical:
    # put_table_annotations() creates a TableAnnotation row only when a
    # description is supplied (`if tbl_row is None: if desc is not None:`), so
    # saving column annotations on a table whose description was left blank
    # produces ColumnAnnotation rows with no parent. Deriving this purely from
    # tbl_by_name (as the first pass did) meant those orphaned columns were
    # never classified as dropped and never marked stale — so M3 kept using
    # them forever, which is exactly the failure this story exists to prevent.
    tracked_table_names = {n for n, r in tbl_by_name.items() if not r.is_stale} | {
        tname
        for tname, cols in cols_by_table.items()
        if any(not c.is_stale for c in cols.values())
    }
    dropped_table_names = sorted(
        n for n in tracked_table_names if n not in live_table_names
    )
    dropped_table_set = set(dropped_table_names)

    # ── Columns ────────────────────────────────────────────────────────────
    # Diff every live table that isn't being dropped this round — this
    # naturally covers brand-new tables too (their stored column map is
    # simply empty), so every one of a new table's live columns becomes its
    # own new_column entry. Tables already in dropped_table_names are NOT
    # individually column-diffed (redundant with the one dropped_table
    # entry — their columns are cascaded to is_stale=True on reconcile).
    new_columns: list[dict] = []
    dropped_columns: list[dict] = []
    type_changed: list[dict] = []

    for tname in sorted(n for n in live_table_names if n not in dropped_table_set):
        live_cols = live_columns[tname]
        if not live_cols:
            # The object exists but the connected user can see none of its
            # columns. Treating that as "zero columns" would report EVERY
            # stored column of it as dropped (and reconcile would stale them),
            # so there is nothing trustworthy to diff — skip it, as the old
            # per-table failure path did.
            logger.warning(
                "Skipping column diff for %s.%s — no columns visible to the "
                "connected database user",
                schema_name,
                tname,
            )
            continue

        live_col_names = {c["name"] for c in live_cols}
        stored_cols = cols_by_table.get(tname, {})
        table_is_baselined = tname in baselined_tables

        for col in live_cols:
            cname = col["name"]
            row = stored_cols.get(cname)
            if row is None or row.is_stale or row.data_type is None:
                new_columns.append(
                    {
                        "table_name": tname,
                        "column_name": cname,
                        "new_type": col["type"],
                        # Drift only counts against an established baseline — a
                        # first scan records one instead of reporting against it.
                        # The predicate is a module-level pure function so the
                        # rule can be unit-tested without a live schema.
                        "genuine": is_genuine_new_column(
                            row_exists=row is not None,
                            row_is_stale=bool(row is not None and row.is_stale),
                            table_is_baselined=table_is_baselined,
                        ),
                    }
                )
            elif row.data_type != col["type"]:
                type_changed.append(
                    {
                        "table_name": tname,
                        "column_name": cname,
                        "old_type": row.data_type,
                        "new_type": col["type"],
                    }
                )

        for cname, row in stored_cols.items():
            if row.is_stale or row.data_type is None:
                continue
            if cname not in live_col_names:
                dropped_columns.append(
                    {
                        "table_name": tname,
                        "column_name": cname,
                        "old_type": row.data_type,
                    }
                )

    return {
        "tbl_by_name": tbl_by_name,
        "cols_by_table": cols_by_table,
        "new_table_names": new_table_names,
        "dropped_table_names": dropped_table_names,
        "new_columns": new_columns,
        "dropped_columns": dropped_columns,
        "type_changed": type_changed,
    }


def _report_from_scan(
    scan: dict[str, Any], datasource_id: str, schema_name: str
) -> dict:
    """Build a DeviationReport-shaped dict from a _scan() result."""
    new_tables = [
        {
            "deviation_type": "new_table",
            "table_name": n,
            "column_name": None,
            "old_type": None,
            "new_type": None,
        }
        for n in scan["new_table_names"]
    ]
    dropped_tables = [
        {
            "deviation_type": "dropped_table",
            "table_name": n,
            "column_name": None,
            "old_type": None,
            "new_type": None,
        }
        for n in scan["dropped_table_names"]
    ]
    new_columns = [
        {
            "deviation_type": "new_column",
            "table_name": c["table_name"],
            "column_name": c["column_name"],
            "old_type": None,
            "new_type": c["new_type"],
        }
        for c in scan["new_columns"]
    ]
    dropped_columns = [
        {
            "deviation_type": "dropped_column",
            "table_name": c["table_name"],
            "column_name": c["column_name"],
            "old_type": c["old_type"],
            "new_type": None,
        }
        for c in scan["dropped_columns"]
    ]
    type_changed = [
        {
            "deviation_type": "type_changed",
            "table_name": c["table_name"],
            "column_name": c["column_name"],
            "old_type": c["old_type"],
            "new_type": c["new_type"],
        }
        for c in scan["type_changed"]
    ]
    total = (
        len(new_tables)
        + len(dropped_tables)
        + len(new_columns)
        + len(dropped_columns)
        + len(type_changed)
    )

    return {
        "datasource_id": datasource_id,
        "schema_name": schema_name,
        "new_tables": new_tables,
        "dropped_tables": dropped_tables,
        "new_columns": new_columns,
        "dropped_columns": dropped_columns,
        "type_changed": type_changed,
        "total_count": total,
    }


async def detect_deviations(
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    db: AsyncSession,
) -> dict:
    """
    Read-only. Diffs the live schema against stored annotations and returns a
    DeviationReport-shaped dict. Never mutates table_annotations/column_annotations.
    """
    scan = await _scan(datasource_id, schema_name, tenant_id, db)
    return _report_from_scan(scan, datasource_id, schema_name)


async def refresh_key_flags(
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    db: AsyncSession,
) -> int:
    """
    Copy PRIMARY KEY / FOREIGN KEY roles from the live schema onto
    column_annotations. Returns how many rows changed (the caller commits).

    WHY THIS EXISTS. build_schema_context renders those flags into the DDL the
    SQL model reads — "PK/FK markers tell the model which columns are join
    keys", the single strongest join hint it gets. But the only writer was a
    manual annotation save carrying the flags in its payload, so measured
    across all four registered datasources, 0 of 2,975 columns had either flag
    set and every CREATE TABLE in every prompt was keyless.

    Matching is case-insensitive on both table and column: Oracle folds
    unquoted identifiers to upper case, PostgreSQL to lower, and EKYC's schema
    uses quoted mixed-case names.

    Best effort. A failure here (unreachable target DB, a user without
    ALL_CONSTRAINTS privilege) logs and returns 0 rather than failing the
    reconcile that called it — stale key flags cost prompt quality, a failed
    reconcile costs the whole drift workflow.
    """
    try:
        config = await get_datasource_runtime_config(datasource_id, tenant_id, db)
        live_keys = await discover_key_columns(config, schema_name)
    except Exception as exc:
        logger.warning(
            "Could not read key constraints for %s.%s (%s) — key flags left unchanged.",
            datasource_id,
            schema_name,
            type(exc).__name__,
        )
        return 0

    rows = (
        (
            await db.execute(
                select(ColumnAnnotation).where(
                    ColumnAnnotation.datasource_id
                    == service._parse_uuid(datasource_id),
                    ColumnAnnotation.tenant_id == tenant_id,
                    ColumnAnnotation.schema_name == schema_name,
                )
            )
        )
        .scalars()
        .all()
    )

    updated = 0
    for row in rows:
        is_pk, is_fk = live_keys.get(
            ((row.table_name or "").upper(), (row.column_name or "").upper()),
            (False, False),
        )
        # A column that LOST its constraint is reset too — a key flag is a
        # statement about the live schema, not an annotation someone wrote.
        if bool(row.is_primary_key) != is_pk or bool(row.is_foreign_key) != is_fk:
            row.is_primary_key = is_pk
            row.is_foreign_key = is_fk
            updated += 1

    if updated:
        await db.flush()
        logger.info(
            "Refreshed key flags on %d column(s) of %s.%s",
            updated,
            datasource_id,
            schema_name,
        )
    return updated


async def reconcile_deviations(
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    db: AsyncSession,
) -> dict:
    """
    Re-detects fresh, then applies EVERY deviation found in one commit:
      - new_table/new_column   -> stub row (or revive a stale one).
                                  needs_review=True only for GENUINE drift —
                                  a revived (previously is_stale) table/column,
                                  or a new column on an already-tracked table.
                                  A brand-new stub on a table nobody has ever
                                  annotated is NOT flagged needs_review (it's
                                  "undocumented", not "changed") — see the
                                  `genuine` tagging in _scan().
      - dropped_table/column   -> is_stale=True (annotation text/PII/sensitivity preserved)
      - type_changed           -> data_type updated, needs_review=True

    Returns a ReconcileResponse-shaped dict whose `applied` field is the
    exact DeviationReport just computed and applied — not whatever the
    caller may have last previewed via detect_deviations(). Also fires a
    `schema_drift` notification (US 116898) when this reconcile applied at
    least one GENUINE deviation — see the notify_schema_drift call below.
    """
    ds_uuid = service._parse_uuid(datasource_id)
    scan = await _scan(datasource_id, schema_name, tenant_id, db)
    now = datetime.now(UTC)

    tbl_by_name = scan["tbl_by_name"]
    cols_by_table = scan["cols_by_table"]

    # ── new_table: insert, or revive an existing stale row ──────────────────
    # tbl_row is only ever non-None here when it was is_stale (that's the
    # only way a tracked row lands in new_table_names) — i.e. this branch is
    # always a genuine revival. tbl_row is None means "never tracked at
    # all" — undocumented, not drift, so no review flag.
    new_tables_created = 0
    genuine_new_tables = 0
    for tname in scan["new_table_names"]:
        tbl_row: TableAnnotation | None = tbl_by_name.get(tname)
        if tbl_row is None:
            tbl_row = TableAnnotation(
                datasource_id=ds_uuid,
                tenant_id=tenant_id,
                schema_name=schema_name,
                table_name=tname,
                description=None,
                needs_review=False,
                is_stale=False,
            )
            db.add(tbl_row)
            # Record it so the new_column loop below can resolve a soft
            # table_annotation_id link for columns on this same brand-new
            # table (the flush() right after this loop populates .id on
            # it — a client-side default isn't assigned until flush).
            tbl_by_name[tname] = tbl_row
        else:
            tbl_row.is_stale = False
            tbl_row.needs_review = True
            genuine_new_tables += 1
        new_tables_created += 1

    # Populate .id on every TableAnnotation stub just added above so the
    # new_column loop below can stamp table_annotation_id correctly.
    await db.flush()

    # ── dropped_table: soft-delete + cascade to its columns ─────────────────
    dropped_tables_marked_stale = 0
    for tname in scan["dropped_table_names"]:
        # .get(), not [], because a dropped table may legitimately have no
        # TableAnnotation row — only ColumnAnnotation rows (see the
        # tracked_table_names comment in _scan). The column cascade below is
        # what actually matters in that case, and it runs either way.
        tbl_row = tbl_by_name.get(tname)
        if tbl_row is not None:
            tbl_row.is_stale = True
        dropped_tables_marked_stale += 1

        await db.execute(
            sa_update(ColumnAnnotation)
            .where(
                ColumnAnnotation.datasource_id == ds_uuid,
                ColumnAnnotation.schema_name == schema_name,
                ColumnAnnotation.tenant_id == tenant_id,
                ColumnAnnotation.table_name == tname,
                ColumnAnnotation.is_stale == False,
            )
            .values(is_stale=True)
        )

    # ── new_column: insert, or revive/re-baseline an existing row ───────────
    new_columns_applied = 0
    genuine_new_columns = 0
    for c in scan["new_columns"]:
        tname, cname, new_type = c["table_name"], c["column_name"], c["new_type"]
        genuine = c.get("genuine", True)
        col_row: ColumnAnnotation | None = cols_by_table.get(tname, {}).get(cname)
        parent_tbl = tbl_by_name.get(tname)
        if col_row is None:
            db.add(
                ColumnAnnotation(
                    datasource_id=ds_uuid,
                    tenant_id=tenant_id,
                    schema_name=schema_name,
                    table_name=tname,
                    column_name=cname,
                    annotation=None,
                    pii_flag=False,
                    sensitivity_tag=None,
                    data_type=new_type,
                    last_verified_at=now,
                    needs_review=genuine,
                    is_stale=False,
                    # Soft link — parent_tbl may be a pre-existing row, the
                    # stub just created (and flushed) above in this same call,
                    # or None on a table nobody has ever annotated at all.
                    table_annotation_id=parent_tbl.id if parent_tbl else None,
                )
            )
        else:
            # Revival/re-baseline only — annotation/pii_flag/sensitivity_tag
            # are a human's prior work and must survive untouched.
            col_row.data_type = new_type
            col_row.last_verified_at = now
            col_row.needs_review = genuine
            col_row.is_stale = False
            # Self-heal: this table may have just gained a TableAnnotation
            # row for the first time (the new_table loop above).
            col_row.table_annotation_id = parent_tbl.id if parent_tbl else None
        new_columns_applied += 1
        if genuine:
            genuine_new_columns += 1

    # ── dropped_column: soft-delete only ─────────────────────────────────────
    dropped_columns_marked_stale = 0
    for c in scan["dropped_columns"]:
        cols_by_table[c["table_name"]][c["column_name"]].is_stale = True
        dropped_columns_marked_stale += 1

    # ── type_changed: refresh data_type, flag for review ─────────────────────
    type_changes_applied = 0
    for c in scan["type_changed"]:
        col_row = cols_by_table[c["table_name"]][c["column_name"]]
        col_row.data_type = c["new_type"]
        col_row.last_verified_at = now
        col_row.needs_review = True
        type_changes_applied += 1

    await db.flush()

    # Genuine drift only — dropped tables/columns, type changes, and revived
    # (previously-stale) tables/columns/new-columns-on-a-tracked-table.
    # Deliberately excludes brand-new stub rows on tables nobody has ever
    # annotated (see the `genuine` tagging in _scan()) — those aren't drift,
    # so a first reconcile on a big, mostly-undocumented legacy schema
    # doesn't fire a notification for hundreds of merely-undocumented items.
    genuine_count = (
        genuine_new_tables
        + dropped_tables_marked_stale
        + genuine_new_columns
        + dropped_columns_marked_stale
        + type_changes_applied
    )

    if genuine_count > 0:
        # Local import to avoid a circular dep at module-import time (same
        # pattern chat/service.py uses for its own notification calls).
        from app.db.models.datasource import Datasource
        from app.modules.notifications import service as notification_service

        ds_name = (
            await db.execute(
                select(Datasource.name).where(
                    Datasource.id == ds_uuid,
                    Datasource.tenant_id == tenant_id,
                )
            )
        ).scalar_one_or_none()

        await notification_service.notify_schema_drift(
            tenant_id=tenant_id,
            user_id=None,  # broadcast to all admins, per US 116898's AC
            datasource_id=datasource_id,
            datasource_name=ds_name,
            schema_name=schema_name,
            deviation_count=genuine_count,
        )

    # Key roles are refreshed from the live schema on every reconcile, after
    # the stubs above exist so brand-new columns get their flags in the same
    # pass. Best effort — see refresh_key_flags().
    key_flags_updated = await refresh_key_flags(
        datasource_id, schema_name, tenant_id, db
    )

    applied = _report_from_scan(scan, datasource_id, schema_name)
    return {
        "datasource_id": datasource_id,
        "schema_name": schema_name,
        "applied": applied,
        "key_flags_updated": key_flags_updated,
        "new_tables_created": new_tables_created,
        "dropped_tables_marked_stale": dropped_tables_marked_stale,
        "new_columns_applied": new_columns_applied,
        "dropped_columns_marked_stale": dropped_columns_marked_stale,
        "type_changes_applied": type_changes_applied,
        "total_applied": applied["total_count"],
    }
