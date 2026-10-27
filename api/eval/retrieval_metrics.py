"""
eval/retrieval_metrics.py
─────────────────────────
Phase A4 — retrieval metrics computed from the pipeline's own trace fields
(`retrieval_trace`, `selected_tables`, `schema_context`, `join_paths`,
`prompt_chars`) against a golden case's footprint (eval/footprint.py).

All functions are PURE and unit-tested; the runner only gathers inputs.

  table_recall_at_k   fraction of required tables ranked within the top K
                      (dense rank; equivalents honoured)
  table_mrr           mean reciprocal rank of the required tables
                      (a table absent from the ranking contributes 0)
  selected_recall     fraction of required tables that reached the prompt at
                      all — includes grounding appends, which have no rank
  column_recall       fraction of required columns that appear in the DDL
                      the model was actually shown
  bridge_recall       fraction of required TABLE PAIRS for which some join
                      edge between them was shown
  candidate_precision fraction of selected tables that were required
"""

from __future__ import annotations

import re
from typing import Any

from eval.footprint import Footprint, edge_tables

RECALL_KS = (5, 8, 12)

# Trace reasons for tables added AFTER the semantic top-k: value grounding's
# lookup tables and (2026-10-18) the tables an applied query rule declares in
# required_tables. They carry their real position as `final_rank` (13+), so
# rank-based Recall@K counts them where they sit and `selected_recall` counts
# them as having reached the prompt.
APPEND_REASONS = ("code_domain_append", "code_row_append", "rule_required_append")


def _ranks(retrieval_trace: list[dict[str, Any]],
           selected_tables: list[str] | None = None) -> dict[str, int]:
    """
    TABLE -> best rank (1-based).

    Uses the trace's `dense_rank` when the selector reports one. The hybrid
    selector (3-channel RRF + LLM rerank) does NOT — its trace carries
    dense_rank=None for every table — and with only that source every
    Recall@K and the MRR were 0.000 on every case, which read as "retrieval is
    broken" when `selected_recall` said 75% of the needed tables were in fact
    shown. Without a reported rank, the position in `selected_tables` IS the
    fused-and-reranked order the selector returned, so that is the rank.
    """
    out: dict[str, int] = {}
    for r in retrieval_trace or []:
        rank = r.get("final_rank") or r.get("dense_rank")
        name = (r.get("table") or "").upper()
        if rank is None or not name:
            continue
        out[name] = min(rank, out.get(name, rank))
    if not out:
        for i, name in enumerate(selected_tables or [], 1):
            out.setdefault((name or "").upper(), i)
    return out


def _best_rank(table: str, fp: Footprint, ranks: dict[str, int]) -> int | None:
    candidates = [table] + sorted(fp.acceptable.get(table, set()))
    found = [ranks[c] for c in candidates if c in ranks]
    return min(found) if found else None


def table_recall_at_k(fp: Footprint, retrieval_trace: list[dict[str, Any]], k: int,
                      selected_tables: list[str] | None = None) -> float | None:
    if not fp.tables:
        return None
    ranks = _ranks(retrieval_trace, selected_tables)
    hit = sum(1 for t in fp.tables if (r := _best_rank(t, fp, ranks)) is not None and r <= k)
    return hit / len(fp.tables)


def table_mrr(fp: Footprint, retrieval_trace: list[dict[str, Any]],
              selected_tables: list[str] | None = None) -> float | None:
    if not fp.tables:
        return None
    ranks = _ranks(retrieval_trace, selected_tables)
    total = 0.0
    for t in fp.tables:
        r = _best_rank(t, fp, ranks)
        total += (1.0 / r) if r else 0.0
    return total / len(fp.tables)


def selected_recall(fp: Footprint, selected_tables: list[str]) -> float | None:
    if not fp.tables:
        return None
    return len(fp.satisfied_tables(set(selected_tables or []))) / len(fp.tables)


_DDL_TABLE_RE = re.compile(r'^--\s*Table:\s*[^.\s]+\.\s*"?([A-Za-z0-9_$#]+)"?', re.M)


def ddl_columns(schema_context: str) -> set[tuple[str, str]]:
    """
    (TABLE, COLUMN) pairs present in the rendered DDL. Parses the exact layout
    context_builder.build_schema_context emits: a "-- Table: SCHEMA.T" header,
    then "    COLUMN TYPE ... -- annotation" lines until ");".
    """
    out: set[tuple[str, str]] = set()
    current: str | None = None
    for line in (schema_context or "").splitlines():
        m = _DDL_TABLE_RE.match(line)
        if m:
            current = m.group(1).upper()
            continue
        if current is None:
            continue
        stripped = line.strip()
        if stripped.startswith(");"):
            current = None
            continue
        if line.startswith("    ") and not stripped.startswith("--"):
            name = stripped.split()[0].strip('",') if stripped.split() else ""
            if name:
                out.add((current, name.upper()))
    return out


def column_recall(fp: Footprint, schema_context: str) -> float | None:
    if not fp.columns:
        return None
    shown = ddl_columns(schema_context)
    return len(fp.columns & shown) / len(fp.columns)


def bridge_recall(fp: Footprint, join_paths: list[dict[str, Any]]) -> float | None:
    """Required TABLE pairs with at least one shown join edge between them."""
    required_pairs = {edge_tables(e) for e in fp.joins if len(edge_tables(e)) == 2}
    if not required_pairs:
        return None
    shown_pairs = {
        frozenset({(p.get("from_table") or "").upper(), (p.get("to_table") or "").upper()})
        for p in join_paths or []
    }
    return len(required_pairs & shown_pairs) / len(required_pairs)


def candidate_precision(fp: Footprint, selected_tables: list[str]) -> float | None:
    if not selected_tables:
        return None
    required_or_equiv = set(fp.tables)
    for alts in fp.acceptable.values():
        required_or_equiv |= alts
    sel = {s.upper() for s in selected_tables}
    return len(sel & required_or_equiv) / len(sel)


def compute_all(fp: Footprint, state: dict[str, Any]) -> dict[str, Any]:
    """Every metric for one case, from a final (or retrieval-only) pipeline state."""
    trace = state.get("retrieval_trace") or []
    selected = state.get("selected_tables") or []
    ranks = _ranks(trace, selected)
    satisfied = fp.satisfied_tables(set(selected))
    missing = sorted(t for t in fp.tables if t not in satisfied)
    return {
        **{f"table_recall@{k}": table_recall_at_k(fp, trace, k, selected) for k in RECALL_KS},
        "table_mrr": table_mrr(fp, trace, selected),
        "selected_recall": selected_recall(fp, selected),
        "column_recall": column_recall(fp, state.get("schema_context") or ""),
        "bridge_recall": bridge_recall(fp, state.get("join_paths") or []),
        "candidate_precision": candidate_precision(fp, selected),
        "prompt_chars": state.get("prompt_chars") or None,
        "gold_tables": sorted(fp.tables),
        "gold_table_ranks": {t: _best_rank(t, fp, ranks) for t in sorted(fp.tables)},
        "missing_tables": missing,
        "code_domain_hits": [h.get("discriminator_value") for h in state.get("code_domain_hits") or []],
        # Annotated lookup rows (0026): table + evidence channel per hit.
        "code_row_hits": [f"{h.get('table')}:{h.get('reason')}" for h in state.get("code_row_hits") or []],
        "resolved_terms": [t.get("keyword") for t in state.get("resolved_terms") or []],
        "appended_tables": [r["table"] for r in trace if r.get("reason") in APPEND_REASONS],
        **column_search_metrics(fp, state.get("column_retrieval")),
    }


def aggregate(per_case: list[dict[str, Any]]) -> dict[str, Any]:
    """Mean of every numeric metric over the cases where it is defined."""
    keys = [f"table_recall@{k}" for k in RECALL_KS] + [
        "column_retrieval_recall@5", "column_retrieval_recall@10", "column_retrieval_recall@20", "column_mrr",
        "table_mrr", "selected_recall", "column_recall", "bridge_recall",
        "candidate_precision", "prompt_chars",
    ]
    out: dict[str, Any] = {}
    for key in keys:
        vals = [m[key] for m in per_case if m.get(key) is not None]
        out[key] = round(sum(vals) / len(vals), 4) if vals else None
        out[f"{key}__n"] = len(vals)
    return out


def column_search_metrics(fp: Footprint, retrieval: dict | None) -> dict:
    """Identity-search recall, distinct from existing DDL column coverage.

Each required object contributes its reciprocal rank, as in table_mrr. The
evaluation candidate horizon is recorded separately (100); absent hits are 0.
"""
    if retrieval is None:
        return {}
    hits = retrieval.get("columns") or []
    ranks = {(h["table_name"].upper(),h["column_name"].upper()):h["fused_rank"] for h in hits}
    gold_ranks = {}
    for required in fp.columns:
        alternatives = {required} | fp.acceptable_columns.get(required,set())
        found = [ranks[c] for c in alternatives if c in ranks]
        gold_ranks[required] = min(found) if found else None
    count = len(gold_ranks)
    return {
        **{f"column_retrieval_recall@{k}":sum(r is not None and r<=k for r in gold_ranks.values())/count
           if count else None for k in (5,10,20)},
        "column_mrr":sum(1/r if r else 0 for r in gold_ranks.values())/count if count else None,
        "missing_retrieved_columns":[list(c) for c,r in sorted(gold_ranks.items()) if r is None],
        "gold_column_ranks":{".".join(c):r for c,r in sorted(gold_ranks.items())},
        "parent_table_best_rank":retrieval.get("parent_table_best_rank",{}),
        "best_parent_table_hit_from_columns":retrieval.get("best_parent_table_hit"),
    }
