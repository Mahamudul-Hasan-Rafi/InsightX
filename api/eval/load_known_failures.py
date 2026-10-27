"""
eval/load_known_failures.py
───────────────────────────
Load the curated known-failure records into `m3_known_mistakes`, the table
`knowledge_base/known_mistakes.py::_fetch_confirmed_findings` reads.

    cd api
    python -m eval.load_known_failures            # dry run — derives + verifies
    python -m eval.load_known_failures --apply
    python -m eval.load_known_failures --clear

WHY `tables` HAD TO BE DERIVED, AND WHY AN EMPTY ARRAY IS NOT AN OPTION
──────────────────────────────────────────────────────────────────────
`build_known_failures.py` writes no `tables` field, but the retrieval predicate
is a table-overlap EXISTS against the turn's current selection:

    AND EXISTS (SELECT 1 FROM unnest(tables) AS t(name)
                WHERE UPPER(t.name) = ANY(:tables_upper))

unnest of an empty array yields no rows, so EXISTS is false for every turn.
Loading these with an empty array would store 20 rows that are permanently
unreachable — the feature would look applied and deliver nothing, which is the
exact failure shape this curation exists to avoid. The tables are therefore
derived from each record's REFERENCE SQL (`correct_sql`), which is the right
source: the question the predicate asks is "does this finding bear on the
tables this turn selected", and the reference names exactly the tables a
correct answer touches.

Matching is restricted to the schema's REAL table names rather than to any
identifier-shaped token. An earlier proxy-recall measurement in this directory
was inflated by a regex that counted CTE aliases as tables; the same mistake
here would attach a finding to a table that does not exist, and the overlap
test would then simply never fire for it.

ONE ROW PER RECORD; `occurrences` = HOW MANY RUNS IT FAILED
───────────────────────────────────────────────────────────
`occurrences` drives the prompt ordering (`ORDER BY occurrences DESC`), so it
carries the honest signal already present in the data: a diagnosis that held
across all four benchmark runs outranks one seen once. It is NOT a critic
confirmation count — nothing here came from the critic, and
`critic_persist_mistakes_enabled` stays False.

REVERSIBILITY
─────────────
`--clear` deletes exactly the rows whose `issue_category` is the marker below,
so this load can be undone without touching a genuine critic-persisted finding.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import json
import re
import uuid
from pathlib import Path

DS = "162fe678-d864-4e4e-bf65-ce8fdf885782"
SCHEMA, TENANT = "ORBHRM", "InsightX"
CATEGORY = "curated_dev_failure_2026_10_22"


async def real_tables(db) -> set[str]:
    """The schema's actual, non-stale table names, upper-cased."""
    from sqlalchemy import text
    rows = (await db.execute(text(
        """SELECT DISTINCT upper(table_name) AS t FROM table_annotations
           WHERE datasource_id = CAST(:d AS uuid) AND schema_name = :s
             AND COALESCE(is_stale, false) = false"""),
        {"d": DS, "s": SCHEMA})).scalars().all()
    return set(rows)


def tables_in(sql: str, known: set[str]) -> list[str]:
    """Real table names appearing as whole words in `sql`."""
    tokens = {t.upper() for t in re.findall(r"[A-Za-z][A-Za-z0-9_]{2,}", sql or "")}
    return sorted(tokens & known)


# A table listed by more than this share of the records cannot distinguish one
# record from another, so keeping it only makes every finding match every turn.
_HUB_SHARE = 0.50
# Never leave a record with no table — it would become unretrievable, which is
# the failure this loader exists to prevent.
_MIN_TABLES_PER_RECORD = 2


def drop_hub_tables(records: list[dict]) -> dict[str, int]:
    """
    Narrow each record's `tables` to the tables that actually ROUTE it.

    The arrays start out as every table the reference SQL touches, and the
    day-level attendance references join eight or more (calendar, weekend,
    holiday, shift, punches, exceptions, movements, leave). Measured over these
    20 records: PYEMPMAS appears in 70%, ABSENT_APPROVAL_APPLICATION and
    PYHOLTAB in 55%, PYATTSDL and PYACSLOG in 50%. The read path filters on
    table overlap and then orders by `occurrences`, so with arrays that broad
    almost every turn matched most findings and got the same three back — a
    holiday question was served an attendance finding.

    That is the same defect `fetch_known_mistakes` already fixes on its other
    source, where CLAUDE.md records it as "one hub table can no longer make
    every failure relevant". This applies the same rule here: a table carried
    by over half the records is a hub and is dropped, with each record keeping
    its most distinctive tables so none becomes unretrievable.

    Returns the document frequencies, for the report.
    """
    n = len(records)
    df: dict[str, int] = {}
    for r in records:
        for t in r["tables"]:
            df[t] = df.get(t, 0) + 1

    for r in records:
        # Most distinctive (rarest) first, so a trim keeps the informative ones.
        ranked = sorted(r["tables"], key=lambda t: (df[t], t))
        kept = [t for t in ranked if df[t] / n <= _HUB_SHARE]
        if len(kept) < _MIN_TABLES_PER_RECORD:
            kept = ranked[:_MIN_TABLES_PER_RECORD]
        r["tables"] = sorted(kept)
    return df


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--clear", action="store_true")
    ap.add_argument("--src", default="eval/curation/known_failures.jsonl")
    args = ap.parse_args()

    from sqlalchemy import text
    from app.db.session import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        if args.clear:
            n = (await db.execute(text(
                """DELETE FROM m3_known_mistakes
                   WHERE datasource_id = CAST(:d AS uuid) AND tenant_id = :t
                     AND schema_name = :s AND issue_category = :c
                   RETURNING id"""),
                {"d": DS, "t": TENANT, "s": SCHEMA, "c": CATEGORY})).rowcount
            await db.commit()
            print(f"cleared {n} curated known-failure row(s)")
            return 0

        known = await real_tables(db)
        print(f"real non-stale tables in {SCHEMA}: {len(known)}")

        records = [json.loads(line) for line in
                   Path(args.src).read_text(encoding="utf-8").splitlines() if line.strip()]
        golden = {c["id"]: c for c in importlib.import_module(
            "eval.datasets.orbhrm_golden").cases_for()}

        rows: list[dict] = []
        unreachable: list[str] = []
        for r in records:
            ref = r.get("correct_sql") or golden.get(r["case_id"], {}).get("golden_sql", "")
            tabs = tables_in(ref, known)
            if not tabs:
                # Would be stored but never retrieved — refuse rather than pretend.
                unreachable.append(r["record_id"])
                continue
            issue = (r["issue"] or "").strip()
            rows.append(dict(
                question=r["question"],
                bad_sql=(r.get("bad_sql") or "").strip(),
                issue=issue,
                tables=tabs,
                # `runs_failed` is already a COUNT in the JSONL, not a list of
                # run names — len() on it raised TypeError.
                occurrences=max(1, int(r.get("runs_failed") or 1)),
                # `issue_hash` is varchar(32) — a 40-char slice raised
                # StringDataRightTruncationError. 32 hex chars of sha256 is
                # still 128 bits, so collision risk over 20 rows is nil.
                issue_hash=hashlib.sha256(
                    f"{r['case_id']}|{issue}".encode("utf-8")).hexdigest()[:32],
                case_id=r["case_id"],
            ))

        df = drop_hub_tables(rows)
        n = max(1, len(rows))
        hubs = [(t, c) for t, c in sorted(df.items(), key=lambda x: -x[1])
                if c / n > _HUB_SHARE]
        print(f"records: {len(records)}   loadable: {len(rows)}")
        print(f"  hub tables dropped from every array (>{_HUB_SHARE:.0%} of records): "
              f"{[f'{t} {c}/{n}' for t, c in hubs]}")
        print(f"  table-array sizes after narrowing: "
              f"{sorted(len(x['tables']) for x in rows)}")
        if unreachable:
            print(f"  REFUSED (reference SQL named no real table): {unreachable}")
        for x in sorted(rows, key=lambda x: -x["occurrences"])[:6]:
            print(f"   {x['case_id']}  occ={x['occurrences']}  "
                  f"tables={x['tables'][:4]}  {x['issue'][:58]}")
        tot = sum(len(x["issue"]) for x in rows)
        print(f"  issue text: {tot:,} chars total, mean {tot // max(1, len(rows)):,}")

        if not args.apply:
            print("\nDRY RUN — nothing written. Re-run with --apply.")
            return 0

        existing = (await db.execute(text(
            """SELECT count(*) FROM m3_known_mistakes
               WHERE datasource_id = CAST(:d AS uuid) AND tenant_id = :t
                 AND schema_name = :s AND issue_category = :c"""),
            {"d": DS, "t": TENANT, "s": SCHEMA, "c": CATEGORY})).scalar()
        if existing:
            print(f"{existing} curated row(s) already present — run --clear first.")
            return 1

        for x in rows:
            await db.execute(text(
                """INSERT INTO m3_known_mistakes
                   (id, datasource_id, tenant_id, schema_name, question, bad_sql,
                    issue, issue_category, issue_hash, tables, occurrences,
                    first_seen, last_seen)
                   VALUES (:i, CAST(:d AS uuid), :t, :s, :q, :bad, :iss, :cat,
                           :h, :tabs, :occ, now(), now())"""),
                {"i": uuid.uuid4(), "d": DS, "t": TENANT, "s": SCHEMA,
                 "q": x["question"], "bad": x["bad_sql"], "iss": x["issue"],
                 "cat": CATEGORY, "h": x["issue_hash"], "tabs": x["tables"],
                 "occ": x["occurrences"]})

        from app.modules.nl_query.result_cache import bump_context_version, get_cache
        get_cache().invalidate_datasource(DS)
        await bump_context_version(DS, db)
        await db.commit()
        n = (await db.execute(text(
            """SELECT count(*) FROM m3_known_mistakes
               WHERE datasource_id = CAST(:d AS uuid)"""), {"d": DS})).scalar()
        print(f"\nLOADED {len(rows)}; m3_known_mistakes now holds {n}. Caches invalidated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
