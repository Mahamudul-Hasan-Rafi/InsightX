"""
eval/curation/verify_spare_references.py
────────────────────────────────────────
Execute each SPARE case's golden reference against the live Oracle database and
report whether it can be trusted enough to join the dev split.

    cd api
    python -m eval.curation.verify_spare_references

WHY THE SPARES ARE NOT FREE CASES
─────────────────────────────────
Widening the eval looks like it should be cheap: 12 spares are sitting there.
But they are spares because of what their own split tags say — 9 of 12 carry
`reference-questionable`, 5 carry `duckdb-verified-only` / `not-pipeline-tested`
and 6 carry `question-parameterised`. Those are exactly the properties that make
a case harmful as a measurement:

  * A WRONG reference is a permanent false failure. No pipeline change can ever
    pass it, so it does not add resolving power — it adds a constant offset plus
    noise, which is strictly worse than a smaller clean set.
  * A PARAMETERISED question ("in a given year") has no single right answer, so
    the reference silently encodes one reading and scores the pipeline against
    a choice the question never stated.
  * `duckdb-verified-only` means the SQL was only ever checked against a local
    extract, not the live schema, so it may not even execute here.

Execution is necessary but NOT sufficient. A reference that runs can still be
semantically wrong, which is why this script reports the shape and leaves the
`reference-questionable` judgement to a human: executing is the cheap filter
that removes the ones that cannot be rescued at all.

WHAT THIS DOES AND DOES NOT CHANGE
──────────────────────────────────
Read-only. It executes references and writes a report. It does not edit
`eval/splits.jsonl`, does not move any case into dev, and never touches the 35
held-out test cases.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from pathlib import Path

DS = "162fe678-d864-4e4e-bf65-ce8fdf885782"
SCHEMA = "ORBHRM"
# A reference that returns nothing is not automatically wrong, but on this
# database an empty gold answer has repeatedly meant the reference, not the
# data — so it is called out rather than counted as verified.
_SUSPECT_TAGS = {"reference-questionable", "duckdb-verified-only",
                 "not-pipeline-tested", "question-parameterised"}


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="eval/benchmark/2026-10-22/spare_verification.json")
    ap.add_argument("--timeout", type=int, default=240)
    args = ap.parse_args()

    import importlib
    from sqlalchemy import select
    from app.db.session import AsyncSessionLocal
    from app.db.models.datasource import Datasource
    from app.modules.datasources.service import _datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql
    from app.core.config import settings

    object.__setattr__(settings, "nl_query_statement_timeout_seconds", args.timeout)

    splits = [json.loads(l) for l in
              Path("eval/splits.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    spare = {r["case_id"]: r for r in splits if r["role"] == "spare"}
    cases = {c["id"]: c for c in
             importlib.import_module("eval.datasets.orbhrm_golden").cases_for()}

    async with AsyncSessionLocal() as db:
        ds = (await db.execute(
            select(Datasource).where(Datasource.id == uuid.UUID(DS)))).scalar_one()
        cfg = _datasource_runtime_config(ds)

    out: list[dict] = []
    for cid in sorted(spare):
        row, case = spare[cid], cases[cid]
        tags = set(row.get("tags") or [])
        rec = {"case_id": cid, "category": case.get("category"),
               "question": case["question"], "tags": sorted(tags),
               "suspect_tags": sorted(tags & _SUSPECT_TAGS)}
        try:
            res = await execute_sql(cfg, case["golden_sql"], max_rows=5000)
            rec.update(executes=True,
                       row_count=len(res.get("rows") or []),
                       columns=[str(c) for c in (res.get("columns") or [])],
                       error=None)
        except Exception as exc:
            rec.update(executes=False, row_count=None, columns=None,
                       error=f"{type(exc).__name__}: {str(exc)[:200]}")
        out.append(rec)
        flag = "OK " if rec["executes"] else "ERR"
        print(f"  {flag} {cid}  rows={rec['row_count']}  "
              f"suspect={rec['suspect_tags']}")
        if rec["error"]:
            print(f"        {rec['error']}")

    p = Path(args.out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, indent=1), encoding="utf-8")

    runs = [r for r in out if r["executes"]]
    empty = [r for r in runs if r["row_count"] == 0]
    clean = [r for r in runs if not r["suspect_tags"] and r["row_count"]]
    rescuable = [r for r in runs if r["row_count"]
                 and r["suspect_tags"] == ["question-parameterised"]]
    print(f"\n{len(out)} spares: {len(runs)} execute, {len(out)-len(runs)} fail")
    print(f"  returned 0 rows (reference suspect): "
          f"{[r['case_id'] for r in empty]}")
    print(f"  CLEAN - no suspect tag, non-empty: {[r['case_id'] for r in clean]}")
    print(f"  RESCUABLE - only parameterisation to fix: "
          f"{[r['case_id'] for r in rescuable]}")
    print(f"  needs reference review before use: "
          f"{[r['case_id'] for r in runs if 'reference-questionable' in r['suspect_tags']]}")
    print(f"\nwrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
