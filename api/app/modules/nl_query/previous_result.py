"""
app/modules/nl_query/previous_result.py
────────────────────────────────────────
Loading the previous turn's result for REUSE: re-rendering it as another chart,
exporting it, or answering a follow-up question from its rows.

WHY REUSE NEEDS ITS OWN SECURITY CHECKS
───────────────────────────────────────
A stored result was authorised and masked for the user at the moment it RAN.
Reusing it later skips the SQL pipeline, and with it every gate: table
permissions, column governance, masking. Permissions can be revoked and
clearance lowered in between. So every reuse re-applies both, against the
caller's CURRENT grants:

  * table permissions — the stored SQL's tables must all still be permitted.
    This FAILS CLOSED: if the stored SQL cannot be parsed for a restricted user,
    the result is not reused (find_unauthorized_tables fails open on a parse
    error, which is acceptable before execution where the database still gates,
    but not here, where nothing downstream would).
  * column masking — mask_rows is re-applied with current clearance. Masking is
    one-way: rows masked when they ran stay masked; a lowered clearance masks
    more.

WHICH RESULT IS "PREVIOUS"
──────────────────────────
The most recent assistant turn that actually RAN SQL (sql IS NOT NULL) and
succeeded. Re-render and export turns store copies of rows without SQL; they are
skipped as sources, so provenance (the SQL, and therefore the tables) is always
known. The newest re-rendered chart is still honoured for exports.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlglot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clearance import Clearance
from app.db.models.chat import ChatMessage
from app.db.models.datasource import Datasource
from app.db.models.nl_query import NLQueryHistory
from app.modules.nl_query.column_governance import load_governance, mask_rows
from app.modules.nl_query.intent.history import PreviousResultMeta
from app.modules.nl_query.sql_validator import (
    _DIALECT_MAP,
    find_unauthorized_tables,
    map_output_columns,
    map_output_origins,
)

logger = logging.getLogger(__name__)


@dataclass
class ReuseOutcome:
    """`result` is None when nothing may be reused; `refusal` says why."""

    result: dict[str, Any] | None
    refusal: str = ""  # "" | "none" | "unauthorized"


def _conversation_uuid(conversation_id: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(conversation_id))
    except (ValueError, TypeError, AttributeError):
        return None


def _source_query(conv_uuid: uuid.UUID):
    """The most recent successful assistant turn that ran SQL and returned rows."""
    return (
        select(ChatMessage)
        .where(
            ChatMessage.conversation_id == conv_uuid,
            ChatMessage.role == "assistant",
            ChatMessage.rows.is_not(None),
            ChatMessage.sql.is_not(None),
            ChatMessage.error_message.is_(None),
        )
        .order_by(ChatMessage.created_at.desc())
        .limit(1)
    )


async def load_previous_result_meta(
    conversation_id: str, db: AsyncSession
) -> PreviousResultMeta:
    """
    Column names and row count only — what the classifier may see. No
    authorization here on purpose: nothing is reused on the strength of this;
    load_reusable_result re-checks before any rows are touched.
    """
    conv_uuid = _conversation_uuid(conversation_id)
    if conv_uuid is None:
        return PreviousResultMeta()
    msg = (await db.execute(_source_query(conv_uuid))).scalar_one_or_none()
    if msg is None or not msg.columns or not (msg.row_count or 0):
        return PreviousResultMeta()
    return PreviousResultMeta(True, int(msg.row_count or 0), tuple(msg.columns))


def tables_permitted(
    sql: str,
    allowed_tables: set[str] | None,
    engine: str,
    schema_name: str | None = None,
) -> bool:
    """Current table grants still cover every table the stored SQL reads."""
    if allowed_tables is None:
        return True  # unrestricted (admin)
    if not sql:
        return False
    try:
        if sqlglot.parse_one(sql, dialect=_DIALECT_MAP.get(engine, "postgres")) is None:
            return False
    except Exception:
        return False  # fail closed — see module docstring
    # schema_name: <schema>.DUAL is Oracle's dummy table (2026-10-18).
    return not find_unauthorized_tables(
        sql, allowed_tables, engine=engine, schema_name=schema_name
    )


def choose_visualization(
    source_viz: dict | None,
    source_created_at: datetime | None,
    latest_viz: dict | None,
    latest_created_at: datetime | None,
    latest_has_sql: bool,
) -> dict | None:
    """
    Prefer a chart re-rendered AFTER the source ran (a derived turn has no SQL),
    so "show it as a pie chart" followed by "export that" exports the pie.
    """
    if (
        latest_viz
        and not latest_has_sql
        and source_created_at is not None
        and latest_created_at is not None
        and latest_created_at >= source_created_at
    ):
        return latest_viz
    return source_viz


async def load_reusable_result(
    *,
    conversation_id: str,
    tenant_id: str,
    datasource_id: str,
    schema_name: str,
    allowed_tables: set[str] | None,
    clearance: Clearance | None,
    db: AsyncSession,
) -> ReuseOutcome:
    conv_uuid = _conversation_uuid(conversation_id)
    if conv_uuid is None:
        if conversation_id:
            logger.warning(
                "Unexpected non-UUID conversation_id for result reuse: %r",
                conversation_id,
            )
        return ReuseOutcome(None, "none")

    source = (await db.execute(_source_query(conv_uuid))).scalar_one_or_none()
    if source is None:
        return ReuseOutcome(None, "none")

    try:
        rows = json.loads(source.rows) if source.rows else []
    except (TypeError, ValueError):
        logger.warning(
            "Corrupt ChatMessage.rows for message %s — not reusable.", source.id
        )
        rows = []
    if not rows:
        return ReuseOutcome(None, "none")

    engine = (
        await db.execute(
            select(Datasource.engine).where(
                Datasource.id == uuid.UUID(str(datasource_id)),
                Datasource.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none() or "postgresql"

    if not tables_permitted(source.sql or "", allowed_tables, engine, schema_name):
        logger.warning(
            "Previous result %s not reused: its tables are no longer all permitted for this user.",
            source.id,
        )
        return ReuseOutcome(None, "unauthorized")

    governance = await load_governance(
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=tenant_id,
        db=db,
        clearance=clearance,
    )
    columns = list(source.columns or [])
    if not governance.is_empty:
        col_sources, query_tables, _ = map_output_columns(
            source.sql or "", engine=engine
        )
        # column_origins: a renamed value is masked by its source column (2026-10-18).
        rows, _ = mask_rows(
            columns,
            rows,
            governance,
            column_sources=col_sources,
            query_tables=query_tables,
            column_origins=map_output_origins(source.sql or "", engine=engine),
        )

    latest = (
        await db.execute(
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id == conv_uuid,
                ChatMessage.role == "assistant",
                ChatMessage.rows.is_not(None),
                ChatMessage.error_message.is_(None),
            )
            .order_by(ChatMessage.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    visualization = choose_visualization(
        source.visualization,
        source.created_at,
        latest.visualization if latest else None,
        latest.created_at if latest else None,
        bool(latest and latest.sql),
    )

    question = ""
    if source.query_id is not None:
        hist = await db.get(NLQueryHistory, source.query_id)
        if hist is not None and hist.tenant_id == tenant_id:
            question = hist.question or ""

    return ReuseOutcome(
        {
            "question": question or (source.content or "")[:120],
            "narrative": source.content or "",
            "columns": columns,
            "rows": rows,
            "row_count": source.row_count or len(rows),
            "visualization": visualization,
            "sql": source.sql or "",
            # For the in-memory follow-up path (inmemory_result.py): the dialect
            # the stored SQL is written in, and the columns redacted for this caller.
            "engine": engine,
            "schema_name": schema_name,
        }
    )
