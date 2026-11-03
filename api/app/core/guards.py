# api/app/core/guards.py
#
# FastAPI dependency factory for role-based access control.
#
# Pattern from the project guide:
#   Depends(require_role("feat:datasource:create"))
#
# The factory returns a dependency that:
#   1. Resolves the current user (from cookie or Bearer header via get_current_user)
#   2. Checks whether the user holds the required role
#   3. Raises 403 if not — the route handler is never reached
#   4. Returns the current_user dict so the route can read claims (tenant_id, id, etc.)
#
# Admins (insightx-admin realm role) bypass all role checks.

from typing import Callable

from fastapi import Depends, HTTPException, status

from app.core.security import get_current_user

from app.core.clearance import (
    COLUMN_LEVEL_CONFIDENTIAL,
    COLUMN_LEVEL_RESTRICTED,
    Clearance,
    column_clearance_role,
)


def require_role(role: str) -> Callable:
    """
    Return a FastAPI dependency that enforces a single role.

    Usage:
        @router.post("/")
        async def create(..., current_user: dict = Depends(require_role("feat:datasource:create"))):
            ...

    Adding a new guarded operation = one Depends() call. Nothing else changes.
    """
    def _checker(current_user: dict = Depends(get_current_user)) -> dict:
        realm_roles:  list[str] = current_user.get("roles", [])
        client_roles: list[str] = current_user.get("client_roles", [])

        # insightx-admin (realm role) bypasses all feature-level checks
        if "insightx-admin" in realm_roles:
            return current_user

        if role not in client_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to perform this action. "
                       "Please contact your administrator.",
            )
        return current_user

    # Give the inner function a unique name so FastAPI generates distinct dependency keys
    _checker.__name__ = f"require_role_{role.replace(':', '_')}"
    return _checker


# ── Fine-grained, per-resource permission sets ──────────────────────────────
#
# Unlike require_role() (all-or-nothing per operation), these derive the SET
# of resource names a user may act on from their client_roles — used to
# filter query results / candidate lists rather than reject a whole request.
#
# feat:{datasource_name}:read                 — which datasources a user may
#                                               see/use at all.
# {datasource_name}:table:{table_name}:read   — which tables WITHIN a specific
#                                               datasource a user's queries may
#                                               touch. Datasource-SCOPED: the
#                                               same table name in two different
#                                               datasources is two distinct
#                                               grants, so a grant on one never
#                                               leaks access to the other.
#
# Roles are provisioned automatically by app/core/keycloak_roles.py.

def _parse_role(role: str) -> tuple[str, str, str] | None:
    """Split "prefix:name:permission" into its 3 parts, or None if malformed."""
    parts = role.split(":")
    if len(parts) != 3:
        return None
    return parts[0], parts[1], parts[2]


def _allowed_names(current_user: dict, prefix: str) -> set[str] | None:
    """
    Returns the set of resource names granted via "{prefix}:{name}:read"
    client roles, or None if the user is unrestricted (same insightx-admin
    bypass require_role() uses — an empty set would incorrectly mean "no
    access to anything," so "no restriction" needs its own sentinel).
    """
    if "insightx-admin" in current_user.get("roles", []):
        return None

    names: set[str] = set()
    for role in current_user.get("client_roles", []):
        parsed = _parse_role(role)
        if parsed and parsed[0] == prefix and parsed[2] == "read":
            names.add(parsed[1])
    return names


def get_allowed_datasources(current_user: dict) -> set[str] | None:
    """Datasource names this user may see/use — None means unrestricted."""
    return _allowed_names(current_user, "feat")


def get_allowed_tables(current_user: dict, datasource_name: str | None) -> set[str] | None:
    """
    Table names WITHIN ``datasource_name`` this user's queries may touch,
    derived from ``{datasource_name}:table:{table_name}:read`` client roles.

    The datasource is scoped FIRST — its name forms the role prefix — and only
    then the table, so a grant on ``customers`` in datasource "ekyc" can never
    authorise a ``customers`` table in a different datasource.

    Returns:
      None      — unrestricted (insightx-admin bypass).
      set()     — restricted, but the user holds no table grant in THIS
                  datasource → deny all its tables. A falsy ``datasource_name``
                  (unknown/unresolved datasource) also yields set() for
                  non-admins, i.e. deny-by-default.
      {names…}  — exactly those tables are permitted.

    Prefix matching (rather than ``split(':')``) is used deliberately so that
    datasource names containing spaces or colons still scope correctly.
    """
    if "insightx-admin" in current_user.get("roles", []):
        return None

    if not datasource_name:
        return set()

    prefix = f"{datasource_name}:table:"
    suffix = ":read"
    names: set[str] = set()
    for role in current_user.get("client_roles", []):
        if role.startswith(prefix) and role.endswith(suffix):
            table_name = role[len(prefix):-len(suffix)]
            if table_name:
                names.add(table_name)
    return names


# ─────────────────────────────────────────────────────────────────────────────
# Data clearance (column-level governance)
# ─────────────────────────────────────────────────────────────────────────────
#
# Everything above answers "may this caller REACH this resource". Clearance
# answers "may this caller read the columns classified sensitive" in ONE
# datasource, from two per-datasource roles (see app/core/clearance.py):
#
#   {datasource_name}:column:confidential:read  -> confidential/PII values unmasked
#   {datasource_name}:column:restricted:read    -> restricted columns usable and readable
#
# insightx-admin gets full clearance, the same bypass the table roles above
# have (product decision, 2026-11-01). Both roles are created automatically by
# keycloak_roles.py for every datasource, so an admin only has to assign them.


def get_data_clearance(current_user: dict | None, datasource_name: str | None) -> Clearance:
    """
    Resolve the caller's data clearance WITHIN ``datasource_name``.

    The datasource is required (not optional) on purpose: clearance is
    datasource-scoped, and a caller that forgot to pass it would otherwise get
    whatever a default implied. An unknown datasource name yields no clearance.

    A None or role-less caller gets NO clearance. That is the opposite default
    from get_allowed_tables, where None means unrestricted, and the asymmetry is
    intentional: an absent identity — an external API key, which carries no
    Keycloak roles at all — must never widen what is visible.
    """
    user = current_user or {}
    if "insightx-admin" in (user.get("roles") or []):
        return Clearance.full()
    if not datasource_name:
        return Clearance.none()
    client_roles = set(user.get("client_roles") or [])
    return Clearance(
        confidential=column_clearance_role(datasource_name, COLUMN_LEVEL_CONFIDENTIAL) in client_roles,
        restricted=column_clearance_role(datasource_name, COLUMN_LEVEL_RESTRICTED) in client_roles,
    )
