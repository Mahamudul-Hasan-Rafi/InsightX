"""
app/modules/glossary/service.py

M8 — Tools Glossary (partial implementation). Terms are datasource-scoped —
see app/db/models/glossary.py's module docstring.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import delete as sa_delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.datasource import Datasource
from app.db.models.glossary import GlossaryTerm
from app.modules.glossary.builtin_terms import builtin_term_dicts

logger = logging.getLogger(__name__)


def _parse_uuid(value: str, field: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"Invalid {field}: {value!r}")


async def _get_datasource(datasource_id: str, tenant_id: str, db: AsyncSession) -> Datasource:
    """Validates the datasource exists and belongs to this tenant — used by create/update."""
    ds_uuid = _parse_uuid(datasource_id, "datasource_id")
    ds = (
        await db.execute(
            select(Datasource).where(Datasource.id == ds_uuid, Datasource.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if ds is None:
        raise ValueError(f"Datasource {datasource_id!r} not found")
    return ds


def _to_response_dict(
    term: GlossaryTerm,
    datasource: Optional[Datasource],
    resolves_to_warnings: Optional[list[str]] = None,
) -> dict:
    return {
        "id":               str(term.id),
        "keyword":          term.keyword,
        "long_form":        term.long_form,
        "description":      term.description,
        "category":         term.category,
        "datasource_id":    str(term.datasource_id),
        "datasource_name":  datasource.name if datasource else None,
        "schema_name":      datasource.default_schema if datasource else None,
        "applied_in_chat":  term.last_applied_at is not None,
        "last_applied_at":  term.last_applied_at.isoformat() if term.last_applied_at else None,
        "resolves_to":      term.resolves_to,
        "resolves_to_warnings": list(resolves_to_warnings or []),
        "created_at":       term.created_at.isoformat(),
        "updated_at":       term.updated_at.isoformat(),
        "is_builtin":       False,
    }


async def create_term(payload, tenant_id: str, user_id: str, db: AsyncSession) -> dict:
    datasource = await _get_datasource(payload.datasource_id, tenant_id, db)

    term = GlossaryTerm(
        tenant_id=tenant_id,
        datasource_id=datasource.id,
        keyword=payload.keyword.strip(),
        long_form=(payload.long_form or "").strip() or None,
        description=payload.description.strip(),
        category=(payload.category or "").strip() or None,
        resolves_to=payload.resolves_to.model_dump() if payload.resolves_to else None,
        created_by=user_id,
    )
    db.add(term)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ValueError(
            f"A glossary term for '{payload.keyword.strip()}' already exists for this datasource."
        ) from exc
    # created_at/updated_at are server defaults — reload before serialising.
    await db.refresh(term)
    warnings = await check_resolves_to_codes(term.resolves_to, term.datasource_id, tenant_id, db)
    await _invalidate_grounding_cache(term.datasource_id, term.resolves_to, db)
    return _to_response_dict(term, datasource, warnings)


async def list_terms(
    tenant_id: str,
    db: AsyncSession,
    datasource_id: Optional[str] = None,
) -> dict:
    """
    datasource_id: when given, scopes the list to ONE datasource — used by
    the chat composer's "@" picker (only offer terms relevant to the
    conversation's current datasource). Omitted entirely for the main
    /glossary admin page, which shows every term across every datasource.
    """
    where_clauses = [GlossaryTerm.tenant_id == tenant_id]
    if datasource_id is not None:
        where_clauses.append(GlossaryTerm.datasource_id == _parse_uuid(datasource_id, "datasource_id"))

    result = await db.execute(
        select(GlossaryTerm, Datasource)
        .join(Datasource, Datasource.id == GlossaryTerm.datasource_id, isouter=True)
        .where(*where_clauses)
        .order_by(GlossaryTerm.keyword.asc())
    )
    rows = result.all()
    items = [_to_response_dict(term, ds) for term, ds in rows]
    # Global, code-defined entries (e.g. the @schema-exploration mode switch)
    # go first so the picker always offers them, on every datasource and for
    # every tenant — see glossary/builtin_terms.py for why they are not rows.
    items = builtin_term_dicts() + items
    return {"items": items, "total": len(items)}


async def get_term(term_id: str, tenant_id: str, db: AsyncSession) -> dict:
    term, ds = await _get_owned_term(term_id, tenant_id, db)
    return _to_response_dict(term, ds)


async def update_term(term_id: str, payload, tenant_id: str, db: AsyncSession) -> dict:
    term, ds = await _get_owned_term(term_id, tenant_id, db)

    if payload.keyword is not None:
        term.keyword = payload.keyword.strip()
    if payload.description is not None:
        term.description = payload.description.strip()
    if payload.long_form is not None:
        term.long_form = payload.long_form.strip() or None
    if payload.category is not None:
        term.category = payload.category.strip() or None
    if payload.datasource_id is not None:
        ds = await _get_datasource(payload.datasource_id, tenant_id, db)
        term.datasource_id = ds.id
    # Phase B2 — `resolves_to` is the one field where an explicit null is a
    # real instruction (clear the binding), so key PRESENCE decides, not
    # value-is-not-None like the fields above.
    binding_sent = "resolves_to" in payload.model_fields_set
    had_binding = term.resolves_to is not None
    if binding_sent:
        term.resolves_to = payload.resolves_to.model_dump() if payload.resolves_to else None

    try:
        await db.flush()
    except IntegrityError as exc:
        # Capture the keyword BEFORE rollback(). Rolling back expires every
        # persistent object, so reading `term.keyword` afterwards triggered a
        # lazy refresh from sync context inside an AsyncSession and raised
        # MissingGreenlet — the exact trap this file documents a few lines
        # below. The user got an opaque 500 instead of the intended 409, and
        # the router's duplicate-keyword branch was unreachable.
        attempted_keyword = payload.keyword.strip() if payload.keyword else "this keyword"
        await db.rollback()
        raise ValueError(
            f"A glossary term for '{attempted_keyword}' already exists for this datasource."
        ) from exc
    # updated_at is onupdate=func.now() (server-computed) — after an UPDATE,
    # SQLAlchemy expires it rather than refreshing it in place, and reading
    # an expired attribute from the plain sync _to_response_dict() below
    # would try to lazy-load it outside any awaited context, raising
    # MissingGreenlet. await db.refresh() reloads it safely here instead —
    # same fix already applied to datasources/service.py::deactivate_datasource().
    await db.refresh(term)
    warnings = await check_resolves_to_codes(term.resolves_to, term.datasource_id, tenant_id, db)
    # Any edit touching a bound term (the binding itself, or the keyword that
    # triggers it) changes future prompts, so cached answers are stale.
    await _invalidate_grounding_cache(term.datasource_id, binding_sent or had_binding, db)
    return _to_response_dict(term, ds, warnings)


async def check_resolves_to_codes(
    resolves_to: Optional[dict],
    datasource_id: uuid.UUID,
    tenant_id: str,
    db: AsyncSession,
) -> list[str]:
    """
    Phase B2 — ADVISORY validation of a code binding against the indexed code
    catalog. Returns human-readable warnings; never raises and never blocks the
    save, because the catalog may legitimately not be indexed yet while an HR
    reviewer is recording the organisation's convention.
    """
    if not resolves_to:
        return []
    from sqlalchemy import func as sa_func
    from app.db.models.code_domain import CodeDomain

    try:
        row = (
            await db.execute(
                select(CodeDomain.values_json).where(
                    CodeDomain.datasource_id == datasource_id,
                    CodeDomain.tenant_id == tenant_id,
                    sa_func.upper(CodeDomain.table_name) == str(resolves_to.get("table", "")).upper(),
                    sa_func.upper(CodeDomain.discriminator_column) == str(resolves_to.get("discriminator", "")).upper(),
                    CodeDomain.discriminator_value == str(resolves_to.get("discriminator_value", "")),
                )
            )
        ).first()
    except Exception as exc:  # noqa: BLE001 — advisory only
        logger.warning("resolves_to catalog check failed: %s", exc)
        return []

    if row is None:
        return [
            "This code domain is not in the indexed code catalog — index code "
            "domains for this datasource to verify the codes."
        ]
    known = {str(v.get("code")) for v in (row[0] or [])}
    return [
        f"Code '{c}' does not exist in this domain."
        for c in resolves_to.get("codes") or [] if str(c) not in known
    ]


async def _invalidate_grounding_cache(datasource_id: uuid.UUID, relevant: object, db: AsyncSession) -> None:
    """
    A bound glossary term changes the SQL prompt for every matching question,
    so a cached answer computed before the change must not be served after it.
    Same two-step invalidation POST /nl-query/{id}/index performs. Best-effort.
    """
    if not relevant:
        return
    try:
        from app.modules.nl_query.result_cache import bump_context_version
        from app.modules.nl_query.result_cache import get_cache
        get_cache().invalidate_datasource(str(datasource_id))
        await bump_context_version(str(datasource_id), db)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Result-cache invalidation after glossary change failed: %s", exc)


async def delete_term(term_id: str, tenant_id: str, db: AsyncSession) -> bool:
    term_uuid = _parse_uuid(term_id, "term_id")
    result = await db.execute(
        sa_delete(GlossaryTerm).where(
            GlossaryTerm.id == term_uuid, GlossaryTerm.tenant_id == tenant_id,
        )
    )
    return result.rowcount > 0


async def _get_owned_term(
    term_id: str, tenant_id: str, db: AsyncSession,
) -> tuple[GlossaryTerm, Optional[Datasource]]:
    term_uuid = _parse_uuid(term_id, "term_id")
    row = (
        await db.execute(
            select(GlossaryTerm, Datasource)
            .join(Datasource, Datasource.id == GlossaryTerm.datasource_id, isouter=True)
            .where(GlossaryTerm.id == term_uuid, GlossaryTerm.tenant_id == tenant_id)
        )
    ).first()
    if row is None:
        raise ValueError(f"Glossary term {term_id!r} not found")
    return row[0], row[1]


# ─────────────────────────────────────────────────────────────────────────
# Chat integration — used by app/modules/chat/service.py
# ─────────────────────────────────────────────────────────────────────────

async def fetch_terms_for_prompt(
    term_ids: list[str], tenant_id: str, db: AsyncSession,
) -> list[dict]:
    """
    Returns {keyword, long_form, description} for each valid, tenant-owned
    term ID — used to build the glossary context block injected into the
    SQL-generation prompt (see app/modules/nl_query/agent/nodes/
    sql_generator.py). Silently skips IDs that don't parse or don't belong
    to this tenant, rather than raising — a stale/invalid term reference in
    a chat payload shouldn't block the whole message from being answered.

    Not re-checked against the conversation's datasource here — the
    composer's "@" picker only ever offers terms already scoped to the
    active conversation's datasource (see list_terms()'s datasource_id
    filter), so by the time a term_id reaches this function it's already
    correctly scoped by construction.
    """
    valid_uuids: list[uuid.UUID] = []
    for tid in term_ids or []:
        try:
            valid_uuids.append(_parse_uuid(tid, "term_id"))
        except ValueError:
            continue
    if not valid_uuids:
        return []

    result = await db.execute(
        select(GlossaryTerm).where(
            GlossaryTerm.id.in_(valid_uuids), GlossaryTerm.tenant_id == tenant_id,
        )
    )
    return [
        {"keyword": t.keyword, "long_form": t.long_form, "description": t.description}
        for t in result.scalars().all()
    ]


def format_glossary_context(terms: list[dict]) -> str:
    """
    Formats fetched term dicts into the text block prepended to the SQL
    prompt — same pattern as few_shot_examples/known_mistakes in
    sql_generator.py (a plain '\\n\\n'-joined prefix, not a template the LLM
    has to parse out of a larger structure).
    """
    if not terms:
        return ""
    lines = ["GLOSSARY — the user explicitly referenced these business terms; "
             "use these EXACT definitions rather than guessing at what they mean:"]
    for t in terms:
        label = t["keyword"] if not t.get("long_form") else f"{t['keyword']} ({t['long_form']})"
        lines.append(f"- {label}: {t['description']}")
    return "\n".join(lines)


async def mark_applied(term_ids: list[str], tenant_id: str, db: AsyncSession) -> None:
    """
    Sets last_applied_at = now() for every referenced term — drives the
    "Applied in chat" badge on the glossary page. Best-effort: called from
    chat/service.py in its own session/try-except, same pattern as chat
    artifact archiving, so a glossary write failure can never affect the
    chat answer itself.
    """
    valid_uuids: list[uuid.UUID] = []
    for tid in term_ids or []:
        try:
            valid_uuids.append(_parse_uuid(tid, "term_id"))
        except ValueError:
            continue
    if not valid_uuids:
        return

    result = await db.execute(
        select(GlossaryTerm).where(
            GlossaryTerm.id.in_(valid_uuids), GlossaryTerm.tenant_id == tenant_id,
        )
    )
    now = datetime.now(timezone.utc)
    for term in result.scalars().all():
        term.last_applied_at = now
    await db.flush()
