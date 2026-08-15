"""
tests/test_viz_request.py
─────────────────────────
Covers the two independent defects behind "chart selection is not working,
everything comes back as a table":

  A. A follow-up naming only a chart type ("in pie chart") ran the whole SQL
     pipeline again and answered a DIFFERENT question — intent_classifier maps
     chart phrasing to a data intent, so with no real question in the message
     the model invented one. Fixed by detect_viz_only_request() +
     export_detector's re-render path.

  B. Any breakdown over 30 categories had exactly ONE structurally-valid
     candidate (data_table), so no chart could ever be chosen — not by the
     user, not by the tie-break model. Fixed by giving bar charts their own
     row cap.

The negative cases matter more than the positives here. A false positive on
(A) re-renders STALE data while the user believes they asked something new —
the silent-wrong-answer failure mode this codebase repeatedly guards against.
A false negative just costs one redundant (but correct) re-query.
"""

import pytest

from app.modules.nl_query.viz_request import detect_viz_only_request
from app.modules.nl_query.visualization_builder import (
    _MAX_BAR_ROWS,
    _MAX_PIE_SLICES,
    _classify_column,
    _detect_candidates,
    build_visualization,
)


def _breakdown(n: int):
    """n-row (categorical, numeric) result — the district-wise-count shape."""
    rows = [[f"District {i}", 50 - i] for i in range(n)]
    col_types = [_classify_column([r[i] for r in rows]) for i in range(2)]
    return ["district", "count"], rows, col_types


# ── A. viz-only follow-up detection ──────────────────────────────────────────

@pytest.mark.parametrize("question,expected", [
    ("in pie chart",              "pie_chart"),
    ("show this as a pie chart",  "pie_chart"),
    ("make it a line graph",      "line_chart"),
    ("convert to pie chart",      "pie_chart"),
    ("as a bar chart",            "bar_chart"),
])
def test_re_render_phrasings_are_detected(question, expected):
    assert detect_viz_only_request(question) == expected


@pytest.mark.parametrize("question", [
    # Each names a chart type AND asks for data — must NOT short-circuit onto
    # the previous turn's rows.
    "pie chart of loans by product",
    "bar chart comparing Q1 vs Q2 sales",
    "show me a pie chart of accounts per branch",
    "line chart of account openings by month",
    "district wise account count",     # names no chart type at all
    "",
])
def test_real_questions_are_not_treated_as_re_renders(question):
    assert detect_viz_only_request(question) is None


# ── B. chart candidacy past 30 rows ──────────────────────────────────────────

def test_large_breakdown_still_offers_a_chart():
    """
    64 districts is a routine result here. Before the fix this returned
    ['data_table'] alone, which is what made chart selection look broken:
    there was nothing to select between.
    """
    cols, rows, types = _breakdown(64)
    candidates = _detect_candidates(cols, rows, types, 64)
    assert "bar_chart" in candidates
    assert candidates.index("bar_chart") < candidates.index("data_table")


def test_bar_cap_is_still_a_cap():
    cols, rows, types = _breakdown(_MAX_BAR_ROWS + 5)
    assert _detect_candidates(cols, rows, types, len(rows)) == ["data_table"]


def test_pie_stays_tightly_capped():
    """Raising the BAR cap must not have loosened pie — 64 slices is unreadable."""
    for n in (_MAX_PIE_SLICES, _MAX_PIE_SLICES + 1):
        cols, rows, types = _breakdown(n)
        got = _detect_candidates(cols, rows, types, n)
        assert ("pie_chart" in got) is (n <= _MAX_PIE_SLICES)


# ── Honouring (or declining) an explicit request ─────────────────────────────

@pytest.mark.anyio
@pytest.mark.parametrize("n,question,expected", [
    (5,  "in pie chart",  "pie_chart"),   # supported -> honour it
    (64, "in pie chart",  "bar_chart"),   # unsupported -> fall back, not to a table
    (64, "as a bar chart", "bar_chart"),
])
async def test_requested_type_honoured_or_downgraded(n, question, expected):
    cols, rows, _ = _breakdown(n)
    viz = await build_visualization(
        question=question, columns=cols, rows=rows, row_count=n,
    )
    assert viz["vizType"] == expected
