"""
eval/era_hr_adjudicate.py
─────────────────────────
Separate the benchmark's automatic verdicts into the ones that need a human
judgement and the ones that do not, using only the per-column digests already
recorded by `eval.era_hr_benchmark`.

    cd api
    python -m eval.era_hr_adjudicate --out-dir eval/reports/<dir>

WHY THIS EXISTS
───────────────
The comparison contract says a result is correct when "all columns the question
asks for are present with the same values and row set". Deciding WHICH columns a
question asks for is a judgement, and automating it past a certain point means
quietly tuning the scorer until the score improves — which would make the whole
measurement worthless. So the harness computes the strict verdict mechanically,
and this module isolates exactly the cases where that strict verdict might be
too harsh, with the evidence needed to settle each one:

  SUBSET_CORRECT  the row set matches AND every generated column reproduces some
                  reference column exactly (equal value-multiset digests). The
                  generated answer is a correct PROJECTION of the reference; the
                  only question left is whether an omitted reference column was
                  actually requested. These need a human decision.

  VALUES_DIFFER   at least one generated column matches no reference column, or
                  the row counts differ. The answer is wrong on its own terms,
                  whatever the question asked for. No judgement needed.

Digests, never values: this is live HR data, the same rule
`eval/verify_golden.py` follows. Two columns are equal iff their digests are.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

CORRECT = {"EXACT", "EQUIVALENT"}


def classify(rec: dict) -> tuple[str, dict]:
    ref = rec.get("reference_result") or {}
    gen = rec.get("generated_result") or {}
    rd, gd = ref.get("column_digests") or {}, gen.get("column_digests") or {}
    if rec["verdict"] in CORRECT:
        return "AUTO_CORRECT", {}
    if not rd or not gd:
        return "NO_RESULT", {}
    if ref.get("row_count") != gen.get("row_count"):
        return "VALUES_DIFFER", {"why": "row counts differ"}

    # Greedy one-to-one match of generated columns onto reference columns.
    taken, pairs, unmatched_gen = set(), {}, []
    for g, dig in gd.items():
        hit = next((r for r, rdig in rd.items() if r not in taken and rdig == dig), None)
        if hit is None:
            unmatched_gen.append(g)
        else:
            taken.add(hit); pairs[g] = hit
    omitted = [r for r in rd if r not in taken]
    flags = ref.get("column_flags") or {}
    detail = {"matched": pairs, "unmatched_generated": unmatched_gen,
              "omitted_reference": omitted,
              "omitted_flags": {o: flags.get(o, {}) for o in omitted}}
    if unmatched_gen:
        return "VALUES_DIFFER", detail
    return "SUBSET_CORRECT", detail


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    recs = [json.loads(l) for l in
            (out_dir / "examples.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    recs = list({r["example_id"]: r for r in recs}.values())

    buckets = {}
    for r in recs:
        kind, detail = classify(r)
        r["_adjudication_class"] = kind
        r["_adjudication_detail"] = detail
        buckets.setdefault(kind, []).append(r)

    print(f"{len(recs)} examples\n")
    for kind in ("AUTO_CORRECT", "SUBSET_CORRECT", "VALUES_DIFFER", "NO_RESULT"):
        ids = [r["example_id"] for r in buckets.get(kind, [])]
        print(f"  {kind:15} {len(ids):>3}  {' '.join(sorted(ids))}")

    print("\n" + "=" * 78)
    print("CASES NEEDING A JUDGEMENT (generated output is a correct projection)")
    print("=" * 78)
    for r in sorted(buckets.get("SUBSET_CORRECT", []), key=lambda x: x["example_id"]):
        d = r["_adjudication_detail"]
        print(f"\n--- {r['example_id']}  (automatic: {r['verdict']})  rows="
              f"{(r.get('reference_result') or {}).get('row_count')}")
        print(f"  Q: {r['question']}")
        print(f"  generated -> reference column matches: {d['matched']}")
        print(f"  omitted reference column(s): {d['omitted_reference']}")
        for o, f in d["omitted_flags"].items():
            print(f"      {o}: helper_id={f.get('helper_id')} name_like={f.get('name_like')} "
                  f"echoes_question={f.get('echoes_question')} essential={f.get('essential')}")

    print("\n" + "=" * 78)
    print("CASES THAT ARE WRONG ON THEIR OWN TERMS (no judgement needed)")
    print("=" * 78)
    for r in sorted(buckets.get("VALUES_DIFFER", []), key=lambda x: x["example_id"]):
        d = r["_adjudication_detail"]
        print(f"\n--- {r['example_id']}  (automatic: {r['verdict']})")
        print(f"  Q: {r['question'][:140]}")
        print(f"  ref rows={(r.get('reference_result') or {}).get('row_count')} "
              f"gen rows={(r.get('generated_result') or {}).get('row_count')}")
        if d.get("why"):
            print(f"  {d['why']}")
        else:
            print(f"  generated column(s) matching nothing in the reference: "
                  f"{d.get('unmatched_generated')}")
            print(f"  (matched: {d.get('matched')})")

    (out_dir / "adjudication.json").write_text(json.dumps(
        {r["example_id"]: {"automatic_verdict": r["verdict"],
                           "class": r["_adjudication_class"],
                           "detail": r["_adjudication_detail"],
                           "question": r["question"]} for r in recs},
        indent=1, default=str), encoding="utf-8")
    print(f"\nwrote {out_dir/'adjudication.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
