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

Explicit chart-type requests ("show this as a pie chart") are handled by a
cheap deterministic keyword match (_extract_requested_chart_type), NOT the
LLM — same reasoning as above: recognizing the literal word "pie" in the
question is a string-matching fact, not a judgment call. When the request
names a structurally valid candidate it's honored directly (no LLM round
trip needed); when it doesn't fit the data's actual shape, it's passed to
the tie-break LLM as a strong hint so it can pick the closest alternative
instead of silently ignoring what the user asked for.

Two-dimensional breakdowns (e.g. "deposits by branch and month" — two
category/date columns plus one metric) get their own candidate path
(stacked_bar_chart / pivot_table) via a pivot into a {row, series} matrix.
Column-shape detection alone can't tell "breakdown" apart from "flow"
(sankey_diagram) or "sequence of deltas" (waterfall_chart) — those need
semantic column-naming conventions this module has no reliable way to infer
from column names/values alone, so getting them wrong would produce a
misleading chart rather than just a missed opportunity. They're
deliberately NOT auto-detected here; data_table remains the safe fallback.
`map` is the one exception: latitude/longitude columns are unambiguous by
NAME (not shape — the values are just floats like any other numeric
column), so that one keyword match is reliable enough to auto-detect.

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
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import langfuse_tracing
from app.core.llm_factory import get_chat

logger = logging.getLogger(__name__)

_MAX_CHART_ROWS  = 30    # scatter/two-dim x-axis legibility cap
# Bar charts get a HIGHER cap than everything else sharing _MAX_CHART_ROWS.
#
# 30 was applied uniformly, which meant any breakdown over 30 categories had
# exactly ONE structurally-valid candidate — data_table. Bangladesh has 64
# districts, so "district-wise account count", one of the most common questions
# this deployment gets, could only ever render as a table no matter what the
# user asked for or what the tie-break model would have preferred. That read as
# "chart selection is broken", and functionally it was: there was nothing left
# to select between.
#
# A bar chart differs from the others sharing that constant in that it degrades
# gracefully — bars stay readable when sorted and rendered horizontally, and the
# renderer already scrolls. A scatter plot with 64 unlabelled points or a
# 64-column stacked bar does not, so those keep the tighter cap.
_MAX_LINE_ROWS   = 366   # line charts stay legible with far more points (e.g. daily-over-a-year)
_MAX_BAR_ROWS    = 75    # sorted horizontal bars stay legible well past 30
_MAX_PIE_SLICES  = 12    # more slices than this and a pie chart is unreadable
_MAX_SERIES      = 8     # cap on distinct series for a two-dimensional grouped/stacked bar
_MAX_PIVOT_ROWS  = 500   # pivot_table paginates client-side — tolerates far more rows than a chart
_MAX_PIVOT_COLS  = 25    # ...but pivoted COLUMNS don't paginate — keep the grid horizontally sane
_MAX_MAP_POINTS  = 500

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}:\d{2})?")

_VIZ_PICK_SYSTEM_PROMPT = (
    "You choose the best chart type for a data-analysis result. "
    "Respond with ONLY valid JSON, no markdown, no prose: "
    '{"vizType": "..."}\n'
    "You MUST pick exactly one value from the candidate list you are given "
    "— never invent a type that isn't in that list."
)

# ── Explicit chart-type request keywords ──────────────────────────────────────
# Order matters: more specific phrases ("stacked bar") must be checked before
# their generic substring ("bar") would otherwise match first.
_CHART_KEYWORD_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(stacked|grouped)\s+bar\b", re.IGNORECASE), "stacked_bar_chart"),
    (re.compile(r"\bpie\s*(chart|graph)?\b", re.IGNORECASE), "pie_chart"),
    (re.compile(r"\bbar\s*(chart|graph)?\b", re.IGNORECASE), "bar_chart"),
    (re.compile(r"\b(line\s*(chart|graph)|trend\s*line)\b", re.IGNORECASE), "line_chart"),
    (re.compile(r"\bscatter\s*(plot|chart|graph)?\b", re.IGNORECASE), "scatter_plot"),
    (re.compile(r"\b(pivot\s*table|cross[- ]?tab(ulation)?)\b", re.IGNORECASE), "pivot_table"),
    (re.compile(r"\b(on a map|choropleth|geographic(al)?(ly)?)\b", re.IGNORECASE), "map"),
    (re.compile(r"\b(kpi|scorecard|single number|headline number)\b", re.IGNORECASE), "kpi_card"),
    (re.compile(r"\b(table|tabular|spreadsheet|raw (data|rows)|grid view)\b", re.IGNORECASE), "data_table"),
]

# ── Geo column name matching (for `map`) ───────────────────────────────────────
_LAT_TOKENS = {"lat", "latitude"}
_LNG_TOKENS = {"lng", "lon", "long", "longitude"}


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


def _name_tokens(name: str) -> set[str]:
    """'branchLat' -> {'branch', 'lat'}; 'BRANCH_LNG' -> {'branch', 'lng'}."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name or "")
    return {t.lower() for t in re.split(r"[^a-zA-Z0-9]+", spaced) if t}


def _find_geo_columns(columns: list[str]) -> tuple[int, int] | None:
    """
    (lat_index, lng_index) if column NAMES unambiguously mark a coordinate
    pair, else None. Name-driven on purpose — coordinate values are just
    floats, indistinguishable from any other numeric column by shape alone;
    the column name is the only reliable signal available here.
    """
    lat_i = lng_i = None
    for i, name in enumerate(columns):
        tokens = _name_tokens(name)
        if lat_i is None and tokens & _LAT_TOKENS:
            lat_i = i
        if lng_i is None and tokens & _LNG_TOKENS:
            lng_i = i
    if lat_i is not None and lng_i is not None:
        return lat_i, lng_i
    return None


def _extract_requested_chart_type(question: str) -> str | None:
    """
    Cheap, deterministic keyword match for an EXPLICIT chart-type ask
    ("show this as a pie chart", "plot it on a line graph"). Returns None
    when the question doesn't name a type — the overwhelmingly common case,
    where absence just means "let the shape-driven candidates + tie-break
    LLM decide" (unchanged behaviour).
    """
    for pattern, viz_type in _CHART_KEYWORD_RULES:
        if pattern.search(question or ""):
            return viz_type
    return None


# ─────────────────────────────────────────────────────────────────────────────
# 2. Candidate detection — which vizTypes are STRUCTURALLY valid for this shape
# ─────────────────────────────────────────────────────────────────────────────

def _pivot_dims(
    rows: list[list[Any]], cat_idx: list[int], date_idx: list[int],
) -> tuple[int, int] | None:
    """
    Identifies a two-dimensional breakdown shape (exactly two non-numeric
    columns, at least one of them categorical — pure date+date pairs, e.g.
    a start/end range, aren't a sensible pivot). Returns
    (row_dim_index, series_dim_index): the higher-cardinality dimension
    becomes the row/x-axis (there can be many), the lower-cardinality one
    becomes the series/pivoted-column axis (few, distinguishable series
    reads better than dozens) — independent of which order they were
    SELECTed in.
    """
    dims = date_idx + cat_idx
    if len(dims) != 2 or not cat_idx:
        return None
    i1, i2 = dims
    d1 = len({row[i1] for row in rows})
    d2 = len({row[i2] for row in rows})
    return (i1, i2) if d1 >= d2 else (i2, i1)


def _detect_candidates(
    columns: list[str], rows: list[list[Any]], col_types: list[str], row_count: int,
) -> list[str]:
    numeric_idx = [i for i, t in enumerate(col_types) if t == "numeric"]
    date_idx    = [i for i, t in enumerate(col_types) if t == "date"]
    cat_idx     = [i for i, t in enumerate(col_types) if t == "categorical"]
    # Total non-numeric ("grouping") columns. The single-dimension blocks
    # below must require exactly ONE of these — checking len(cat_idx)==1 or
    # len(date_idx)==1 alone isn't enough, since a categorical+date shape
    # (e.g. branch + month) has len(cat_idx)==1 too, but is a TWO-dimensional
    # breakdown that needs the pivot path further down, not a single-series
    # bar/pie/line built by blindly reading cat_idx[0]/date_idx[0] and
    # silently ignoring the other grouping column.
    dim_count = len(cat_idx) + len(date_idx)

    candidates: list[str] = []

    if row_count == 1 and len(numeric_idx) == 1 and len(col_types) <= 2:
        candidates.append("kpi_card")

    if dim_count == 1 and len(cat_idx) == 1 and len(numeric_idx) == 1:
        if 2 <= row_count <= _MAX_PIE_SLICES:
            candidates.append("pie_chart")
        if row_count <= _MAX_BAR_ROWS:
            candidates.append("bar_chart")

    if dim_count == 1 and len(cat_idx) == 1 and len(numeric_idx) >= 2 and row_count <= _MAX_CHART_ROWS:
        candidates.append("stacked_bar_chart")
        candidates.append("bar_chart")

    if dim_count == 1 and len(date_idx) == 1 and len(numeric_idx) >= 1 and row_count <= _MAX_LINE_ROWS:
        candidates.append("line_chart")

    if len(numeric_idx) == 2 and not cat_idx and not date_idx and row_count <= _MAX_CHART_ROWS:
        candidates.append("scatter_plot")

    # Two-dimensional breakdown (e.g. "deposits by branch and month") — every
    # block above only ever looks at ONE grouping column, so without this a
    # query like SELECT branch, month, SUM(amount) only ever qualifies for
    # data_table even though it's an extremely common BI query shape.
    pivot = _pivot_dims(rows, cat_idx, date_idx)
    if pivot and len(numeric_idx) == 1:
        row_i, series_i = pivot
        row_dim_count = len({row[row_i]    for row in rows})
        series_count  = len({row[series_i] for row in rows})
        if series_count <= _MAX_SERIES and row_dim_count <= _MAX_CHART_ROWS:
            candidates.append("stacked_bar_chart")
        if row_dim_count <= _MAX_PIVOT_ROWS and series_count <= _MAX_PIVOT_COLS:
            candidates.append("pivot_table")

    geo = _find_geo_columns(columns)
    # Name alone isn't enough — _find_geo_columns matches "lat"/"lng" purely
    # by column NAME (values are just floats, indistinguishable from any
    # other numeric column by shape). If the actual values in those columns
    # aren't numeric (e.g. a VARCHAR lat/lng, or a driver that returns text),
    # _build_map_points' center-point average would crash on a str + int
    # addition — checked here, not there, for the same reason every other
    # candidate check validates shape before it's promised to the builder.
    if (
        geo
        and col_types[geo[0]] == "numeric"
        and col_types[geo[1]] == "numeric"
        and 1 <= row_count <= _MAX_MAP_POINTS
    ):
        candidates.append("map")

    candidates.append("data_table")   # always structurally valid — universal fallback

    seen: set[str] = set()
    return [c for c in candidates if not (c in seen or seen.add(c))]


async def _pick_viz_type(
    question:   str,
    candidates: list[str],
    requested:  str | None,
    *,
    tenant_id:  str | None = None,
    db:         AsyncSession | None = None,
) -> str:
    """
    Resolves ambiguity between multiple structurally-valid candidates.
    An explicit user request that IS structurally valid wins immediately,
    no LLM round trip needed — that's just honoring what was literally
    asked for. An explicit request that ISN'T valid for this data shape is
    passed to the tie-break LLM as a hint so it can steer toward the
    closest available alternative instead of picking blind.

    tenant_id / db are optional so callers that never need the tie-break
    (single candidate, or explicit-request-matches path) don't have to
    thread them through. If a tie-break is needed but tenant_id/db weren't
    provided, we degrade gracefully to the first candidate.
    """
    if requested and requested in candidates:
        return requested
    if len(candidates) == 1:
        return candidates[0]
    if tenant_id is None or db is None:
        # No tenant scope reachable — no way to build the tie-break LLM.
        # Deterministic fallback: pick the first candidate, same behavior
        # as the LLM-failure branch below.
        return candidates[0]
    try:
        llm = await get_chat(
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0,
            format="json",
            num_predict=50,
        )
        hint = (
            f"The user explicitly asked for a '{requested}' chart, but that "
            f"exact type isn't valid for this result (wrong column mix or "
            f"too many rows/slices). Pick the closest reasonable alternative "
            f"from the candidates below.\n"
            if requested else ""
        )
        prompt = (
            f"{hint}"
            f"Question: {question}\n"
            f"Candidate chart types: {candidates}\n"
            f"Which one best fits what the user is asking to see?"
        )
        # Streamed internally (not .ainvoke()) so a mid-generation
        # cancellation has a chance of actually reaching Ollama — see
        # sql_generator.py's node for the fuller explanation.
        parts: list[str] = []
        # Names this model call in Langfuse traces (no effect on the request).
        langfuse_tracing.label_next_call("chart_type_pick")
        async for chunk in llm.astream([
            SystemMessage(content=_VIZ_PICK_SYSTEM_PROMPT),
            HumanMessage(content=prompt),
        ]):
            text = chunk.content if hasattr(chunk, "content") else ""
            if text:
                parts.append(text)
        choice = str(json.loads("".join(parts).strip()).get("vizType", "")).strip()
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


def _pivot_matrix(
    rows: list[list[Any]], row_i: int, series_i: int, num_i: int,
) -> tuple[list[str], list[str], dict[str, dict[str, Any]]]:
    """
    Accumulates rows into a {row_value: {series_value: number}} matrix,
    preserving first-seen order on both axes (stable and predictable —
    alphabetical would scramble e.g. natural month-name ordering).
    Shared by _build_grouped_bar and _build_pivot_table, which only differ
    in how they reshape this same matrix into their spec'd `data` payload.

    SUMS values for a repeated (row, series) pair rather than overwriting —
    the SQL prompt asks the model to GROUP BY both dimensions, but nothing
    downstream enforces that, so a not-quite-aggregated result (e.g. a
    missing GROUP BY column) would otherwise silently drop data on
    last-value-wins. Summing is also the standard pivot-table convention
    (same as Excel/spreadsheet pivots) and, as a side effect, coalesces a
    present-but-NULL metric to 0 — consistent with a combination that never
    appeared in the rows at all, which also defaults to 0 below. Without
    this, those two different "no value" cases would render inconsistently
    (JSON null vs. 0) for what a chart should treat the same way.
    """
    row_order: list[str] = []
    series_order: list[str] = []
    matrix: dict[str, dict[str, Any]] = {}
    for row in rows:
        r, s, v = str(row[row_i]), str(row[series_i]), row[num_i]
        if r not in matrix:
            matrix[r] = {}
            row_order.append(r)
        if s not in series_order:
            series_order.append(s)
        matrix[r][s] = matrix[r].get(s, 0) + (v or 0)
    return row_order, series_order, matrix


def _build_grouped_bar(rows: list[list[Any]], row_i: int, series_i: int, num_i: int) -> dict:
    """Two-dimensional breakdown as stacked_bar_chart's {labels, series} shape."""
    row_order, series_order, matrix = _pivot_matrix(rows, row_i, series_i, num_i)
    return {
        "labels": row_order,
        "series": [
            {"name": s, "data": [matrix[r].get(s, 0) for r in row_order]}
            for s in series_order
        ],
    }


def _build_pivot_table(
    columns: list[str], rows: list[list[Any]], row_i: int, series_i: int, num_i: int,
) -> dict:
    row_order, series_order, matrix = _pivot_matrix(rows, row_i, series_i, num_i)
    return {
        "rowLabel": _humanize(columns[row_i]),
        "columns": series_order,
        "rows": [
            {"label": r, "values": [matrix[r].get(s, 0) for s in series_order]}
            for r in row_order
        ],
    }


def _build_map_points(
    rows: list[list[Any]], lat_i: int, lng_i: int, label_i: int | None, value_i: int | None,
) -> dict:
    points: list[dict[str, Any]] = []
    for row in rows:
        lat, lng = row[lat_i], row[lng_i]
        if lat is None or lng is None:
            continue
        point: dict[str, Any] = {"lat": lat, "lng": lng}
        if label_i is not None and row[label_i] is not None:
            point["label"] = str(row[label_i])
        if value_i is not None and row[value_i] is not None:
            point["value"] = row[value_i]
        points.append(point)

    data: dict[str, Any] = {"mode": "points", "points": points}
    if points:
        # Centered on the data itself rather than left for the frontend to
        # guess — a reasonable default view, not a claim about accuracy.
        data["center"] = [
            sum(p["lat"] for p in points) / len(points),
            sum(p["lng"] for p in points) / len(points),
        ]
        data["zoom"] = 6
    return data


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
    *,
    tenant_id: str | None = None,
    db:        AsyncSession | None = None,
) -> dict | None:
    """
    Returns a Visualization envelope dict (vizType/title/data) matching
    VISUALIZATION_SPEC.md, or None if there's nothing to visualize (empty
    result). Never raises — falls back to data_table on any builder error,
    since that's structurally valid for literally any columns/rows shape.

    tenant_id/db are optional so historical callers still work — when
    absent, the LLM tie-break in _pick_viz_type degrades to picking the
    first candidate, same failure mode as an LLM error.
    """
    if row_count == 0 or not columns or not rows:
        return None

    col_types   = [_classify_column([row[i] for row in rows]) for i in range(len(columns))]
    numeric_idx = [i for i, t in enumerate(col_types) if t == "numeric"]
    date_idx    = [i for i, t in enumerate(col_types) if t == "date"]
    cat_idx     = [i for i, t in enumerate(col_types) if t == "categorical"]

    requested  = _extract_requested_chart_type(question)
    candidates = _detect_candidates(columns, rows, col_types, row_count)
    viz_type   = await _pick_viz_type(
        question, candidates, requested, tenant_id=tenant_id, db=db,
    )
    title      = (question or "Result").strip()[:100]

    try:
        if viz_type == "kpi_card":
            data = _build_kpi_card(columns, rows)
        elif viz_type == "pie_chart":
            data = _build_pie_chart(columns, rows, cat_idx[0], numeric_idx[0])
        elif viz_type in ("bar_chart", "stacked_bar_chart"):
            # Must mirror _detect_candidates' dim_count==1 gate EXACTLY — a
            # lone check of len(cat_idx)==1 can't tell "one categorical
            # column, nothing else" apart from "one categorical + one date
            # column" (a two-dim breakdown), and would wrongly reuse the
            # single-series cartesian builder for the latter, silently
            # dropping the date dimension.
            if len(cat_idx) == 1 and not date_idx and numeric_idx:
                data = _build_cartesian(columns, rows, cat_idx[0], numeric_idx)
            else:
                row_i, series_i = _pivot_dims(rows, cat_idx, date_idx)
                data = _build_grouped_bar(rows, row_i, series_i, numeric_idx[0])
        elif viz_type == "line_chart":
            data = _build_cartesian(columns, rows, date_idx[0], numeric_idx)
        elif viz_type == "scatter_plot":
            data = _build_scatter_plot(columns, rows, numeric_idx[0], numeric_idx[1])
        elif viz_type == "pivot_table":
            row_i, series_i = _pivot_dims(rows, cat_idx, date_idx)
            data = _build_pivot_table(columns, rows, row_i, series_i, numeric_idx[0])
        elif viz_type == "map":
            geo = _find_geo_columns(columns)
            label_i = next((i for i in cat_idx if i not in geo), None)
            value_i = next((i for i in numeric_idx if i not in geo), None)
            data = _build_map_points(rows, geo[0], geo[1], label_i, value_i)
        else:
            viz_type, data = "data_table", _build_data_table(columns, rows)
    except Exception as exc:
        logger.warning("Visualization payload build failed for %s (%s) — falling back to data_table.", viz_type, exc)
        viz_type, data = "data_table", _build_data_table(columns, rows)

    return {"vizType": viz_type, "title": title, "data": data}
