"""
app/core/keycloak_roles.py
─────────────────────────────
Derives Keycloak client roles from the metadata DB's registered datasources
by connecting to each one and LIVE-introspecting its own default_schema (the
same schema-scoped browse() the Object Browser tree UI uses) — not gated on
M2 annotations, so a freshly-registered, never-annotated datasource still
gets full role coverage.

Deliberately NOT discover_schema() (the unscoped, whole-instance variant M1's
GET /datasources/{id}/schema uses) — for Oracle especially, that returns
every table/view visible to the connecting DB user across ALL schemas,
including thousands of engine-internal tables (Oracle Text, XDB, Resource
Manager, the unified audit trail, ...). Scoping to default_schema is what
keeps table:{table_name}:read meaning "a table this datasource's own schema
actually has."

Role formats
────────────
  table:{table_name}:read       — one per distinct table name found in an
                                   included datasource's default_schema
  feat:{datasource_name}:read   — one per successfully-introspected
                                   datasource (matches this app's existing
                                   feat:<resource>:<action> convention — see
                                   app/core/guards.py)

Three call sites share this module so the logic never drifts between them:
  - app/main.py's lifespan()                    — full sync, automatic,
                                                    best-effort, every startup
  - datasources/router.py's create_datasource() — single-datasource sync,
                                                    fired right after a new
                                                    datasource is registered
  - api/scripts/publish_keycloak_roles.py       — manual CLI run (dry-run/apply)

Auth
────
Uses a SEPARATE realm-admin account (settings.keycloak_admin_*) to call the
Admin REST API — NOT the InsightX client's own OAuth credentials, which have
no realm-management permissions. See .env.example.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.db.models.datasource import Datasource
from app.db.session import AsyncSessionLocal

logger = logging.getLogger(__name__)


@dataclass
class RoleSyncResult:
    wanted:          int = 0
    already_existed: int = 0
    to_create:       list[str] = field(default_factory=list)  # missing roles (populated even in dry runs)
    created:         list[str] = field(default_factory=list)  # subset actually created this call
    collisions:      dict[str, list[str]] = field(default_factory=dict)
    failures:        list[tuple[str, str]] = field(default_factory=list)  # (datasource_name, error)
    skipped_reason:  str | None = None  # set when the sync didn't run at all (e.g. not configured)


def _parse_exclude_list(raw: str) -> set[str]:
    return {name.strip() for name in raw.split(",") if name.strip()}


_BROWSE_PAGE_SIZE = 200


async def _fetch_role_sources(
    exclude: set[str], only_datasource_id: str | None,
) -> tuple[dict[str, list[str]], set[str], list[tuple[str, str]]]:
    """
    Live-connects to every included, registered datasource and introspects
    ONLY its own default_schema (via the same schema_name-scoped browse()
    used by the Object Browser's tree UI) — NOT discover_schema(), which
    returns every table/view visible to the connecting DB user across the
    ENTIRE instance. For Oracle in particular that includes thousands of
    engine-internal tables (Oracle Text's DR$*, XDB's XDB$*, Resource
    Manager's WLM_*, the unified audit trail AUD$UNIFIED, etc.) — none of
    which are "this datasource's tables" in any meaningful sense.

    Datasources with no default_schema configured are skipped (recorded in
    `failures`) rather than guessed at, since there'd be no safe scope to
    introspect.

    Returns:
      - table_name -> [datasource names it came from]  (for collision reporting)
      - {names of datasources successfully introspected}
      - [(datasource name, error message)] for datasources that couldn't be
        reached/introspected (inactive, connection failure, no default_schema,
        unsupported engine, ...) — these don't abort the rest of the sync.
    """
    # Local import: this is orchestration glue over the datasources module,
    # not a dependency core/ should carry at import time.
    from app.modules.datasources.service import get_datasource_runtime_config

    tables: dict[str, list[str]] = defaultdict(list)
    ds_names: set[str] = set()
    failures: list[tuple[str, str]] = []

    async with AsyncSessionLocal() as db:
        query = select(Datasource)
        if only_datasource_id:
            query = query.where(Datasource.id == uuid.UUID(only_datasource_id))
        result = await db.execute(query)
        datasources = list(result.scalars().all())

        for ds in datasources:
            if ds.name in exclude:
                continue
            if not ds.default_schema:
                failures.append((ds.name, "no default_schema configured — nothing safe to scope to"))
                continue
            try:
                config = await get_datasource_runtime_config(str(ds.id), ds.tenant_id, db)
                table_names = await _browse_all_tables(config, ds.default_schema)
            except Exception as exc:
                failures.append((ds.name, str(exc)))
                continue

            ds_names.add(ds.name)
            for table_name in table_names:
                tables[table_name].append(ds.name)

    return tables, ds_names, failures


async def _browse_all_tables(config: dict, schema_name: str) -> list[str]:
    """Pages through browse_schema_tables() and returns every TABLE (not VIEW) name."""
    from app.modules.datasources.schema_inspector import browse_schema_tables

    names: list[str] = []
    offset = 0
    while True:
        page = await browse_schema_tables(config, schema_name, offset=offset, limit=_BROWSE_PAGE_SIZE)
        for obj in page.get("objects", []):
            if obj.get("type") == "TABLE" and obj.get("name"):
                names.append(obj["name"])
        if not page.get("has_more"):
            break
        offset += _BROWSE_PAGE_SIZE

    return names


async def _get_admin_token(client: httpx.AsyncClient) -> str:
    resp = await client.post(
        f"{settings.keycloak_url}/realms/{settings.keycloak_admin_realm}/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id":  settings.keycloak_admin_client_id,
            "username":   settings.keycloak_admin_username,
            "password":   settings.keycloak_admin_password,
        },
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


async def _get_client_uuid(client: httpx.AsyncClient, token: str) -> str:
    resp = await client.get(
        f"{settings.keycloak_url}/admin/realms/{settings.keycloak_realm}/clients",
        params={"clientId": settings.keycloak_client_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    resp.raise_for_status()
    matches = resp.json()
    if not matches:
        raise RuntimeError(
            f"No client '{settings.keycloak_client_id}' found in realm "
            f"'{settings.keycloak_realm}'."
        )
    return matches[0]["id"]


async def _get_existing_role_names(client: httpx.AsyncClient, token: str, client_uuid: str) -> set[str]:
    # max=-1 (Keycloak's "no limit" sentinel) — a fixed page size like 1000
    # would silently under-report once the client has more roles than that,
    # making already-created roles look missing and get re-attempted.
    resp = await client.get(
        f"{settings.keycloak_url}/admin/realms/{settings.keycloak_realm}/clients/{client_uuid}/roles",
        headers={"Authorization": f"Bearer {token}"},
        params={"max": -1},
    )
    resp.raise_for_status()
    return {r["name"] for r in resp.json()}


async def _create_role(
    client: httpx.AsyncClient, token: str, client_uuid: str, name: str, description: str,
) -> None:
    resp = await client.post(
        f"{settings.keycloak_url}/admin/realms/{settings.keycloak_realm}/clients/{client_uuid}/roles",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": name, "description": description},
    )
    resp.raise_for_status()


async def _delete_role(client: httpx.AsyncClient, token: str, client_uuid: str, name: str) -> None:
    # Role names (e.g. "feat:AI DB:read") can contain spaces/colons — quote()
    # so they survive as one path segment instead of breaking the URL.
    resp = await client.delete(
        f"{settings.keycloak_url}/admin/realms/{settings.keycloak_realm}/clients/{client_uuid}/roles/{quote(name, safe='')}",
        headers={"Authorization": f"Bearer {token}"},
    )
    resp.raise_for_status()


@dataclass
class PurgeResult:
    matched:        list[str] = field(default_factory=list)  # roles matching the purge criteria
    deleted:        list[str] = field(default_factory=list)  # subset actually deleted (apply=True only)
    skipped_reason: str | None = None


async def purge_generated_roles(*, apply: bool = False) -> PurgeResult:
    """
    Deletes every role this module could have created: table:*:read
    (exclusively ours — no other code in this app uses that prefix), plus
    feat:*:read specifically (NOT feat:*:view, which is where this app's own
    pre-existing, unrelated feature-gating roles live — e.g. feat:datasource:view,
    feat:dashboard:view. Only feat:{datasource_name}:read roles were ever
    created by sync_keycloak_roles(); nothing else uses that :read suffix).

    Existed for the one-off cleanup after a since-fixed bug in
    _fetch_role_sources() (an earlier version called the unscoped
    discover_schema() instead of a default_schema-scoped browse(), producing
    thousands of bogus Oracle-internal-table roles) — kept as a recovery
    tool in case a future scoping regression needs the same fix.

    dry run (apply=False, the default) only lists what WOULD be deleted.
    """
    if not settings.keycloak_url or not settings.keycloak_admin_username or not settings.keycloak_admin_password:
        return PurgeResult(skipped_reason="Keycloak admin API not configured")

    async with httpx.AsyncClient(timeout=30.0) as client:
        token = await _get_admin_token(client)
        client_uuid = await _get_client_uuid(client, token)
        existing = await _get_existing_role_names(client, token, client_uuid)

        matched = sorted(
            name for name in existing
            if name.startswith("table:") or (name.startswith("feat:") and name.endswith(":read"))
        )
        result = PurgeResult(matched=matched)

        if not apply:
            return result

        for name in matched:
            await _delete_role(client, token, client_uuid, name)
            result.deleted.append(name)

    return result


async def sync_keycloak_roles(
    *, apply: bool = True, extra_exclude: set[str] | None = None,
    only_datasource_id: str | None = None,
) -> RoleSyncResult:
    """
    Computes wanted roles by live-introspecting registered datasources and
    (if apply=True) creates any that don't exist yet on the InsightX
    Keycloak client.

    only_datasource_id: scope introspection to a single datasource (used
    right after a new one is registered) instead of every registered
    datasource (used by the startup sync and the manual script).

    Never raises for expected "not configured" states (empty KEYCLOAK_URL —
    dev mode — or missing admin credentials) — returns a result with
    `skipped_reason` set instead, so callers can log-and-continue rather
    than crash. Genuine Keycloak API failures (bad credentials, network
    error, wrong realm) DO raise — those indicate misconfiguration worth
    surfacing loudly, not silently swallowing. Per-datasource introspection
    failures (unreachable DB, inactive, unsupported engine) do NOT raise —
    they're collected in `failures` and the rest of the sync proceeds.
    """
    exclude = _parse_exclude_list(settings.keycloak_role_sync_exclude_datasources)
    if extra_exclude:
        exclude |= extra_exclude

    if not settings.keycloak_url:
        return RoleSyncResult(skipped_reason="KEYCLOAK_URL not set (dev mode)")
    if not settings.keycloak_admin_username or not settings.keycloak_admin_password:
        return RoleSyncResult(skipped_reason="KEYCLOAK_ADMIN_USERNAME/PASSWORD not set")

    tables, ds_names, failures = await _fetch_role_sources(exclude, only_datasource_id)
    table_roles = {f"table:{name}:read": name for name in tables}
    datasource_roles = {f"feat:{name}:read": name for name in ds_names}
    wanted = {**table_roles, **datasource_roles}
    collisions = {name: sorted(set(srcs)) for name, srcs in tables.items() if len(set(srcs)) > 1}

    result = RoleSyncResult(wanted=len(wanted), collisions=collisions, failures=failures)

    if not wanted:
        return result

    async with httpx.AsyncClient(timeout=30.0) as client:
        token = await _get_admin_token(client)
        client_uuid = await _get_client_uuid(client, token)
        existing = await _get_existing_role_names(client, token, client_uuid)

        to_create = {name: wanted[name] for name in wanted if name not in existing}
        result.already_existed = len(wanted) - len(to_create)
        result.to_create = sorted(to_create)

        if not apply or not to_create:
            return result

        for name, key in to_create.items():
            description = (
                f"Read access to table '{key}'" if name.startswith("table:")
                else f"Read access to datasource '{key}'"
            )
            await _create_role(client, token, client_uuid, name, description)
            result.created.append(name)

    return result
