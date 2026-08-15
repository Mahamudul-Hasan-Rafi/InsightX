"""
api/scripts/publish_keycloak_roles.py
───────────────────────────────────────
CLI wrapper around app.core.keycloak_roles.sync_keycloak_roles() — the same
logic app/main.py's lifespan() now runs automatically (best-effort,
non-blocking) on every app startup. Use this script to preview a sync (dry
run) or force one manually, and to exclude specific datasources ad hoc
without touching KEYCLOAK_ROLE_SYNC_EXCLUDE_DATASOURCES in .env.

Role formats: {datasource_name}:table:{table_name}:read (datasource-scoped),
feat:{datasource_name}:read — see app/core/keycloak_roles.py's docstring for
the full explanation. (Legacy flat table:{table_name}:read roles are also
matched by --purge so a purge+resync migrates cleanly to the new naming.)

Safety
──────
Dry run by default. Pass --apply to actually create roles. Existing roles
are fetched first and skipped (idempotent — safe to re-run after new
tables/datasources are added).

Usage:
    .venv/Scripts/python.exe scripts/publish_keycloak_roles.py
    .venv/Scripts/python.exe scripts/publish_keycloak_roles.py --apply
    .venv/Scripts/python.exe scripts/publish_keycloak_roles.py --exclude-datasource "InsightX DB" --apply

    # Recovery: delete every table:*:read and feat:{datasource}:read role
    # (never touches feat:*:view roles — this app's own unrelated
    # feature-gating roles) before resyncing. See purge_generated_roles()'s
    # docstring for why this exists.
    .venv/Scripts/python.exe scripts/publish_keycloak_roles.py --purge
    .venv/Scripts/python.exe scripts/publish_keycloak_roles.py --purge --apply
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.keycloak_roles import purge_generated_roles, sync_keycloak_roles


async def _purge(apply: bool) -> None:
    result = await purge_generated_roles(apply=apply)

    if result.skipped_reason:
        print(f"Skipped: {result.skipped_reason}")
        return

    print(f"{len(result.matched)} role(s) match the purge criteria (table:*:read, feat:*:read):\n")
    for name in result.matched:
        print(f"   {name}")

    if not apply:
        print("\nDry run — no changes made. Re-run with --purge --apply to delete these roles.")
    else:
        print(f"\nDeleted {len(result.deleted)} role(s).")


async def main(apply: bool, exclude_datasources: list[str]) -> None:
    result = await sync_keycloak_roles(apply=apply, extra_exclude=set(exclude_datasources))

    if result.skipped_reason:
        print(f"Skipped: {result.skipped_reason}")
        return

    if result.failures:
        print("Datasources that could not be introspected (skipped):")
        for name, error in result.failures:
            print(f"   {name}: {error}")
        print()

    if result.collisions:
        print("WARNING: table-name collisions (shared role across multiple datasources):")
        for name, srcs in result.collisions.items():
            print(f"   table:{name}:read  <-  {', '.join(srcs)}")
        print()

    print(f"{result.wanted} role(s) wanted, {result.already_existed} already exist on the client.")
    print(f"{len(result.to_create)} role(s) {'created:' if apply else 'would be created (dry run):'}\n")
    for name in result.to_create:
        print(f"   {name}")

    # Legacy prune (obsolete flat table:*:read roles). Computed even in dry run.
    if result.legacy_to_delete:
        verb = "Deleted" if apply else "Would delete"
        print(f"\n{verb} {len(result.legacy_to_delete)} legacy 'table:*:read' role(s)"
              " (superseded by datasource-scoped roles):\n")
        for name in result.legacy_to_delete:
            print(f"   {name}")
        if not apply:
            print("\n   ⚠ Deleting these also unassigns them from users. If you need to")
            print("     carry grants over, run scripts/migrate_table_roles.py first.")

    if not apply:
        print("\nDry run — no changes made. Re-run with --apply to create/prune these roles.")
    else:
        print(f"\nDone — created {len(result.created)} role(s), deleted {len(result.deleted_legacy)} legacy role(s).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Actually create (or, with --purge, delete) roles (default: dry run).")
    parser.add_argument("--purge", action="store_true", help="Delete generated roles instead of creating them.")
    parser.add_argument(
        "--exclude-datasource", action="append", default=[], dest="exclude_datasources",
        metavar="NAME",
        help="Datasource name to exclude (repeatable; added on top of KEYCLOAK_ROLE_SYNC_EXCLUDE_DATASOURCES).",
    )
    args = parser.parse_args()
    if args.purge:
        asyncio.run(_purge(apply=args.apply))
    else:
        asyncio.run(main(apply=args.apply, exclude_datasources=args.exclude_datasources))
