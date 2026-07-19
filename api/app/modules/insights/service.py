"""
app/modules/insights/service.py

M4 — Create Insight / US 111863: Insight Data Model, Persistence & Save
from Chat Query; US 111864: Insight List View & Chart Renderer.

PERMISSIONS: every function that touches a specific datasource's insight
accepts an `allowed_datasources: set[str] | None` parameter — the same
value app/core/guards.py's get_allowed_datasources() returns, computed by
the router from the caller's feat:{name}:read client roles. None means
unrestricted (admin bypass, or dev mode). This mirrors
app/modules/datasources/service.py's list_datasources() exactly: an insight
is a saved snapshot OF a specific datasource's data, so the same fine-grained
ABAC that gates live queries against that datasource also gates insights
saved from it — otherwise revoking a user's feat:{name}:read role would
still leave them able to view/re-run everything they'd previously saved
from it, which defeats the point of revoking access.
"""
from __future__ import annotations

import logging
import uuid
from typing import Optional

from sqlalchemy import delete as sa_delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.datasource import Datasource
from app.db.models.insight import Insight
from app.modules.insights.schemas import InsightCreatePayload, ResultSnapshot
from app.modules.nl_query.sql_validator import validate_sql

logger = logging.getLogger(__name__)

# A saved insight stores a PREVIEW snapshot of its result, not the full
# result set — re-running (POST /{id}/rerun) always re-executes the SQL
# for a complete, fresh answer (bounded by the normal
# settings.nl_query_max_result_rows cap). Keeping the persisted snapshot
# small keeps the insights table cheap to list/scan even with thousands of
# saved insights.
MAX_SNAPSHOT_ROWS = 500


def _parse_uuid(value: str, field: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"Invalid {field}: {value!r}")


def _trim_snapshot(snapshot: ResultSnapshot) -> dict:
    rows = snapshot.rows[:MAX_SNAPSHOT_ROWS]
    return {
        "columns":       snapshot.columns,
        "rows":          rows,
        "row_count":     snapshot.row_count,
        "visualization": snapshot.visualization,
        # Lets the viewer show "showing 500 of 4,213 rows — re-run for the
        # full result" instead of silently truncating.
        "snapshot_truncated": len(snapshot.rows) > MAX_SNAPSHOT_ROWS,
    }


def _check_datasource_allowed(
    ds_name: Optional[str], allowed_datasources: Optional[set[str]],
) -> None:
    """
    Raises PermissionError unless the caller holds feat:{ds_name}:read (or
    is unrestricted). Mirrors annotations/router.py's _require_table_access
    pattern — same idea (a fine-grained resource check layered on top of
    the base auth dependency), just checked in the service layer here since
    insights don't have a single obvious router-layer choke point the way
    annotations' per-table routes do (list_insights spans many datasources
    at once).
    """
    if allowed_datasources is None:
        return  # unrestricted (admin bypass / dev mode)
    if ds_name is None or ds_name not in allowed_datasources:
        raise PermissionError(
            "You don't have permission to access insights for this datasource."
        )


async def create_insight(
    payload:             InsightCreatePayload,
    tenant_id:            str,
    user_id:              str,
    db:                    AsyncSession,
    allowed_datasources:  Optional[set[str]] = None,
) -> dict:
    ds_engine, ds_name = await _get_datasource_engine_and_name(
        payload.datasource_id, tenant_id, db,
    )
    _check_datasource_allowed(ds_name, allowed_datasources)

    # Defense in depth: the SQL already ran once (in the chat pipeline) to
    # produce the result being saved, but re-validate here too — this
    # endpoint is a plain REST POST, callable directly (e.g. via the API/SDK
    # in M11) without going through the chat pipeline's own
    # safety_validator node, so a malicious or buggy direct caller
    # shouldn't be able to persist (and later re-run, see rerun_insight
    # below) a write statement under the guise of an "insight".
    validation = validate_sql(payload.sql, engine=ds_engine or "postgresql")
    if not validation.is_valid:
        raise ValueError(f"Refusing to save insight: {validation.error}")

    row = Insight(
        tenant_id=tenant_id,
        user_id=user_id,
        title=payload.title.strip(),
        nl_query=payload.nl_query,
        sql=validation.sql,
        datasource_id=_parse_uuid(payload.datasource_id, "datasource_id"),
        schema_name=payload.schema_name,
        chart_type=payload.chart_type or "data_table",
        result_schema=_trim_snapshot(payload.result_schema),
        source_conversation_id=(
            _parse_uuid(payload.source_conversation_id, "source_conversation_id")
            if payload.source_conversation_id else None
        ),
        source_message_id=(
            _parse_uuid(payload.source_message_id, "source_message_id")
            if payload.source_message_id else None
        ),
    )
    db.add(row)
    await db.flush()
    return await get_insight(str(row.id), tenant_id, db, allowed_datasources)


async def list_insights(
    tenant_id:            str,
    user_id:              str,
    limit:                 int,
    offset:                int,
    db:                    AsyncSession,
    allowed_datasources:  Optional[set[str]] = None,
) -> dict:
    """
    allowed_datasources filters the list to only datasources the caller
    CURRENTLY has feat:{name}:read for — applied at the SQL level (not
    post-query in Python) so `total`/pagination stay correct even when it
    excludes rows. An insight saved from a datasource whose access was
    since revoked simply stops appearing here (it isn't deleted — regaining
    the role makes it visible again).
    """
    where_clauses = [Insight.tenant_id == tenant_id, Insight.user_id == user_id]

    base_stmt = (
        select(Insight, Datasource.name)
        .join(Datasource, Datasource.id == Insight.datasource_id, isouter=True)
        .where(*where_clauses)
    )
    count_stmt = (
        select(func.count())
        .select_from(Insight)
        .join(Datasource, Datasource.id == Insight.datasource_id, isouter=True)
        .where(*where_clauses)
    )
    if allowed_datasources is not None:
        base_stmt = base_stmt.where(Datasource.name.in_(allowed_datasources))
        count_stmt = count_stmt.where(Datasource.name.in_(allowed_datasources))

    total = (await db.execute(count_stmt)).scalar_one()

    rows = (
        await db.execute(
            base_stmt.order_by(Insight.created_at.desc()).limit(limit).offset(offset)
        )
    ).all()

    items = [
        {
            "id":               str(insight.id),
            "title":            insight.title,
            "chart_type":       insight.chart_type,
            "datasource_id":    str(insight.datasource_id),
            "datasource_name":  ds_name,
            "created_at":       insight.created_at.isoformat(),
        }
        for insight, ds_name in rows
    ]
    return {"items": items, "total": int(total), "limit": limit, "offset": offset}


async def get_insight(
    insight_id:           str,
    tenant_id:             str,
    db:                    AsyncSession,
    allowed_datasources:  Optional[set[str]] = None,
) -> dict:
    ins_uuid = _parse_uuid(insight_id, "insight_id")
    stmt = (
        select(Insight, Datasource.name)
        .join(Datasource, Datasource.id == Insight.datasource_id, isouter=True)
        .where(Insight.id == ins_uuid, Insight.tenant_id == tenant_id)
    )
    result = (await db.execute(stmt)).first()
    if result is None:
        raise ValueError(f"Insight {insight_id!r} not found")
    insight, ds_name = result
    _check_datasource_allowed(ds_name, allowed_datasources)
    return _to_detail_dict(insight, ds_name)


async def delete_insight(insight_id: str, tenant_id: str, db: AsyncSession) -> bool:
    # No datasource-access check here on purpose — an insight is the user's
    # OWN saved artifact (already scoped to tenant_id + implicitly to the
    # owning user via the router), so they can always remove their own
    # reference to it even if their access to the underlying datasource was
    # since revoked. Access to VIEW or RE-RUN it is what's gated, not
    # cleanup.
    ins_uuid = _parse_uuid(insight_id, "insight_id")
    result = await db.execute(
        sa_delete(Insight).where(Insight.id == ins_uuid, Insight.tenant_id == tenant_id)
    )
    return result.rowcount > 0


async def rerun_insight(
    insight_id:           str,
    tenant_id:             str,
    db:                    AsyncSession,
    allowed_datasources:  Optional[set[str]] = None,
) -> dict:
    """
    Re-executes the insight's saved SQL against the LIVE datasource (US
    111864's "Re-run button re-executes the saved SQL and refreshes the
    result") and overwrites the stored snapshot with the fresh copy, so the
    next plain GET reflects the latest data too.
    """
    from app.modules.datasources.service import get_datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql

    ins_uuid = _parse_uuid(insight_id, "insight_id")
    row = (
        await db.execute(
            select(Insight).where(Insight.id == ins_uuid, Insight.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise ValueError(f"Insight {insight_id!r} not found")

    # Re-validate access AND SQL safety on every re-run too, not just at
    # save time — a user's feat:{name}:read role can be revoked at any
    # point after an insight was saved, and a datasource could in principle
    # be re-pointed at a different database by delete+recreate under the
    # same name between saves. Both checks are cheap; skipping either would
    # leave a real gap.
    ds_engine, ds_name = await _get_datasource_engine_and_name(
        str(row.datasource_id), tenant_id, db,
    )
    _check_datasource_allowed(ds_name, allowed_datasources)

    validation = validate_sql(row.sql, engine=ds_engine or "postgresql")
    if not validation.is_valid:
        raise ValueError(f"Refusing to re-run insight: {validation.error}")

    config = await get_datasource_runtime_config(
        datasource_id=str(row.datasource_id), tenant_id=tenant_id, db=db,
    )
    if row.schema_name:
        config["schema_name"] = row.schema_name

    exec_result = await execute_sql(config=config, sql=validation.sql)

    snapshot = ResultSnapshot(
        columns=exec_result["columns"],
        rows=exec_result["rows"],
        row_count=exec_result["row_count"],
        # A re-run keeps whatever visualization spec was saved originally —
        # re-deriving a fresh chart spec from a raw result set is the
        # chat pipeline's job (the `visualization` agent node), not this
        # endpoint's; only the underlying data refreshes.
        visualization=(row.result_schema or {}).get("visualization"),
    )
    row.result_schema = _trim_snapshot(snapshot)
    await db.flush()

    return {
        "id":            str(row.id),
        "result_schema": row.result_schema,
        "exec_ms":       exec_result["exec_ms"],
    }


async def _get_datasource_engine_and_name(
    datasource_id: str, tenant_id: str, db: AsyncSession,
) -> tuple[Optional[str], Optional[str]]:
    try:
        ds_uuid = _parse_uuid(datasource_id, "datasource_id")
    except ValueError:
        return None, None
    result = await db.execute(
        select(Datasource.engine, Datasource.name).where(
            Datasource.id == ds_uuid, Datasource.tenant_id == tenant_id,
        )
    )
    row = result.first()
    return (row[0], row[1]) if row else (None, None)


def _to_detail_dict(insight: Insight, ds_name: Optional[str]) -> dict:
    return {
        "id":               str(insight.id),
        "tenant_id":        insight.tenant_id,
        "user_id":          insight.user_id,
        "title":            insight.title,
        "nl_query":         insight.nl_query,
        "sql":              insight.sql,
        "datasource_id":    str(insight.datasource_id),
        "datasource_name":  ds_name,
        "schema_name":      insight.schema_name,
        "chart_type":       insight.chart_type,
        "result_schema":    insight.result_schema,
        "created_at":       insight.created_at.isoformat(),
        "updated_at":       insight.updated_at.isoformat(),
    }
