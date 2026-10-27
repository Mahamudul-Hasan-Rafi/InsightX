"""
eval/pruning/rerun_infra_failures.py
────────────────────────────────────
Remove records that failed for INFRASTRUCTURE reasons so the harness's
`--resume` will re-run exactly those cases, and nothing else.

    cd api
    python -m eval.pruning.rerun_infra_failures --run eval/reports/<dir>          # report
    python -m eval.pruning.rerun_infra_failures --run eval/reports/<dir> --apply  # strip

WHAT COUNTS AS INFRASTRUCTURE, AND WHY THE DISTINCTION IS NOT A LOOPHOLE
────────────────────────────────────────────────────────────────────────
A provider rate limit, a connection reset or a 5xx says nothing about whether
the pipeline can answer the question — it says the request never reached a
model. Scoring it as a wrong answer measures the provider, and on a 27-case
suite one such case is 3.7 points.

The opposite mistake is worse, so the filter is deliberately narrow: ONLY
errors whose recorded cause matches a transport/quota class are eligible. A
timeout is NOT included — a query too slow to finish is a real property of the
SQL the pipeline wrote. Neither is "no SQL produced", which is a generation
failure. Anything the filter does not recognise stays as a failure.

Every removal is printed with its recorded cause, and the re-run is reported
separately in the write-up rather than folded silently into the headline, so a
reader can see how many cases were retried and why.

WHY THIS IS NEEDED NOW AND WAS NOT BEFORE
─────────────────────────────────────────
The eval determinism pin sets `allow_fallbacks: False` on a single OpenRouter
provider, which is what makes two arms comparable — and also removes the spare
capacity that previously absorbed a rate limit. Determinism and resilience pull
in opposite directions here; this script pays for the former without letting it
corrupt the measurement.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

# Transport / quota classes only. Deliberately excludes TimeoutError and
# "no SQL produced": both are real pipeline outcomes.
_INFRA = re.compile(
    r"(RateLimitError|429|Too Many Requests|APIConnectionError|ConnectionError|"
    r"ConnectionReset|RemoteProtocolError|ServiceUnavailable|InternalServerError|"
    r"BadGateway|50[234])", re.I)

_FAIL_VERDICTS = {"EXEC_ERROR", "REF_ERROR"}


def cause_of(rec: dict) -> str:
    """Everything that records why this case failed, as one searchable string."""
    bits = [str(rec.get("verdict_reason") or "")]
    for t in (rec.get("timeouts_or_reruns") or []):
        bits.append(str(t.get("outcome") or ""))
        bits.append(str(t.get("error_kind") or ""))
    bits.append(str(rec.get("execution_error") or ""))
    return " | ".join(b for b in bits if b)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", required=True)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    p = Path(args.run) / "examples.jsonl"
    if not p.exists():
        print(f"no examples.jsonl in {args.run}")
        return 1
    rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]

    infra, kept = [], []
    for r in rows:
        cause = cause_of(r)
        if r.get("verdict") in _FAIL_VERDICTS and _INFRA.search(cause):
            infra.append((r["example_id"], cause[:120]))
        else:
            kept.append(r)

    print(f"{len(rows)} record(s); {len(infra)} infrastructure failure(s)")
    for cid, why in infra:
        print(f"  {cid}: {why}")
    other = [(r["example_id"], cause_of(r)[:90]) for r in kept
             if r.get("verdict") in _FAIL_VERDICTS]
    if other:
        print(f"\n{len(other)} failure(s) KEPT as real (not infrastructure):")
        for cid, why in other:
            print(f"  {cid}: {why}")

    if not infra:
        print("\nnothing to strip.")
        return 0
    if not args.apply:
        print("\nDRY RUN — re-run with --apply, then re-invoke the harness with "
              "--resume to redo exactly these cases.")
        return 0

    bak = p.with_suffix(".jsonl.before_infra_rerun")
    if not bak.exists():
        bak.write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    p.write_text("\n".join(json.dumps(r, default=str) for r in kept) + "\n",
                 encoding="utf-8")
    print(f"\nstripped {len(infra)} record(s); original kept at {bak.name}")
    print("now re-run the harness with --resume to redo exactly those cases.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
