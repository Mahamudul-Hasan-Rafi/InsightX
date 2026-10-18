"""
eval/verify_golden.py
─────────────────────
Phase A3 — execute every reference SQL in a suite against the live datasource
and record a FINGERPRINT of its true result (never the values themselves).

    .venv/Scripts/python.exe -m eval.verify_golden --suite orbhrm
    .venv/Scripts/python.exe -m eval.verify_golden --suite orbhrm_dump
    .venv/Scripts/python.exe -m eval.verify_golden --suite orbhrm --case H18

`orbhrm` remains the real-HR target. `orbhrm_dump` is the separate restored
test copy with lowercase metadata schema and separate fingerprints.

Writes eval/datasets/<suite>_fingerprints.json. Each case is recorded as one of:
  verified          executed, returned rows              -> scoreable
  empty_expected    zero rows AND tagged `empty-by-data` -> the correct answer is
                    "nothing"; scoreable (empty vs empty passes)
  empty             executed, returned ZERO rows         -> suspicious: a gate
                    whose expected answer is "nothing" passes any query that
                    also returns nothing. Review before trusting the case.
  error             the reference failed to execute      -> the runner will
                    report it ERROR_GOLDEN and exclude it from accuracy
  not_applicable    caveat (trap) cases — there is no correct SQL to verify

The printed report also lists each case's gold footprint (tables, and joins
that need a relationship join_rule) so a human can hand-correct the dataset's
`footprint` overrides — the first pass is derived, the plan requires it be
reviewed.

Read-only: only the suite's own SELECTs are executed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import replace
from pathlib import Path

_API_DIR = Path(__file__).resolve().parents[1]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from datetime import datetime, timezone  # noqa: E402

from eval.datasets import SUITE_NAMES, get_suite  # noqa: E402
from eval.datasets.orbhrm_golden import has_unbound_placeholders  # noqa: E402
from eval.fingerprint import fingerprint_rows, load_fingerprints, write_fingerprints  # noqa: E402
from eval.footprint import extract_footprint  # noqa: E402
from eval.runner import DATASETS_DIR, _assert_read_only, _execute_sql, _golden_truncated  # noqa: E402


async def verify(suite_name: str, only_case: str | None) -> int:
    from app.db.session import AsyncSessionLocal
    from app.modules.datasources.service import get_datasource_runtime_config
    from eval.runner import _resolve_datasource_id

    suite = get_suite(suite_name)
    path = DATASETS_DIR / f"{suite.name}_fingerprints.json"
    results = load_fingerprints(path)
    # include_excluded: a case can be excluded from SCORING (open-ended, or the
    # document pasted another case's SQL under its question) and still have a
    # reference worth verifying — and an excluded case with a real reference is
    # precisely what `--retrieval-only` uses. Suites without the parameter
    # (EKYC) are unaffected.
    ids = {c.strip() for c in only_case.split(",") if c.strip()} if only_case else None
    try:
        cases = suite.cases_for(only_ids=ids, include_excluded=True)
    except TypeError:
        cases = suite.cases_for(only_ids=ids)
    now = datetime.now(timezone.utc).isoformat()
    counts: dict[str, int] = {}

    async with AsyncSessionLocal() as db:
        # Resolve the intended active registration by its configured name or
        # explicit EVAL_<SUITE>_DATASOURCE_ID override. This is essential for
        # orbhrm_dump, whose fail-closed default must never reach the real HR DB.
        suite = replace(suite, datasource_id=await _resolve_datasource_id(suite, db))
        config = await get_datasource_runtime_config(suite.datasource_id, suite.tenant, db)
        config["schema_name"] = suite.schema
        for case in cases:
            cid = case["id"]
            fp = extract_footprint(case["golden_sql"], case.get("footprint"))
            if case.get("grade_kind") == "caveat":
                entry = {"status": "not_applicable", "verified_at": now}
            elif has_unbound_placeholders(case["golden_sql"]):
                # A `:name` placeholder still in the SQL has no value to bind outside the app —
                # executing yields DPY-4010, which says nothing about the SQL.
                entry = {"status": "not_applicable", "verified_at": now,
                         "note": "bind-parameterised; not executable without values"}
            else:
                _assert_read_only(case["golden_sql"], cid)
                cols, rows, err = await _execute_sql(config, case["golden_sql"], case.get("timeout_s"))
                # Network blips (DPY-4011 closed connection, empty pool after a
                # VPN hiccup) are not defects in the reference: retry once.
                if err and any(m in err for m in ("DPY-4011", "DPY-6005", "CONNECTIVITY", "pool is empty")):
                    await asyncio.sleep(3)
                    cols, rows, err = await _execute_sql(config, case["golden_sql"], case.get("timeout_s"))
                if not err and _golden_truncated(len(rows)):
                    # Hit the executor's row cap: the fingerprint would describe an
                    # arbitrary prefix, and the runner will refuse to score it.
                    entry = {"status": "truncated", "verified_at": now,
                             "note": f"returned {len(rows)} rows = the row cap; tighten the reference"}
                elif err:
                    entry = {"status": "error", "error": err[:300], "verified_at": now}
                else:
                    entry = {**fingerprint_rows(cols, rows),
                             "status": ("verified" if rows else
                                        "empty_expected" if "empty-by-data" in (case.get("tags") or [])
                                        else "empty"),
                             "verified_at": now}
            results[cid] = entry
            counts[entry["status"]] = counts.get(entry["status"], 0) + 1
            extra = (f"rows={entry.get('row_count')} cols={entry.get('col_count')}"
                     if "row_count" in entry else entry.get("error", ""))
            print(f"{cid:<4} {entry['status']:<15} {extra}")
            print(f"     tables={sorted(fp.tables)} transformed_joins="
                  f"{[sorted(e) for e in fp.transformed_joins]}")

    write_fingerprints(path, suite.name, results)
    print(f"\nWritten: {path}")
    print("Summary: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    if counts.get("error") or counts.get("empty"):
        print("Review every `error` and `empty` case before capturing a baseline.")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Verify golden references and record result fingerprints")
    p.add_argument("--suite", choices=SUITE_NAMES, default="orbhrm")
    p.add_argument("--case", help="Verify one case id, or several comma-separated (H60,H61).")
    args = p.parse_args()
    return asyncio.run(verify(args.suite, args.case))


if __name__ == "__main__":
    raise SystemExit(main())
