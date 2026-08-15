"""
agent/tools/csv_tool.py
────────────────────────
Deterministic CSV generation for the export tool-calling loop — the third
export format alongside pdf_tool.py and excel_tool.py.

Like its two siblings, this module contains NO LLM logic. The ReAct agent in
export_tool_node.py only decides *whether* to call it; the bytes it returns are
produced by plain Python from the rows the SQL pipeline already fetched.

RELATIONSHIP TO POST /api/v1/artifacts/csv
──────────────────────────────────────────
The row encoding is deliberately delegated to artifacts.service's
`_rows_to_csv_bytes` rather than reimplemented here. Two independent CSV
writers would eventually disagree on quoting, embedded newlines, or NULL
rendering, and the same query would then produce different files depending on
whether the user clicked the download button or asked for a CSV in chat. One
encoder, two entry points.

The one intentional difference is the UTF-8 BOM (see below).
"""

from __future__ import annotations

from typing import Any

# Single source of truth for row→CSV encoding (quoting, None → "", newlines).
# Private by name, shared by intent — see the module docstring above.
from app.modules.artifacts.service import _rows_to_csv_bytes

# Excel on Windows decodes a BOM-less CSV using the system ANSI codepage, which
# mangles any non-ASCII text — for this dataset that means Bengali district,
# upazila, and applicant names. The API download path serves bytes over HTTP
# with an explicit charset, so it does not need this; a file the user opens
# directly from the "Shared files" drawer does. Three bytes, and the difference
# between readable and corrupted names.
_UTF8_BOM = b"\xef\xbb\xbf"


def build_csv_export(
    *,
    title:     str,
    narrative: str,
    columns:   list[str],
    rows:      list[list[Any]],
) -> bytes:
    """
    Render the current tabular result as CSV bytes.

    The signature intentionally mirrors `build_excel_export` so
    export_tool_node.py can treat all three generators uniformly.

    `narrative` is accepted for that symmetry but is NOT written into the file.
    CSV is a pure tabular interchange format: a prose header line would break
    every downstream consumer (pandas.read_csv, Excel's import wizard, a BI
    tool's file upload) by shifting the header row. Users who want the
    narrative alongside the data have the PDF and Excel exports, both of which
    have a real place to put it.
    """
    return _UTF8_BOM + _rows_to_csv_bytes(columns, rows)
