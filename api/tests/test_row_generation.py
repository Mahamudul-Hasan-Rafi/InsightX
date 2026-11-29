"""
"Generate with AI" for lookup-table rows (2026-10-27). Pure tests — no
target database, no LLM. The contracts: suggestions are cleaned to the save
endpoint's own limits, the prompt only ever renders the columns passed in
(key + strictly ungoverned), and the generator writes nothing.
"""
import inspect

from app.modules.code_domains import row_generation as rg
from app.modules.code_domains.schemas import MAX_ANNOTATION_CHARS, MAX_SYNONYMS
from tests.test_annotation_transfer import _code_only


def test_clean_suggestion_accepts_the_documented_shape():
    out = rg.clean_suggestion({"annotation": "  Sick   leave. ", "synonyms": ["medical leave", "Medical Leave", ""]})
    assert out == {"annotation": "Sick leave.", "synonyms": ["medical leave"]}


def test_clean_suggestion_tolerates_bare_text_and_comma_synonyms():
    assert rg.clean_suggestion("Annual leave")["annotation"] == "Annual leave"
    assert rg.clean_suggestion({"annotation": "x", "synonyms": "a, b; c"})["synonyms"] == ["a", "b", "c"]


def test_clean_suggestion_drops_empty_and_enforces_limits():
    assert rg.clean_suggestion({"annotation": "   "}) is None
    assert rg.clean_suggestion(None) is None
    out = rg.clean_suggestion({"annotation": "y" * 5000, "synonyms": [f"s{i}" for i in range(50)] + ["z" * 500]})
    assert len(out["annotation"]) == MAX_ANNOTATION_CHARS
    assert len(out["synonyms"]) == MAX_SYNONYMS


def test_reply_matched_by_prompt_row_id_first():
    folded = {"r1": {"annotation": "by label"}, "1": {"annotation": "by value"}}
    assert rg.reply_for_row(folded, "r1", {"id": "1"}) == {"annotation": "by label"}


def test_reply_keyed_by_single_column_key_value_is_accepted():
    # IMDB lookups: "r1: id=1, kind=movie" — the model answered {"1": ...}.
    folded = {"1": {"annotation": "movie"}, "2": {"annotation": "tv series"}}
    assert rg.reply_for_row(folded, "r2", {"id": "2"}) == {"annotation": "tv series"}
    assert rg.reply_for_row(folded, "r3", {"id": "3"}) is None


def test_reply_for_composite_key_is_never_guessed():
    folded = {"a": {"annotation": "x"}}
    assert rg.reply_for_row(folded, "r1", {"k1": "a", "k2": "b"}) is None


def test_prompt_renders_only_the_columns_it_is_given():
    prompt = rg.build_row_prompt(
        table_name="LEAVE_TYPE", schema_name="HR", table_description="Leave codes.",
        column_notes={"CODE": "Leave type code"}, columns=["CODE", "LABEL"],
        types={"CODE": "VARCHAR2(5)", "LABEL": "VARCHAR2(50)"}, key_columns=["CODE"],
        withheld=["SECRET_COL"], examples=[],
        # The row dict carries a governed value; it must not be rendered.
        batch=[("r1", {"CODE": "LV003", "LABEL": "Sick", "SECRET_COL": "TOPSECRET"})],
    )
    assert "r1: CODE=LV003, LABEL=Sick" in prompt
    assert "TOPSECRET" not in prompt
    assert "SECRET_COL" in prompt and "values not shown" in prompt
    assert "(row key)" in prompt and "Leave type code" in prompt


def test_long_values_are_truncated():
    assert len(rg._short("x" * 1000)) <= rg._VALUE_CHARS + 1
    assert rg._short(None) == "NULL"


def test_generation_writes_nothing():
    body = _code_only(inspect.getsource(rg.generate_row_annotations))
    for forbidden in ("upsert_row_annotation", "commit(", "INSERT", "db.add("):
        assert forbidden not in body, f"row generation must not call {forbidden}"


def test_generation_reads_only_strictly_ungoverned_columns():
    body = _code_only(inspect.getsource(rg.generate_row_annotations))
    assert "matchable_columns()" in body and "read_all_rows" in body
