"""
app/modules/code_domains/service.py
───────────────────────────────────
Business logic for declared lookup sources, the domain catalog, and the
domain-label review flow. Services FLUSH; the router commits.

LABEL REVIEW
────────────
A domain like PYHDRCDE='LV' is meaningless to a model until someone says it is
"Leave Type". The LLM can PROPOSE that from the value list, but the label
feeds a hard constraint into SQL generation (it is how the model decides which
domain a question is about), and a wrong label is worse than none. So:

    unlabelled --propose--> proposed --approve--> approved
                                     \\--reject--> rejected --propose--> ...

Only `approved` labels are ever used by retrieval or the prompt. This is the
same "machine proposes, human disposes" shape as the knowledge-graph candidate
queue, reduced to a status column because there is exactly one decision.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Optional

from sqlalchemy import Text, cast, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import langfuse_tracing
from app.db.models.code_domain import CodeDomain, CodeLookupSource
from app.db.models.code_domain import CodeRowAnnotation

logger = logging.getLogger(__name__)

# Domains with more values than this return a preview in list responses; the
# full list stays in the database. (IN has 5,881 values on ORBHRM.)
LIST_VALUE_PREVIEW = 200


def _uuid(value: str, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        raise ValueError(f"Invalid {field}: {value!r}")


# ─────────────────────────────────────────────────────────────────────────────
# Sources
# ─────────────────────────────────────────────────────────────────────────────

async def list_sources(datasource_id: str, tenant_id: str, db: AsyncSession,
                       schema_name: Optional[str] = None) -> list[dict[str, Any]]:
    ds = _uuid(datasource_id, "datasource_id")
    counts = (
        select(CodeDomain.source_id, func.count().label("n"))
        .group_by(CodeDomain.source_id).subquery()
    )
    # Annotated / stale row counts per source (0026) — drive the card badges.
    rows = (
        select(
            CodeRowAnnotation.source_id,
            func.count().label("annotated"),
            func.count().filter(CodeRowAnnotation.is_stale.is_(True)).label("stale"),
        )
        .group_by(CodeRowAnnotation.source_id).subquery()
    )
    stmt = (
        select(CodeLookupSource, counts.c.n, rows.c.annotated, rows.c.stale)
        .join(counts, counts.c.source_id == CodeLookupSource.id, isouter=True)
        .join(rows, rows.c.source_id == CodeLookupSource.id, isouter=True)
        .where(CodeLookupSource.datasource_id == ds, CodeLookupSource.tenant_id == tenant_id)
        .order_by(CodeLookupSource.table_name)
    )
    if schema_name:
        stmt = stmt.where(CodeLookupSource.schema_name == schema_name)
    return [
        _source_dict(src, n or 0, annotated or 0, stale or 0)
        for src, n, annotated, stale in (await db.execute(stmt)).all()
    ]


def _apply_structure(src: CodeLookupSource, payload) -> None:
    """Copy a (validated, canonicalised) structure onto the ORM row."""
    src.key_columns = payload.key_columns
    src.code_column = payload.code_column
    src.label_column = payload.label_column
    src.discriminator_column = payload.discriminator_column
    src.parent_column = payload.parent_column
    src.root_markers = payload.root_markers
    src.row_filters = [f.model_dump() for f in payload.row_filters] if payload.row_filters else None
    src.reference_format = payload.reference_format
    # The legacy pair is folded into row_filters by the schema and cleared on
    # every write, so the two can never disagree.
    src.filter_column = None
    src.filter_value = None


async def create_source(datasource_id: str, tenant_id: str, user_id: str, payload, db: AsyncSession) -> dict:
    """
    Persist a declaration. The caller has ALREADY validated it against the
    live schema (validate_declaration), which also canonicalised the names.
    """
    src = CodeLookupSource(
        datasource_id=_uuid(datasource_id, "datasource_id"),
        tenant_id=tenant_id,
        schema_name=payload.schema_name,
        table_name=payload.table_name,
        created_by=user_id,
    )
    _apply_structure(src, payload)
    db.add(src)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ValueError(f"{payload.table_name} is already declared as a lookup table.") from exc
    await db.refresh(src)
    return _source_dict(src, 0)


async def update_source(datasource_id: str, source_id: str, tenant_id: str, payload,
                        db: AsyncSession) -> tuple[dict, bool]:
    """
    Replace a declaration's structure. Returns (source, structure_changed).
    When the structure changed, the domains built from the OLD structure are
    deleted: they would otherwise keep answering questions with a grouping
    nobody declared any more, until the next index happened to rebuild them.
    Row annotations are kept — they are keyed on the row, not the structure —
    and the next index re-checks them.
    """
    src = await get_source(datasource_id, source_id, tenant_id, db)
    before = _structure_fingerprint(src)
    _apply_structure(src, payload)
    changed = before != _structure_fingerprint(src)
    if changed:
        await db.execute(text("DELETE FROM m3_code_domains WHERE source_id = :sid"), {"sid": str(src.id)})
    await db.flush()
    await db.refresh(src)
    counts = await _row_counts(src.id, db)
    return _source_dict(src, 0, *counts), changed


def _structure_fingerprint(src: CodeLookupSource) -> tuple:
    return (src.key_columns, src.code_column, src.label_column, src.discriminator_column,
            src.parent_column, src.root_markers, src.row_filters, src.reference_format)


async def _row_counts(source_id: uuid.UUID, db: AsyncSession) -> tuple[int, int]:
    row = (await db.execute(
        select(func.count(), func.count().filter(CodeRowAnnotation.is_stale.is_(True)))
        .where(CodeRowAnnotation.source_id == source_id)
    )).one()
    return int(row[0] or 0), int(row[1] or 0)


async def get_source(datasource_id: str, source_id: str, tenant_id: str, db: AsyncSession) -> CodeLookupSource:
    src = (await db.execute(
        select(CodeLookupSource).where(
            CodeLookupSource.id == _uuid(source_id, "source_id"),
            CodeLookupSource.datasource_id == _uuid(datasource_id, "datasource_id"),
            CodeLookupSource.tenant_id == tenant_id,
        )
    )).scalar_one_or_none()
    if src is None:
        raise ValueError("Lookup source not found")
    return src


async def get_source_by_table(datasource_id: str, schema_name: str, table_name: str,
                              tenant_id: str, db: AsyncSession) -> CodeLookupSource:
    """The declaration for one table (case-insensitive) — 404 when undeclared."""
    src = (await db.execute(
        select(CodeLookupSource).where(
            CodeLookupSource.datasource_id == _uuid(datasource_id, "datasource_id"),
            CodeLookupSource.tenant_id == tenant_id,
            CodeLookupSource.schema_name == schema_name,
            func.upper(CodeLookupSource.table_name) == table_name.upper(),
        )
    )).scalar_one_or_none()
    if src is None:
        raise ValueError(f"{table_name} is not a declared lookup table")
    return src


def source_view(src: CodeLookupSource) -> dict[str, Any]:
    """Plain-dict view of a declaration, the shape data_browser/indexer take."""
    return {
        "id": str(src.id), "schema_name": src.schema_name, "table_name": src.table_name,
        "key_columns": src.key_columns, "code_column": src.code_column,
        "label_column": src.label_column, "discriminator_column": src.discriminator_column,
        "parent_column": src.parent_column, "root_markers": src.root_markers,
        "row_filters": src.row_filters, "filter_column": src.filter_column,
        "filter_value": src.filter_value, "reference_format": src.reference_format,
    }


async def delete_source(datasource_id: str, source_id: str, tenant_id: str, db: AsyncSession) -> bool:
    """Deleting a source CASCADEs its domains (FK), so the catalog shrinks with it."""
    res = await db.execute(
        text("""
            DELETE FROM m3_code_lookup_sources
            WHERE id = :sid AND datasource_id = :ds AND tenant_id = :tid
        """),
        {"sid": str(_uuid(source_id, "source_id")),
         "ds": str(_uuid(datasource_id, "datasource_id")), "tid": tenant_id},
    )
    return (res.rowcount or 0) > 0


def _source_dict(src: CodeLookupSource, domain_count: int,
                 annotated_rows: int = 0, stale_rows: int = 0) -> dict[str, Any]:
    from app.modules.code_domains.data_browser import effective_row_filters

    view = source_view(src)
    return {
        "id": str(src.id),
        "schema_name": src.schema_name,
        "table_name": src.table_name,
        "structure": "category" if src.discriminator_column else "hierarchy" if src.parent_column else "flat",
        "key_columns": src.key_columns,
        "code_column": src.code_column,
        "label_column": src.label_column,
        "discriminator_column": src.discriminator_column,
        "parent_column": src.parent_column,
        "root_markers": src.root_markers,
        "row_filters": effective_row_filters(view),
        "reference_format": src.reference_format,
        "domain_count": int(domain_count),
        "annotated_rows": int(annotated_rows),
        "stale_rows": int(stale_rows),
        "created_by": src.created_by,
        "created_at": src.created_at.isoformat() if src.created_at else "",
    }


# ─────────────────────────────────────────────────────────────────────────────
# Domains
# ─────────────────────────────────────────────────────────────────────────────

async def list_domains(
    datasource_id: str, tenant_id: str, schema_name: str, db: AsyncSession,
    limit: int = 50, offset: int = 0, search: Optional[str] = None,
    full_values: bool = False, domain_kind: Optional[str] = None,
) -> dict[str, Any]:
    """
    Paginated catalog. `search` matches the discriminator value, the approved
    or proposed label, or any value label (case-insensitive), so a reviewer can
    type "leave" and find the LV domain.

    `full_values=True` returns every value (used by the glossary binding
    picker, which needs the complete code list of ONE domain).
    """
    ds = _uuid(datasource_id, "datasource_id")
    where = [CodeDomain.datasource_id == ds, CodeDomain.tenant_id == tenant_id,
             CodeDomain.schema_name == schema_name]
    # Each structure section of the tab lists only its own kind (0026).
    if domain_kind:
        where.append(CodeDomain.domain_kind == domain_kind)
    if search and search.strip():
        like = f"%{search.strip().lower()}%"
        where.append(
            func.lower(CodeDomain.discriminator_value).like(like)
            | func.lower(func.coalesce(CodeDomain.domain_label, "")).like(like)
            | func.lower(func.coalesce(CodeDomain.proposed_label, "")).like(like)
            | func.lower(cast(CodeDomain.values_json, Text)).like(like)
        )
    total = (await db.execute(select(func.count()).select_from(CodeDomain).where(*where))).scalar() or 0
    rows = (
        await db.execute(
            select(CodeDomain).where(*where)
            .order_by(CodeDomain.table_name, CodeDomain.discriminator_column, CodeDomain.discriminator_value)
            .limit(max(1, min(limit, 500))).offset(max(0, offset))
        )
    ).scalars().all()
    return {"items": [_domain_dict(d, full_values) for d in rows], "total": int(total)}


def _domain_dict(d: CodeDomain, full_values: bool) -> dict[str, Any]:
    values = list(d.values_json or [])
    truncated = not full_values and len(values) > LIST_VALUE_PREVIEW
    return {
        "id": str(d.id),
        "source_id": str(d.source_id),
        "domain_kind": d.domain_kind or "category",
        "table_name": d.table_name,
        "discriminator_column": d.discriminator_column,
        "discriminator_value": d.discriminator_value,
        "code_column": d.code_column,
        "label_column": d.label_column,
        "proposed_label": d.proposed_label,
        "label_status": d.label_status,
        "domain_label": d.domain_label,
        "value_count": d.value_count,
        "values": values[:LIST_VALUE_PREVIEW] if truncated else values,
        "values_truncated": truncated,
        "indexed_at": d.indexed_at.isoformat() if d.indexed_at else "",
    }


async def _get_domain(datasource_id: str, domain_id: str, tenant_id: str, db: AsyncSession) -> CodeDomain:
    d = (
        await db.execute(
            select(CodeDomain).where(
                CodeDomain.id == _uuid(domain_id, "domain_id"),
                CodeDomain.datasource_id == _uuid(datasource_id, "datasource_id"),
                CodeDomain.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if d is None:
        raise ValueError("Code domain not found")
    return d


# ─────────────────────────────────────────────────────────────────────────────
# Label review
# ─────────────────────────────────────────────────────────────────────────────

_LABEL_PROMPT = """You name code domains in a legacy HR/banking database.
A lookup table {table} holds many domains, split by {disc}. Domain {disc}='{value}' contains these labels:

{labels}

Reply with ONLY a short noun phrase (2-4 words, Title Case) naming what these values are,
e.g. "Leave Type", "Employee Category", "Designation". No quotes, no explanation."""

# Hierarchy groups (0026): one parent code and its direct children.
_HIERARCHY_LABEL_PROMPT = """You name groups of codes in a legacy business database.
In lookup table {table}, the rows whose {disc} is '{value}' are children of the parent code '{value}'.
Their labels are:

{labels}

Reply with ONLY a short noun phrase (2-4 words, Title Case) naming what these child values are,
e.g. "Leave Type", "Employee Category", "Designation". No quotes, no explanation."""


async def propose_label(datasource_id: str, domain_id: str, tenant_id: str, db: AsyncSession) -> dict:
    """
    Ask the LLM for a label. The result is stored as `proposed_label` ONLY —
    never applied — and the domain moves to `proposed` for human review.
    """
    from app.core.llm_factory import get_chat

    d = await _get_domain(datasource_id, domain_id, tenant_id, db)
    labels = [v.get("label") or v.get("code") or "" for v in (d.values_json or [])][:60]
    template = _HIERARCHY_LABEL_PROMPT if d.domain_kind == "hierarchy" else _LABEL_PROMPT
    prompt = template.format(
        table=d.table_name, disc=d.discriminator_column, value=d.discriminator_value,
        labels="\n".join(f"- {lbl}" for lbl in labels),
    )
    llm = await get_chat(purpose="annotation", tenant_id=tenant_id, db=db, temperature=0, num_predict=30)
    # Names this model call in Langfuse traces (no effect on the request).
    langfuse_tracing.label_next_call("code_domain_label_proposal", domain_id=domain_id)
    resp = await llm.ainvoke(prompt)
    raw = getattr(resp, "content", resp)
    proposal = _clean_label(raw if isinstance(raw, str) else str(raw))
    if not proposal:
        raise RuntimeError("The model returned no usable label.")
    d.proposed_label = proposal
    d.label_status = "proposed"
    await db.flush()
    await db.refresh(d)
    return _domain_dict(d, full_values=False)


async def approve_label(datasource_id: str, domain_id: str, tenant_id: str,
                        label: Optional[str], db: AsyncSession) -> dict:
    """
    Approve (optionally editing) the label. The label is part of the embedded
    document, so the caller schedules a re-embed afterwards.
    """
    d = await _get_domain(datasource_id, domain_id, tenant_id, db)
    final = _clean_label(label) if label else (d.proposed_label or "")
    if not final:
        raise ValueError("Nothing to approve — propose a label or supply one.")
    d.domain_label = final
    d.proposed_label = d.proposed_label or final
    d.label_status = "approved"
    await db.flush()
    await db.refresh(d)
    return _domain_dict(d, full_values=False)


async def reject_label(datasource_id: str, domain_id: str, tenant_id: str, db: AsyncSession) -> dict:
    """Reject the proposal. Also withdraws a previously approved label."""
    d = await _get_domain(datasource_id, domain_id, tenant_id, db)
    d.label_status = "rejected"
    d.domain_label = None
    await db.flush()
    await db.refresh(d)
    
    return _domain_dict(d, full_values=False)


def _clean_label(raw: Optional[str]) -> str:
    """First line, stripped of quotes/punctuation, capped at 255 chars."""
    line = (raw or "").strip().splitlines()[0] if (raw or "").strip() else ""
    return line.strip().strip("\"'`.").strip()[:255]


async def invalidate_grounding_cache(datasource_id: str, db: AsyncSession) -> None:
    """Catalog or label changes alter future prompts — cached answers are stale."""
    try:
        from app.modules.nl_query.result_cache import bump_context_version, get_cache
        get_cache().invalidate_datasource(str(datasource_id))
        await bump_context_version(str(datasource_id), db)
    except Exception as exc:  # noqa: BLE001 — best-effort
        logger.warning("Result-cache invalidation after code-domain change failed: %s", exc)
