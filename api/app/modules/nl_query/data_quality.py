"""
app/modules/nl_query/data_quality.py
────────────────────────────────────
Phase C1 — data-quality CAVEATS on answers computed over masked, stale or
deprecated data.

THE FAILURE THIS PREVENTS
─────────────────────────
ORBHRM traps 26-30 are deliberately unanswerable:
  PYEMPMAS.PYBASPAY  masked to the constant 1 for every employee
  PYEMPMAS.PYMARTST  masked to 'MSSIN' for every employee
  PYEMPMAS.MOTHRNAM  masked to 'Test'
  PYLATDTL           no data after 2023-11 (use PYATNYER)
  PYLEVPRO           deprecated by PYLEVBAL
Without a guard the pipeline happily reports "the average base pay is 1" or
"all 511 employees are single" — a confident wrong answer, the worst outcome
in the suite. There is no correct SQL for these; the correct behaviour is a
caveat.

TWO LAYERS
──────────
1. Prevention — context_builder renders the flag inline in the DDL, so the
   model can avoid the object or redirect (PYLATDTL -> PYATNYER).
2. Detection (this module) — if the SQL that actually EXECUTED touched a
   flagged object anyway, result_analyzer prepends a caveat to the narrative.
   Not optional and not LLM-dependent: it is computed from the executed SQL's
   AST and the stored flags.

Flags are human-authored (annotation editor, or
scripts/seed_orbhrm_quality_flags.py). An unflagged datasource performs one
cheap indexed query per answered question and gets no caveat.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.nl_query.sql_validator import find_referenced_columns

logger = logging.getLogger(__name__)

_FLAG_TEXT: dict[str, str] = {
    "masked_constant": "is masked in this dataset (every row holds the same placeholder value), so any figure computed from it is not real",
    "stale":           "is stale — it is no longer being populated",
    "deprecated":      "is deprecated — a replacement source should be used",
}


async def load_quality_flags(
    datasource_id: str,
    tenant_id: str,
    schema_name: str,
    tables: set[str],
    db: AsyncSession,
) -> dict[str, Any]:
    """
    Flags for the given tables (lower-cased names):
      {"tables":  {table_lower: {"table", "flag", "note"}},
       "columns": {(table_lower, column_lower): {"table", "column", "flag", "note"}}}
    Case-insensitive, because the executed SQL's identifiers and the stored
    annotation casing need not agree (Oracle folds unquoted names).
    """
    empty: dict[str, Any] = {"tables": {}, "columns": {}}
    if not tables:
        return empty
    params = {
        "ds": str(uuid.UUID(str(datasource_id))), "tid": tenant_id, "schema": schema_name,
        "tables_upper": [t.upper() for t in tables],
    }
    t_rows = (
        await db.execute(
            text("""
                SELECT table_name, data_quality_flag, coverage_note
                FROM table_annotations
                WHERE datasource_id = :ds AND tenant_id = :tid AND schema_name = :schema
                  AND data_quality_flag IS NOT NULL
                  AND UPPER(table_name) = ANY(:tables_upper)
            """),
            params,
        )
    ).mappings().all()
    c_rows = (
        await db.execute(
            text("""
                SELECT table_name, column_name, data_quality_flag, coverage_note
                FROM column_annotations
                WHERE datasource_id = :ds AND tenant_id = :tid AND schema_name = :schema
                  AND data_quality_flag IS NOT NULL
                  AND UPPER(table_name) = ANY(:tables_upper)
            """),
            params,
        )
    ).mappings().all()
    return {
        "tables": {
            r["table_name"].lower(): {"table": r["table_name"], "flag": r["data_quality_flag"],
                                      "note": r["coverage_note"] or ""}
            for r in t_rows
        },
        "columns": {
            (r["table_name"].lower(), r["column_name"].lower()): {
                "table": r["table_name"], "column": r["column_name"],
                "flag": r["data_quality_flag"], "note": r["coverage_note"] or "",
            }
            for r in c_rows
        },
    }


def caveats_for(
    columns: set[tuple[str, str]],
    tables: set[str],
    has_star: bool,
    flags: dict[str, Any],
) -> list[dict[str, str]]:
    """
    Pure: which flagged objects the executed statement touched.

    Returns [{object, flag, note}] where object is "TABLE" or "TABLE.COLUMN",
    ordered tables-first then columns, de-duplicated. A `SELECT *` over a table
    counts as touching every flagged column of that table.
    """
    out: list[dict[str, str]] = []
    for t in sorted(tables):
        info = flags.get("tables", {}).get(t)
        if info:
            out.append({"object": info["table"], "flag": info["flag"], "note": info["note"]})
    touched = set(columns)
    if has_star:
        touched |= {key for key in flags.get("columns", {}) if key[0] in tables}
    for key in sorted(touched):
        info = flags.get("columns", {}).get(key)
        if info:
            out.append({"object": f"{info['table']}.{info['column']}", "flag": info["flag"], "note": info["note"]})
    return out


def render_caveat_text(caveats: list[dict[str, str]]) -> str:
    """User-facing caveat paragraph prepended to the narrative ("" when none)."""
    if not caveats:
        return ""
    lines = []
    for c in caveats:
        desc = _FLAG_TEXT.get(c["flag"], f"has a data-quality problem ({c['flag']})")
        note = f" {c['note'].strip()}" if (c.get("note") or "").strip() else ""
        if note and not note.rstrip().endswith("."):
            note += "."
        lines.append(f"**{c['object']}** {desc}.{note}")
    header = "⚠ **Data-quality caveat:** " if len(lines) == 1 else "⚠ **Data-quality caveats:**\n- "
    body = lines[0] if len(lines) == 1 else "\n- ".join(lines)
    return f"{header}{body}\n\n"


async def compute_caveats(
    *,
    sql: str,
    engine: str,
    datasource_id: str,
    tenant_id: str,
    schema_name: str,
    db: AsyncSession,
) -> list[dict[str, str]]:
    """End-to-end: parse the executed SQL, load flags, match. Never raises."""
    try:
        columns, tables, has_star = find_referenced_columns(sql or "", engine)
        if not tables:
            return []
        flags = await load_quality_flags(datasource_id, tenant_id, schema_name, tables, db)
        caveats = caveats_for(columns, tables, has_star, flags)
        if caveats:
            logger.info("Data-quality caveat(s) for executed SQL: %s", [c["object"] for c in caveats])
        return caveats
    except Exception as exc:  # noqa: BLE001 — a caveat lookup must never fail the answer
        logger.warning("Data-quality caveat lookup failed (%s) — narrative left unannotated.", exc)
        return []
