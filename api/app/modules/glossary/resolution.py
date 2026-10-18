"""
app/modules/glossary/resolution.py
──────────────────────────────────
Phase B2 — automatic matching of glossary terms that carry a structured code
binding (`glossary_terms.resolves_to`) against a question.

WHY AUTOMATIC FOR BOUND TERMS ONLY
──────────────────────────────────
Ordinary glossary terms reach the pipeline only when a user explicitly
attaches them with the "@" picker, and that behaviour is unchanged. A term
with a `resolves_to` binding is different in kind: it records an
organisational CONVENTION ("sick leave" means LV/003) that the user asking the
question has no reason to know exists. Requiring an "@" attachment would make
the binding useless for exactly the people it is for, so bound terms are
matched against every question for their datasource.

This module deliberately writes nothing into `glossary_context` — that field
is read by the intent classifier, which this work must not influence. Matched
bindings flow into their own state fields (`resolved_terms*`) instead.

MATCHING RULE
─────────────
A term matches when its `keyword` or `long_form` occurs in the question as a
whole phrase, case-insensitively, with an optional plural "s". Whole-phrase
(not substring) matching is what stops "CL" matching inside "clerk". No fuzzy
or embedding match: a binding is a HARD constraint, and a false-positive match
would force wrong codes into an unrelated question.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any, Iterable, Optional

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.glossary import GlossaryTerm
from app.modules.glossary.schemas import ResolvesTo

logger = logging.getLogger(__name__)


def phrase_pattern(phrase: str) -> Optional[re.Pattern[str]]:
    """
    Compile the whole-phrase matcher for one keyword/long form.

    Word boundaries are expressed as "not preceded/followed by a letter or
    digit" rather than \\b, so phrases that start or end with punctuation
    (e.g. "A/C") still match. Internal whitespace is matched flexibly.
    """
    phrase = (phrase or "").strip()
    if len(phrase) < 2:
        return None
    parts = [re.escape(p) for p in phrase.split()]
    body = r"\s+".join(parts)
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?:e?s)?(?![A-Za-z0-9])", re.IGNORECASE)


def term_matches_question(keyword: str, long_form: Optional[str], question: str) -> bool:
    """True if the keyword or long form occurs in the question as a whole phrase."""
    for phrase in (keyword, long_form):
        pat = phrase_pattern(phrase or "")
        if pat is not None and pat.search(question or ""):
            return True
    return False


def binding_to_resolved(term_id: str, keyword: str, raw_binding: Any) -> Optional[dict[str, Any]]:
    """
    Validate a stored `resolves_to` JSON and flatten it into the structured
    shape the prompt renderer and the critic consume. Returns None (and logs)
    for a malformed binding — a bad row must never break question answering.
    """
    try:
        b = ResolvesTo.model_validate(raw_binding)
    except ValidationError as exc:
        logger.warning("Ignoring malformed resolves_to on glossary term %s: %s", term_id, exc)
        return None
    return {
        "term_id":             term_id,
        "keyword":             keyword,
        "table":               b.table,
        "discriminator":       b.discriminator,
        "discriminator_value": b.discriminator_value,
        "code_column":         b.code_column,
        "codes":               list(b.codes),
        "note":                b.note or "",
    }


async def match_resolved_terms(
    *,
    question: str,
    datasource_id: str,
    tenant_id: str,
    explicit_term_ids: Iterable[str],
    allowed_tables: Optional[list[str]],
    db: AsyncSession,
) -> list[dict[str, Any]]:
    """
    Every bound glossary term that applies to this question: matched by phrase,
    or explicitly attached via "@". De-duplicated by term id, ordered by
    keyword for a stable prompt.

    `allowed_tables` (None = unrestricted) filters out any binding whose lookup
    table the caller may not see — a binding must never leak a table into the
    prompt that table-level RBAC excluded.
    """
    try:
        ds_uuid = uuid.UUID(str(datasource_id))
    except (ValueError, TypeError):
        return []

    rows = (
        await db.execute(
            select(GlossaryTerm.id, GlossaryTerm.keyword, GlossaryTerm.long_form, GlossaryTerm.resolves_to)
            .where(
                GlossaryTerm.datasource_id == ds_uuid,
                GlossaryTerm.tenant_id == tenant_id,
                GlossaryTerm.resolves_to.is_not(None),
            )
            .order_by(GlossaryTerm.keyword.asc())
        )
    ).all()
    if not rows:
        return []  # the common case: no bound terms for this datasource

    explicit = {str(t) for t in explicit_term_ids or []}
    allowed_upper = {t.upper() for t in allowed_tables} if allowed_tables is not None else None

    out: list[dict[str, Any]] = []
    for term_id, keyword, long_form, binding in rows:
        tid = str(term_id)
        if tid not in explicit and not term_matches_question(keyword, long_form, question):
            continue
        resolved = binding_to_resolved(tid, keyword, binding)
        if resolved is None:
            continue
        if allowed_upper is not None and resolved["table"].upper() not in allowed_upper:
            continue
        out.append(resolved)
    return out
