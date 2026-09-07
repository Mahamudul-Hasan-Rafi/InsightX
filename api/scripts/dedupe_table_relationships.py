"""
api/scripts/dedupe_table_relationships.py
─────────────────────────────────────────
One-time cleanup for duplicate rows in `table_relationships`.

WHY THEY EXIST
──────────────
`sync_discovered_relationships` is DELETE-then-INSERT and, until the advisory
lock was added, ran with no serialisation from a fire-and-forget BackgroundTask.
Two syncs firing together — which React StrictMode's dev double-invoke produced
on every mount of the table browser — each opened their own session, and under
READ COMMITTED neither DELETE could see the other's uncommitted INSERTs, so BOTH
batches survived.

Measured on this deployment: 74 rows for 48 distinct relationships. Every
duplicate is exactly ×2 and every pair was written **10.2 ms apart**, which is
what makes the concurrency explanation certain rather than plausible.

WHY THIS IS SAFE
────────────────
The copies are byte-identical apart from `id` and the timestamps. Verified
before writing this: no case-only variants, no reciprocal A→B / B→A pairs, no
group whose rows disagree on `relationship_type`, `is_discovered` or
`discovery_method`, and the `*_table_annotation_id` soft links agree within
every group. So "keep the oldest, drop the rest" loses nothing.

WHY A SCRIPT AND NOT A MIGRATION
────────────────────────────────
The duplicates are harmless in the query path — `dedup_edges` collapses them
before the prompt and the index queries use SELECT DISTINCT — so this is a
tidy-up, not a correctness fix, and it does not belong in a migration that runs
unattended on every environment. This repo already puts one-time data operations
in `scripts/` (see `backfill_column_types.py`, `clear_baseline_review_flags.py`)
and reserves migrations for schema. Migration 0010 states the principle
directly: a human decides data cleanup.

No unique constraint is added, deliberately. The duplicates were a concurrency
artefact, not a modelling error, and the advisory lock in
`sync_discovered_relationships` plus the existence check in
`create_relationship` stop them at the source. A constraint would additionally
have to decide what to do about legitimately-reversed rows (A→B and B→A are
distinct rows describing one relationship, and FK direction is load-bearing for
the AGE join graph), which is a modelling question this cleanup does not need to
answer.

SAFETY
──────
* Dry run by default. Pass --apply to write.
* Metadata-DB only. No connection to any customer database.
* Keeps the OLDEST row of each group (`created_at`, `id` as tiebreak) so the
  surviving row is the one other rows may already reference.
* REFUSES to delete when a group's rows disagree on anything but id/timestamps —
  that would mean the duplicates are not what this script assumes, and a human
  should look.
* Idempotent: a second run reports 0.

Usage:
    .venv/Scripts/python.exe scripts/dedupe_table_relationships.py
    .venv/Scripts/python.exe scripts/dedupe_table_relationships.py --apply
    .venv/Scripts/python.exe scripts/dedupe_table_relationships.py --apply --datasource-id <uuid>
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402

from app.db.session import AsyncSessionLocal  # noqa: E402

# The natural key. Deliberately excludes discovery_method / is_discovered /
# relationship_type: including any of them would treat the same logical edge
# recorded under two provenances as two different relationships.
_KEY_COLS = (
    "datasource_id", "tenant_id", "schema_name",
    "from_table", "from_column", "to_table", "to_column",
)


def _key(alias: str = "") -> str:
    """The natural key, optionally table-qualified (`tenant_id` is ambiguous
    once `datasources` is joined in)."""
    prefix = f"{alias}." if alias else ""
    return ", ".join(prefix + c for c in _KEY_COLS)


_KEY = _key()


async def run(apply: bool, only_ds: str | None) -> None:
    where, params = "TRUE", {}
    if only_ds:
        where = "r.datasource_id = CAST(:ds AS uuid)"
        params["ds"] = only_ds

    async with AsyncSessionLocal() as db:
        totals = (await db.execute(
            text(f"""
                SELECT count(*) AS rows,
                       count(DISTINCT ({_KEY})) AS distinct_keys
                  FROM table_relationships r
                 WHERE {where}
            """),
            params,
        )).one()
        dupes = totals.rows - totals.distinct_keys

        print()
        print(f"rows           : {totals.rows}")
        print(f"distinct        : {totals.distinct_keys}")
        print(f"duplicates      : {dupes}")

        if dupes == 0:
            print("\nNothing to do.")
            return

        print("\nPer datasource:")
        for r in (await db.execute(
            text(f"""
                SELECT d.name, r.schema_name,
                       count(*) AS rows,
                       count(DISTINCT ({_key("r")})) AS distinct_keys
                  FROM table_relationships r
                  JOIN datasources d ON d.id = r.datasource_id
                 WHERE {where}
                 GROUP BY 1, 2 ORDER BY 1, 2
            """),
            params,
        )).all():
            extra = r.rows - r.distinct_keys
            if extra:
                print(f"  {r[0]:<14} {r[1]:<12} {r.rows:>4} rows, "
                      f"{r.distinct_keys:>4} distinct, {extra:>3} duplicate")

        # Refuse if the copies are not actually interchangeable.
        conflicts = (await db.execute(
            text(f"""
                SELECT count(*) FROM (
                    SELECT 1 FROM table_relationships r
                     WHERE {where}
                     GROUP BY {_KEY}
                    HAVING count(*) > 1
                       AND (count(DISTINCT relationship_type) > 1
                         OR count(DISTINCT coalesce(discovery_method, '~')) > 1
                         OR count(DISTINCT is_discovered::text) > 1
                         OR count(DISTINCT coalesce(from_table_annotation_id::text, '~')) > 1
                         OR count(DISTINCT coalesce(to_table_annotation_id::text, '~')) > 1)
                ) x
            """),
            params,
        )).scalar() or 0
        if conflicts:
            print(
                f"\nREFUSING: {conflicts} duplicate group(s) whose rows differ in "
                f"relationship_type, discovery_method, is_discovered or a soft link.\n"
                f"These are not interchangeable copies, so 'keep the oldest' is not\n"
                f"obviously right. Inspect them before running this script:\n\n"
                f"  SELECT * FROM table_relationships\n"
                f"   ORDER BY {_KEY}, created_at;\n"
            )
            return

        if not apply:
            print("\nDRY RUN — nothing written. Re-run with --apply to delete "
                  f"{dupes} duplicate row(s), keeping the oldest of each group.")
            return

        result = await db.execute(
            text(f"""
                DELETE FROM table_relationships r
                 WHERE r.id IN (
                     SELECT id FROM (
                         SELECT id, row_number() OVER (
                                    PARTITION BY {_KEY}
                                    ORDER BY created_at, id
                                ) AS rn
                           FROM table_relationships r2
                          WHERE {where.replace('r.', 'r2.')}
                     ) ranked
                      WHERE ranked.rn > 1
                 )
            """),
            params,
        )
        await db.commit()
        print(f"\nAPPLIED — deleted {result.rowcount or 0} duplicate row(s).")
        print("Re-run without --apply to confirm the count is now 0.")


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Remove exact duplicate rows from table_relationships."
    )
    ap.add_argument("--apply", action="store_true",
                    help="Write the change. Without this the script only reports.")
    ap.add_argument("--datasource-id", default=None, help="Scope to one datasource UUID.")
    args = ap.parse_args()
    asyncio.run(run(args.apply, args.datasource_id))


if __name__ == "__main__":
    main()
