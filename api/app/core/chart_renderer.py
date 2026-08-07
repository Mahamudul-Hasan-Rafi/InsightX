"""
app/core/chart_renderer.py
────────────────────────────
Server-side static rendering of a Visualization envelope (see
VISUALIZATION_SPEC.md) to PNG bytes, for embedding in the "Save as Insight"
PDF report (app/core/report_generator.py). Chart.js on the frontend has no
server-side equivalent, so this is a separate, deliberately simpler renderer
aimed at "print-friendly PNG for a report," not at matching the interactive
chart pixel-for-pixel.

Uses matplotlib's object-oriented API (Figure + FigureCanvasAgg) rather than
pyplot — pyplot keeps a global current-figure state that is NOT safe to share
across concurrent asyncio requests in this FastAPI server; the OO API
sidesteps that entirely (no global state, nothing to leak between requests).

Coverage: bar_chart, stacked_bar_chart, line_chart, pie_chart, scatter_plot
— the five vizTypes visualization_builder.py actually renders as an
IMAGE-shaped chart. kpi_card is deliberately NOT here — a single number reads
better as native PDF text than a rasterised image, so report_generator.py
renders it directly as a reportlab flowable instead. data_table / pivot_table
need no image (the report already prints the table).
map / gauge_chart / waterfall_chart / sankey_diagram have no renderer here —
`render_visualization_png()` returns None for them, exactly as it does for any
malformed / unsupported input, so a report turn with one of these just shows
its data table with no image, never a broken PDF.

An intermediate M5/M6 draft added `_render_kpi` / `_render_waterfall` /
`_render_gauge` here for a per-insight PNG export endpoint that has since been
scoped out (M6 export is now PDF-only for report insights). Those helpers were
removed to keep this module's coverage story a straight 5/12 rather than a
partial 8/12 that no live code path actually reaches.
"""

from __future__ import annotations

import io
import logging
from typing import Any

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

logger = logging.getLogger(__name__)

_FIGSIZE = (7.2, 4.0)   # inches — matches the embedding width report_generator.py uses
_DPI = 150

_PALETTE = [
    "#2563eb", "#059669", "#d97706", "#dc2626",
    "#7c3aed", "#0891b2", "#db2777", "#65a30d",
]


def _new_figure() -> tuple[Figure, Any]:
    fig = Figure(figsize=_FIGSIZE, dpi=_DPI)
    ax = fig.add_subplot(111)
    return fig, ax


def _style_axes(ax, *, has_legend: bool) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis="y", linestyle="-", linewidth=0.6, color="#e5e7eb", zorder=0)
    ax.set_axisbelow(True)
    ax.tick_params(labelsize=9)
    if has_legend:
        ax.legend(fontsize=8.5, frameon=False, loc="upper left", bbox_to_anchor=(1.01, 1.0))


def _fig_to_png_bytes(fig: Figure) -> bytes:
    buf = io.BytesIO()
    FigureCanvasAgg(fig).print_png(buf)
    return buf.getvalue()


def _color(i: int) -> str:
    return _PALETTE[i % len(_PALETTE)]


# ─────────────────────────────────────────────────────────────────────────────
# Per-type renderers — field names match VISUALIZATION_SPEC.md exactly
# ─────────────────────────────────────────────────────────────────────────────

def _render_bar(data: dict, *, stacked: bool) -> bytes:
    labels = [str(v) for v in data["labels"]]
    series = data["series"]
    fig, ax = _new_figure()
    x = list(range(len(labels)))

    if stacked:
        bottoms = [0.0] * len(labels)
        for i, s in enumerate(series):
            values = [(v or 0) for v in s["data"]]
            ax.bar(x, values, bottom=bottoms, label=s.get("name", f"Series {i + 1}"),
                   color=_color(i), zorder=3)
            bottoms = [b + v for b, v in zip(bottoms, values)]
    else:
        n = max(len(series), 1)
        width = 0.8 / n
        for i, s in enumerate(series):
            values = [(v or 0) for v in s["data"]]
            offsets = [xi + (i - (n - 1) / 2) * width for xi in x]
            ax.bar(offsets, values, width=width, label=s.get("name", f"Series {i + 1}"),
                   color=_color(i), zorder=3)

    ax.set_xticks(x)
    rotate = len(labels) > 6
    ax.set_xticklabels(labels, rotation=30 if rotate else 0, ha="right" if rotate else "center")
    _style_axes(ax, has_legend=len(series) > 1)
    fig.tight_layout()
    return _fig_to_png_bytes(fig)


def _render_line(data: dict) -> bytes:
    labels = [str(v) for v in data["labels"]]
    series = data["series"]
    fig, ax = _new_figure()
    x = list(range(len(labels)))

    for i, s in enumerate(series):
        values = [v for v in s["data"]]
        color = _color(i)
        ax.plot(x, values, label=s.get("name", f"Series {i + 1}"),
                color=color, linewidth=2, marker="o", markersize=3.5, zorder=3)
        if s.get("area"):
            ax.fill_between(x, values, color=color, alpha=0.12, zorder=2)

    ax.set_xticks(x)
    rotate = len(labels) > 8
    ax.set_xticklabels(labels, rotation=30 if rotate else 0, ha="right" if rotate else "center")
    _style_axes(ax, has_legend=len(series) > 1)
    fig.tight_layout()
    return _fig_to_png_bytes(fig)


def _render_pie(data: dict) -> bytes:
    segments = data["segments"]
    labels = [str(s.get("label", "")) for s in segments]
    values = [(s.get("value") or 0) for s in segments]
    fig, ax = _new_figure()
    colors = [_color(i) for i in range(len(segments))]
    ax.pie(
        values, labels=labels, colors=colors, autopct="%1.0f%%",
        textprops={"fontsize": 9}, pctdistance=0.75, startangle=90,
    )
    ax.axis("equal")
    fig.tight_layout()
    return _fig_to_png_bytes(fig)


def _render_scatter(data: dict) -> bytes:
    series = data["series"]
    fig, ax = _new_figure()

    for i, s in enumerate(series):
        points = s.get("points") or []
        xs = [p["x"] for p in points]
        ys = [p["y"] for p in points]
        sizes = [max((p.get("r") or 6) * 6, 10) for p in points]
        ax.scatter(xs, ys, s=sizes, label=s.get("name", f"Series {i + 1}"),
                   color=_color(i), alpha=0.75, zorder=3)

    if data.get("xLabel"):
        ax.set_xlabel(str(data["xLabel"]), fontsize=9)
    if data.get("yLabel"):
        ax.set_ylabel(str(data["yLabel"]), fontsize=9)
    _style_axes(ax, has_legend=len(series) > 1)
    fig.tight_layout()
    return _fig_to_png_bytes(fig)


_RENDERERS = {
    "bar_chart":         lambda data: _render_bar(data, stacked=False),
    "stacked_bar_chart": lambda data: _render_bar(data, stacked=True),
    "line_chart":        _render_line,
    "pie_chart":          _render_pie,
    "scatter_plot":       _render_scatter,
}


def render_visualization_png(viz: dict | None) -> bytes | None:
    """
    Returns PNG bytes for a Visualization envelope, or None when there's
    nothing to rasterize — missing/malformed input, or a vizType with no
    renderer above (kpi_card, data_table, pivot_table, map, gauge_chart,
    waterfall_chart, sankey_diagram). Never raises: a bad chart should degrade
    to "no image, table still shows," never break the whole report.
    """
    if not viz or not isinstance(viz, dict):
        return None
    viz_type = viz.get("vizType")
    renderer = _RENDERERS.get(viz_type)
    if renderer is None:
        return None
    try:
        return renderer(viz.get("data") or {})
    except Exception as exc:
        logger.warning("Chart render failed for vizType=%s (%s) — omitting image.", viz_type, exc)
        return None
