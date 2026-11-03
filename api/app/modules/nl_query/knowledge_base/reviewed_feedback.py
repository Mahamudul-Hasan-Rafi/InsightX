"""
knowledge_base/reviewed_feedback.py
───────────────────────────────────
The one switch that decides whether curator-reviewed thumbs-down feedback may
reach a SQL prompt (`settings.reviewed_feedback_in_prompts_enabled`).

A "known mistake" review (app/modules/feedback_review) writes into two stores
that already feed prompts:

  * a diagnosis   -> m3_known_mistakes, issue_category = REVIEWED_FEEDBACK_CATEGORY
  * corrected SQL -> nl_query_examples, its id recorded in the reviewed
                     history row's feedback_review_refs ->> 'example_id'

While the switch is OFF every reader must skip exactly those rows, so a
curator can work the queue without changing any user's prompt — and turning
it ON (after a paired evaluation) releases all reviewed knowledge at once.

WHY EXAMPLES ARE FILTERED THROUGH THE HISTORY REFS, VIA to_jsonb
────────────────────────────────────────────────────────────────
nl_query_examples has no provenance column; the review that created an
example is the authoritative record of where it came from (reopen uses the
same ids to undo it). feedback_review_refs only exists after migration 0031,
and naming a missing column is a parse error that would cost an unmigrated
database ALL its few-shot examples. `to_jsonb(row) -> 'feedback_review_refs'`
reads the column when it exists and yields NULL when it does not, so the same
SQL is correct before and after 0031 with no schema probe. Measured on the
shared metadata DB (2026-11-01, 81 history rows for ERA HR DB): ~2 ms, and the
`datasource_id` filter keeps it bounded by one datasource's history.
"""

from __future__ import annotations

from app.core.config import settings
from app.db.models.nl_query import REVIEWED_FEEDBACK_CATEGORY


def reviewed_feedback_allowed() -> bool:
    """True when reviewed feedback may appear in prompts."""
    return bool(settings.reviewed_feedback_in_prompts_enabled)


def known_mistake_exclusion() -> tuple[str, dict]:
    """
    A WHERE fragment (with its bind parameter) for m3_known_mistakes reads.
    Empty when reviewed feedback is allowed. The fragment starts with AND.
    """
    if reviewed_feedback_allowed():
        return "", {}
    return ("AND issue_category IS DISTINCT FROM :reviewed_feedback_category",
            {"reviewed_feedback_category": REVIEWED_FEEDBACK_CATEGORY})


def example_exclusion(ds_param: str = "ds_id") -> str:
    """
    A WHERE fragment for a read of nl_query_examples (referenced by its bare
    table name). `ds_param` is the name of the caller's existing bind
    parameter holding the datasource id (cast here, so text and uuid both
    work). Empty when reviewed feedback is allowed; starts with AND.

    NOT IN over a subquery is NULL-poisoned — one NULL makes it exclude
    everything — so the subquery keeps only non-NULL ids.
    """
    if reviewed_feedback_allowed():
        return ""
    return f"""
          AND nl_query_examples.id::text NOT IN (
                SELECT to_jsonb(fb) -> 'feedback_review_refs' ->> 'example_id'
                FROM nl_query_history fb
                WHERE fb.datasource_id = CAST(:{ds_param} AS uuid)
                  AND (to_jsonb(fb) -> 'feedback_review_refs' ->> 'example_id') IS NOT NULL
          )"""
