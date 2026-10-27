"""
api/app/modules/annotations/comment_import.py

"Import from column comments" — copy the TARGET database's own DDL column
comments (Oracle COMMENT ON COLUMN, PostgreSQL col_description, SQL Server's
MS_Description extended property) into column annotations.

TWO STEPS, AND THE SECOND NEVER TRUSTS THE FIRST
────────────────────────────────────────────────
The UI previews first (what would be filled, what conflicts with text a human
already wrote, what is identical), then the user picks a mode and applies.
Apply RE-PLANS from a fresh read of the dictionary rather than replaying the
preview, exactly as reconcile_deviations re-detects instead of trusting a
detect report: between the two clicks somebody may have saved a column or
changed a comment, and writing a stale plan would overwrite that silently.

WHAT IT WRITES — `annotation`, and nothing else
───────────────────────────────────────────────
A comment is a description, so it lands in the main description field (the
"legacy" annotation every retrieval consumer reads — see CLAUDE.md, Module 3).
PII flags, sensitivity tags, structured metadata and data-quality flags are
human governance decisions a comment knows nothing about, and the drift fields
(`data_type`, `last_verified_at`, `needs_review`, `is_stale`) belong to the
reconciler. A row created here therefore looks exactly like a row created by
an annotation import: documentation, invisible to drift until a reconcile
baselines its table (see transfer_service's module docstring for why).

Like transfer_service, this deliberately does NOT go through
`service.put_table_annotations`, which deletes contentless rows.

MODES
─────
  fill_empty  (default) — only columns with no stored annotation text get the
              comment. A conflict keeps the human-written text.
  overwrite   — a conflict is replaced by the comment.
A column whose stored text already equals the comment is never touched.

Services flush(), never commit() — the request's get_db() commits.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Iterable, Literal, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.annotation import ColumnAnnotation, TableAnnotation
from app.modules.annotations.service import _parse_uuid, _table_annotation_ids_by_name

logger = logging.getLogger(__name__)

CommentImportMode = Literal["fill_empty", "overwrite"]

# Bound on how many individual columns a preview lists. Counts stay exact;
# only the itemised list is capped, so a 4,000-column Oracle schema cannot turn
# a preview into a megabyte of JSON.
MAX_PREVIEW_ITEMS = 1000


def _norm(text: Optional[str]) -> str:
    """Whitespace-insensitive comparison key: 'same text, different wrapping'
    is not a conflict worth asking a human about."""
    return " ".join((text or "").split())


@dataclass
class CommentItem:
    """One commented column and what importing its comment would do."""
    table_name: str
    column_name: str
    comment: str
    current: Optional[str]
    # fill      — no stored text; the comment is written in either mode
    # conflict  — stored text differs; written only in overwrite mode
    # same      — stored text already equals the comment; never written
    # stale     — the stored row (or its table) is marked dropped; skipped
    status: str
    # The stored row, when one exists. Not serialised — apply() uses it.
    row: Optional[ColumnAnnotation] = field(default=None, repr=False)


@dataclass
class CommentPlan:
    items: list[CommentItem]
    # Tables that today hold no description and no annotated column. They are
    # outside the NL-to-SQL index (context_builder.is_indexable_table) and join
    # it once a comment lands — worth telling the user before they apply.
    newly_indexable: set[str]
    # Live columns in scope (None when the live column list was unavailable),
    # so the preview can say how many columns have no comment at all.
    live_column_total: Optional[int]

    def counts(self) -> dict[str, int]:
        out = {"fill": 0, "conflict": 0, "same": 0, "stale": 0}
        for item in self.items:
            out[item.status] += 1
        return out

    def writes(self, mode: CommentImportMode) -> list[CommentItem]:
        """The items apply() would write under `mode`."""
        return [
            i for i in self.items
            if i.status == "fill" or (i.status == "conflict" and mode == "overwrite")
        ]

    def writes_selected(self, keys: set[tuple[str, str]]) -> tuple[list[CommentItem], list[str]]:
        """
        "Choose columns": exactly the ticked columns, matched case-insensitively
        on (table, column). A ticked conflict is OVERWRITTEN — ticking it is
        the decision. Returns (to_write, skipped) where `skipped` names every
        ticked column that is no longer writable on this FRESH plan (now
        identical, marked dropped, no longer commented, or not visible to the
        caller — all reported the same way, so the reason never leaks whether
        an ungranted table exists).
        """
        wanted = {(t.upper(), c.upper()) for t, c in keys}
        by_key = {(i.table_name.upper(), i.column_name.upper()): i for i in self.items}
        to_write: list[CommentItem] = []
        skipped: list[str] = []
        for t, c in sorted(wanted):
            item = by_key.get((t, c))
            if item is not None and item.status in ("fill", "conflict"):
                to_write.append(item)
            else:
                skipped.append(f"{t}.{c}")
        return to_write, skipped


def _resolve_scope(
    names: Iterable[str],
    table_names: Optional[set[str]],
) -> set[str]:
    """
    Which of the dictionary's tables the request covers. `table_names` comes
    from the URL/UI and may differ in case from the dictionary (Oracle stores
    upper case), so match case-insensitively; None means the whole schema.
    """
    names = set(names)
    if table_names is None:
        return names
    wanted = {t.upper() for t in table_names}
    return {n for n in names if n.upper() in wanted}


def plan_comment_import(
    *,
    comments: dict[str, dict[str, str]],
    stored_columns: Iterable,
    stored_tables: Iterable,
    allowed_tables: Optional[set[str]],
    table_names: Optional[set[str]] = None,
    live_columns: Optional[dict[str, list[dict]]] = None,
) -> CommentPlan:
    """
    Decide, per commented column, what an import would do. PURE — no DB, no
    network — so every rule below is unit-testable.

    `allowed_tables is None` is the unrestricted sentinel (guards.py); an empty
    SET means "may see nothing". A table the caller may not see is dropped
    before anything is counted, so a preview never reveals its comments, its
    columns, or that it exists.

    Stored rows are matched case-insensitively. The dictionary returns the
    engine's own casing; a stored row written under a different casing (an
    old import, a lower-cased schema) must be updated, not shadowed by a
    second row the unique constraint would then reject.
    """
    in_scope = _resolve_scope(comments.keys(), table_names)
    if allowed_tables is not None:
        permitted = {t.upper() for t in allowed_tables}
        in_scope = {t for t in in_scope if t.upper() in permitted}

    cols_by_key = {
        (str(r.table_name).upper(), str(r.column_name).upper()): r for r in stored_columns
    }
    tables_by_key = {str(t.table_name).upper(): t for t in stored_tables}

    # Which tables already carry curated text (a description or a documented
    # column) — the is_indexable_table predicate, evaluated on stored state.
    # Structured business descriptions count too, exactly as they do in
    # context_builder (effective_table_description / column_has_description).
    documented: set[str] = {
        key for key, t in tables_by_key.items()
        if (t.description or "").strip() or (getattr(t, "business_description", None) or "").strip()
    }
    documented |= {
        tkey for (tkey, _), r in cols_by_key.items()
        if (r.annotation or "").strip() or (getattr(r, "business_description", None) or "").strip()
    }

    items: list[CommentItem] = []
    for table in sorted(in_scope):
        tbl_row = tables_by_key.get(table.upper())
        table_stale = bool(tbl_row is not None and getattr(tbl_row, "is_stale", False))
        for column, comment in sorted(comments[table].items()):
            row = cols_by_key.get((table.upper(), column.upper()))
            current = row.annotation if row is not None else None
            if table_stale or (row is not None and getattr(row, "is_stale", False)):
                # Normally impossible — the comment came from the live
                # dictionary, so the column exists — but a stale flag is
                # reconcile's to clear, not ours. Skip and let the UI say so.
                status = "stale"
            elif not (current or "").strip():
                status = "fill"
            elif _norm(current) == _norm(comment):
                status = "same"
            else:
                status = "conflict"
            items.append(CommentItem(
                table_name=table, column_name=column, comment=comment,
                current=current, status=status, row=row,
            ))

    newly_indexable = {
        i.table_name for i in items
        if i.status == "fill" and i.table_name.upper() not in documented
    }

    live_total: Optional[int] = None
    if live_columns is not None:
        live_scope = _resolve_scope(live_columns.keys(), table_names)
        if allowed_tables is not None:
            permitted = {t.upper() for t in allowed_tables}
            live_scope = {t for t in live_scope if t.upper() in permitted}
        live_total = sum(len(live_columns[t]) for t in live_scope)

    return CommentPlan(items=items, newly_indexable=newly_indexable,
                       live_column_total=live_total)


def summarize_plan(plan: CommentPlan, mode: Optional[CommentImportMode] = None) -> dict:
    """
    The JSON a preview returns: exact counts, per-table counts, and a capped
    item list. Conflicts are listed first — they are what the user has to
    decide about — then fills, so a cap never hides a conflict behind fills.
    """
    counts = plan.counts()
    per_table: dict[str, dict[str, int]] = {}
    for item in plan.items:
        bucket = per_table.setdefault(item.table_name,
                                      {"fill": 0, "conflict": 0, "same": 0, "stale": 0})
        bucket[item.status] += 1

    ordered = (
        [i for i in plan.items if i.status == "conflict"]
        + [i for i in plan.items if i.status == "fill"]
        + [i for i in plan.items if i.status == "stale"]
    )
    listed = ordered[:MAX_PREVIEW_ITEMS]
    comments_found = len(plan.items)
    return {
        "comments_found": comments_found,
        "fill": counts["fill"],
        "conflict": counts["conflict"],
        "same": counts["same"],
        "stale": counts["stale"],
        "live_columns": plan.live_column_total,
        "columns_without_comment": (
            max(plan.live_column_total - comments_found, 0)
            if plan.live_column_total is not None else None
        ),
        "tables": [
            {"table_name": name, **bucket} for name, bucket in sorted(per_table.items())
        ],
        "tables_newly_indexable": sorted(plan.newly_indexable),
        "items": [
            {"table_name": i.table_name, "column_name": i.column_name,
             "status": i.status, "comment": i.comment, "current": i.current}
            for i in listed
        ],
        "items_truncated": len(ordered) > len(listed),
        # Only meaningful once a mode is known (the apply response).
        **({"would_write": len(plan.writes(mode))} if mode else {}),
    }


async def load_stored_annotations(
    *,
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    db: AsyncSession,
) -> tuple[list[ColumnAnnotation], list[TableAnnotation]]:
    """The stored column and table rows of one datasource+tenant+schema."""
    ds_uuid = _parse_uuid(datasource_id)
    scope = lambda m: (m.datasource_id == ds_uuid, m.tenant_id == tenant_id,  # noqa: E731
                       m.schema_name == schema_name)
    cols = (await db.execute(select(ColumnAnnotation).where(*scope(ColumnAnnotation)))).scalars().all()
    tbls = (await db.execute(select(TableAnnotation).where(*scope(TableAnnotation)))).scalars().all()
    return list(cols), list(tbls)


async def apply_comment_import(
    *,
    plan: CommentPlan,
    mode: CommentImportMode,
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    db: AsyncSession,
    selected: Optional[set[tuple[str, str]]] = None,
) -> dict:
    """
    Write the plan. Only `annotation` is set — see the module docstring for
    why every other field is out of bounds. flush() only.

    `selected` (2026-10-27, "Choose columns") overrides `mode`: exactly the
    ticked (table, column) pairs are written, conflicts included.
    """
    ds_uuid = _parse_uuid(datasource_id)
    skipped_selection: list[str] = []
    if selected is not None:
        to_write, skipped_selection = plan.writes_selected(selected)
    else:
        to_write = plan.writes(mode)

    # Soft link for brand-new rows; .get() — a table without a TableAnnotation
    # row is a legitimate state and leaves the link NULL.
    new_tables = {i.table_name for i in to_write if i.row is None}
    ids_by_name = await _table_annotation_ids_by_name(
        ds_uuid, schema_name, tenant_id, new_tables, db,
    ) if new_tables else {}

    created = updated = 0
    tables_touched: set[str] = set()
    for item in to_write:
        if item.row is None:
            db.add(ColumnAnnotation(
                datasource_id=ds_uuid,
                tenant_id=tenant_id,
                schema_name=schema_name,
                table_name=item.table_name,
                column_name=item.column_name,
                annotation=item.comment,
                table_annotation_id=ids_by_name.get(item.table_name),
            ))
            created += 1
        else:
            item.row.annotation = item.comment
            updated += 1
        tables_touched.add(item.table_name)

    await db.flush()
    counts = plan.counts()
    logger.info(
        "Column-comment import ds=%s schema=%s mode=%s: created=%d updated=%d "
        "conflicts_kept=%d same=%d stale=%d",
        datasource_id, schema_name, mode, created, updated,
        counts["conflict"] if mode == "fill_empty" else 0, counts["same"], counts["stale"],
    )
    written_keys = {(i.table_name, i.column_name) for i in to_write}
    conflicts_kept = sum(
        1 for i in plan.items
        if i.status == "conflict" and (i.table_name, i.column_name) not in written_keys
    )
    return {
        "mode": "selected" if selected is not None else mode,
        "columns_created": created,
        "columns_updated": updated,
        "conflicts_kept": conflicts_kept,
        "skipped_selection": skipped_selection[:MAX_PREVIEW_ITEMS],
        "unchanged": counts["same"],
        "skipped_stale": counts["stale"],
        "tables_touched": sorted(tables_touched),
        "tables_newly_indexable": sorted(plan.newly_indexable & tables_touched),
    }
