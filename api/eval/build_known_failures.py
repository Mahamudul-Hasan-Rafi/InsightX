"""
eval/build_known_failures.py
────────────────────────────
Join the curated diagnoses in `eval/curation/known_failure_records.py` to the
actual wrong SQL from the benchmark runs and the reference SQL from the golden
set, and write `eval/curation/known_failures.jsonl`.

    cd api
    python -m eval.build_known_failures

Also emits the SQL needed to load these into `m3_known_mistakes` — but does NOT
execute it. Loading changes what the prompt contains, and no prompt change is
applied here without a measurement behind it.
"""
from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path

RUNS = {
    "run1_gptoss":    "eval/reports/era-hr-benchmark-2026-10-22",
    "run2_kimi_oai":  "eval/reports/era-hr-bigmodels-2026-10-22",
    "run3_kimi_snow": "eval/reports/era-hr-run3-snowflake-criticon",
    "run4_criticoff": "eval/reports/era-hr-run4-snowflake-criticoff",
}
CORRECT = {"EXACT", "EQUIVALENT"}


def load_runs() -> dict[str, dict[str, dict]]:
    out: dict[str, dict[str, dict]] = {}
    for name, path in RUNS.items():
        f = Path(path) / "examples_final.jsonl"
        if not f.exists():
            continue
        out[name] = {}
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                out[name][d["example_id"]] = d
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="eval/curation/known_failures.jsonl")
    args = ap.parse_args()

    recs = importlib.import_module("eval.curation.known_failure_records").RECORDS
    golden = {c["id"]: c for c in
              importlib.import_module("eval.datasets.orbhrm_golden").cases_for()}
    runs = load_runs()

    rows = []
    for r in recs:
        cid = r["case_id"]
        g = golden[cid]
        # Pick the wrong SQL from a run where this case actually failed, so the
        # record shows real output rather than a reconstruction.
        bad_sql, bad_from, verdicts = None, None, {}
        for name, by_id in runs.items():
            d = by_id.get(cid)
            if not d:
                continue
            v = d.get("final_verdict") or d.get("verdict")
            verdicts[name] = v
            if v not in CORRECT and bad_sql is None and d.get("final_sql"):
                bad_sql, bad_from = d["final_sql"].strip(), name
        rows.append(dict(
            record_id=r["id"], case_id=cid, question=g["question"],
            failure_type=r["failure_type"], fix_kind=r["fix_kind"],
            confidence=r["confidence"], runs_failed=r["runs_failed"],
            verdict_by_run=verdicts,
            what_went_wrong=r["what_went_wrong"],
            why_it_is_hard=r["why_it_is_hard"],
            general_fix=r["general_fix"],
            bad_sql=bad_sql, bad_sql_from_run=bad_from,
            correct_sql=g["golden_sql"],
            # Phrased "CATEGORY — detail" so knowledge_base.known_mistakes
            # .issue_category() derives the category the same way the live
            # critic path does. Not loaded here; see the module docstring.
            issue=f"{r['failure_type'].upper().replace('_',' ')} — {r['what_went_wrong']}",
        ))

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(json.dumps(x) for x in rows) + "\n", encoding="utf-8")

    import collections
    print(f"wrote {out}  ({len(rows)} records)")
    print("  by failure_type:", dict(collections.Counter(x["failure_type"] for x in rows)))
    print("  by fix_kind    :", dict(collections.Counter(x["fix_kind"] for x in rows)))
    print("  by confidence  :", dict(collections.Counter(x["confidence"] for x in rows)))
    missing = [x["record_id"] for x in rows if not x["bad_sql"]]
    print(f"  records without captured wrong SQL: {missing or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
