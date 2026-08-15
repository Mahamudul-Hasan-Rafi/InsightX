"""
app/modules/insights/pdf_generator.py

Renders a saved conversation into a single PDF report using ReportLab
(pure-Python — no native/system dependency like WeasyPrint's GTK/Cairo, so
it installs the same way on local Windows dev as it does in the container).

Each turn becomes one section: the user's question, the assistant's
narrative, the SQL it ran (if any), and a capped preview of the result rows
(if any). Charts are NOT re-rendered here — there's no server-side chart
rendering pipeline in this codebase (see app/modules/artifacts/router.py's
chart-image upload, which is client-rendered), so a saved insight is a
readable report of the conversation, not a pixel-perfect replay of the chat
UI.
"""
from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from typing import Iterable, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.core.richtext import markdown_to_flowables
from app.db.models.chat import ChatMessage

# Keeps the PDF a reasonable size for a "report", not a data export — the
# full result set is still reachable by re-opening the live conversation.
MAX_TABLE_ROWS = 50
MAX_CELL_CHARS = 40

_styles = getSampleStyleSheet()
_question_style = ParagraphStyle(
    "InsightQuestion", parent=_styles["Heading3"],
    spaceBefore=14, textColor=colors.HexColor("#1a3d7c"),
)
_narrative_style = ParagraphStyle("InsightNarrative", parent=_styles["BodyText"], spaceAfter=6)
_sql_style = ParagraphStyle(
    "InsightSql", parent=_styles["Code"], fontSize=8, leading=10,
    backColor=colors.HexColor("#f2f2f2"), borderPadding=6,
)


def render_conversation_pdf(
    *,
    title:           str,
    datasource_name: Optional[str],
    messages:        Iterable[ChatMessage],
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
            f"Datasource: {_escape(datasource_name or 'Unknown')} — "
            f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC",
            _styles["Normal"],
        ),
        Spacer(1, 0.6 * cm),
    ]

    for msg in messages:
        if msg.role == "user":
            story.append(Paragraph(_escape(msg.content), _question_style))
            continue

        if msg.content:
            # Assistant narratives are Markdown (see app/core/richtext.py) —
            # convert rather than escape, or '**' prints literally.
            story.extend(markdown_to_flowables(msg.content, _narrative_style))

        if msg.sql:
            story.append(Paragraph(_escape(msg.sql), _sql_style))
            story.append(Spacer(1, 0.3 * cm))

        table = _result_table(msg.columns, msg.rows)
        if table is not None:
            story.append(table)
            story.append(Spacer(1, 0.4 * cm))

    doc.build(story)
    return buf.getvalue()


def _result_table(columns: Optional[list], rows_json: Optional[str]) -> Optional[Table]:
    if not columns or not rows_json:
        return None
    try:
        rows = json.loads(rows_json)
    except (TypeError, ValueError):
        return None
    if not rows:
        return None

    data = [list(columns)] + [[_cell(c) for c in row] for row in rows[:MAX_TABLE_ROWS]]
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8edf7")),
        ("FONTSIZE", (0, 0), (-1, -1), 7),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return table


def _cell(value) -> str:
    s = "—" if value is None else str(value)
    return s if len(s) <= MAX_CELL_CHARS else s[: MAX_CELL_CHARS - 1] + "…"


def _escape(text: Optional[str]) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
