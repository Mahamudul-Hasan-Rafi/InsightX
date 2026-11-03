"""
app/modules/feedback_review/service.py
──────────────────────────────────────
Curator review of thumbs-down feedback (Phase 2 of the feedback plan).

WHY THIS EXISTS
───────────────
Phase 1 (migration 0030) records why a user rejected an answer. Nothing could
act on it: known_mistakes.py only reads history rows that carry an execution
error, and a thumbs-down on a query that ran has none (all 23 thumbs-downs
across five datasources on 2026-10-30). Feedback is NOT fed to the SQL model
directly — a comment is unverified, once in a prompt it applies to every user
of the datasource, and it is a prompt-injection surface. A curator resolves
each thumbs-down instead, into one of the EXISTING curated stores, each of
which already has a prompt reader with its own topic / table-scope filters:

  known_mistake  the curator's diagnosis -> m3_known_mistakes (read by
                 known_mistakes._fetch_confirmed_findings and labelled there as
                 a reviewed diagnosis); an optional corrected SQL ->
                 nl_query_examples (read by few_shot.py as a curated example)
  query_rule     a standing convention ("employee profiles include the decoded
                 status") -> m3_query_rules, created through the Query Rules
                 API first; only its id is linked here
  dismissed      not an SQL problem, or the feedback itself was wrong

NEUTRAL BY DEFAULT: nothing here runs during a question. A datasource with no
resolved feedback gets exactly the prompts it got before — and so does one WITH
resolved feedback while settings.reviewed_feedback_in_prompts_enabled is False
(the default): the prompt readers skip reviewed rows until an administrator
turns it on after a paired evaluation (knowledge_base/reviewed_feedback.py).
Linked query rules are ordinary rules and follow their own enable switch.

SPECIFIC VALUES: a corrected SQL is checked for literals that only fit the
rejected question (specific_values.py). The first save is refused with the
list; re-sending with allow_specific_values keeps them deliberately.

REOPEN undoes precisely what a resolution created (ids in
feedback_review_refs). A diagnosis that matched an existing finding only bumped
its `occurrences`, so reopen decrements and deletes the row only at zero —
never removing a finding another review still relies on. A linked query rule
is NOT deleted: rules have their own editor and may have been edited since.

Every write that changes prompt content invalidates the result cache and bumps
the context version (the same call the Query Rules router makes), so a cached
answer built without the new knowledge is never served.

Transaction ownership: functions flush; the router commits.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Optional

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.nl_query import (
    FEEDBACK_REVIEW_DISMISSED,
    FEEDBACK_REVIEW_KNOWN_MISTAKE,
    FEEDBACK_REVIEW_QUERY_RULE,
    NL_QUERY_FEEDBACK as H,
    REVIEWED_FEEDBACK_CATEGORY,
)

logger = logging.getLogger(__name__)

_MAX_LIST = 500


class ReviewConflict(Exception):
    """The item is already reviewed (or not reviewed, for a reopen)."""


class ReviewInvalid(ValueError):
    """The resolution cannot be stored as asked (unparseable SQL, etc.)."""


class ReviewNeedsConfirmation(ReviewConflict):
    """
    The corrected SQL keeps values that look specific to this one question
    (specific_values.py). Nothing was written; the curator either generalises
    the SQL or re-sends with allow_specific_values=True.
    """

    def __init__(self, findings: list[str]):
        super().__init__("The corrected SQL contains values that look specific to this question.")
        self.findings = findings


def _uuid(value: str, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        raise LookupError(f"{what} not found.") from None


def _scope(ds: uuid.UUID, tenant_id: str, schema_name: str):
    """Rows of this datasource / tenant / schema."""
    return and_(H.c.datasource_id == ds, H.c.tenant_id == tenant_id, H.c.schema_name == schema_name)


# A thumbs-down still waiting for a curator; and anything already reviewed
# (kept listed even if the user later changed the rating, so a reviewer can
# see and reopen what they did).
_PENDING = and_(H.c.is_correct.is_(False), H.c.feedback_review_status.is_(None))
_REVIEWED = H.c.feedback_review_status.is_not(None)


def _item(row: Any) -> dict[str, Any]:
    refs = row.feedback_review_refs
    if isinstance(refs, str):           # some drivers return JSONB as text
        refs = json.loads(refs)
    return {
        "query_id": str(row.id),
        "created_at": row.created_at,
        "user_id": row.user_id,
        "question": row.question,
        "sql": row.executed_sql or row.generated_sql,
        "row_count": row.row_count,
        "error_message": row.error_message,
        "reasons": list(row.feedback_reasons or []),
        "comment": row.feedback_comment,
        "feedback_at": row.feedback_at,
        "review_status": row.feedback_review_status,
        "reviewed_by": row.feedback_reviewed_by,
        "reviewed_at": row.feedback_reviewed_at,
        "review_note": row.feedback_review_note,
        "review_refs": refs,
    }


_COLUMNS = [
    H.c.id, H.c.created_at, H.c.user_id, H.c.question, H.c.executed_sql, H.c.generated_sql,
    H.c.row_count, H.c.error_message, H.c.feedback_reasons, H.c.feedback_comment, H.c.feedback_at,
    H.c.feedback_review_status, H.c.feedback_reviewed_by, H.c.feedback_reviewed_at,
    H.c.feedback_review_note, H.c.feedback_review_refs,
]


async def list_feedback(datasource_id: str, tenant_id: str, schema_name: str, status_filter: str,
                        limit: int, db: AsyncSession) -> dict[str, Any]:
    ds = _uuid(datasource_id, "Datasource")
    which = {"pending": _PENDING, "reviewed": _REVIEWED}.get(status_filter, or_(_PENDING, _REVIEWED))
    rows = (await db.execute(
        select(*_COLUMNS).where(_scope(ds, tenant_id, schema_name), which)
        # Newest feedback first; rows rated before 0030 have no feedback_at.
        .order_by(H.c.feedback_at.desc().nulls_last(), H.c.created_at.desc())
        .limit(max(1, min(limit, _MAX_LIST)))
    )).all()
    pending = (await db.execute(
        select(func.count()).select_from(H).where(_scope(ds, tenant_id, schema_name), _PENDING)
    )).scalar_one()
    from app.modules.nl_query.knowledge_base.reviewed_feedback import reviewed_feedback_allowed
    return {"items": [_item(r) for r in rows], "pending_count": int(pending),
            "in_prompts": reviewed_feedback_allowed()}


async def _load(ds: uuid.UUID, qid: uuid.UUID, tenant_id: str, schema_name: str, db: AsyncSession):
    row = (await db.execute(
        select(*_COLUMNS, H.c.is_correct).where(H.c.id == qid, _scope(ds, tenant_id, schema_name))
    )).first()
    if row is None:
        raise LookupError("Feedback not found.")
    return row


async def _engine(ds: uuid.UUID, tenant_id: str, db: AsyncSession) -> str:
    from app.db.models.datasource import Datasource
    engine = (await db.execute(
        select(Datasource.engine).where(Datasource.id == ds, Datasource.tenant_id == tenant_id)
    )).scalar_one_or_none()
    if engine is None:
        raise LookupError("Datasource not found.")
    return engine


async def _check_example_sql(sql: str, ds: uuid.UUID, tenant_id: str, schema_name: str,
                             engine: str, db: AsyncSession):
    """
    A corrected SQL becomes an example shown in OTHER users' prompts, so it is
    held to what /execute requires of hand-written SQL: one read-only query,
    only this schema's current tables, and no restricted column (whose name
    must never reach a prompt of a user without clearance).
    """
    from app.modules.nl_query.column_governance import load_governance
    from app.modules.nl_query.hierarchical_retrieval import current_tables
    from app.modules.nl_query.knowledge_base.few_shot import _tables_in
    from app.modules.nl_query.sql_validator import find_restricted_columns

    try:
        tables = _tables_in(sql, engine)
    except ValueError:
        raise ReviewInvalid("The corrected SQL must be exactly one read-only SELECT that parses.") from None
    known = {t.upper() for t in await current_tables(str(ds), schema_name, tenant_id, db)}
    unknown = sorted(t for t in tables if t.upper() not in known)
    if not tables or unknown:
        raise ReviewInvalid("The corrected SQL names tables that are not documented in this schema: "
                            + (", ".join(unknown) or "none found"))
    governance = await load_governance(datasource_id=str(ds), schema_name=schema_name,
                                       tenant_id=tenant_id, db=db)   # strictest clearance
    if governance.restricted:
        refs = find_restricted_columns(sql, governance.is_restricted_column, engine=engine)
        if refs:
            raise ReviewInvalid(f"The corrected SQL references restricted column(s): {', '.join(refs)}.")
    return governance


async def _record_known_mistake(row: Any, diagnostic: str, ds: uuid.UUID, tenant_id: str,
                                schema_name: str, engine: str, db: AsyncSession) -> dict[str, Any]:
    from app.modules.nl_query.knowledge_base.few_shot import _tables_in
    from app.modules.nl_query.knowledge_base.known_mistakes import _has_diagnostic, issue_hash

    bad_sql = (row.executed_sql or row.generated_sql or "").strip()
    try:
        tables = sorted(_tables_in(bad_sql, engine))
    except ValueError:
        tables = []
    # The prompt reader matches a finding to a question by the tables its SQL
    # reads; a finding without them could never be shown.
    if not tables:
        raise ReviewInvalid("This answer's SQL could not be parsed, so a diagnosis could never be matched "
                            "to a future question. Turn it into a rule or dismiss it instead.")
    # The reader drops text that reads like the pipeline's own apologies
    # ("unable to", "could not generate"...). Refuse it here rather than store
    # a diagnosis that silently never appears.
    if not _has_diagnostic({"error_message": diagnostic}):
        raise ReviewInvalid("Describe what was wrong in the SQL; phrases like 'unable to' or "
                            "'could not generate' are filtered out of prompts.")
    result = (await db.execute(text("""
        INSERT INTO m3_known_mistakes (
            datasource_id, tenant_id, schema_name, question, bad_sql,
            issue, issue_category, issue_hash, tables
        ) VALUES (:ds, :tid, :schema, :question, :bad_sql, :issue, :category, :hash, :tables)
        ON CONFLICT (datasource_id, tenant_id, schema_name, issue_category, issue_hash)
        DO UPDATE SET occurrences = m3_known_mistakes.occurrences + 1, last_seen = NOW()
        RETURNING id
    """), {
        "ds": str(ds), "tid": tenant_id, "schema": schema_name,
        "question": row.question[:4000], "bad_sql": bad_sql[:8000], "issue": diagnostic,
        "category": REVIEWED_FEEDBACK_CATEGORY, "hash": issue_hash(diagnostic), "tables": tables,
    })).scalar_one()
    return {"known_mistake_id": str(result)}


async def resolve(datasource_id: str, tenant_id: str, schema_name: str, query_id: str,
                  reviewer_id: Optional[str], req, db: AsyncSession) -> dict[str, Any]:
    ds = _uuid(datasource_id, "Datasource")
    qid = _uuid(query_id, "Feedback")
    row = await _load(ds, qid, tenant_id, schema_name, db)
    if row.feedback_review_status is not None:
        raise ReviewConflict("This feedback has already been reviewed. Reopen it to change the decision.")
    if row.is_correct is not False:
        raise ReviewConflict("This answer is no longer rated as wrong.")

    refs: dict[str, Any] = {}
    if req.action == FEEDBACK_REVIEW_KNOWN_MISTAKE:
        engine = await _engine(ds, tenant_id, db)
        if req.corrected_sql:
            # Validate BEFORE writing anything, so a bad SQL leaves no half-done review.
            governance = await _check_example_sql(req.corrected_sql, ds, tenant_id, schema_name, engine, db)
            # The example reaches OTHER users' prompts: a value that only fits
            # this question (a person's name, an employee number) must be kept
            # on purpose, never by accident.
            if not req.allow_specific_values:
                from app.modules.feedback_review.specific_values import specific_value_findings
                findings = specific_value_findings(req.corrected_sql, engine, governance.should_mask)
                if findings:
                    raise ReviewNeedsConfirmation(findings)
        refs.update(await _record_known_mistake(row, req.diagnostic, ds, tenant_id, schema_name, engine, db))
        if req.corrected_sql:
            example_id = (await db.execute(text("""
                INSERT INTO nl_query_examples (id, datasource_id, tenant_id, schema_name, question, example_sql)
                VALUES (:id, :ds, :tid, :schema, :question, :sql) RETURNING id
            """), {"id": str(uuid.uuid4()), "ds": str(ds), "tid": tenant_id, "schema": schema_name,
                   "question": row.question, "sql": req.corrected_sql})).scalar_one()
            refs["example_id"] = str(example_id)
    elif req.action == FEEDBACK_REVIEW_QUERY_RULE:
        from app.db.models.query_rule import QueryRule
        rid = _uuid(req.query_rule_id, "Query rule")
        exists = (await db.execute(select(QueryRule.id).where(
            QueryRule.id == rid, QueryRule.datasource_id == ds,
            QueryRule.tenant_id == tenant_id, QueryRule.schema_name == schema_name,
        ))).scalar_one_or_none()
        if exists is None:
            raise LookupError("Query rule not found in this schema.")
        refs["query_rule_id"] = str(rid)
    # dismissed: nothing is created.

    await db.execute(update(H).where(H.c.id == qid).values(
        feedback_review_status=req.action,
        feedback_reviewed_by=reviewer_id,
        feedback_reviewed_at=func.now(),
        feedback_review_note=req.note,
        feedback_review_refs=refs or None,
    ))
    await db.flush()
    logger.info("Feedback %s reviewed as %s (refs %s).", query_id, req.action, sorted(refs))
    return _item(await _load(ds, qid, tenant_id, schema_name, db))


async def reopen(datasource_id: str, tenant_id: str, schema_name: str, query_id: str,
                 db: AsyncSession) -> tuple[dict[str, Any], dict[str, Any]]:
    """Undo a resolution. Returns (the item, the refs that were undone)."""
    ds = _uuid(datasource_id, "Datasource")
    qid = _uuid(query_id, "Feedback")
    row = await _load(ds, qid, tenant_id, schema_name, db)
    if row.feedback_review_status is None:
        raise ReviewConflict("This feedback has not been reviewed.")
    refs = row.feedback_review_refs or {}
    if isinstance(refs, str):
        refs = json.loads(refs)

    if refs.get("known_mistake_id"):
        # Decrement; delete only when no other review still relies on it.
        left = (await db.execute(text("""
            UPDATE m3_known_mistakes SET occurrences = occurrences - 1
            WHERE id = :id AND datasource_id = :ds AND tenant_id = :tid
            RETURNING occurrences
        """), {"id": refs["known_mistake_id"], "ds": str(ds), "tid": tenant_id})).scalar_one_or_none()
        if left is not None and left <= 0:
            await db.execute(text("DELETE FROM m3_known_mistakes WHERE id = :id"),
                             {"id": refs["known_mistake_id"]})
    if refs.get("example_id"):
        await db.execute(text("""
            DELETE FROM nl_query_examples WHERE id = :id AND datasource_id = :ds AND tenant_id = :tid
        """), {"id": refs["example_id"], "ds": str(ds), "tid": tenant_id})
    # A linked query rule is left alone (see module docstring).

    await db.execute(update(H).where(H.c.id == qid).values(
        feedback_review_status=None, feedback_reviewed_by=None, feedback_reviewed_at=None,
        feedback_review_note=None, feedback_review_refs=None,
    ))
    await db.flush()
    logger.info("Feedback %s reopened (undid %s).", query_id, sorted(refs))
    return _item(await _load(ds, qid, tenant_id, schema_name, db)), dict(refs)


def changes_prompts(action: Optional[str], refs: Optional[dict[str, Any]] = None) -> bool:
    """Whether a resolution (or undoing it) changes what a prompt can contain."""
    return action == FEEDBACK_REVIEW_KNOWN_MISTAKE or bool(refs and (refs.get("known_mistake_id") or refs.get("example_id")))


__all__ = ["ReviewConflict", "ReviewInvalid", "ReviewNeedsConfirmation", "list_feedback", "resolve", "reopen", "changes_prompts",
           "FEEDBACK_REVIEW_DISMISSED", "FEEDBACK_REVIEW_QUERY_RULE"]
