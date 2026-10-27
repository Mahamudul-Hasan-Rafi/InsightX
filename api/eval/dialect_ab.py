"""
eval/dialect_ab.py
───────────────────
Three-arm A/B of the seeded ORBHRM dialect against the 20-case golden set.

    cd api && python -m eval.dialect_ab            # all three arms
    cd api && python -m eval.dialect_ab --arms A,C

ARMS
────
  A  dialect ON, code-domain grounding OFF   <- the state shipped today
  B  dialect text OFF, grounding OFF         <- isolates the PROSE contribution
  C  dialect ON, grounding ON                <- does grounding add on top

WHAT ARM B DOES AND DOES NOT REVERT
───────────────────────────────────
It deactivates the dialect ROW only. The four `table_relationships.join_condition`
overrides stay in place in every arm, deliberately: reverting them would restore
a join that is MEASURED to match zero rows (0 of 511), so arm B would not be a
"before" state, it would be a known-broken state, and every arm-B failure would
be attributable to that rather than to the missing prose. The overrides are
justified on their own evidence and are not what this experiment is testing.

READING THE RESULT
──────────────────
Single-pass. eval/VARIANCE.md documents a 6.9-point spread on identical code,
which on 20 cases is about two cases — so a 1-2 case difference between arms
here is NOT a result. This run exists to find WHICH cases moved; the movers
then get `--repeat 3` and only a case that moves consistently counts.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from app.db.session import AsyncSessionLocal

DATASOURCE_ID = "4a969ece-60be-44fd-a011-3d388d3dabc5"
SCHEMA_NAME   = "ORBHRM"
OUT_DIR       = Path(__file__).resolve().parent / "results" / "dialect-ab"

ARMS: dict[str, tuple[bool, bool, str]] = {
    # arm: (dialect_active, grounding_enabled, label)
    "A": (True,  False, "dialect ON,  grounding OFF"),
    "B": (False, False, "dialect OFF, grounding OFF"),
    "C": (True,  True,  "dialect ON,  grounding ON"),
}

_CASE_ROW = re.compile(r"^\|\s*(H[A-Z]?\d+)\s*\|\s*(\w+)\s*\|[^|]*\|\s*`?(\w+)`?\s*\|")


async def _set_dialect_active(active: bool) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(
            text("UPDATE datasource_dialects SET is_active = :a, updated_at = NOW() "
                 "WHERE datasource_id = CAST(:ds AS uuid) AND UPPER(schema_name) = :sc"),
            {"a": active, "ds": DATASOURCE_ID, "sc": SCHEMA_NAME},
        )
        # The generation context is cached per datasource; without this bump an
        # arm can be scored against the PREVIOUS arm's context.
        from app.modules.nl_query.result_cache import bump_context_version
        await bump_context_version(DATASOURCE_ID, db)
        await db.commit()


def _parse(stdout: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in stdout.splitlines():
        m = _CASE_ROW.match(line.strip())
        if m:
            out[m.group(1)] = m.group(3)
    return out


def _run_arm(arm: str, repeat: int, cases: str | None, dataset: str) -> tuple[dict[str, str], str]:
    env = dict(os.environ)
    env["CODE_DOMAIN_GROUNDING_ENABLED"] = "true" if ARMS[arm][1] else "false"
    cmd = [sys.executable, "-m", "eval.runner", "--dataset", dataset,
           "--repeat", str(repeat)]
    if cases:
        cmd += ["--case", cases]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    return _parse(proc.stdout), proc.stdout + "\n--- STDERR ---\n" + proc.stderr[-4000:]


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--arms", default="A,B,C")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--case", default=None, help="comma-separated case ids")
    ap.add_argument("--dataset", default="orbhrm",
                    help="golden set to run (orbhrm | orbhrm-codelookup)")
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    results: dict[str, dict[str, str]] = {}

    try:
        for arm in [a.strip().upper() for a in args.arms.split(",") if a.strip()]:
            active, grounding, label = ARMS[arm]
            print(f"\n=== ARM {arm}: {label} (repeat={args.repeat}) ===", flush=True)
            await _set_dialect_active(active)
            outcomes, raw = _run_arm(arm, args.repeat, args.case, args.dataset)
            (OUT_DIR / f"{stamp}-arm{arm}.log").write_text(raw, encoding="utf-8")
            results[arm] = outcomes
            passed = sum(1 for v in outcomes.values() if v == "PASS")
            print(f"ARM {arm}: {passed}/{len(outcomes)} PASS", flush=True)
    finally:
        # Never leave the dialect switched off because a run was interrupted.
        await _set_dialect_active(True)
        print("\n[dialect restored to active]", flush=True)

    # ── Per-case comparison ────────────────────────────────────────────────
    arms = list(results)
    all_cases = sorted({c for r in results.values() for c in r})
    lines = [f"# Dialect A/B — {stamp}", "",
             "| Case | " + " | ".join(f"{a} ({ARMS[a][2]})" for a in arms) + " | moved |",
             "| --- | " + " | ".join("---" for _ in arms) + " | --- |"]
    movers: list[str] = []
    for case in all_cases:
        vals = [results[a].get(case, "—") for a in arms]
        moved = "yes" if len(set(vals)) > 1 else ""
        if moved:
            movers.append(case)
        lines.append(f"| {case} | " + " | ".join(f"`{v}`" for v in vals) + f" | {moved} |")
    lines += ["", "| Arm | PASS | of |", "| --- | --- | --- |"]
    for a in arms:
        lines.append(f"| {a} | {sum(1 for v in results[a].values() if v == 'PASS')} "
                     f"| {len(results[a])} |")
    if movers:
        lines += ["", f"Movers: {','.join(movers)}"  # at repeat>1 these ARE confirmed,
                  "", "Confirm with:",
                  f"    python -m eval.dialect_ab --arms {','.join(arms)} "
                  f"--repeat 3 --case {','.join(movers)}"]
    else:
        lines += ["", "No case changed outcome between arms."]

    report = "\n".join(lines)
    (OUT_DIR / f"{stamp}-summary.md").write_text(report, encoding="utf-8")
    print("\n" + report)
    print(f"\nWritten to {OUT_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
