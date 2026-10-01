"""
app/modules/nl_query/column_pruner.py
──────────────────────────────────────
Phase 3 — decide which COLUMNS of the selected tables reach the DDL.

MEASURED PROBLEM
────────────────
A real 12-table ORBHRM context is 1,979 columns and ~14,300 tokens. A typical
answer reads three to six of them, so roughly 1.3% of the column text is
load-bearing for any one question and the rest is distraction the model must
read past.

The danger is the reverse of the table case, and worse. A missing TABLE errors
or returns an obviously empty result. A missing COLUMN makes the model
substitute a different column that IS present and return a confident, plausible,
wrong number — nothing raises, nothing is logged, and no validator fires. So
this module is built around not dropping a needed column, and only secondarily
around dropping many.

WHAT IT KEEPS, AND WHY EACH RULE EXISTS
───────────────────────────────────────
Set A, unconditional, never budgeted away:

  * PRIMARY KEYS and FOREIGN KEYS — needed by the query's shape, not its
    wording.
  * JOIN COLUMNS of the relationships actually resolved for this prompt. A
    question asks for two tables; the column that connects them is named
    nowhere in it.
  * DATE / TIMESTAMP columns — nearly every question in this domain is
    time-scoped, and the period column is rarely named ("in 2023").
  * DECLARED LOOKUP columns (m3_code_lookup_sources, migration 0014): the
    code, label and discriminator of a discriminated lookup. "Division name"
    shares no token with PYCODDES, so it can only be known by declaration.
  * DECLARED DISPLAY LABELS (table_annotations.display_label_column,
    migration 028): what a human means by "which employees" is PYEMPNAM, and
    the question contains no token pointing at it.

Set B, ranked and capped: columns whose NAME or ANNOTATION matches the
question's terms.

Measured in eval/phase3_shadow.py across the 19 ORBHRM golden cases that carry
column references — 1,979 columns reduced to 731 (37%), dropping a needed
column in 0 of 19. Getting there took four iterations, and two of them were
about DECLARED METADATA rather than selector design: pruning safely is a data
problem more than an algorithm problem.

THE CAP BOUNDS SET B ONLY
─────────────────────────
An earlier version computed `room = CAP - len(keep_a)`, which starved matching
whenever the must-keeps already reached the cap — PYEMPMAS has 116 columns and
plenty of keys and dates, so no matched column ever got a slot, and the shadow
run reported 7/19 unsafe. That was a defect in the selector, not evidence about
pruning. Must-keeps are unconditional by definition and cannot be budgeted.

PARITY IS STRUCTURAL
────────────────────
`build_schema_context` (what the model is SHOWN) and `get_known_columns` (what
`find_hallucinated_columns` considers legitimate) both call this one function
with the same arguments. If they could diverge, a cleared user's perfectly
valid column reference would be reported as a hallucination — the same class of
invariant the clearance pair already documents. One function, called twice, is
the only version of this that cannot rot.

OFF BY DEFAULT, AND IT ESCALATES
────────────────────────────────
`settings.ddl_column_pruning_enabled` is False. When on, pruning applies to the
FIRST generation attempt only: any retry sees the full DDL, so a pruned column
that caused a failure cannot cause the same failure twice. Callers signal that
by passing `question=None` on a retry.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

logger = logging.getLogger(__name__)

# Matched columns per table, ON TOP of the unconditional set.
_MATCH_BUDGET = 15

# Below this, a table is not worth pruning: the whole point is relieving
# attention pressure, and a narrow table contributes none.
_MIN_COLUMNS_TO_PRUNE = 20

_STOPWORDS = {
    "the", "a", "an", "of", "in", "for", "and", "or", "by", "with", "how",
    "many", "show", "list", "what", "which", "who", "their", "there", "was",
    "were", "are", "is", "each", "all", "most", "top", "that", "have", "has",
    "had", "did", "do", "per", "on", "at", "to", "me", "from", "give",
}


def _terms(question: str) -> set[str]:
    return {
        w for w in re.findall(r"[a-z0-9]+", (question or "").lower())
        if len(w) > 2 and w not in _STOPWORDS
    }


def _matches(term: str, haystack: str) -> bool:
    """
    Substring, plus a 5-character prefix so "absences" reaches PYABSENT.

    Deliberately not looser: 3- and 4-character prefixes were measured and
    recovered nothing extra while admitting far more noise into a fixed budget.
    """
    return term in haystack or (len(term) >= 5 and term[:5] in haystack)


async def select_ddl_columns(
    *,
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    table_names:   list[str],
    question:      Optional[str],
    db:            AsyncSession,
) -> Optional[dict[str, set[str]]]:
    """
    {TABLE: {COLUMNS to show}}, or None meaning "show everything".

    None — today's behaviour — is returned whenever pruning would be a guess:
    the feature is off, there is no question (a retry), or the metadata query
    failed. Names are upper-cased because Oracle folds unquoted identifiers and
    a case-sensitive comparison would silently drop exactly the columns that
    matter.
    """
    if not settings.ddl_column_pruning_enabled or not question or not table_names:
        return None

    names = [t.upper() for t in table_names]
    try:
        cols = (await db.execute(
            text("""
                SELECT table_name, column_name, coalesce(annotation, ''),
                       is_primary_key, is_foreign_key, coalesce(data_type, '')
                FROM column_annotations
                WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
                  AND schema_name = :schema AND is_stale = false
                  AND UPPER(table_name) = ANY(:names)
            """),
            {"ds": datasource_id, "tid": tenant_id, "schema": schema_name, "names": names},
        )).all()

        joins = (await db.execute(
            text("""
                SELECT from_table, from_column, to_table, to_column
                FROM table_relationships
                WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
                  AND schema_name = :schema
            """),
            {"ds": datasource_id, "tid": tenant_id, "schema": schema_name},
        )).all()

        lookups = (await db.execute(
            text("""
                SELECT table_name, code_column, label_column, discriminator_column
                FROM m3_code_lookup_sources
                WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
                  AND schema_name = :schema
            """),
            {"ds": datasource_id, "tid": tenant_id, "schema": schema_name},
        )).all()

        labels = (await db.execute(
            text("""
                SELECT table_name, display_label_column
                FROM table_annotations
                WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
                  AND schema_name = :schema AND display_label_column IS NOT NULL
            """),
            {"ds": datasource_id, "tid": tenant_id, "schema": schema_name},
        )).all()
    except Exception as exc:
        # Fail OPEN. A metadata query that fails must cost nothing; showing the
        # whole DDL is exactly what happens today.
        logger.warning("Column pruning skipped (%s) — showing the full DDL.", exc)
        return None

    if not cols:
        return None

    by_table: dict[str, list[dict]] = {}
    for t, c, ann, pk, fk, dt in cols:
        by_table.setdefault(t.upper(), []).append({
            "col": c.upper(), "ann": (ann or "").lower(),
            "pk": bool(pk), "fk": bool(fk), "dt": (dt or "").upper(),
        })

    structural: dict[str, set[str]] = {}
    for ft, fc, tt, tc in joins:
        structural.setdefault(ft.upper(), set()).add(fc.upper())
        structural.setdefault(tt.upper(), set()).add(tc.upper())
    for t, code_c, label_c, disc_c in lookups:
        for c in (code_c, label_c, disc_c):
            if c:
                structural.setdefault(t.upper(), set()).add(c.upper())
    for t, lbl in labels:
        if lbl:
            structural.setdefault(t.upper(), set()).add(lbl.upper())

    terms = _terms(question)
    resolved: dict[str, set[str]] = {}
    dropped_total = kept_total = 0

    for table, items in by_table.items():
        if len(items) < _MIN_COLUMNS_TO_PRUNE:
            resolved[table] = {i["col"] for i in items}
            kept_total += len(items)
            continue

        keep = {
            i["col"] for i in items
            if i["pk"] or i["fk"]
            or i["col"] in structural.get(table, set())
            or "DATE" in i["dt"] or "TIMESTAMP" in i["dt"]
        }
        scored = sorted(
            ((sum(1 for w in terms if _matches(w, i["col"].lower() + " " + i["ann"])), i["col"])
             for i in items if i["col"] not in keep),
            reverse=True,
        )
        keep |= {c for s, c in scored[:_MATCH_BUDGET] if s > 0}

        resolved[table] = keep
        kept_total += len(keep)
        dropped_total += len(items) - len(keep)

    if dropped_total:
        logger.info(
            "DDL column pruning: %d kept, %d dropped across %d table(s) for: %.60s",
            kept_total, dropped_total, len(resolved), question,
        )
    return resolved
