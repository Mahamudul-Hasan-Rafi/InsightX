"""
eval/taxonomy.py
────────────────
Phase A4 — tag every NON-passing case with the pipeline LAYER it failed in.

Before this, diagnosis was guesswork because only the final SQL was measured.
The layers, in the order they are checked (earliest pipeline stage wins —
a table that never reached the prompt explains everything downstream of it):

  golden_error           the reference itself failed; not a pipeline failure
  table_retrieval_miss   a required table never reached the prompt
  bridge_miss            all tables present, but no join edge was shown for a
                         required table pair
  column_grounding       a required column is absent from the DDL shown
  dialect                execution failed with an engine error (ORA-/syntax)
  unrequested_filter     the SQL filters a column the reference does not
  critic_miss            the critic reviewed and approved SQL whose VALUES are
                         wrong
  generation_reasoning   everything needed was present and it is still wrong

Layers that cannot be derived mechanically — code_value_semantics,
join_semantics, genuine_ambiguity, missing_semantic_metadata — come from a
manual `failure_layer` on the dataset case, which always overrides.
"""

from __future__ import annotations

from typing import Any, Optional

import sqlglot
from sqlglot import exp

from eval import matcher
from eval.footprint import Footprint

AUTO_LAYERS = (
    "golden_error", "table_retrieval_miss", "bridge_miss", "column_grounding",
    "dialect", "unrequested_filter", "critic_miss", "generation_reasoning",
)
MANUAL_LAYERS = (
    "code_value_semantics", "join_semantics", "genuine_ambiguity",
    "missing_semantic_metadata",
)


def filtered_columns(sql: str, dialect: str = "oracle") -> set[str]:
    """Upper-cased column NAMES referenced inside WHERE clauses (all levels)."""
    try:
        parsed = sqlglot.parse_one(sql, dialect=dialect)
    except Exception:  # noqa: BLE001
        return set()
    if parsed is None:
        return set()
    out: set[str] = set()
    for where in parsed.find_all(exp.Where):
        for col in where.find_all(exp.Column):
            if col.name:
                out.add(col.name.upper())
    return out


def classify_failure(
    *,
    case: dict[str, Any],
    outcome: str,
    metrics: Optional[dict[str, Any]],
    generated_sql: str,
    error_detail: str,
    critic_verdict: str,
    footprint: Footprint,
) -> Optional[str]:
    """Return the failure layer for one case, or None when it passed."""
    if outcome in (matcher.PASS, matcher.CAVEAT_PASS):
        return None
    if case.get("failure_layer"):
        return case["failure_layer"]
    if outcome == matcher.ERROR_GOLDEN:
        return "golden_error"

    m = metrics or {}
    if m.get("selected_recall") is not None and m["selected_recall"] < 1.0:
        return "table_retrieval_miss"
    if m.get("bridge_recall") is not None and m["bridge_recall"] < 1.0:
        return "bridge_miss"
    if m.get("column_recall") is not None and m["column_recall"] < 1.0:
        return "column_grounding"
    if outcome == matcher.FAIL_EXEC:
        return "dialect"
    if outcome in (matcher.FAIL_ROWS, matcher.FAIL_COLUMNS) and generated_sql:
        extra = filtered_columns(generated_sql) - filtered_columns(case.get("golden_sql", ""))
        if extra:
            return "unrequested_filter"
        if critic_verdict in ("pass", "verified_fix"):
            return "critic_miss"
    return "generation_reasoning"
