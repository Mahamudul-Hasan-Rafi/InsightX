"""
eval/intent_compare.py
───────────────────────
Compare intent-benchmark runs by SEVERITY, across repeats.

One run is not a measurement: eval/VARIANCE.md documents a 6.9-point spread on
identical code. This tool takes several result files per variant (written by
eval.intent_runner), scores each with eval.intent_severity, and reports per
variant the min..max of every tier plus the cases that were critical/high in
ANY run — a case that fails one run in three is still a case that fails.

USAGE
─────
  .venv/Scripts/python.exe -m eval.intent_compare \
      --dataset eval/datasets/intent_gold.jsonl \
      --baseline eval/results/intent_structured_A.json eval/results/intent_structured_B.json \
      --candidate eval/results/intent_structured_C.json eval/results/intent_structured_D.json

Gate: the candidate's WORST run may not exceed the baseline's WORST run in
critical or high. Comparing worst-to-worst is deliberate — it is the
conservative reading of a noisy measurement, and it is exactly the direction
in which a regression would hide behind a lucky run.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from eval.intent_runner import load_cases
from eval.intent_severity import relation_group, severity_report

_TIERS = ("critical", "high", "low")


def _route_accuracy(records: list[dict[str, Any]]) -> float:
    if not records:
        return 0.0
    return sum(1 for r in records
               if (r.get("predicted") or {}).get("route") == r["expected"]["route"]) / len(records)


def _relation_group_accuracy(records: list[dict[str, Any]]) -> float:
    scored = [r for r in records if relation_group(r["expected"].get("relation"))]
    if not scored:
        return 0.0
    hits = sum(1 for r in scored
               if relation_group((r.get("predicted") or {}).get("relation"))
               == relation_group(r["expected"].get("relation")))
    return hits / len(scored)


def summarise(paths: list[str], cases: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Severity across several runs of one variant."""
    runs = []
    for p in paths:
        data = json.loads(Path(p).read_text(encoding="utf-8"))
        # Judge EVERY run against the CURRENT dataset labels, not the labels
        # frozen into the result file when it ran. Otherwise relabelling a case
        # (e.g. the intent-v6 three-relation relabel) would score the baseline
        # and the candidate against different answers, and the comparison would
        # measure the relabel instead of the change.
        records = [
            {**r, "expected": cases[r["id"]]["expected"]} if r["id"] in cases else r
            for r in data["records"]
        ]
        rep = severity_report(records, cases)
        sc = data["score"]
        runs.append({
            "path": p,
            "prompt": data["meta"].get("prompt_version"),
            "counts": rep["counts"],
            "cases": rep["cases"],
            "route_accuracy": _route_accuracy(records),
            # By BEHAVIOUR GROUP (independent / dependent / correction), so a
            # five-label v5 run and a three-label v6 run are comparable.
            "relation_accuracy": _relation_group_accuracy(records),
            "escalation_rate": sc["escalation_rate"],
            "p95_ms": sc["latency_ms"]["p95"],
            "inert": rep["inert_relation_differences"],
        })
    worst = {t: max(r["counts"][t] for r in runs) for t in _TIERS}
    best = {t: min(r["counts"][t] for r in runs) for t in _TIERS}
    ever: dict[str, set[str]] = {t: set() for t in _TIERS}
    for r in runs:
        for t in _TIERS:
            ever[t] |= {f"{x['id']}:{x['code']}" for x in r["cases"][t]}
    return {"runs": runs, "worst": worst, "best": best,
            "ever": {t: sorted(v) for t, v in ever.items()}}


def _range(vals: list[float], pct: bool = False) -> str:
    lo, hi = min(vals), max(vals)
    f = (lambda v: f"{v * 100:.1f}%") if pct else (lambda v: f"{v:.0f}")
    return f(lo) if lo == hi else f"{f(lo)}–{f(hi)}"


def render(name: str, s: dict[str, Any]) -> str:
    runs = s["runs"]
    lines = [
        f"### {name}  ({len(runs)} run(s), prompt {runs[0]['prompt']})",
        "",
        "| metric | range across runs |",
        "|---|---|",
    ]
    for t in _TIERS:
        lines.append(f"| {t} | {_range([r['counts'][t] for r in runs])} |")
    lines += [
        f"| route accuracy | {_range([r['route_accuracy'] for r in runs], pct=True)} |",
        f"| relation accuracy (by behaviour group) | {_range([r['relation_accuracy'] or 0 for r in runs], pct=True)} |",
        f"| escalated to verifier | {_range([r['escalation_rate'] for r in runs], pct=True)} |",
        f"| p95 latency (ms) | {_range([r['p95_ms'] for r in runs])} |",
        f"| inert relation differences | {_range([r['inert'] for r in runs])} |",
        "",
    ]
    for t in ("critical", "high"):
        lines.append(f"- **{t} in any run:** " + (", ".join(s["ever"][t]) or "none"))
    return "\n".join(lines) + "\n"


def main() -> int:
    p = argparse.ArgumentParser(description="Severity comparison across intent runs")
    p.add_argument("--dataset", required=True)
    p.add_argument("--baseline", nargs="+", required=True)
    p.add_argument("--candidate", nargs="*", default=[])
    p.add_argument("--out", help="Write the markdown report here as well.")
    a = p.parse_args()

    cases = {c["id"]: c for c in load_cases(Path(a.dataset))}
    base = summarise(a.baseline, cases)
    out = [f"# Intent severity comparison — {Path(a.dataset).name}", "", render("baseline", base)]
    passed = True
    if a.candidate:
        cand = summarise(a.candidate, cases)
        out.append(render("candidate", cand))
        reasons = [f"{t}: worst run {base['worst'][t]} -> {cand['worst'][t]}"
                   for t in ("critical", "high") if cand["worst"][t] > base["worst"][t]]
        passed = not reasons
        out.append("## Gate: " + ("PASS" if passed else "FAIL — " + "; ".join(reasons)))
    text = "\n".join(out)
    print(text)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
