"""
agent/tools/excel_tool.py
────────────────────────────
Deterministic Excel (.xlsx) builder — the actual work behind the
generate_excel_export tool bound in agent/nodes/export_tool_node.py's
ReAct loop.

Per the product requirement this is for TABULAR data specifically — a
clean, formatted data sheet, not a narrative report (that's the PDF tool's
job, see pdf_tool.py). A short "Summary" sheet with the title/narrative is
still included for context, but the "Data" sheet is the actual deliverable.
"""
from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

_HEADER_FILL = PatternFill(start_color="1A3D7C", end_color="1A3D7C", fill_type="solid")
_HEADER_FONT = Font(color="FFFFFF", bold=True)
_MAX_WIDTH_SAMPLE_ROWS = 200   # only sample this many rows when auto-sizing columns


def build_excel_export(*, title: str, narrative: str, columns: list[str], rows: list[list[Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"

    for col_idx, col_name in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=col_idx, value=col_name)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center")

    for row_idx, row in enumerate(rows, start=2):
        for col_idx, value in enumerate(row, start=1):
            ws.cell(row=row_idx, column=col_idx, value=_excel_safe(value))

    ws.freeze_panes = "A2"
    _autosize_columns(ws, columns, rows)

    if narrative:
        _add_summary_sheet(wb, title, narrative)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _autosize_columns(ws, columns: list[str], rows: list[list[Any]]) -> None:
    sample = rows[:_MAX_WIDTH_SAMPLE_ROWS]
    for col_idx, col_name in enumerate(columns, start=1):
        width = len(str(col_name))
        for row in sample:
            if col_idx - 1 < len(row):
                width = max(width, len(str(row[col_idx - 1])))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(width + 2, 10), 40)


def _add_summary_sheet(wb: Workbook, title: str, narrative: str) -> None:
    summary = wb.create_sheet("Summary")
    summary["A1"] = title
    summary["A1"].font = Font(bold=True, size=14)
    summary["A2"] = f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC"
    summary["A2"].font = Font(italic=True, color="666666")
    summary["A4"] = narrative
    summary["A4"].alignment = Alignment(wrap_text=True, vertical="top")
    summary.column_dimensions["A"].width = 100
    summary.row_dimensions[4].height = 120


def _excel_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)
