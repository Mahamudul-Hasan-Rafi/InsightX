"""
app/core/report_generator.py

M4 — "Save as Insight" report generation.

Two steps, kept in one module since neither is reusable independently:
  1. generate_synthesis() — one LLM call over the WHOLE conversation,
     producing a cohesive narrative that ties findings together across
     turns (as opposed to the per-turn narratives already stored on each
     ChatMessage, which this reuses rather than re-generates).
  2. build_report_pdf() — assembles the synthesis + per-turn detail
     (question, narrative, a data preview table, the SQL) into a PDF via
     reportlab, entirely in memory (io.BytesIO — nothing touches local
     disk, since the result goes straight to MinIO).

Chart images are rendered server-side via app/core/chart_renderer.py
(matplotlib, headless) from the SAME `visualization` JSON envelope already
persisted on each ChatMessage — no frontend involvement needed, since the
"Save as Insight" request is (and stays) a single blocking JSON POST with
no chart upload step. kpi_card is the one exception: rendered as a native
reportlab flowable (_kpi_card_flowable below) rather than an image, since a
single number reads sharper as real PDF text than as a rasterized PNG.
An `@schema-exploration` turn's relationships are drawn the same way, as a
native vector flowable: app/core/erd_renderer.py ports the chat's ERD layout
(web/lib/utils/erd-layout.utils.ts) to a ReportLab Drawing.
Raw SQL is deliberately NOT included in the report — this is a business
document, not a debugging artifact; the data table already shows what the
query returned, which is what a report reader actually needs.
"""
from __future__ import annotations

import io
import json
import logging
from typing import Any, Optional
from xml.sax.saxutils import escape as _xml_escape

from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.richtext import markdown_to_flowables, markdown_to_inline
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    Image,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.core import langfuse_tracing
from app.core.chart_renderer import render_visualization_png
from app.core.erd_renderer import ERD_LEGEND, render_erd_drawing
from app.core.llm_factory import get_chat

logger = logging.getLogger(__name__)

# Data preview rows shown per turn in the PDF — this is a printed report,
# not a data export (the CSV/download options already cover "give me every
# row"), so a short preview plus the row count is what's actually useful
# on a page.
_MAX_PREVIEW_ROWS_PER_TURN = 15
_MAX_PREVIEW_COLS_PER_TURN = 6   # wide result sets get truncated column-wise too, to fit the page
# Schema-exploration relationship diagram: the letter frame is 7in x 9.5in
# (0.75in margins). A little narrower than the frame (its own padding), and
# short enough that the "Relationships" heading and legend fit on the same page.
_ERD_MAX_WIDTH = 6.8 * inch
_ERD_MAX_HEIGHT = 6.5 * inch


_SYNTHESIS_SYSTEM_PROMPT = (
    "You are a senior financial analyst writing the executive summary of a "
    "bank management report. You will be given a sequence of questions and "
    "the findings that answered each one. Write a substantive, professional "
    "synthesis (4-6 developed paragraphs) that pulls the key findings into a "
    "single coherent narrative for an executive reader.\n\n"
    "Hard rules:\n"
    "- STATE EACH FIGURE ONCE. Do not repeat the same number, percentage, or "
    "finding in more than one sentence or paragraph — say it, then move on.\n"
    "- STAY GROUNDED. Only report what the data actually shows (counts, "
    "totals, comparisons, trends). NEVER speculate about causes, motives, "
    "or implications the query didn't measure (e.g. don't infer WHY a "
    "number is what it is, or what it means for strategy/marketing/"
    "business model, unless the data itself answers that).\n"
    "- NO FILLER. Cut hedging and throat-clearing phrases like 'it's worth "
    "noting', 'this is a significant finding', 'ultimately', 'as we move "
    "forward' — every sentence should carry a fact.\n"
    "- GROUP, DON'T LIST. Combine related findings into one paragraph rather "
    "than restating each question-and-answer pair in sequence.\n"
    "- DEVELOP EACH FINDING. Don't just restate a number — characterise it. "
    "Give its magnitude, how it compares against the other figures in the "
    "same set, how the distribution is shaped (concentrated in a few "
    "categories vs. spread evenly), and what is notably absent or an "
    "outlier. This is what makes the summary worth reading over the raw "
    "tables, but it must stay strictly descriptive of the data — "
    "characterising a distribution is not the same as speculating about its "
    "cause, and the STAY GROUNDED rule still governs.\n"
    "- Open with a paragraph that frames the overall scope of what was "
    "analysed (the population size and the dimensions examined) before "
    "moving into the specific findings.\n"
    "- Use precise, formal business language — plain declarative sentences, "
    "not marketing tone.\n\n"
    "FORMATTING CONTRACT — this text is rendered directly into a PDF, so "
    "obey it exactly:\n"
    "- Write flowing PROSE. No section headings, no bullet points, no "
    "numbered lists, no tables, no code blocks.\n"
    "- Separate paragraphs with a blank line.\n"
    "- The ONLY markup permitted is **double asterisks around a key figure** "
    "to bold it (for example: **266 accounts**). Use it sparingly — for the "
    "handful of numbers that matter most, not every value you mention.\n"
    "- Never use single asterisks, underscores, backticks, or '#' anywhere.\n\n"
    "Respond with ONLY the narrative prose — no preamble, no sign-off."
)


async def generate_synthesis(
    turns: list[dict],
    *,
    tenant_id: str,
    db: AsyncSession,
) -> str:
    """
    turns: [{"question": str, "narrative": str}, ...] — one entry per
    successful chat turn, in order. M9 — routes through the LLM factory
    (purpose="narrative"), so a tenant that has switched narrative
    generation to OpenRouter gets the same cloud model here too, keeping
    the report tone consistent with the per-turn narratives already in
    the conversation.
    """
    if not turns:
        return "This conversation has no completed queries to summarise yet."

    body = "\n\n".join(
        f"Q{i+1}: {t['question']}\nFindings: {t['narrative']}"
        for i, t in enumerate(turns)
    )

    try:
        # Langfuse: a named trace for the insight-report synthesis; the model
        # call is recorded inside it through the llm_factory seam.
        with langfuse_tracing.trace_operation(
            "insight-report-synthesis", tags=("report",),
            input={"turn_count": len(turns)}, metadata={"tenant_id": tenant_id},
        ) as lf_op:
            llm = await get_chat(
                purpose="narrative",
                tenant_id=tenant_id,
                db=db,
                temperature=0.3,
                num_predict=1024,
            )
            response = await llm.ainvoke([
                SystemMessage(content=_SYNTHESIS_SYSTEM_PROMPT),
                HumanMessage(content=body),
            ])
            text = (response.content or "").strip()
            lf_op.set_output(text)
        if text:
            return text
        raise ValueError("Model returned an empty synthesis")
    except Exception as exc:
        logger.warning("Report synthesis LLM call failed, using fallback: %s", exc)
        # Fallback: concatenate the per-turn narratives plainly rather than
        # failing the whole report — a less polished summary is still a
        # working report.
        #
        # Deliberately NOT bulleted. This used to prefix each turn with a
        # literal "• ", which is what put raw bullet glyphs in the Executive
        # Summary of every report generated while the LLM was unreachable —
        # an executive summary reads as prose, and the reader has no way to
        # tell they're looking at a degraded fallback anyway.
        return "\n\n".join((t.get("narrative") or "").strip() for t in turns if t.get("narrative"))


def _esc(text: Optional[str]) -> str:
    """Escapes text for safe use inside a reportlab Paragraph (which parses
    a subset of XML/HTML markup — raw '<'/'>'/'&' from SQL or narrative
    text would otherwise break rendering or be silently mis-parsed)."""
    return _xml_escape(text or "")


def _build_styles():
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        name="ReportTitle", parent=styles["Title"], fontSize=22, spaceAfter=4,
    ))
    styles.add(ParagraphStyle(
        name="ReportMeta", parent=styles["Normal"], fontSize=9.5,
        textColor=colors.HexColor("#6b7280"), spaceAfter=16,
    ))
    styles.add(ParagraphStyle(
        name="SectionHeading", parent=styles["Heading1"], fontSize=15, spaceBefore=18, spaceAfter=8,
    ))
    styles.add(ParagraphStyle(
        name="TurnQuestion", parent=styles["Heading2"], fontSize=11.5,
        textColor=colors.HexColor("#1f2937"), spaceBefore=14, spaceAfter=4,
    ))
    styles.add(ParagraphStyle(
        name="TurnNarrative", parent=styles["Normal"], fontSize=10, leading=14, spaceAfter=6,
    ))
    styles.add(ParagraphStyle(
        name="TableCaption", parent=styles["Normal"], fontSize=8.5,
        textColor=colors.HexColor("#6b7280"), spaceBefore=2, spaceAfter=10,
    ))
    styles.add(ParagraphStyle(
        name="KpiValue", parent=styles["Normal"], fontSize=22, leading=26,
        textColor=colors.HexColor("#1f2937"), spaceBefore=4, spaceAfter=0,
    ))
    styles.add(ParagraphStyle(
        name="KpiLabel", parent=styles["Normal"], fontSize=9.5,
        textColor=colors.HexColor("#6b7280"), spaceBefore=0, spaceAfter=8,
    ))
    return styles


def _format_kpi_value(value: Any, unit: Optional[str]) -> str:
    if isinstance(value, bool):
        text = str(value)
    elif isinstance(value, (int, float)):
        text = f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"
    else:
        text = str(value)
    return f"{text} {unit}".strip() if unit else text


def _kpi_card_flowable(viz: dict, styles) -> list:
    """
    Native reportlab text, not an image — a single headline number reads
    sharper as real PDF text (crisp at any zoom/print size) than as a
    rasterized chart, and there's no axes/legend/series to justify the
    overhead of a matplotlib figure for one value.
    """
    data = viz.get("data") or {}
    value = data.get("value")
    if value is None:
        return []
    label = data.get("label") or viz.get("title") or ""
    value_text = _format_kpi_value(value, data.get("unit"))

    flowables = [Paragraph(_esc(value_text), styles["KpiValue"])]
    if label:
        flowables.append(Paragraph(_esc(str(label)), styles["KpiLabel"]))
    delta = data.get("delta") or {}
    if delta.get("value") is not None:
        # The arrow glyphs are our own literals, so they're safe unescaped;
        # every value that came from the query result is escaped. `value` used
        # to be interpolated raw here — the one call site in this file that
        # skipped _esc — which would break the Paragraph parse on a delta
        # value carrying '<' or '&'.
        direction = {"up": "▲", "down": "▼", "flat": "→"}.get(delta.get("direction"), "")
        delta_text = (
            f"{direction} {_esc(str(delta['value']))}% "
            f"{_esc(str(delta.get('label') or ''))}"
        ).strip()
        flowables.append(Paragraph(delta_text, styles["KpiLabel"]))
    return flowables


def _chart_image_flowable(viz: Optional[dict]) -> list:
    """[Image, Spacer] for one turn's chart, or [] if there's nothing to
    rasterize (no visualization, or a vizType chart_renderer doesn't cover —
    see its module docstring for the exact list)."""
    if not viz:
        return []
    png_bytes = render_visualization_png(viz)
    if not png_bytes:
        return []
    # Matches chart_renderer._FIGSIZE's 7.2:4.0 aspect ratio so the image
    # isn't stretched — the page's content width (letter minus 0.75in
    # margins each side) is 7.0in, so 6.4in leaves a small margin of its own.
    width = 6.4 * inch
    height = width * (4.0 / 7.2)
    return [Image(io.BytesIO(png_bytes), width=width, height=height), Spacer(1, 6)]


def _data_table_flowable(columns: list[str], rows: list[list[Any]], row_count: int, styles) -> list:
    """Returns [Table, Paragraph(caption)] for one turn's result preview, or [] if there's no data."""
    if not columns or not rows:
        return []

    cols = columns[:_MAX_PREVIEW_COLS_PER_TURN]
    preview = rows[:_MAX_PREVIEW_ROWS_PER_TURN]

    header = [Paragraph(f"<b>{_esc(str(c))}</b>", styles["TableCaption"]) for c in cols]
    data = [header]
    for row in preview:
        cells = [str(c) for c in row[:_MAX_PREVIEW_COLS_PER_TURN]]
        data.append([Paragraph(_esc(cell)[:60], styles["TableCaption"]) for cell in cells])

    table = Table(data, hAlign="LEFT", repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3f4f6")),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e5e7eb")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
    ]))

    caption_bits = [f"Showing {len(preview)} of {row_count:,} rows"]
    if len(columns) > _MAX_PREVIEW_COLS_PER_TURN:
        caption_bits.append(f"{len(columns) - _MAX_PREVIEW_COLS_PER_TURN} column(s) omitted for width")
    caption = Paragraph(" — ".join(caption_bits), styles["TableCaption"])

    return [table, caption]


def _schema_exploration_flowables(payload: Optional[dict], styles) -> list:
    """Render the structured result of an ``@schema-exploration`` turn.

    Schema exploration has no SQL rows or visualization. Its useful result is
    the metadata-backed payload stored on ``ChatMessage.schema_exploration``;
    without this branch an insight kept only the short fallback narrative.
    The defensive checks let older or partially populated payloads degrade to
    less detail instead of failing the entire save request.
    """
    if not isinstance(payload, dict):
        return []

    flowables: list = []
    tables = payload.get("tables")
    if isinstance(tables, list) and tables:
        flowables.append(Paragraph("Schema details", styles["TurnQuestion"]))
        for table_info in tables:
            if not isinstance(table_info, dict):
                continue
            table_name = str(table_info.get("table_name") or "Unknown table")
            schema_name = table_info.get("schema_name")
            qualified_name = f"{schema_name}.{table_name}" if schema_name else table_name
            relevance = table_info.get("relevance")
            heading = qualified_name + (f" ({relevance})" if relevance else "")
            flowables.append(Paragraph(f"<b>{_esc(heading)}</b>", styles["TurnNarrative"]))

            purpose = table_info.get("purpose")
            if purpose:
                # Model-written Markdown (`identifier`, **bold**), like the
                # relationship and join-path text below: escaping it wholesale
                # printed the literal backticks and asterisks in the report.
                flowables.append(Paragraph(markdown_to_inline(str(purpose)), styles["TurnNarrative"]))

            columns = table_info.get("columns")
            if not isinstance(columns, list) or not columns:
                continue
            column_rows = [[
                Paragraph("<b>Column</b>", styles["TableCaption"]),
                Paragraph("<b>Type / keys</b>", styles["TableCaption"]),
                Paragraph("<b>Description</b>", styles["TableCaption"]),
            ]]
            for column in columns:
                if not isinstance(column, dict):
                    continue
                flags = []
                if column.get("is_primary_key"):
                    flags.append("PK")
                if column.get("is_foreign_key"):
                    flags.append("FK")
                if column.get("is_pii"):
                    flags.append("PII")
                type_and_flags = " · ".join(
                    part for part in [str(column.get("data_type") or ""), *flags] if part
                )
                description = column.get("description") or column.get("why_relevant") or ""
                column_rows.append([
                    Paragraph(_esc(str(column.get("column_name") or "")), styles["TableCaption"]),
                    Paragraph(_esc(type_and_flags), styles["TableCaption"]),
                    Paragraph(markdown_to_inline(str(description)), styles["TableCaption"]),
                ])
            if len(column_rows) > 1:
                column_table = Table(
                    column_rows, hAlign="LEFT", repeatRows=1,
                    colWidths=[1.65 * inch, 1.45 * inch, 3.55 * inch],
                )
                column_table.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3f4f6")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e5e7eb")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ]))
                flowables.extend([column_table, Spacer(1, 8)])

    relationships = payload.get("relationships")
    if isinstance(relationships, list) and relationships:
        heading = Paragraph("Relationships", styles["TurnQuestion"])
        # The ERD-style diagram the chat shows under its relationships table,
        # drawn as native vector graphics (app/core/erd_renderer.py — a port
        # of the chat's layout). Kept with its heading so the heading is never
        # stranded at the bottom of a page; scaled to fit one page frame.
        # None (no drawable relationships, or an unusable old payload) leaves
        # just the list below, as before.
        diagram = render_erd_drawing(payload, max_width=_ERD_MAX_WIDTH, max_height=_ERD_MAX_HEIGHT)
        if diagram is not None:
            flowables.append(KeepTogether([
                heading, diagram, Spacer(1, 3), Paragraph(_esc(ERD_LEGEND), styles["TableCaption"]),
                Spacer(1, 6),
            ]))
        else:
            flowables.append(heading)
        for relation in relationships:
            if not isinstance(relation, dict):
                continue
            left = f"{relation.get('from_table') or ''}.{relation.get('from_column') or ''}".strip(".")
            right = f"{relation.get('to_table') or ''}.{relation.get('to_column') or ''}".strip(".")
            relation_type = relation.get("relationship_type") or "related to"
            text = f"{left} → {right} ({relation_type})"
            explanation = relation.get("explanation")
            if explanation:
                text += f" — {explanation}"
            flowables.append(Paragraph(markdown_to_inline(f"• {text}"), styles["TurnNarrative"]))

    join_paths = payload.get("join_paths")
    if isinstance(join_paths, list) and join_paths:
        flowables.append(Paragraph("Join paths", styles["TurnQuestion"]))
        for join_path in join_paths:
            if not isinstance(join_path, dict):
                continue
            path = join_path.get("path")
            path_text = " → ".join(str(part) for part in path) if isinstance(path, list) else ""
            description = join_path.get("description") or ""
            text = path_text + (f" — {description}" if path_text and description else str(description))
            if text:
                flowables.append(Paragraph(markdown_to_inline(f"• {text}"), styles["TurnNarrative"]))

    caveats = payload.get("caveats")
    if isinstance(caveats, list) and caveats:
        flowables.append(Paragraph("Caveats", styles["TurnQuestion"]))
        for caveat in caveats:
            if caveat:
                flowables.append(Paragraph(markdown_to_inline(f"• {caveat}"), styles["TurnNarrative"]))

    live_data_note = payload.get("live_data_note")
    if live_data_note:
        flowables.append(Paragraph(f"<i>{_esc(str(live_data_note))}</i>", styles["TurnNarrative"]))

    return flowables


def build_report_pdf(
    *,
    title: str,
    datasource_name: str,
    conversation_title: str,
    generated_at: str,
    synthesis: str,
    turns: list[dict],
) -> bytes:
    """
    turns: [{
        "question": str, "narrative": str, "visualization": dict | None,
        "schema_exploration": dict | None,
        "columns": list[str], "rows": list[list], "row_count": int,
    }, ...]

    Pure function — takes already-fetched/already-generated content and
    returns PDF bytes. No I/O here (DB/LLM/MinIO all happen in
    app/modules/insights/service.py, which calls generate_synthesis() above
    and then this).
    """
    styles = _build_styles()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=letter,
        topMargin=0.75 * inch, bottomMargin=0.75 * inch,
        leftMargin=0.75 * inch, rightMargin=0.75 * inch,
        title=title,
    )

    story: list = [
        Paragraph(_esc(title), styles["ReportTitle"]),
        Paragraph(
            f"{_esc(datasource_name)} &nbsp;·&nbsp; {_esc(conversation_title)} "
            f"&nbsp;·&nbsp; Generated {_esc(generated_at)}",
            styles["ReportMeta"],
        ),
        Paragraph("Executive Summary", styles["SectionHeading"]),
    ]
    # markdown_to_flowables, not split()+_esc: the narrative is Markdown (see
    # app/core/richtext.py's module docstring for why that's by design), so
    # escaping it wholesale printed literal '**' and '•' in the report.
    story.extend(markdown_to_flowables(
        synthesis,
        styles["TurnNarrative"],
        heading_style=styles["TurnQuestion"],
    ))
    story.append(Spacer(1, 8))

    if turns:
        story.append(Paragraph("Detailed Findings", styles["SectionHeading"]))
        for i, turn in enumerate(turns, start=1):
            turn_block: list = [
                Paragraph(f"{i}. {_esc(turn['question'])}", styles["TurnQuestion"]),
            ]
            # Per-turn narratives come straight from ChatMessage.content, whose
            # own prompt permits **bold** — same conversion as the synthesis.
            turn_block.extend(markdown_to_flowables(
                turn.get("narrative") or "", styles["TurnNarrative"],
            ))
            schema_exploration = turn.get("schema_exploration")
            if schema_exploration:
                turn_block.extend(_schema_exploration_flowables(schema_exploration, styles))
            else:
                viz = turn.get("visualization")
                if viz and viz.get("vizType") == "kpi_card":
                    turn_block.extend(_kpi_card_flowable(viz, styles))
                else:
                    turn_block.extend(_chart_image_flowable(viz))
                turn_block.extend(_data_table_flowable(
                    turn.get("columns") or [], turn.get("rows") or [],
                    turn.get("row_count") or 0, styles,
                ))
            # KeepTogether: best-effort — reportlab will still split a turn
            # across pages if the block genuinely doesn't fit on one, but
            # this avoids a question getting orphaned from its own answer
            # on a page break for the common case.
            story.append(KeepTogether(turn_block))

    doc.build(story)
    return buf.getvalue()
