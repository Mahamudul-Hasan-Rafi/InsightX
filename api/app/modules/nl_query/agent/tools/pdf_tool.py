"""
agent/tools/pdf_tool.py
─────────────────────────
Deterministic PDF report builder — the actual work behind the
generate_pdf_report tool bound in agent/nodes/export_tool_node.py's
ReAct loop.

Per the product requirement, this is an INSIGHT report, not a technical
artifact: it contains the narrative finding and the chart (rendered
server-side via chart_renderer.py — the browser-rendered client-side chart
image used elsewhere in this codebase, see artifacts/service.py, isn't
available here since this runs entirely in the backend agent loop with no
browser in the loop). It deliberately never shows the SQL that produced it
— compare api/app/modules/insights/pdf_generator.py, the OTHER pdf
generator in this codebase, which DOES show SQL because it exports a full
conversation TRANSCRIPT for a more technical audience; this one exports a
single business-facing FINDING.
"""
from __future__ import annotations

import io
from datetime import datetime, timezone
from typing import Any, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.core.richtext import markdown_to_flowables
from app.modules.nl_query.chart_renderer import render_chart_png

# A "reference table" beneath the narrative/chart grounds the finding in
# real numbers without turning the report back into a raw data dump — the
# full result set is still reachable by re-opening the conversation or
# using the Excel export tool instead.
MAX_TABLE_ROWS = 25
MAX_CELL_CHARS = 40

_styles = getSampleStyleSheet()
_subtitle_style = ParagraphStyle(
    "ReportSubtitle", parent=_styles["Normal"], textColor=colors.HexColor("#666666"),
)
_narrative_style = ParagraphStyle(
    "ReportNarrative", parent=_styles["BodyText"], fontSize=11, leading=15, spaceAfter=10,
)


def build_pdf_report(
    *,
    title:           str,
    narrative:       str,
    columns:         list[str],
    rows:            list[list[Any]],
    visualization:   Optional[dict[str, Any]],
    datasource_name: str,
) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        topMargin=2 * cm, bottomMargin=2 * cm, leftMargin=2 * cm, rightMargin=2 * cm,
        title=title,
    )

    story: list = [
        Paragraph(_escape(title), _styles["Title"]),
        Paragraph(
            f"{_escape(datasource_name or 'Data')} — "
            f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC",
            _subtitle_style,
        ),
        Spacer(1, 0.5 * cm),
    ]

    # markdown_to_flowables, not one big _escape'd Paragraph: the narrative
    # comes from result_analyzer, whose prompt permits **bold** (see
    # app/core/richtext.py). This also fixes multi-paragraph narratives, which
    # previously collapsed into a single run-on block because nothing here
    # ever split on blank lines.
    story.extend(markdown_to_flowables(narrative, _narrative_style))

    chart_png = render_chart_png(visualization) if visualization else None
    if chart_png:
        story.append(Image(io.BytesIO(chart_png), width=16 * cm, height=8.5 * cm))
        story.append(Spacer(1, 0.5 * cm))

    table = _reference_table(columns, rows)
    if table is not None:
        story.append(Paragraph("Reference data", _styles["Heading3"]))
        story.append(table)

    doc.build(story)
    return buf.getvalue()


def _reference_table(columns: list[str], rows: list[list[Any]]) -> Optional[Table]:
    if not columns or not rows:
        return None
    data = [list(columns)] + [[_cell(c) for c in row] for row in rows[:MAX_TABLE_ROWS]]
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8edf7")),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return table


def _cell(value: Any) -> str:
    s = "—" if value is None else str(value)
    return s if len(s) <= MAX_CELL_CHARS else s[: MAX_CELL_CHARS - 1] + "…"


def _escape(text: Optional[str]) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
