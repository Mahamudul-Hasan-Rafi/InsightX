"""Regression coverage for saving schema-exploration chats as insights."""
from __future__ import annotations

from types import SimpleNamespace

from app.core.report_generator import build_report_pdf
from app.modules.insights.service import _pair_up_turns


SCHEMA_RESULT = {
    "mode": "schema_only",
    "question": "Where is branch information stored?",
    "summary": "Branch information is stored in BRANCH.",
    "tables": [{
        "table_name": "BRANCH",
        "schema_name": "CORE",
        "purpose": "Stores branch details.",
        "relevance": "primary",
        "columns": [{
            "column_name": "BR_CD",
            "data_type": "VARCHAR(12)",
            "is_primary_key": True,
            "is_foreign_key": False,
            "is_pii": False,
            "description": "Branch code.",
            "why_relevant": "Identifies a branch.",
        }],
    }],
    "relationships": [],
    "join_paths": [],
    "caveats": ["Descriptions come from the data dictionary."],
    "live_data_note": None,
}


def _message(role: str, content: str, **values):
    defaults = {
        "error_message": None,
        "schema_exploration": None,
        "rows": None,
        "visualization": None,
        "columns": None,
        "row_count": None,
    }
    defaults.update(values)
    return SimpleNamespace(role=role, content=content, **defaults)


def test_pair_up_turns_preserves_structured_schema_result():
    turns = _pair_up_turns([
        _message("user", "@schema-exploration Where is branch information stored?"),
        _message(
            "assistant",
            "Branch information is stored in **BRANCH**.",
            schema_exploration=SCHEMA_RESULT,
        ),
    ])

    assert len(turns) == 1
    assert turns[0]["schema_exploration"] == SCHEMA_RESULT
    assert turns[0]["rows"] == []


def test_schema_exploration_turn_builds_a_pdf_without_query_rows():
    pdf = build_report_pdf(
        title="Schema insight",
        datasource_name="Banking",
        conversation_title="Branch schema",
        generated_at="2026-10-27 12:00",
        synthesis="Branch information is stored in **BRANCH**.",
        turns=[{
            "question": "@schema-exploration Where is branch information stored?",
            "narrative": "Branch information is stored in **BRANCH**.",
            "schema_exploration": SCHEMA_RESULT,
            "visualization": None,
            "columns": [],
            "rows": [],
            "row_count": 0,
        }],
    )

    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 1_000


def test_the_mode_token_is_not_part_of_a_reported_question():
    turns = _pair_up_turns([
        _message("user", "@schema-exploration Where is branch information stored?"),
        _message("assistant", "In BRANCH.", schema_exploration=SCHEMA_RESULT),
    ])
    assert turns[0]["question"] == "Where is branch information stored?"


def test_an_ordinary_question_is_reported_as_written():
    turns = _pair_up_turns([_message("user", "How many branches?"), _message("assistant", "Twelve.")])
    assert turns[0]["question"] == "How many branches?"


def test_model_written_text_renders_its_markdown_in_the_pdf():
    from app.core.report_generator import _build_styles, _schema_exploration_flowables

    payload = {"tables": [{
        "table_name": "APPLICANT", "purpose": "holds `APPLICANT` **core** data",
        "columns": [{"column_name": "NID", "why_relevant": "the `applicant.nid` value"}],
    }]}
    text = " ".join(getattr(f, "text", "") for f in _schema_exploration_flowables(payload, _build_styles()))

    def cells(flowable):
        return [c.text for row in getattr(flowable, "_cellvalues", []) for c in row if hasattr(c, "text")]

    text += " ".join(c for f in _schema_exploration_flowables(payload, _build_styles()) for c in cells(f))
    assert "`" not in text and "**" not in text
    assert "<b>core</b>" in text and "applicant.nid" in text
