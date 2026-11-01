"""
tests/test_schema_exploration_text_format.py
─────────────────────────────────────────────
Model-written text reaches a public-facing UI and PDF reports, and both
render only **bold** and `identifier` — never HTML. A model asked to "mention
table and column names" wrapped them in <code>…</code>, which users saw
verbatim. validator.clean_model_text normalises every model string.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.schema_exploration import validator
from app.modules.nl_query.schema_exploration.prompts import SYSTEM_PROMPT
from app.modules.nl_query.schema_exploration.schemas import LLMOutput
from app.modules.nl_query.schema_exploration.validator import clean_model_text

from test_schema_exploration_validator import _ground
from schema_exploration_fakes import good_reply


REAL = (
    "The primary table for applicant data is the <code>applicant</code> table. It contains "
    "<code>id</code>, <code>name</code>, and foreign keys like <code>filesId</code> (applicant_file)."
)


def test_the_reported_summary_becomes_backticked_identifiers():
    out = clean_model_text(REAL, 2000)
    assert "<code>" not in out and "</code>" not in out
    assert out == (
        "The primary table for applicant data is the `applicant` table. It contains "
        "`id`, `name`, and foreign keys like `filesId` (applicant_file)."
    )


@pytest.mark.parametrize("raw, expected", [
    ("<CODE class='x'>BR_CD</CODE>", "`BR_CD`"),
    ("<tt>a</tt> and <kbd>b</kbd>", "`a` and `b`"),
    ("<code>`already`</code>", "`already`"),                      # no doubled backticks
    ("<code></code>empty", "empty"),
    ("<b>Key</b> point and <strong>this</strong>", "**Key** point and **this**"),
    ("line one<br>line two<br/>three", "line one\nline two\nthree"),
    ("<p>para</p><p>next</p>", "para\nnext"),
    ("<span style='x'>kept text</span>", "kept text"),            # unknown tag: text kept
    ("balance < 0 and a<b", "balance < 0 and a<b"),               # not tags: untouched
    ("A &amp; B &lt;ok&gt;", "A & B <ok>"),                       # entities decoded last
    ("```sql\nSELECT 1\n```", "SELECT 1"),                        # fences dropped
    ("", ""),
    (None, ""),
])
def test_cleaning_rules(raw, expected):
    assert clean_model_text(raw, 500) == expected


def test_clipping_happens_after_cleaning():
    assert clean_model_text("<code>" + "x" * 50 + "</code>", 10) == "`" + "x" * 9


def test_every_model_written_field_is_cleaned_in_the_response():
    reply = good_reply(
        summary="Branches live in <code>BRANCH</code>.",
        tables=[{"table_name": "BRANCH", "purpose": "the <b>branch</b> master", "relevance": "primary",
                 "columns": [{"column_name": "BR_CD", "why_relevant": "key <code>BR_CD</code>"}]},
                {"table_name": "ACCOUNTS", "purpose": "", "relevance": "supporting", "columns": []}],
        relationships=[{"from_table": "ACCOUNTS", "from_column": "BR_CD", "to_table": "BRANCH",
                        "to_column": "BR_CD", "explanation": "via <code>BR_CD</code>"}],
        join_paths=[{"description": "accounts with their <code>BRANCH</code>", "path": ["ACCOUNTS", "BRANCH"]}],
        caveats=["<i>check</i> the <code>REGION</code> link", "<br>"],
    )
    resp = _ground(LLMOutput.model_validate(reply))
    dumped = str(resp.model_dump())
    assert "<code>" not in dumped and "<b>" not in dumped and "<i>" not in dumped and "<br>" not in dumped
    assert resp.summary == "Branches live in `BRANCH`."
    assert resp.tables[0].purpose == "the **branch** master"
    assert resp.tables[0].columns[0].why_relevant == "key `BR_CD`"
    assert resp.relationships[0].explanation == "via `BR_CD`"
    assert resp.join_paths[0].description == "accounts with their `BRANCH`"
    assert resp.caveats[0] == "check the `REGION` link"
    assert "" not in resp.caveats                                   # a tag-only caveat disappears


def test_prompt_asks_for_backticks_and_forbids_html():
    assert "single backticks" in SYSTEM_PROMPT and "Do NOT use HTML tags" in SYSTEM_PROMPT


@pytest.mark.parametrize("text", [
    "42 employees have grade <B and salary >5000.",     # measured: became "grade 5000."
    "3 rows have department <Unassigned>.",
    "Contact Rahim <rahim@era.com> for 12 cases.",
    "Use `List<String>` here.",
    "Keep `<b>` as written.",
    "a < b > c",
])
def test_prose_that_only_looks_like_a_tag_is_never_deleted(text):
    assert clean_model_text(text, 200) == text


@pytest.mark.parametrize("text, expected", [
    ("<div class='x'>kept</div>", "kept"),
    ("<H2>Title</H2> body", "Title body"),
    ("<a href=x>link</a>", "link"),
])
def test_real_html_tags_are_still_removed(text, expected):
    assert clean_model_text(text, 200) == expected
