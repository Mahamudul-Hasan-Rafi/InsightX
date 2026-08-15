"""
tests/test_export_formats.py
─────────────────────────────
Tests for T1 — CSV as a third export format alongside PDF and Excel.

Covers the two things that change: format DETECTION (export_detector) and the
CSV bytes themselves (csv_tool). The tool-registration wiring in
export_tool_node is exercised indirectly — its fallback path is driven entirely
by parse_export_formats(), which is tested directly here.
"""
from __future__ import annotations

import csv
import io

import pytest

from app.modules.nl_query.agent.nodes.export_detector import (
    detect_export_format, format_label, parse_export_formats,
)
from app.modules.nl_query.agent.tools.csv_tool import build_csv_export


# ── Detection: single formats ────────────────────────────────────────────────
@pytest.mark.parametrize("question,expected", [
    ("export that as csv",                 "csv"),
    ("give me a CSV",                      "csv"),
    ("now export that as excel",           "excel"),
    ("generate a pdf of this",             "pdf"),
    ("show me district-wise accounts",     ""),      # no export requested
])
def test_single_format_detection(question, expected):
    assert detect_export_format(question) == expected


# ── Detection: combinations (the reason the enum became a set) ───────────────
@pytest.mark.parametrize("question,expected", [
    ("give me a pdf and a csv",            "pdf,csv"),
    ("export as excel and csv",            "excel,csv"),
    ("i want pdf, excel and csv",          "pdf,excel,csv"),
    ("send the pdf and the spreadsheet",   "pdf,excel"),
])
def test_multi_format_combinations(question, expected):
    assert detect_export_format(question) == expected


def test_detection_is_case_insensitive():
    assert detect_export_format("Export As CSV") == "csv"
    assert detect_export_format("give me a PDF and CSV") == "pdf,csv"


def test_csv_word_boundary_does_not_false_match():
    """\\bcsv\\b must not fire inside an unrelated word."""
    assert "csv" not in detect_export_format("show me the csvfile_count column")
    assert "csv" not in detect_export_format("group by mycsv")


def test_generic_report_request_still_defaults_to_pdf():
    """Pre-existing behaviour must not regress: bare 'report' => PDF."""
    assert detect_export_format("generate a report of this") == "pdf"


# ── parse_export_formats: canonical ordering + legacy alias ──────────────────
def test_parse_returns_canonical_order_regardless_of_input_order():
    assert parse_export_formats("csv,pdf") == ["pdf", "csv"]
    assert parse_export_formats("csv,excel,pdf") == ["pdf", "excel", "csv"]


def test_legacy_both_alias_still_means_pdf_plus_excel():
    """Persisted pre-CSV state must keep working (backward compatibility)."""
    assert parse_export_formats("both") == ["pdf", "excel"]


def test_parse_empty_is_empty_list():
    assert parse_export_formats("") == []


def test_format_label_reads_naturally():
    assert format_label("pdf") == "PDF"
    assert format_label("pdf,excel") == "PDF and Excel"
    assert format_label("pdf,excel,csv") == "PDF, Excel and CSV"
    assert format_label("both") == "PDF and Excel"
    assert format_label("") == "report"


# ── CSV bytes ────────────────────────────────────────────────────────────────
def _decode(data: bytes) -> list[list[str]]:
    """Strip the BOM and parse back into rows."""
    text = data.decode("utf-8-sig")
    return [r for r in csv.reader(io.StringIO(text))]


def test_csv_contains_header_and_all_rows():
    data = build_csv_export(
        title="t", narrative="n",
        columns=["district", "count"],
        rows=[["Dhaka", 67], ["Khulna", 22]],
    )
    assert _decode(data) == [["district", "count"], ["Dhaka", "67"], ["Khulna", "22"]]


def test_csv_starts_with_utf8_bom_for_excel_compatibility():
    data = build_csv_export(title="t", narrative="", columns=["a"], rows=[["x"]])
    assert data.startswith(b"\xef\xbb\xbf")


def test_non_ascii_survives_round_trip():
    """Bengali names must not be mangled — the reason the BOM is there."""
    data = build_csv_export(
        title="t", narrative="", columns=["name"], rows=[["ঢাকা"]],
    )
    assert _decode(data)[1] == ["ঢাকা"]


def test_nulls_render_as_empty_not_the_string_none():
    data = build_csv_export(title="t", narrative="", columns=["a", "b"], rows=[[None, 1]])
    assert _decode(data)[1] == ["", "1"]


def test_embedded_delimiters_and_newlines_are_quoted():
    data = build_csv_export(
        title="t", narrative="",
        columns=["note"], rows=[['has, comma and "quote"'], ["has\nnewline"]],
    )
    parsed = _decode(data)
    assert parsed[1] == ['has, comma and "quote"']
    assert parsed[2] == ["has\nnewline"]


def test_narrative_is_not_written_into_the_csv():
    """
    CSV must stay pure tabular — a prose line would shift the header row and
    break pandas/Excel import. Documented in csv_tool's docstring.
    """
    data = build_csv_export(
        title="t", narrative="THIS PROSE MUST NOT APPEAR",
        columns=["a"], rows=[["x"]],
    )
    assert b"THIS PROSE MUST NOT APPEAR" not in data
    assert _decode(data) == [["a"], ["x"]]


def test_empty_result_still_emits_header():
    data = build_csv_export(title="t", narrative="", columns=["a", "b"], rows=[])
    assert _decode(data) == [["a", "b"]]
