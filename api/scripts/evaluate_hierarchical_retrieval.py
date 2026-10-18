"""Compare gated Phase D retrieval checkpoints without any SQL generation.

From api/ (PowerShell accepts these as single-line commands):
  python scripts/evaluate_hierarchical_retrieval.py --checkpoints baseline,fusion,graph,selective
  python scripts/evaluate_hierarchical_retrieval.py --reranker-subset --checkpoints baseline,graph
  python scripts/evaluate_hierarchical_retrieval.py --case H01,H06 --checkpoints shadow,active

Use --suite orbhrm_dump for the separate restored test database (lowercase
metadata schema). EVAL_ORBHRM_DUMP_DATASOURCE_ID can pin its active registration.
Indexes must already be fresh.
No index repair, SQL-generation node, target connection or result cache is used.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

API_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(API_DIR))

from eval.datasets import SUITE_NAMES, get_suite  # noqa: E402
from eval.hierarchical import CHECKPOINTS, RERANKER_CASES, evaluate  # noqa: E402


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--suite", choices=SUITE_NAMES, default="orbhrm")
    p.add_argument("--checkpoints", default="baseline,fusion,graph,selective")
    p.add_argument("--case", help="Comma-separated case IDs; unresolved footprints are reported.")
    p.add_argument("--repeat", type=int, default=None)
    p.add_argument("--rerank", action="store_true", help="Use the existing live table reranker.")
    p.add_argument("--reranker-subset", action="store_true", help="Fixed eight-case subset, live reranker, three trials by default.")
    p.add_argument("--output", type=Path, help="Scorecard JSON; defaults to gitignored eval/results/.")
    p.add_argument("--debug-output", type=Path, help="Explicit export containing plans and authorized deep context, without vectors.")
    return p


def report(scorecard):
    lines = [f"# {scorecard['suite']} hierarchical retrieval checkpoints", "",
        f"Target: {scorecard['evaluation_target']['datasource_name']} / `{scorecard['evaluation_target']['schema']}`.",
        f"Repeat: {scorecard['repeat']}; live reranker: {scorecard['reranker_enabled']}.",
        "No SQL generation or target execution. New production defaults remain inactive.", "",
        "| Checkpoint | Cases | Recall@5 | Recall@8 | Recall@12 | Table MRR | Column@5 | Column@10 | Column@20 | Column MRR | Latency s | Prompt chars |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for name, stage in scorecard["checkpoints"].items():
        m = stage["metrics"]
        fields = [m.get(k) for k in ("table_recall@5", "table_recall@8", "table_recall@12", "table_mrr",
            "column_retrieval_recall@5", "column_retrieval_recall@10", "column_retrieval_recall@20",
            "column_mrr", "elapsed_s", "prompt_chars")]
        lines.append("| " + " | ".join(map(str, [name, stage["cases"], *fields])) + " |")
        if stage["failed_cases"]:
            lines.append(f"\n{name}: failed cases {', '.join(stage['failed_cases'])}; this checkpoint is not a valid activation gate.")
        if stage["unresolved_column_footprints"]:
            lines.append(f"\n{name}: unresolved column footprints {', '.join(stage['unresolved_column_footprints'])}.")
    lines.extend(["", *scorecard["limitations"]])
    return "\n".join(lines) + "\n"


async def run(args):
    from eval.runner import _select_cases
    suite = get_suite(args.suite)
    checkpoints = [name.strip() for name in args.checkpoints.split(",") if name.strip()]
    if not checkpoints or len(checkpoints) != len(set(checkpoints)) or set(checkpoints) - set(CHECKPOINTS):
        raise ValueError("Checkpoints must be a nonempty, unique subset of " + ", ".join(CHECKPOINTS))
    if args.reranker_subset and args.case:
        raise ValueError("--reranker-subset already selects its fixed cases; omit --case")
    ids = set(RERANKER_CASES) if args.reranker_subset else ({x.strip().upper() for x in args.case.split(",")} if args.case else None)
    cases = _select_cases(suite, category=None, only_ids=ids, retrieval_only=True)
    if not cases or (ids and ids - {c["id"] for c in cases}):
        raise ValueError("Case selection is empty or contains unknown IDs")
    repeat = args.repeat if args.repeat is not None else 3 if args.reranker_subset else 1
    if repeat < 1:
        raise ValueError("--repeat must be positive")
    scorecard, details = await evaluate(suite, cases, checkpoints, repeat=repeat,
        rerank=args.rerank or args.reranker_subset, debug=bool(args.debug_output))
    scorecard["generated_at"] = datetime.now(timezone.utc).isoformat()
    stamp = scorecard["generated_at"].replace(":", "-").replace(".", "-")
    output = args.output or API_DIR / "eval" / "results" / f"{suite.name}-hierarchical-retrieval-{stamp}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(scorecard, indent=2, default=str), encoding="utf-8")
    markdown = report(scorecard)
    output.with_suffix(".md").write_text(markdown, encoding="utf-8")
    if args.debug_output:
        args.debug_output.parent.mkdir(parents=True, exist_ok=True)
        args.debug_output.write_text(json.dumps({"evaluation_target": scorecard["evaluation_target"],
            "checkpoints": details}, indent=2, default=str), encoding="utf-8")
    print(markdown, flush=True)
    print(f"Scorecard: {output}", flush=True)
    return 2 if any(stage["failed_cases"] or not stage["cases"]
                    for stage in scorecard["checkpoints"].values()) else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = parser().parse_args()
    try:
        raise SystemExit(asyncio.run(run(args)))
    except Exception as exc:
        # Pydantic/driver errors may include entire settings or connection URLs.
        # Only our fixed evaluation/CLI messages are safe for this console.
        message = str(exc) if type(exc) is ValueError and str(exc).startswith((
            "Evaluation ", "Explicit evaluation ", "Checkpoints ", "Case selection ",
            "--repeat ", "--reranker-subset ")) else type(exc).__name__
        raise SystemExit(f"Evaluation stopped: {message}") from None
