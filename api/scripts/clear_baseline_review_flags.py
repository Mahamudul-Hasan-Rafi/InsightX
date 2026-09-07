"""
api/scripts/clear_baseline_review_flags.py
──────────────────────────────────────────
One-time cleanup for `needs_review` flags that were never real schema drift.

WHY THIS EXISTS
───────────────
Until the baseline fix in deviation_detector.py, reconcile decided a column was
"genuine drift" with:

    genuine = (row is not None) or not table_is_undocumented

where `table_is_undocumented` meant "has no TableAnnotation row". Both halves
misfire on any schema that was documented BEFORE drift detection was first run:

  * `row is not None` matched every column annotated before migration 019
    added `data_type` (nullable, no backfill). Those rows have data_type IS
    NULL, which routes them into `new_columns`, and they were then declared
    genuine — a one-time baseline backfill reported as a schema change.
  * `not table_is_undocumented` matched every table for which a PREVIOUS
    reconcile had created a description-less stub row, because having a row
    made the table certify itself as documented on the next run.

Measured on this deployment when the fix was written:

    datasource      column rows   needs_review
    EKYC                    494            485      (432 legacy + 53 stubs)
    HR Database           2 095            542
    InsightX                264             19
    AI DB                    77              0

Zero of EKYC's 494 stored types actually differed from live Oracle, so none of
it was drift.

THE CODE FIX DOES NOT CLEAR THESE, and that is not an oversight — it cannot.
Those rows now have `data_type` populated and matching live, so on the next
reconcile they enter neither `new_columns` nor `type_changed`; reconcile never
reaches the line that writes `needs_review` for them and never re-evaluates it.
A bulk clear is the only remedy for state already on disk.

WHY A SCRIPT AND NOT A MIGRATION
────────────────────────────────
`needs_review` is user-visible governance state, and on some deployment some of
these flags may be genuine drift an admin has not actioned yet. A migration
runs unattended on every environment via entrypoint.sh, with no dry run and no
way to scope. This repo already draws that line: migration 0010 ABORTS with a
per-table count rather than cleaning up orphans itself, precisely so a human
decides. Same reasoning here.

The Schema Drift tab's "Mark all reviewed" button is the primary, self-service
remedy. This script is for operating across several datasources at once, or on
an install with no UI access, and for the audit printout.

SAFETY
──────
* Dry run by default. Pass --apply to write.
* Metadata-DB only. Unlike backfill_column_types.py it opens NO connection to
  any customer database, so it cannot fail on an unreachable host.
* Writes exactly one boolean column. Never touches annotation text, PII or
  sensitivity tags, is_stale, data_type, or last_verified_at — blanking the
  last two would destroy the baseline and make the very next scan re-report
  the whole schema, which is the bug this cleans up after.
* Refuses to clear rows whose table/column is `is_stale`: a dropped item
  genuinely awaits a human decision. Use --include-stale to override.
* Idempotent: a second run reports 0 rows.

Usage:
    .venv/Scripts/python.exe scripts/clear_baseline_review_flags.py
    .venv/Scripts/python.exe scripts/clear_baseline_review_flags.py --apply
    .venv/Scripts/python.exe scripts/clear_baseline_review_flags.py --apply \\
        --datasource-id <uuid> --schema EKYC
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402

from app.db.session import AsyncSessionLocal  # noqa: E402


async def _report(db, where: str, params: dict) -> list[tuple]:
    """Per-datasource/schema breakdown of what is currently flagged."""
    rows = (await db.execute(
        text(f"""
            SELECT d.name, c.schema_name,
                   COUNT(*) FILTER (WHERE c.needs_review)                     AS flagged,
                   COUNT(*) FILTER (WHERE c.needs_review AND c.is_stale)      AS flagged_stale,
                   COUNT(*)                                                   AS total
            FROM column_annotations c
            JOIN datasources d ON d.id = c.datasource_id
            WHERE {where}
            GROUP BY d.name, c.schema_name
            HAVING COUNT(*) FILTER (WHERE c.needs_review) > 0
            ORDER BY d.name, c.schema_name
        """),
        params,
    )).all()
    return list(rows)


async def _fingerprints(db, where: str, params: dict) -> list[tuple]:
    """
    Group flagged rows by the reconcile run that stamped them.

    A mass-flagging event shows up as one timestamp carrying hundreds of rows —
    e.g. EKYC's 2026-09-06 06:15:22 run, which flagged 485 at once. Printed so
    the operator can SEE the signature before approving, instead of trusting
    the script's judgement about which flags were bogus.
    """
    return list((await db.execute(
        text(f"""
            SELECT d.name, c.last_verified_at, COUNT(*) AS n
            FROM column_annotations c
            JOIN datasources d ON d.id = c.datasource_id
            WHERE c.needs_review AND {where}
            GROUP BY d.name, c.last_verified_at
            ORDER BY n DESC
            LIMIT 15
        """),
        params,
    )).all())


async def run(apply: bool, only_ds: str | None, only_schema: str | None,
              include_stale: bool) -> None:
    clauses, params = ["TRUE"], {}
    if only_ds:
        clauses.append("c.datasource_id = CAST(:ds AS uuid)")
        params["ds"] = only_ds
    if only_schema:
        clauses.append("c.schema_name = :schema")
        params["schema"] = only_schema
    where = " AND ".join(clauses)

    async with AsyncSessionLocal() as db:
        rows = await _report(db, where, params)
        if not rows:
            print("No pending review flags match. Nothing to do.")
            return

        print()
        print(f"{'DATASOURCE':<20} {'SCHEMA':<14} {'FLAGGED':>8} {'OF':>7} {'(STALE)':>9}")
        print("-" * 62)
        total = stale_total = 0
        for name, schema, flagged, flagged_stale, tbl_total in rows:
            print(f"{name:<20} {schema:<14} {flagged:>8} {tbl_total:>7} {flagged_stale:>9}")
            total += flagged
            stale_total += flagged_stale
        print("-" * 62)
        print(f"{'TOTAL':<20} {'':<14} {total:>8}")

        print("\nFlagged rows grouped by the scan that stamped them:")
        print("(one timestamp carrying hundreds of rows is a mass-flagging event)")
        for name, verified, n in await _fingerprints(db, where, params):
            print(f"  {name:<20} {str(verified):<34} {n:>6} row(s)")

        if stale_total and not include_stale:
            print(
                f"\n{stale_total} flagged row(s) are on STALE (dropped) columns and will be "
                f"LEFT ALONE —\na dropped item genuinely needs a human decision. "
                f"Pass --include-stale to clear them too."
            )

        stale_clause = "" if include_stale else " AND c.is_stale = false"

        if not apply:
            print("\nDRY RUN — nothing written. Re-run with --apply to clear these flags.")
            print("Only `needs_review` would change; annotation text, PII/sensitivity")
            print("tags, is_stale, data_type and last_verified_at are all left untouched.")
            return

        result = await db.execute(
            text(f"""
                UPDATE column_annotations c
                   SET needs_review = false
                 WHERE c.needs_review{stale_clause} AND {where}
            """),
            params,
        )
        cols = result.rowcount or 0

        tbl_clauses = ["t.needs_review"] + [
            cl.replace("c.", "t.") for cl in clauses[1:]
        ]
        if not include_stale:
            tbl_clauses.append("t.is_stale = false")
        result = await db.execute(
            text(f"""
                UPDATE table_annotations t
                   SET needs_review = false
                 WHERE {' AND '.join(tbl_clauses)}
            """),
            params,
        )
        tbls = result.rowcount or 0

        await db.commit()
        print(f"\nAPPLIED — cleared {cols} column flag(s) and {tbls} table flag(s).")
        print("Re-run without --apply to confirm the backlog is empty.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[3])
    ap.add_argument("--apply", action="store_true",
                    help="Write the change. Without this the script only reports.")
    ap.add_argument("--datasource-id", default=None, help="Scope to one datasource UUID.")
    ap.add_argument("--schema", default=None, help="Scope to one schema name.")
    ap.add_argument("--include-stale", action="store_true",
                    help="Also clear flags on dropped (is_stale) items.")
    args = ap.parse_args()
    asyncio.run(run(args.apply, args.datasource_id, args.schema, args.include_stale))


if __name__ == "__main__":
    main()
