"""
api/app/modules/nl_query/visualization_builder.py
────────────────────────────────────────────────────
Decides whether a SQL result should be visualized, picks a vizType, and
builds the exact payload VISUALIZATION_SPEC.md defines for it.

Design — deterministic payload, LLM only for the ambiguous judgment call
──────────────────────────────────────────────────────────────────────────
Column classification and the set of STRUCTURALLY VALID chart types for a
given result shape are computed in plain code — that's a data-shape fact,
not something that benefits from an LLM's judgment, and getting it wrong
(e.g. wrong field names) would mean a payload the frontend renders as an
inline error (see VISUALIZATION_SPEC.md §5). The actual `data` payload for
whichever type gets chosen is ALSO built deterministically from the real
columns/rows for the same reason — this repo has spent a lot of effort this
session hardening SQL generation against exactly this class of "let the
model freely emit structured output and hope it matches the schema" risk;
applying the same lesson here.

Where the LLM genuinely adds value: when more than one candidate type is
structurally valid (e.g. one categorical + one numeric column with 5 rows
could reasonably be a pie_chart OR a bar_chart), picking between them by
reading the user's actual phrasing ("show me the breakdown" vs "compare
X and Y") is a judgment call, not a data-shape fact — that's the one place
this module asks a model, constrained to choosing from the pre-computed
candidate list so it can never emit something invalid.

Values arrive already serialised by SQLExecutor._serialize_row() — dates
are ISO strings, Decimals are floats, not their original Python types. See
_classify_column()'s date detection, which matches the string SHAPE rather
than isinstance(datetime).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_ollama import ChatOllama

from app.core.config import settings

logger = logging.getLogger(__name__)

_MAX_CHART_ROWS  = 30   # beyond this, only data_table stays a candidate
_MAX_PIE_SLICES  = 12   # more slices than this and a pie chart is unreadable

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}:\d{2})?")

_VIZ_PICK_SYSTEM_PROMPT = (
    "You choose the best chart type for a data-analysis result. "
    "Respond with ONLY valid JSON, no markdown, no prose: "
    '{"vizType": "..."}\n'
    "You MUST pick exactly one value from the candidate list you are given "
    "— never invent a type that isn't in that list."
)


# ─────────────────────────────────────────────────────────────────────────────
# 1. Column classification
# ─────────────────────────────────────────────────────────────────────────────

def _classify_column(values: list[Any]) -> str:
    """Returns 'numeric' | 'date' | 'categorical' from the ACTUAL values in a column."""
    non_null = [v for v in values if v is not None]
    if not non_null:
        return "categorical"
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in non_null):
        return "numeric"
    if all(isinstance(v, str) and _ISO_DATE_RE.match(v) for v in non_null):
        return "date"
    return "categorical"


def _humanize(name: str) -> str:
    """
    'ACCOUNT_COUNT' -> 'Account Count'; 'branchOrAgentPointCode' -> 'Branch Or Agent Point Code'.

    The camelCase-splitting regex only makes sense for a name that's
    actually MIXED case — applying it to an all-uppercase name (Oracle's
    default column-alias casing) inserts a space before every single
    letter, since every letter matches "is uppercase". Only split on
    case-transitions when the name genuinely has both cases present.
    """
    if not name:
        return name
    if any(c.islower() for c in name) and any(c.isupper() for c in name):
        spaced = re.sub(r"(?<!^)(?=[A-Z])", " ", name)
    else:
        spaced = name
    spaced = spaced.replace("_", " ")
    return " ".join(w.capitalize() for w in spaced.split()) or name


# ─────────────────────────────────────────────────────────────────────────────
# 2. Candidate detection — which vizTypes are STRUCTURALLY valid for this shape
# ─────────────────────────────────────────────────────────────────────────────

def _detect_candidates(col_types: list[str], row_count: int) -> list[str]:
    numeric_idx = [i for i, t in enumerate(col_types) if t == "numeric"]
    date_idx    = [i for i, t in enumerate(col_types) if t == "date"]
    cat_idx     = [i for i, t in enumerate(col_types) if t == "categorical"]

    candidates: list[str] = []

    if row_count == 1 and len(numeric_idx) == 1 and len(col_types) <= 2:
        candidates.append("kpi_card")

    if len(cat_idx) == 1 and len(numeric_idx) == 1:
        if 2 <= row_count <= _MAX_PIE_SLICES:
            candidates.append("pie_chart")
        if row_count <= _MAX_CHART_ROWS:
            candidates.append("bar_chart")

    if len(cat_idx) == 1 and len(numeric_idx) >= 2 and row_count <= _MAX_CHART_ROWS:
        candidates.append("stacked_bar_chart")
        candidates.append("bar_chart")

    if len(date_idx) == 1 and len(numeric_idx) >= 1 and row_count <= _MAX_CHART_ROWS:
        candidates.append("line_chart")

    if len(numeric_idx) == 2 and not cat_idx and not date_idx and row_count <= _MAX_CHART_ROWS:
        candidates.append("scatter_plot")

    candidates.append("data_table")   # always structurally valid — universal fallback

    seen: set[str] = set()
    return [c for c in candidates if not (c in seen or seen.add(c))]


async def _pick_viz_type(question: str, candidates: list[str]) -> str:
    """Resolves ambiguity between multiple structurally-valid candidates."""
    if len(candidates) == 1:
        return candidates[0]
    try:
        llm = ChatOllama(
            model=settings.ollama_narrative_model,
            base_url=settings.ollama_base_url,
            temperature=0,
            format="json",
            num_predict=50,
        )
        prompt = (
            f"Question: {question}\n"
            f"Candidate chart types: {candidates}\n"
            f"Which one best fits what the user is asking to see?"
        )
        response = await llm.ainvoke([
            SystemMessage(content=_VIZ_PICK_SYSTEM_PROMPT),
            HumanMessage(content=prompt),
        ])
        choice = str(json.loads(response.content.strip()).get("vizType", "")).strip()
        if choice in candidates:
            return choice
        logger.warning("Viz-type pick returned %r, not in candidates %s — using first.", choice, candidates)
    except Exception as exc:
        logger.warning("Viz-type pick failed (%s) — using first candidate.", exc)
    return candidates[0]


# ─────────────────────────────────────────────────────────────────────────────
# 3. Deterministic payload builders — one per vizType, exact spec field names
# ─────────────────────────────────────────────────────────────────────────────

def _build_kpi_card(columns: list[str], rows: list[list[Any]]) -> dict:
    row = rows[0]
    value: Any = None
    label: str | None = None
    for i, v in enumerate(row):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            value = v
        else:
            label = _humanize(columns[i])
    data: dict[str, Any] = {"value": value}
    if label:
        data["label"] = label
    return data


def _build_pie_chart(columns: list[str], rows: list[list[Any]], cat_i: int, num_i: int) -> dict:
    return {
        "segments": [
            {"label": str(row[cat_i]), "value": row[num_i]}
            for row in rows
        ]
    }


def _build_cartesian(
    columns: list[str], rows: list[list[Any]], label_i: int, series_idx: list[int],
) -> dict:
    """Shared shape for bar_chart / stacked_bar_chart / line_chart."""
    return {
        "labels": [str(row[label_i]) for row in rows],
        "series": [
            {"name": _humanize(columns[i]), "data": [row[i] for row in rows]}
            for i in series_idx
        ],
    }


def _build_scatter_plot(columns: list[str], rows: list[list[Any]], x_i: int, y_i: int) -> dict:
    return {
        "xLabel": _humanize(columns[x_i]),
        "yLabel": _humanize(columns[y_i]),
        "series": [{
            "name": _humanize(columns[y_i]),
            "points": [{"x": row[x_i], "y": row[y_i]} for row in rows],
        }],
    }


def _build_data_table(columns: list[str], rows: list[list[Any]]) -> dict:
    return {
        "columns": [{"key": c, "label": _humanize(c)} for c in columns],
        "rows": [dict(zip(columns, row)) for row in rows],
    }


# ─────────────────────────────────────────────────────────────────────────────
# 4. Entry point
# ─────────────────────────────────────────────────────────────────────────────

async def build_visualization(
    question:  str,
    columns:   list[str],
    rows:      list[list[Any]],
    row_count: int,
) -> dict | None:
    """
    Returns a Visualization envelope dict (vizType/title/data) matching
    VISUALIZATION_SPEC.md, or None if there's nothing to visualize (empty
    result). Never raises — falls back to data_table on any builder error,
    since that's structurally valid for literally any columns/rows shape.
    """
    if row_count == 0 or not columns or not rows:
        return None

    col_types   = [_classify_column([row[i] for row in rows]) for i in range(len(columns))]
    numeric_idx = [i for i, t in enumerate(col_types) if t == "numeric"]
    date_idx    = [i for i, t in enumerate(col_types) if t == "date"]
    cat_idx     = [i for i, t in enumerate(col_types) if t == "categorical"]

    candidates = _detect_candidates(col_types, row_count)
    viz_type   = await _pick_viz_type(question, candidates)
    title      = (question or "Result").strip()[:100]

    try:
        if viz_type == "kpi_card":
            data = _build_kpi_card(columns, rows)
        elif viz_type == "pie_chart":
            data = _build_pie_chart(columns, rows, cat_idx[0], numeric_idx[0])
        elif viz_type in ("bar_chart", "stacked_bar_chart"):
            data = _build_cartesian(columns, rows, cat_idx[0], numeric_idx)
        elif viz_type == "line_chart":
            data = _build_cartesian(columns, rows, date_idx[0], numeric_idx)
        elif viz_type == "scatter_plot":
            data = _build_scatter_plot(columns, rows, numeric_idx[0], numeric_idx[1])
        else:
            viz_type, data = "data_table", _build_data_table(columns, rows)
    except Exception as exc:
        logger.warning("Visualization payload build failed for %s (%s) — falling back to data_table.", viz_type, exc)
        viz_type, data = "data_table", _build_data_table(columns, rows)

    return {"vizType": viz_type, "title": title, "data": data}
