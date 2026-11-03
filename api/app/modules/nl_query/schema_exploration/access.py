"""
schema_exploration/access.py
─────────────────────────────
The caller's access scope for one `@schema-exploration` request — resolved
ONCE and reused by every step (retrieval, graph, context, validator).

This module adds NO access logic of its own. Every decision is made by the
existing M10 helpers in app/core/guards.py and app/modules/nl_query/
column_governance.py — the same functions the NL-to-SQL pipeline calls:

    get_allowed_datasources(user)      feat:{datasource_name}:read
    get_allowed_tables(user, ds_name)  {datasource_name}:table:{table}:read
    get_data_clearance(user, ds_name)  datasource-scoped column clearance
    hide_restricted_columns(clearance) the layer-1 SQL predicate decision

What this module does is package their answers into one frozen object and
expose them in the two forms the pipeline needs: a SQL predicate fragment
(so the filter is applied INSIDE every retrieval query, and top_k fills with
accessible rows instead of being post-filtered down to nothing) and a Python
predicate (so the graph walk and the validator can re-check the same rule).

Two deliberate differences from how the SQL pipeline applies the same grants
— both are gaps that were found during discovery and must NOT be copied:

  1. The datasource grant is enforced. Chat enforces datasource access only
     indirectly (no table grants inside a datasource -> nothing selected),
     which suffices for a query but not for a mode whose output IS the table
     list. Here a missing feat:{ds}:read refuses the request outright.
  2. Table names are compared case-INSENSITIVELY. Retrieval's
     `table_name = ANY(:allowed)` is exact-case while sql_validator's
     find_unauthorized_tables — the authoritative gate — is case-insensitive;
     Keycloak roles are published from a live browse (uppercase on Oracle)
     and the annotation rows may not agree. Matching the validator means a
     grant can never silently drop a table the user is entitled to.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clearance import Clearance
from app.core.guards import (
    get_allowed_datasources,
    get_allowed_tables,
    get_data_clearance,
)
from app.modules.nl_query.column_governance import hide_restricted_columns


@dataclass(frozen=True)
class AccessScope:
    """Everything the pipeline may know about what this caller can see."""

    datasource_id:      str
    datasource_name:    Optional[str]
    # True when feat:{datasource_name}:read is held (or the caller is admin).
    datasource_allowed: bool
    # None = unrestricted (admin). Otherwise the exact grant set, original case.
    allowed_tables:     Optional[frozenset[str]]
    # Uppercased copy for the SQL predicate and Python checks.
    allowed_upper:      Optional[frozenset[str]]
    clearance:          Clearance
    # Whether `restricted` columns must be hidden (no data:restricted:read).
    hide_restricted:    bool

    # ── Python-side checks ──────────────────────────────────────────────────
    def table_allowed(self, table_name: str) -> bool:
        """Case-insensitive table check — None grants mean unrestricted."""
        if not self.datasource_allowed:
            return False
        if self.allowed_upper is None:
            return True
        return (table_name or "").upper() in self.allowed_upper

    # ── SQL-side checks ─────────────────────────────────────────────────────
    def table_predicate(self, column_expr: str) -> str:
        """
        SQL fragment restricting `column_expr` (e.g. "ca.table_name") to the
        grant set — "" when unrestricted. Always paired with sql_params().
        """
        if self.allowed_upper is None:
            return ""
        return f" AND UPPER({column_expr}) = ANY(:allowed_upper)"

    def restricted_predicate(self, column_expr: str = "sensitivity_tag") -> str:
        """
        The layer-1 column-governance predicate, verbatim from
        context_builder: restricted columns are excluded unless the caller
        holds data:restricted:read. Bound via :hide_restricted in sql_params().
        """
        return f" AND (NOT :hide_restricted OR {column_expr} IS DISTINCT FROM 'restricted')"

    def sql_params(self) -> dict[str, Any]:
        params: dict[str, Any] = {"hide_restricted": self.hide_restricted}
        if self.allowed_upper is not None:
            params["allowed_upper"] = sorted(self.allowed_upper)
        return params


def _build(
    *,
    datasource_id: str,
    datasource_name: Optional[str],
    allowed_datasources: Optional[set[str]],
    allowed_tables: Optional[set[str]],
    clearance: Clearance,
) -> AccessScope:
    # feat:{ds}:read — None means unrestricted. A datasource whose name could
    # not be resolved is treated as not granted for non-admins (deny by
    # default, the same posture get_allowed_tables takes for a falsy name).
    if allowed_datasources is None:
        ds_ok = True
    else:
        ds_ok = bool(datasource_name) and datasource_name in allowed_datasources
    tables = frozenset(allowed_tables) if allowed_tables is not None else None
    return AccessScope(
        datasource_id=datasource_id,
        datasource_name=datasource_name,
        datasource_allowed=ds_ok,
        allowed_tables=tables,
        allowed_upper=frozenset(t.upper() for t in tables) if tables is not None else None,
        clearance=clearance,
        hide_restricted=hide_restricted_columns(clearance),
    )


def resolve_scope_for_user(
    current_user: dict[str, Any],
    *,
    datasource_id: str,
    datasource_name: Optional[str],
) -> AccessScope:
    """
    Build the scope straight from a Keycloak identity, using only the
    existing guards. For callers that hold the user dict (REST, tests).
    """
    return _build(
        datasource_id=datasource_id,
        datasource_name=datasource_name,
        allowed_datasources=get_allowed_datasources(current_user),
        allowed_tables=get_allowed_tables(current_user, datasource_name),
        clearance=get_data_clearance(current_user, datasource_name),
    )


def scope_from_state(state: dict[str, Any], *, datasource_name: Optional[str]) -> AccessScope:
    """
    Build the scope from graph state, whose `allowed_tables`,
    `allowed_datasources` and `clearance` were put there by the socket/REST
    layer from the very same guards (see chat/socket_handlers.py and
    nl_query/service.py::_initial_state).
    """
    allowed_tables = state.get("allowed_tables")
    allowed_ds = state.get("allowed_datasources")
    return _build(
        datasource_id=str(state.get("datasource_id", "")),
        datasource_name=datasource_name,
        allowed_datasources=set(allowed_ds) if allowed_ds is not None else None,
        allowed_tables=set(allowed_tables) if allowed_tables is not None else None,
        clearance=Clearance.from_state(state),
    )


async def lookup_datasource_name(datasource_id: str, tenant_id: str, db: AsyncSession) -> Optional[str]:
    """
    The datasource's NAME (the key Keycloak roles are built from), from the
    metadata DB. A one-line SELECT here rather than
    datasources.service.get_datasource_name on purpose: that module imports
    the connection pool at import time, and this package must stay free of
    any path to a target database (see the package docstring).

    A failure reads as "not found", which denies a non-admin. It runs in a
    savepoint because swallowing a SQL error is not enough on PostgreSQL: the
    transaction stays aborted until rolled back, and every later read on this
    session would fail too.
    """
    try:
        async with db.begin_nested():
            row = await db.execute(
                text("SELECT name FROM datasources WHERE id = CAST(:id AS uuid) AND tenant_id = :tid"),
                {"id": datasource_id, "tid": tenant_id},
            )
            first = row.first()
    except Exception:
        return None
    return first[0] if first else None
