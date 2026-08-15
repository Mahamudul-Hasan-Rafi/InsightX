"""
api/scripts/migrate_table_roles.py
──────────────────────────────────
One-off migration helper: re-assign users from the LEGACY flat client roles
    table:{table_name}:read
to the new DATASOURCE-SCOPED roles
    {datasource_name}:table:{table_name}:read

introduced alongside app/core/guards.py::get_allowed_tables(current_user, datasource_name).

WHY A HELPER (and why it asks you to name datasources)
──────────────────────────────────────────────────────
The legacy flat role `table:customers:read` never recorded WHICH datasource's
`customers` table it referred to — that ambiguity is exactly what the new
scheme fixes. So this migration cannot be fully automatic: YOU tell it which
datasource(s) each user's table grants should apply to, via --datasource.

Anti-over-grant guarantees (by construction):
  * At least one --datasource is REQUIRED; with none, the script refuses to run.
  * A user is only ever granted `{ds}:table:{table}:read` for a --datasource you
    named AND only if that role actually EXISTS (i.e. that datasource really has
    that table). Tables that don't exist in a named datasource are skipped and
    reported — never invented.
  * It never removes the old roles (use publish_keycloak_roles.py --purge for
    that, AFTER you've verified the new assignments).

WORKFLOW
────────
  1. Ensure the new roles exist first:
        python scripts/publish_keycloak_roles.py --apply
  2. Dry-run this migration for the datasource(s) you're mapping into:
        python scripts/migrate_table_roles.py --datasource ekyc
        python scripts/migrate_table_roles.py --datasource ekyc --datasource sales
     Review the printed plan carefully.
  3. Apply it:
        python scripts/migrate_table_roles.py --datasource ekyc --apply
  4. Verify users can access what they should, then purge the legacy roles:
        python scripts/publish_keycloak_roles.py --purge --apply

Options:
  --datasource NAME        Datasource to scope re-assignment into. REQUIRED,
                           repeatable. Only tables that exist in this datasource
                           are granted.
  --apply                  Actually assign roles (default: dry run).
  --only-user USERNAME     Limit to specific user(s). Repeatable. Default: all
                           users holding a legacy table role.
  --no-datasource-role     Do NOT also grant feat:{datasource}:read. By default,
                           a user migrated into a datasource also receives that
                           datasource's read role (table access is meaningless
                           without it).

Auth: uses the same realm-admin account as keycloak_roles.py (settings.keycloak_admin_*).
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from urllib.parse import quote

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import settings
from app.core.keycloak_roles import _get_admin_token, _get_client_uuid

_KC = settings.keycloak_url
_REALM = settings.keycloak_realm
_USERS_PAGE = 100


def _hdr(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _get_client_roles(client: httpx.AsyncClient, token: str, cid: str) -> list[dict]:
    resp = await client.get(
        f"{_KC}/admin/realms/{_REALM}/clients/{cid}/roles",
        headers=_hdr(token), params={"max": -1},
    )
    resp.raise_for_status()
    return resp.json()


async def _users_with_role(client: httpx.AsyncClient, token: str, cid: str, role_name: str) -> list[dict]:
    users: list[dict] = []
    first = 0
    while True:
        resp = await client.get(
            f"{_KC}/admin/realms/{_REALM}/clients/{cid}/roles/{quote(role_name, safe='')}/users",
            headers=_hdr(token), params={"first": first, "max": _USERS_PAGE},
        )
        resp.raise_for_status()
        batch = resp.json()
        users.extend(batch)
        if len(batch) < _USERS_PAGE:
            break
        first += _USERS_PAGE
    return users


async def _user_client_role_names(client: httpx.AsyncClient, token: str, cid: str, user_id: str) -> set[str]:
    resp = await client.get(
        f"{_KC}/admin/realms/{_REALM}/users/{user_id}/role-mappings/clients/{cid}",
        headers=_hdr(token),
    )
    resp.raise_for_status()
    return {r["name"] for r in resp.json()}


async def _assign_client_roles(client: httpx.AsyncClient, token: str, cid: str, user_id: str, role_reps: list[dict]) -> None:
    # Keycloak treats assigning an already-held role as a no-op, but we compute
    # the delta ourselves anyway so the dry-run report is accurate.
    resp = await client.post(
        f"{_KC}/admin/realms/{_REALM}/users/{user_id}/role-mappings/clients/{cid}",
        headers=_hdr(token), json=role_reps,
    )
    resp.raise_for_status()


def _legacy_table(name: str) -> str | None:
    """Return the table name if `name` is a legacy flat `table:{table}:read`, else None.

    Uses an exact 3-part split so the new 4-part `{ds}:table:{table}:read` roles
    are never misclassified as legacy.
    """
    parts = name.split(":")
    if len(parts) == 3 and parts[0] == "table" and parts[2] == "read":
        return parts[1]
    return None


async def main(datasources: list[str], apply: bool, grant_ds_role: bool, only_users: list[str]) -> None:
    if not settings.keycloak_url or not settings.keycloak_admin_username or not settings.keycloak_admin_password:
        print("Skipped: Keycloak admin API not configured (KEYCLOAK_URL / KEYCLOAK_ADMIN_*).")
        return
    if not datasources:
        print("ERROR: at least one --datasource is required.")
        print("       This is deliberate: without it the script cannot know which")
        print("       datasource a legacy table grant belongs to, so it refuses to run.")
        return

    only = set(only_users or [])
    mode = "APPLY" if apply else "DRY RUN"
    print(f"=== Legacy table-role migration [{mode}] ===")
    print(f"Datasources in scope: {', '.join(datasources)}")
    if only:
        print(f"Restricted to users: {', '.join(sorted(only))}")
    print()

    async with httpx.AsyncClient(timeout=30.0) as client:
        token = await _get_admin_token(client)
        cid = await _get_client_uuid(client, token)
        by_name = {r["name"]: r for r in await _get_client_roles(client, token, cid)}

        legacy = {name: tbl for name in by_name if (tbl := _legacy_table(name)) is not None}
        if not legacy:
            print("No legacy 'table:{table}:read' roles found — nothing to migrate.")
            return

        # Build the per-user grant plan.
        #   plan: user_id -> {"username": str, "reps": {role_name: rep}}
        plan: dict[str, dict] = {}
        missing_targets: set[tuple[str, str]] = set()  # (table, datasource) with no existing new role

        for old_name, table in sorted(legacy.items()):
            holders = await _users_with_role(client, token, cid, old_name)
            for u in holders:
                username = u.get("username", u["id"])
                if only and username not in only:
                    continue
                for ds in datasources:
                    new_name = f"{ds}:table:{table}:read"
                    rep = by_name.get(new_name)
                    if rep is None:
                        missing_targets.add((table, ds))
                        continue
                    entry = plan.setdefault(u["id"], {"username": username, "reps": {}})
                    entry["reps"][new_name] = rep
                    if grant_ds_role:
                        feat_name = f"feat:{ds}:read"
                        feat_rep = by_name.get(feat_name)
                        if feat_rep is not None:
                            entry["reps"][feat_name] = feat_rep

        if not plan:
            print("No users hold a legacy table role that maps to a table in the named datasource(s).")
            if missing_targets:
                _print_missing(missing_targets)
            return

        # Compute the delta vs what each user already has, and (optionally) apply.
        total_new = 0
        for user_id, entry in sorted(plan.items(), key=lambda kv: kv[1]["username"]):
            current = await _user_client_role_names(client, token, cid, user_id)
            to_grant = {name: rep for name, rep in entry["reps"].items() if name not in current}
            if not to_grant:
                print(f"  {entry['username']:<28} already up to date")
                continue
            total_new += len(to_grant)
            verb = "grant" if not apply else "granting"
            print(f"  {entry['username']:<28} {verb}: {', '.join(sorted(to_grant))}")
            if apply:
                await _assign_client_roles(client, token, cid, user_id, list(to_grant.values()))

        print()
        if apply:
            print(f"Applied {total_new} new role assignment(s) across {len(plan)} user(s).")
        else:
            print(f"DRY RUN — would create {total_new} new role assignment(s) across {len(plan)} user(s).")
            print("Re-run with --apply to make these changes.")

        if missing_targets:
            _print_missing(missing_targets)


def _print_missing(missing_targets: set[tuple[str, str]]) -> None:
    print()
    print("Note — these tables have no role in the named datasource(s) and were skipped")
    print("(the datasource does not contain that table, so nothing was granted):")
    for table, ds in sorted(missing_targets):
        print(f"   {ds}: table '{table}'")


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Migrate legacy flat table roles to datasource-scoped roles.")
    p.add_argument("--datasource", action="append", default=[], metavar="NAME",
                   help="Datasource to scope re-assignment into (REQUIRED, repeatable).")
    p.add_argument("--apply", action="store_true", help="Actually assign roles (default: dry run).")
    p.add_argument("--only-user", action="append", default=[], metavar="USERNAME",
                   help="Limit to specific user(s) (repeatable).")
    p.add_argument("--no-datasource-role", action="store_true",
                   help="Do NOT also grant feat:{datasource}:read to migrated users.")
    return p.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    asyncio.run(main(
        datasources=args.datasource,
        apply=args.apply,
        grant_ds_role=not args.no_datasource_role,
        only_users=args.only_user,
    ))
