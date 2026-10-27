"""
eval/pruning/score.py
─────────────────────
Accuracy with a bootstrap confidence interval, and paired comparison between two
configurations.

    cd api
    python -m eval.pruning.score --run eval/reports/2026-10-23-baseline
    python -m eval.pruning.score --run <new> --against <baseline>

WHY A CONFIDENCE INTERVAL IS NOT OPTIONAL HERE
──────────────────────────────────────────────
Earlier work on this suite reported four single-pass runs at 55.2-65.5% and drew
conclusions from the spread. A repeat-3 check then showed three of the four
apparent movements were noise. On 29 cases the bootstrap interval is roughly
+/-17 points, which is the honest resolution of this instrument — so any delta
smaller than that is reported as UNPROVEN rather than as a gain, exactly as the
brief requires.

PAIRED, NOT INDEPENDENT
───────────────────────
Both configurations answer the SAME questions, so the informative statistic is
how many cases FLIPPED in each direction, not the difference of two rates. An
exact binomial (sign) test on the discordant pairs is the right test: it
conditions on the cases that changed and ignores the ones that did not, which is
where almost all the shared variance lives.

WHICH VERDICT FIELD IS SCORED
─────────────────────────────
`final_verdict` when present (strict -> symmetric re-execution -> adjudicated),
else `verdict`. The owner's instruction for this round is that a column mismatch
is not the point and the question is whether the query's ESSENCE is intact, so
the adjudicated field is the primary number and strict is reported beside it
rather than instead of it.
"""
from __future__ import annotations

import argparse
import json
import random
from math import comb
from pathlib import Path

CORRECT = {"EXACT", "EQUIVALENT"}


def load(run_dir: Path) -> dict[str, dict]:
    """{case_id: record}, preferring the most-processed file available."""
    for name in ("examples_final.jsonl", "examples_rescored.jsonl", "examples.jsonl"):
        f = run_dir / name
        if f.exists():
            rows = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines()
                    if l.strip()]
            return {r["example_id"]: r for r in rows}
    return {}


def verdict_of(rec: dict, field: str = "auto") -> str:
    if field != "auto":
        return rec.get(field) or rec.get("verdict") or ""
    return (rec.get("final_verdict") or rec.get("rescored_verdict")
            or rec.get("verdict") or "")


def is_ok(rec: dict, field: str = "auto") -> bool:
    return verdict_of(rec, field) in CORRECT


def bootstrap_ci(flags: list[bool], resamples: int = 10_000,
                 seed: int = 20261023) -> tuple[float, float, float]:
    """(point estimate, lo, hi) at 95%, resampling CASES with replacement."""
    n = len(flags)
    if n == 0:
        return 0.0, 0.0, 0.0
    point = sum(flags) / n
    rng = random.Random(seed)
    rates = []
    for _ in range(resamples):
        rates.append(sum(flags[rng.randrange(n)] for _ in range(n)) / n)
    rates.sort()
    return point, rates[int(0.025 * resamples)], rates[int(0.975 * resamples) - 1]


def sign_test(b: int, c: int) -> float:
    """Two-sided exact binomial on the discordant pairs."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / (2 ** n))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", required=True)
    ap.add_argument("--against", default=None)
    ap.add_argument("--exclude", default="H38",
                    help="comma-separated eval-item defects kept out of the rate")
    ap.add_argument("--field", default="auto",
                    choices=["auto", "verdict", "rescored_verdict", "final_verdict"])
    args = ap.parse_args()

    excl = {x.strip() for x in args.exclude.split(",") if x.strip()}
    run = load(Path(args.run))
    if not run:
        print(f"no results in {args.run}")
        return 1
    ids = [c for c in sorted(run) if c not in excl]

    flags = [is_ok(run[c], args.field) for c in ids]
    pt, lo, hi = bootstrap_ci(flags)
    print(f"RUN  {args.run}")
    print(f"  scored {len(ids)} case(s), {len(excl & set(run))} excluded ({sorted(excl)})")
    print(f"  accuracy {sum(flags)}/{len(ids)} = {100*pt:.1f}%"
          f"   95% CI [{100*lo:.1f}%, {100*hi:.1f}%]   width {100*(hi-lo):.1f} pts")
    for f in ("verdict", "rescored_verdict", "final_verdict"):
        if any(f in run[c] for c in ids):
            sub = [is_ok(run[c], f) for c in ids]
            print(f"    {f:18} {sum(sub):>2}/{len(ids)} = {100*sum(sub)/len(ids):.1f}%")

    if not args.against:
        return 0

    base = load(Path(args.against))
    paired = [c for c in ids if c in base]
    print(f"\nPAIRED vs {args.against}  ({len(paired)} case(s) in both)")
    a = lambda c: is_ok(run[c], args.field)
    b_ = lambda c: is_ok(base[c], args.field)
    fixed = [c for c in paired if not b_(c) and a(c)]
    broke = [c for c in paired if b_(c) and not a(c)]
    bp, blo, bhi = bootstrap_ci([b_(c) for c in paired])
    ap_, alo, ahi = bootstrap_ci([a(c) for c in paired])
    print(f"  baseline {sum(b_(c) for c in paired)}/{len(paired)} = {100*bp:.1f}% "
          f"[{100*blo:.1f}, {100*bhi:.1f}]")
    print(f"  this run {sum(a(c) for c in paired)}/{len(paired)} = {100*ap_:.1f}% "
          f"[{100*alo:.1f}, {100*ahi:.1f}]")
    print(f"  FIXED  ({len(fixed)}): {', '.join(fixed) or '-'}")
    print(f"  BROKE  ({len(broke)}): {', '.join(broke) or '-'}")
    p = sign_test(len(fixed), len(broke))
    print(f"  discordant {len(fixed)+len(broke)}  sign test p = {p:.3f}")

    delta = 100 * (ap_ - bp)
    width = 100 * max(bhi - blo, ahi - alo)
    verdict = ("UNPROVEN — the delta is inside the confidence interval"
               if abs(delta) < width / 2 or p > 0.05
               else "supported by the paired test")
    print(f"\n  delta {delta:+.1f} pts against an interval ~{width:.0f} pts wide: {verdict}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
