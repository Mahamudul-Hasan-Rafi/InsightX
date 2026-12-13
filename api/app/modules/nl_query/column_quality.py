"""
app/modules/nl_query/column_quality.py
───────────────────────────────────────
Stops a query from FILTERING on a column that is almost always NULL.

THE FAILURE THIS EXISTS FOR
───────────────────────────
"How many employees who joined in 2021 had more than 100 present days in
2023?" answered **0**. The truth is 18. The SQL was valid, ran clean, and
filtered `PYATNYER.PYJOINDT` — a joining date denormalized onto attendance
rows and populated on 8.6% of them — instead of joining the employee master,
where it is populated on every row.

That is the worst failure shape this system has: a confident, specific,
plausible number that is simply wrong, with nothing in the output hinting that
anything went missing.

WHY A DETERMINISTIC CHECK RATHER THAN MORE PROMPT
─────────────────────────────────────────────────
It was tried. The column's description in the DDL opens with

    SPARSELY POPULATED: only 8.6% of rows have a value — use
    ORBHRM."PYEMPMAS"."PYJOINDT" instead, joined on PYEMPCDE.

and the model filtered on it anyway, in three runs out of three. A rule the
model may or may not follow cannot protect a number nobody can eyeball.

WHAT IT CHECKS
──────────────
Only WHERE / HAVING / GROUP BY — the places where a NULL silently removes rows
or splits groups. SELECTING a sparse column is fine: the value is simply NULL
in the output, which is visible and honest.

The flag itself lives in the column's annotation text, written by
scripts/flag_sparse_columns-style profiling, so a schema whose columns are all
well populated carries no flags and this check costs one indexed query and
nothing else.
"""

from __future__ import annotations

import logging
import uuid
from typing import Optional

import sqlglot
from sqlglot import exp
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# The prefix a profiling pass writes at the START of a sparse column's
# annotation (it must be first: the DDL compacts annotations to 240 characters
# and cuts at a sentence boundary, so a warning appended at the end never
# reaches the model — measured).
SPARSE_MARKER = "SPARSELY POPULATED:"

_DIALECTS = {"postgresql": "postgres", "oracle": "oracle", "mssql": "tsql", "delta_lakehouse": "spark"}


async def load_sparse_columns(
    *,
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    table_names:   list[str],
    db:            AsyncSession,
) -> dict[tuple[str, str], str]:
    """
    {(TABLE, COLUMN): the flag text} for the selected tables, upper-cased on
    both sides (Oracle folds identifiers up, PostgreSQL down).

    Never raises: a failure here must not fail a query that would otherwise
    have run — the check is a safety net, not a gate.
    """
    if not table_names:
        return {}
    try:
        rows = (await db.execute(
            text("""
                SELECT table_name, column_name, annotation
                FROM column_annotations
                WHERE datasource_id = :ds AND tenant_id = :tid AND schema_name = :schema
                  AND table_name = ANY(:tables)
                  AND annotation LIKE :marker
            """),
            {"ds": str(uuid.UUID(datasource_id)), "tid": tenant_id, "schema": schema_name,
             "tables": table_names, "marker": f"%{SPARSE_MARKER}%"},
        )).mappings().all()
    except Exception as exc:
        logger.warning("Could not load sparse-column flags (%s) — check skipped.", type(exc).__name__)
        return {}
    return {
        (r["table_name"].upper(), r["column_name"].upper()): _first_sentence(r["annotation"])
        for r in rows
    }


def _first_sentence(annotation: str) -> str:
    """The flag itself, without the description that follows it."""
    text_ = " ".join((annotation or "").split())
    start = text_.find(SPARSE_MARKER)
    if start < 0:
        return text_[:200]
    end = text_.find(". ", start)
    return text_[start:end + 1] if end > 0 else text_[start:start + 200]


def find_sparse_filters(
    sql: str, flagged: dict[tuple[str, str], str], *, engine: str = "postgresql",
) -> list[tuple[str, str]]:
    """
    [(COLUMN, flag text)] for every flagged column used to FILTER or GROUP.

    Resolves each column to its table through the query's own alias map where
    it can. An unqualified column is only reported when EVERY queried table
    that could own it has it flagged — otherwise a sparse `PYATNYER.PYJOINDT`
    would also condemn a perfectly good `PYEMPMAS.PYJOINDT` in the same query.
    """
    if not flagged or not sql:
        return []
    try:
        parsed = sqlglot.parse_one(sql, dialect=_DIALECTS.get(engine, "postgres"))
    except Exception:
        return []          # validate_sql owns reporting unparseable SQL
    if parsed is None:
        return []

    aliases: dict[str, str] = {}
    tables: set[str] = set()
    for table in parsed.find_all(exp.Table):
        name = (table.name or "").upper()
        if not name:
            continue
        tables.add(name)
        aliases[name] = name
        if table.alias:
            aliases[table.alias.upper()] = name

    flagged_columns = {column for _table, column in flagged}
    issues: dict[str, str] = {}
    for clause in _filtering_clauses(parsed):
        for column in clause.find_all(exp.Column):
            name = (column.name or "").upper()
            if name not in flagged_columns:
                continue
            qualifier = (column.table or "").upper()
            if qualifier:
                owner = aliases.get(qualifier, qualifier)
                if (owner, name) in flagged:
                    issues[name] = flagged[(owner, name)]
                continue
            # Unqualified: only flag when no queried table offers a good one.
            owners = [t for t in tables if (t, name) in flagged]
            if owners and len(owners) == len([t for t in tables if (t, name) in flagged or _has_column(flagged, t, name)]):
                issues[name] = flagged[(owners[0], name)]
    return sorted(issues.items())


def _has_column(flagged: dict[tuple[str, str], str], table: str, column: str) -> bool:
    return (table, column) in flagged


def _filtering_clauses(parsed: exp.Expression):
    """WHERE / HAVING / GROUP BY — where a NULL removes rows or splits groups."""
    yield from parsed.find_all(exp.Where)
    yield from parsed.find_all(exp.Having)
    yield from parsed.find_all(exp.Group)


def retry_message(issues: list[tuple[str, str]]) -> str:
    """What the SQL model is told, naming the column and its alternative."""
    lines = "; ".join(f"{column} — {flag}" for column, flag in issues)
    return (
        f"This query FILTERS or GROUPS on a column that is almost always NULL, so it "
        f"would silently return far too little and read as a real answer: {lines} "
        f"Rewrite the query using the alternative named above (join to it if needed). "
        f"If there is no alternative, answer the question without restricting on that "
        f"column."
    )
