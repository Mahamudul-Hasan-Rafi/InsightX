"""
eval/era_hr_rescore.py
──────────────────────
Re-score a completed benchmark by re-executing BOTH sides through the same
executor, so the two result sets cannot differ merely in representation.

    cd api
    python -m eval.era_hr_rescore --out-dir eval/reports/<dir>

WHY THIS IS NEEDED
──────────────────
`eval.era_hr_benchmark` compared the reference result (straight from
`executor.execute_sql`) against the GENERATED result as it appears in the agent
state. Those two paths do not serialise values identically — the pipeline's rows
have been through its own JSON-friendly conversion — so a date could compare
unequal to the very same date. Measured on H45: re-executing both statements
yields byte-identical `absent_date` and `total_absent_days`, while the recorded
digests disagreed. That is an artifact of the measuring instrument, not a
pipeline error, and it silently depresses the score.

The fix is symmetry: run `final_sql` and `reference_sql` through one code path,
normalise both with the same function, and recompute the verdict. The LLM
pipeline is NOT re-run — the SQL it produced is already recorded, so this costs
two queries per example and changes nothing about what was generated.

Verdicts and normalisation rules are imported from `era_hr_benchmark`, so the
contract has exactly one definition.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from pathlib import Path

from eval.era_hr_benchmark import (DATASOURCE_ID, _as_rows, _column_digests,
                                   _column_flags, _hash, compare)


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args()
    out_dir = Path(args.out_dir)

    from app.core.config import settings
    settings.nl_query_statement_timeout_seconds = args.timeout
    from sqlalchemy import select
    from app.db.session import AsyncSessionLocal
    from app.db.models.datasource import Datasource
    from app.modules.nl_query.executor import execute_sql
    from app.modules.datasources.service import _datasource_runtime_config

    recs = [json.loads(l) for l in
            (out_dir / "examples.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    recs = list({r["example_id"]: r for r in recs}.values())

    async with AsyncSessionLocal() as db:
        ds = (await db.execute(select(Datasource).where(
            Datasource.id == uuid.UUID(DATASOURCE_ID)))).scalar_one()
        cfg = _datasource_runtime_config(ds)
        for r in recs:
            before = r["verdict"]
            sql = r.get("final_sql")
            if not sql:
                r["rescored_verdict"] = before          # nothing was generated
                r["rescore_note"] = "no generated SQL to re-execute"
                continue
            try:
                ref = await execute_sql(cfg, r["reference_sql"])
            except Exception as exc:
                r["rescored_verdict"] = "REF_ERROR"
                r["rescore_note"] = f"reference failed: {type(exc).__name__}"
                continue
            try:
                gen = await execute_sql(cfg, sql)
            except Exception as exc:
                r["rescored_verdict"] = "EXEC_ERROR"
                r["rescore_note"] = f"generated SQL failed on re-execution: {type(exc).__name__}: {str(exc)[:160]}"
                continue
            verdict, reason, notes = compare(ref, gen, r["question"], r["reference_sql"])
            rcols, rrows = _as_rows(ref)
            gcols, grows = _as_rows(gen)
            r["rescored_verdict"] = verdict
            r["rescored_reason"] = reason
            r["rescored_column_notes"] = notes
            r["reference_result"] = {"columns": ref.get("columns"), "row_count": len(rrows),
                                     "hash": _hash(ref),
                                     "column_digests": _column_digests(ref),
                                     "column_flags": _column_flags(ref, r["question"])}
            r["generated_result"] = {"columns": gen.get("columns"), "row_count": len(grows),
                                     "hash": _hash(gen),
                                     "column_digests": _column_digests(gen)}
            r["rescore_note"] = ("both sides re-executed through one path"
                                 + ("" if verdict == before else f"; verdict {before} -> {verdict}"))
            print(f"  {r['example_id']:5} {before:15} -> {verdict:15} {r.get('rescored_reason','')[:70]}",
                  flush=True)

    (out_dir / "examples_rescored.jsonl").write_text(
        "\n".join(json.dumps(r, default=str) for r in recs) + "\n", encoding="utf-8")
    changed = [(r["example_id"], r["verdict"], r["rescored_verdict"]) for r in recs
               if r.get("rescored_verdict") and r["rescored_verdict"] != r["verdict"]]
    print(f"\n{len(changed)} verdict(s) changed by symmetric re-execution:")
    for i, a, b in changed:
        print(f"  {i}: {a} -> {b}")
    print(f"\nwrote {out_dir/'examples_rescored.jsonl'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
