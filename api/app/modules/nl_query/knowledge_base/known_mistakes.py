"""
knowledge_base/known_mistakes.py
──────────────────────────────────
Negative-example retrieval — the counterpart to few_shot.py.

Why this exists
────────────────
few_shot.py already captures "what worked" (nl_query_examples + queries the
user thumbs-up'd). Nothing captured "what didn't" — a query that failed
execution (e.g. a hallucinated column), or one that ran fine but got a
thumbs-down because the RESULT was wrong, taught the system nothing beyond
the single request it happened in. The exact same mistake could recur in a
completely different conversation days later, on the same table, for a
similarly-phrased question.

This closes that gap without any new infrastructure: nl_query_history
already records both cases —
  - execution failures (error_message IS NOT NULL), and
  - human-reviewed wrong RESULTS (is_correct = FALSE, from the feedback
    endpoint — the query ran without error, but the answer was wrong)
— this module retrieves the recent ones relevant to the CURRENT question's
tables and surfaces them to the model as "don't do this again," regardless
of which of the two ways the mistake was caught.

Scoping strategy
─────────────────
Matches against the actual SQL text of past failures (ILIKE on
executed_sql/generated_sql), not the tables_selected column — a table
referenced in a failing query isn't guaranteed to have been in that turn's
OWN semantic table-selection results (e.g. it can be pulled in from
conversation-history context on a follow-up question), so tables_selected
is the wrong join key. Matching the SQL text itself against the CURRENT
turn's selected tables is what actually answers "is this past mistake
relevant to what we're about to generate."
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_MAX_MISTAKES = 3   # keep the prompt addition small — this is a guard rail, not a report


async def fetch_known_mistakes(
    datasource_id:   str,
    schema_name:     str,
    tenant_id:       str,
    selected_tables: list[str],
    db:              AsyncSession,
) -> str:
    """
    Returns a formatted block of recent mistakes whose SQL referenced any of
    `selected_tables` — either a hard execution failure or a human-marked-
    wrong result — empty string if none or if selected_tables is empty
    (nothing to match against).
    """
    if not selected_tables:
        return ""

    ds_uuid  = uuid.UUID(datasource_id)
    patterns = [f"%{t}%" for t in selected_tables]

    result = await db.execute(
        text("""
            SELECT question, executed_sql, generated_sql, error_message, is_correct
            FROM nl_query_history
            WHERE datasource_id = :ds_id
              AND tenant_id     = :tid
              AND schema_name   = :schema
              AND (error_message IS NOT NULL OR is_correct = FALSE)
              AND (
                    executed_sql  ILIKE ANY(:patterns)
                 OR generated_sql ILIKE ANY(:patterns)
              )
            ORDER BY created_at DESC
            LIMIT :limit
        """),
        {
            "ds_id":    str(ds_uuid),
            "tid":      tenant_id,
            "schema":   schema_name,
            "patterns": patterns,
            "limit":    _MAX_MISTAKES,
        },
    )
    rows = result.mappings().all()
    if not rows:
        return ""

    lines = ["### Known Mistakes — do NOT repeat these on a similar question"]
    for r in rows:
        sql = (r["executed_sql"] or r["generated_sql"] or "").strip()
        if not sql:
            continue
        lines.append(f"-- Question: {r['question']}")
        if r["error_message"]:
            lines.append(f"-- This failed: {sql}")
            lines.append(f"-- Error: {r['error_message'].strip()[:200]}")
        else:
            # Ran without error, but a human reviewer thumbs-downed the
            # RESULT — no error text to show, so say so explicitly rather
            # than silently dropping a mistake that has no exception behind it.
            lines.append(f"-- This ran without error but the RESULT was marked INCORRECT by the user: {sql}")
        lines.append("")

    if len(lines) == 1:
        return ""   # every row was missing usable SQL text

    logger.info("Surfaced %d known mistake(s) for tables %s.", len(rows), selected_tables)
    return "\n".join(lines)
