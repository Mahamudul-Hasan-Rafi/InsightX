"""
app/modules/nl_query/dialect.py
────────────────────────────────
Load the curated, per-datasource SQL dialect and render it for the prompt.

THE GAP THIS CLOSES
───────────────────
`build_sql_prompt` renders one hardcoded "SQL Dialect Notes" block per ENGINE,
so every Oracle datasource is told the same thing. An engine has syntax; a
DATASOURCE has semantics, and the questions that fail here fail on semantics:

    "how many employees"        -> PYEMPMAS holds 511 rows, 336 of them
                                   resigned. The answer is 164.
    "approved leave"            -> PYLEVSTS 'APR' is 23 rows; 'CLO' is 15,819.
    "sick leave"                -> the two codes literally named SICK LEAVE
                                   hold no rows; the business means LV003
                                   MEDICAL LEAVE.
    division name for employee  -> the stored column pair matches ZERO rows;
                                   the real join concatenates two columns.

None of that is recoverable from column names, from the engine, or from the
data by any amount of model reasoning. It is curated knowledge about one
database, and this module is how it reaches the prompt.

FAIL OPEN, ALWAYS
─────────────────
Every failure path returns `DialectNotes("", "")`, leaving the prompt exactly
as it is without this module. A missing table (the migration has not been
deployed), an unreachable metadata DB, a malformed row — none may cost a user
their answer. This mirrors `datasource_profile.py`, which made the same choice
for the same reason.

WHY schema_name IS MATCHED CASE-INSENSITIVELY
─────────────────────────────────────────────
Oracle folds unquoted identifiers to upper case, but a datasource can be
REGISTERED with any casing — the live metadata has one ORBHRM datasource whose
`default_schema` is 'ORBHRM' and another whose is 'orbhrm', pointing at the
same physical schema. A case-sensitive lookup would silently return no dialect
for one of them, which is the exact failure shape this module exists to
prevent: no error, no log line anybody reads, just a worse answer.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# Hard ceiling per field. The DDL alone is ~14,300 tokens on a real 12-table
# ORBHRM context, and a dialect that rivals it in size stops being a set of
# rules and becomes a second document the model has to reconcile. Generous
# enough for the ORBHRM v1 content (~2,600 chars) with room to grow; small
# enough that a runaway paste cannot dominate the prompt.
_MAX_FIELD_CHARS = 24000   # raised 2026-10-19: see note above

# Probed once per process. The table is additive (Alembic 0025) and a
# deployment that has not run it yet must behave exactly as before rather
# than raising on every question.
_TABLE_PRESENT: bool | None = None


@dataclass(frozen=True)
class DialectNotes:
    """Rendered dialect for one (datasource, schema).

    Two fields rather than one string because they land in DIFFERENT places in
    the prompt: `syntax` is appended to the engine's own syntax notes, where it
    can correct them; `business_rules` is its own section. Merging them would
    put business vocabulary inside a block headed "SQL Dialect Notes", where a
    reader (human or model) does not expect to find the definition of
    "approved".
    """

    syntax:         str = ""
    business_rules: str = ""

    def __bool__(self) -> bool:
        return bool(self.syntax or self.business_rules)


EMPTY = DialectNotes()


async def _table_exists(db: AsyncSession) -> bool:
    """True when `datasource_dialects` is deployed. Probed once, never raises."""
    global _TABLE_PRESENT
    if _TABLE_PRESENT is not None:
        return _TABLE_PRESENT
    try:
        row = (await db.execute(
            text("SELECT to_regclass('datasource_dialects')")
        )).fetchone()
        _TABLE_PRESENT = bool(row and row[0])
    except Exception:
        # Includes SQLite, which has no to_regclass. Treat as absent: the
        # dev fallback has no dialect content anyway.
        _TABLE_PRESENT = False
    if not _TABLE_PRESENT:
        logger.info(
            "datasource_dialects is not deployed — per-datasource SQL rules "
            "are unavailable and the engine defaults apply."
        )
    return _TABLE_PRESENT


def _clip(value: str | None, field: str, datasource_id: str) -> str:
    if not value:
        return ""
    text_value = value.strip()
    if len(text_value) <= _MAX_FIELD_CHARS:
        return text_value
    logger.error(
        "Dialect %s for datasource %s is %d chars and was TRUNCATED to %d - "
        "the last %d characters were DROPPED and are NOT in the prompt. "
        "Dropped text begins: %.120s",
        field, datasource_id, len(text_value), _MAX_FIELD_CHARS,
        len(text_value) - _MAX_FIELD_CHARS, text_value[_MAX_FIELD_CHARS:],
    )
    return text_value[:_MAX_FIELD_CHARS]


async def load_dialect(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> DialectNotes:
    """
    Fetch the active dialect for one (datasource, schema).

    Returns `EMPTY` when there is no row, the table is absent, the row is
    inactive, or anything at all goes wrong.
    """
    if not datasource_id or not schema_name:
        return EMPTY
    if not await _table_exists(db):
        return EMPTY

    try:
        ds_uuid = uuid.UUID(str(datasource_id))
    except (ValueError, AttributeError, TypeError):
        logger.warning("Dialect lookup skipped — datasource_id %r is not a UUID.",
                       datasource_id)
        return EMPTY

    try:
        row = (await db.execute(
            text("""
                SELECT syntax_notes, business_rules, version
                FROM datasource_dialects
                WHERE datasource_id = :ds_id
                  AND tenant_id     = :tid
                  AND UPPER(schema_name) = UPPER(:schema)
                  AND is_active     = TRUE
                LIMIT 1
            """),
            {"ds_id": str(ds_uuid), "tid": tenant_id, "schema": schema_name},
        )).mappings().fetchone()
    except Exception as exc:
        # Fail open — never cost a user an answer over a metadata read.
        logger.warning("Dialect lookup failed (%s) — engine defaults apply.",
                       type(exc).__name__)
        return EMPTY

    if row is None:
        return EMPTY

    notes = DialectNotes(
        syntax=_clip(row["syntax_notes"], "syntax_notes", str(ds_uuid)),
        business_rules=_clip(row["business_rules"], "business_rules", str(ds_uuid)),
    )
    if notes:
        logger.info(
            "Dialect v%s loaded for %s/%s — %d syntax chars, %d rule chars.",
            row["version"], datasource_id, schema_name,
            len(notes.syntax), len(notes.business_rules),
        )
    return notes
