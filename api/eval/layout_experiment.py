"""
eval/layout_experiment.py
──────────────────────────
A/B the SQL-prompt section orderings defined in agent/prompt_layout.py.

    cd api
    python -m eval.layout_experiment --dataset orbhrm-codelookup \
           --layouts legacy,v2a,v2b,v2c --repeat 2

WHY A SEPARATE MODULE
─────────────────────
`eval.runner` scores ONE configuration and writes one scorecard. This drives it
once per layout, then does the thing a per-run scorecard cannot: a PAIRED
comparison of the same case under two orderings.

WHY PAIRED, AND WHY McNEMAR
───────────────────────────
Net accuracy hides the result. A layout that fixes three cases and breaks three
others scores identically to one that changes nothing, and the two are not the
same finding at all — the first means the ordering matters and we have the sign
wrong somewhere, the second means it does not matter.

So the headline here is the FLIP TABLE: which cases went wrong->right and which
right->wrong. McNemar's exact test is the right significance test for exactly
this shape (paired binary outcomes, same items under two conditions): it looks
only at the DISCORDANT pairs and ignores the cases that agree, which are
uninformative about a difference.

With ~15 cases the test will rarely reach p<0.05 — six discordant pairs all in
one direction gives p=0.031, five gives 0.063. That is a property of the sample
size, not a defect: the honest output is "this many flipped each way, p=X",
never a bare accuracy delta presented as an improvement.

WHAT IS HELD CONSTANT
─────────────────────
Same model, temperature, dataset, repeat count and settings; one layout at a
time in a single process; no shared chat history between cases. The only thing
that varies is the section order. For the experiment proper the semantic critic
should be disabled (SEMANTIC_CRITIC_ENABLED=false) so the measurement is of the
generator rather than of a reviewer that fires on ~20% of calls and times out
on some of them.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from math import comb
from pathlib import Path

REPORTS = Path(__file__).resolve().parent / "reports"
_CASE_ROW = re.compile(r"^\|\s*(\w+\d+)\s*\|\s*(\w+)\s*\|[^|]*\|\s*`?(\w+)`?\s*\|")
_PASSING = {"PASS", "PASS_COLUMN_SUBSET"}

def nl_join(parts: list[str]) -> str:
    """Join with a plain LF. Written as chr(10) because this file has been
    edited through shell heredocs that collapse an escaped newline into a real
    one, which silently breaks the literal."""
    return chr(10).join(parts)


def mcnemar_exact(n01: int, n10: int) -> float:
    """
    Two-sided exact McNemar p-value for paired binary outcomes.

    n01 / n10 are the DISCORDANT counts (the cases where the two layouts
    disagree). Concordant cases carry no information about a difference and are
    deliberately excluded — that is the whole point of the test.

    Under the null "a flip is equally likely in either direction", the number
    of flips one way is Binomial(n01+n10, 0.5). Exact rather than the
    chi-square approximation because the counts here are single digits, where
    the approximation is poor.
    """
    n = n01 + n10
    if n == 0:
        return 1.0
    k = min(n01, n10)
    tail = sum(comb(n, i) for i in range(0, k + 1)) / (2 ** n)
    return min(1.0, 2 * tail)


def _parse_outcomes(stdout: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in stdout.splitlines():
        m = _CASE_ROW.match(line.strip())
        if m:
            out.setdefault(m.group(1), m.group(3))
    return out


def _run_layout(layout: str, dataset: str, repeat: int) -> tuple[dict[str, str], str]:
    env = dict(os.environ)
    # The experiment measures the GENERATOR. The critic rewrites its output,
    # fires on roughly a fifth of calls and sometimes times out, which would
    # add variance attributable to neither layout.
    env.setdefault("SEMANTIC_CRITIC_ENABLED", "false")
    proc = subprocess.run(
        [sys.executable, "-m", "eval.runner", "--dataset", dataset,
         "--repeat", str(repeat), "--layout", layout],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    # Keep STDERR too. The pipeline logs timeouts, provider 429s, Oracle errors
    # and critic failures there, and an earlier version of this function kept
    # only stdout — so grepping the saved log for "TimeoutError" returned zero
    # whether or not any had occurred. A measurement harness that cannot see
    # its own failures is worse than none: it reports a clean number over a
    # run that may have been degraded throughout.
    #
    # Tail-bounded because an INFO-level run produces megabytes; the tail is
    # where a late failure lands, and the per-case JSON the runner now always
    # writes carries the authoritative per-case detail regardless.
    stderr_tail = proc.stderr[-20000:] if proc.stderr else ""
    combined = proc.stdout + nl_join(["", "--- STDERR (tail) ---", stderr_tail])
    return _parse_outcomes(proc.stdout), combined


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dataset", default="orbhrm-codelookup")
    ap.add_argument("--layouts", default="legacy,v2a,v2b,v2c")
    ap.add_argument("--repeat", type=int, default=2)
    args = ap.parse_args()

    layouts = [x.strip() for x in args.layouts.split(",") if x.strip()]
    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    results: dict[str, dict[str, str]] = {}
    for layout in layouts:
        print(f"\n=== LAYOUT {layout} (repeat={args.repeat}) ===", flush=True)
        outcomes, raw = _run_layout(layout, args.dataset, args.repeat)
        (REPORTS / f"{stamp}-{layout}.log").write_text(raw, encoding="utf-8")
        results[layout] = outcomes
        passed = sum(1 for v in outcomes.values() if v in _PASSING)
        print(f"LAYOUT {layout}: {passed}/{len(outcomes)} PASS", flush=True)

    base = layouts[0]
    cases = sorted({c for r in results.values() for c in r})
    lines = [f"# Prompt layout experiment — {stamp}", "",
             f"Dataset `{args.dataset}` · repeat {args.repeat} · baseline `{base}` · "
             f"semantic critic disabled", "",
             "| Case | " + " | ".join(f"`{l}`" for l in layouts) + " |",
             "| --- | " + " | ".join("---" for _ in layouts) + " |"]
    for c in cases:
        lines.append(f"| {c} | " + " | ".join(f"`{results[l].get(c, '-')}`" for l in layouts) + " |")

    lines += ["", "| Layout | Passed | of |", "| --- | --- | --- |"]
    for l in layouts:
        lines.append(f"| `{l}` | {sum(1 for v in results[l].values() if v in _PASSING)} "
                     f"| {len(results[l])} |")

    # The part a net accuracy figure cannot show.
    lines += ["", "## Paired comparison against `" + base + "`", ""]
    for l in layouts[1:]:
        gained = [c for c in cases
                  if results[l].get(c) in _PASSING and results[base].get(c) not in _PASSING]
        lost = [c for c in cases
                if results[base].get(c) in _PASSING and results[l].get(c) not in _PASSING]
        p = mcnemar_exact(len(gained), len(lost))
        lines += [
            f"### `{l}`", "",
            f"- wrong -> right: **{len(gained)}** {', '.join(gained) or '-'}",
            f"- right -> wrong: **{len(lost)}** {', '.join(lost) or '-'}",
            f"- net: **{len(gained) - len(lost):+d}** · McNemar exact two-sided **p = {p:.3f}**",
            "",
        ]
        if len(gained) + len(lost) == 0:
            lines.append("No case changed outcome. The ordering made no measurable "
                         "difference on this set.")
        elif p >= 0.05:
            lines.append("Not significant at 0.05. With this many cases that is the "
                         "expected result for anything short of a large effect — "
                         "report the flips, not the net.")
        lines.append("")

    report = "\n".join(lines)
    (REPORTS / f"prompt_layout_{stamp}.md").write_text(report, encoding="utf-8")
    print("\n" + report)
    print(f"\nWritten to {REPORTS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
