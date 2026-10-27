"""
eval/build_few_shot.py
──────────────────────
Assemble the 30 curated few-shot examples and load them into
`nl_query_examples`, the table `knowledge_base/few_shot.py` reads first.

    cd api
    python -m eval.build_few_shot                  # dry run + write the JSONL
    python -m eval.build_few_shot --apply          # also load into the DB
    python -m eval.build_few_shot --clear          # remove what this loaded

The reasoning from `eval/curation/few_shot_logic.py` is prepended to each
example's SQL as a comment header, because `nl_query_examples` has no prose
column and a comment is the only channel that reaches the model. Comments sit
inside `example_sql`, so they also survive the similarity ranking unchanged.

REVERSIBILITY
─────────────
`--clear` deletes exactly the rows whose `example_sql` carries the marker below,
so a load can be undone without touching anything a human curated by hand.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import uuid
from pathlib import Path

DS = "162fe678-d864-4e4e-bf65-ce8fdf885782"
SCHEMA, TENANT = "ORBHRM", "InsightX"
MARKER = "-- [curated few-shot 2026-10-22]"


def render(case: dict, logic: dict, result: dict) -> str:
    """SQL with a comment header carrying the question, result shape and logic."""
    lines = [MARKER]
    cols = result.get("cols") or []
    rows = result.get("rows")
    if rows is not None:
        lines.append(f"-- Verified result: {rows} row(s), columns "
                     f"{', '.join(str(c) for c in cols) or '(none)'}.")
    # Wrap on WORD boundaries. The first version cut at a fixed column and
    # split identifiers in half ("PYMOVDTL) an d", "compan y"), which is worse
    # than no comment at all — a mangled table name in an example is something
    # the model can copy.
    import textwrap
    for line in textwrap.wrap(" ".join(logic["logic"].split()), width=74,
                              break_long_words=False, break_on_hyphens=False):
        lines.append("-- " + line)
    if logic.get("ledger"):
        steps = importlib.import_module("eval.curation.few_shot_logic").LEDGER_STEPS
        lines.append("-- Day-level ledger, in order:")
        for i, s in enumerate(steps, 1):
            wrapped = textwrap.wrap(" ".join(s.split()), width=70,
                                    break_long_words=False, break_on_hyphens=False)
            lines.append(f"--  {i:>2}. {wrapped[0]}")
            for cont in wrapped[1:]:
                lines.append(f"--      {cont}")
    return "\n".join(lines) + "\n" + case["golden_sql"].strip()


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--clear", action="store_true")
    ap.add_argument("--results",
                    default="eval/benchmark/2026-10-22/few_shot_results.json")
    ap.add_argument("--out", default="eval/curation/few_shot_examples.jsonl")
    args = ap.parse_args()

    from sqlalchemy import text
    from app.db.session import AsyncSessionLocal

    if args.clear:
        async with AsyncSessionLocal() as db:
            n = (await db.execute(text(
                """DELETE FROM nl_query_examples
                   WHERE datasource_id=CAST(:d AS uuid) AND tenant_id=:t
                     AND schema_name=:s AND example_sql LIKE :m
                   RETURNING id"""),
                {"d": DS, "t": TENANT, "s": SCHEMA, "m": MARKER + "%"})).rowcount
            await db.commit()
            print(f"cleared {n} curated few-shot row(s)")
        return 0

    LOGIC = importlib.import_module("eval.curation.few_shot_logic").LOGIC
    golden = {c["id"]: c for c in
              importlib.import_module("eval.datasets.orbhrm_golden").cases_for()}
    results = json.load(open(args.results, encoding="utf-8"))

    splits = [json.loads(l) for l in Path("eval/splits.jsonl").read_text(
        encoding="utf-8").splitlines() if l.strip()]
    few_shot_ids = [r["case_id"] for r in splits if r["role"] == "few_shot"]

    # The curation and the split must agree, or an example would be loaded that
    # the split does not call an example.
    assert sorted(few_shot_ids) == sorted(LOGIC), (
        f"splits/LOGIC mismatch: only-in-splits={sorted(set(few_shot_ids)-set(LOGIC))}, "
        f"only-in-logic={sorted(set(LOGIC)-set(few_shot_ids))}")

    rows = []
    for cid in few_shot_ids:
        c, lg = golden[cid], LOGIC[cid]
        res = results.get(cid, {})
        if res.get("error"):
            raise SystemExit(f"{cid} reference did not execute ({res['error']}); "
                             "an unverified example must not be loaded")
        sql = render(c, lg, res)
        rows.append(dict(case_id=cid, question=c["question"], example_sql=sql,
                         result_rows=res.get("rows"), result_columns=res.get("cols"),
                         logic=" ".join(lg["logic"].split()),
                         has_ledger=bool(lg.get("ledger")),
                         chars=len(sql)))

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    total = sum(r["chars"] for r in rows)
    ledger = [r["case_id"] for r in rows if r["has_ledger"]]
    print(f"wrote {out}  ({len(rows)} examples)")
    print(f"  total example_sql: {total:,} chars; mean {total//len(rows):,}; "
          f"max {max(r['chars'] for r in rows):,}")
    print(f"  day-level ledger examples: {len(ledger)} {ledger}")
    big = sorted(rows, key=lambda r: -r["chars"])[:3]
    print("  largest:", [(r["case_id"], r["chars"]) for r in big])

    if not args.apply:
        print("\nDRY RUN — JSONL written, nothing loaded. Re-run with --apply.")
        return 0

    async with AsyncSessionLocal() as db:
        existing = (await db.execute(text(
            """SELECT count(*) FROM nl_query_examples
               WHERE datasource_id=CAST(:d AS uuid) AND tenant_id=:t AND schema_name=:s
                 AND example_sql LIKE :m"""),
            {"d": DS, "t": TENANT, "s": SCHEMA, "m": MARKER + "%"})).scalar()
        if existing:
            print(f"{existing} curated row(s) already present — run --clear first.")
            return 1
        for r in rows:
            await db.execute(text(
                """INSERT INTO nl_query_examples
                   (id, datasource_id, tenant_id, schema_name, question,
                    example_sql, created_at)
                   VALUES (:i, CAST(:d AS uuid), :t, :s, :q, :sql, now())"""),
                {"i": uuid.uuid4(), "d": DS, "t": TENANT, "s": SCHEMA,
                 "q": r["question"], "sql": r["example_sql"]})
        from app.modules.nl_query.result_cache import bump_context_version, get_cache
        get_cache().invalidate_datasource(DS)
        await bump_context_version(DS, db)
        await db.commit()
        n = (await db.execute(text(
            """SELECT count(*) FROM nl_query_examples
               WHERE datasource_id=CAST(:d AS uuid) AND tenant_id=:t"""),
            {"d": DS, "t": TENANT})).scalar()
        print(f"\nLOADED {len(rows)} examples; nl_query_examples now holds {n}. "
              "Caches invalidated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
