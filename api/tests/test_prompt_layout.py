"""
tests/test_prompt_layout.py
────────────────────────────
Contract tests for the SQL-prompt layout registry.

Historical experiment (2026-10-19) required the following properties:

  1. `legacy` is BYTE-IDENTICAL to the pre-refactor prompt. Otherwise a
     measured difference between legacy and a v2 layout could be caused by the
     refactor rather than by the ordering, and the whole A/B is void.

  2. A v2 layout differs from legacy ONLY in ORDER — the same section texts,
     rearranged, nothing reworded, nothing dropped. Otherwise the experiment
     would be varying content and order at once.

The fixtures in `fixtures/legacy_prompts.json` were captured by
`fixtures/capture_legacy_prompts.py` BEFORE the refactor. Do not regenerate
them to make a failure go away: that converts the guard into a tautology.
The 2026-10-24 explicit content repairs remove contradictory Oracle/string
rules. These tests now retain historical fixtures and check preservation of
source inputs and corrected invariants; legacy byte identity is superseded.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.modules.nl_query import context_builder
from app.modules.nl_query.agent import prompt_layout

_FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures" / "legacy_prompts.json").read_text(encoding="utf-8")
)

_SCHEMA = 'CREATE TABLE ORBHRM."PYEMPMAS" (\n  "PYEMPCDE" VARCHAR2(6)  -- code\n);\n'
_JOINS = [
    {"from_table": "PYEMPMAS", "from_column": "PYDIVCDE",
     "to_table": "PYCODMAS", "to_column": "PYSOFCDE",
     "join_condition": "ORBHRM.PYCODMAS.PYHDRCDE || ORBHRM.PYCODMAS.PYSOFCDE "
                       "= ORBHRM.PYEMPMAS.PYDIVCDE AND ORBHRM.PYCODMAS.PYCOMCDE = '999'"},
]
_CASES = {
    "bare": dict(join_paths=[], conversation_history="", dialect_syntax="", dialect_rules=""),
    "joins_only": dict(join_paths=_JOINS, conversation_history="", dialect_syntax="", dialect_rules=""),
    "dialect_both": dict(join_paths=_JOINS, conversation_history="",
                         dialect_syntax="  - ORBHRM identifiers are UPPERCASE.",
                         dialect_rules="HEADCOUNT\nFilter PYSTATUS = 'ST001'."),
    "history": dict(join_paths=_JOINS, conversation_history="User: how many?\nAssistant: 164",
                    dialect_syntax="  - ORBHRM identifiers are UPPERCASE.",
                    dialect_rules="HEADCOUNT\nFilter PYSTATUS = 'ST001'."),
    "task_focus": dict(join_paths=_JOINS, conversation_history="", dialect_syntax="",
                       dialect_rules="", question="Who took the most leave in 2023?"),
}


def _build(model: str, case: str, **extra) -> str:
    kw = dict(_CASES[case])
    question = kw.pop("question", "How many employees are there?")
    return context_builder.build_sql_prompt(
        question=question, schema_name="ORBHRM", schema_context=_SCHEMA,
        sql_model=model, engine="oracle", **kw, **extra,
    )


# Historical fixtures remain immutable evidence. The 2026-10-24 contract repair
# intentionally removes contradictory Oracle/case-filter instructions; byte
# identity is no longer the requirement. Check retained context independently.
@pytest.mark.parametrize("key", sorted(_FIXTURES))
def test_legacy_retains_frozen_fixture_context(key):
    model, case = key.split("|", 1)
    prompt = _build(model, case)
    for marker in (_SCHEMA, "How many employees are there?" if case != "task_focus" else "Who took the most leave"):
        assert marker in prompt
    for field in ("dialect_syntax", "dialect_rules", "conversation_history"):
        value = _CASES[case].get(field)
        if value:
            assert value in prompt and value in _FIXTURES[key]
    assert prompt.count("4. STRING FILTERS") == 1
    assert "for ALL string comparisons" not in prompt
    assert "lowercase quoted" not in prompt


def test_context_contract_is_the_shipped_default():
    from app.core.config import Settings
    assert Settings.model_fields["sql_prompt_layout"].default == "context_v3"


# ── 2. v2 layouts reorder the same content ───────────────────────────────────
_V2 = ["v2a", "v2b", "v2c"]
_BLOCKS = dict(grounding="GROUNDING BLOCK", glossary="GLOSSARY BLOCK",
               few_shot="EXAMPLES BLOCK", known_mistakes="MISTAKES BLOCK",
               retry_blocks="RETRY BLOCK")


@pytest.mark.parametrize("layout", _V2)
def test_v2_contains_every_supplied_block(layout):
    """Nothing may be silently dropped — the worst failure this module has,
    because the result is a plausible answer built from less context."""
    out = _build("openai/gpt-oss-120b", "history", layout=layout, **_BLOCKS)
    for name, text in _BLOCKS.items():
        assert text in out, f"{layout} dropped {name}"
    assert "PYEMPCDE" in out                      # schema
    assert "PYSTATUS = 'ST001'" in out            # datasource rules
    assert "How many employees are there?" in out  # question


@pytest.mark.parametrize("layout", _V2)
def test_v2_reorders_rather_than_rewrites(layout):
    """Same section texts as legacy, different order. Compared as sets of the
    distinctive markers, because the joins/separators legitimately differ."""
    legacy = _build("openai/gpt-oss-120b", "history")
    v2 = _build("openai/gpt-oss-120b", "history", layout=layout)
    for marker in ("PYEMPCDE", "PYSTATUS = 'ST001'", "Conversation So Far",
                   "How many employees are there?"):
        assert (marker in legacy) == (marker in v2), f"{marker} differs under {layout}"
    assert legacy != v2, f"{layout} produced the legacy ordering"


def test_v2b_adds_the_reminder_and_others_do_not():
    model = "openai/gpt-oss-120b"
    assert "BEFORE YOU ANSWER" in _build(model, "history", layout="v2b")
    assert "BEFORE YOU ANSWER" not in _build(model, "history", layout="v2a")
    assert "BEFORE YOU ANSWER" not in _build(model, "history", layout="v2c")


def test_v2a_puts_examples_after_schema_and_v2c_before():
    """The one variable that separates these two layouts. If this assertion
    ever passes trivially (both the same), the pair has stopped being an
    experiment."""
    out_a = _build("openai/gpt-oss-120b", "history", layout="v2a", **_BLOCKS)
    out_c = _build("openai/gpt-oss-120b", "history", layout="v2c", **_BLOCKS)
    assert out_a.index("PYEMPCDE") < out_a.index("EXAMPLES BLOCK")
    assert out_c.index("EXAMPLES BLOCK") < out_c.index("PYEMPCDE")


def test_datasource_rules_sit_near_the_question_in_v2():
    """The placement the v7->v8 measurement motivated: curated rules in the
    recency slot rather than buried mid-prompt."""
    out = _build("openai/gpt-oss-120b", "history", layout="v2a", **_BLOCKS)
    assert out.index("PYSTATUS = 'ST001'") > out.index("EXAMPLES BLOCK")
    assert out.index("PYSTATUS = 'ST001'") < out.index("How many employees are there?")


# ── 3. the registry fails loud ───────────────────────────────────────────────
def test_unknown_layout_raises():
    with pytest.raises(ValueError, match="Unknown prompt layout"):
        prompt_layout.assemble({prompt_layout.SCHEMA: "x"}, "v9z")


def test_legacy_cannot_be_assembled():
    with pytest.raises(ValueError, match="cannot render the 'legacy' layout"):
        prompt_layout.assemble({prompt_layout.SCHEMA: "x"}, "legacy")


def test_unplaced_section_raises():
    """A section a layout forgets must error, never vanish."""
    with pytest.raises(ValueError, match="does not place non-empty section"):
        prompt_layout.assemble(
            {prompt_layout.SCHEMA: "x", prompt_layout.REMINDER: "y"}, "v2a",
        )


def test_unknown_section_name_raises():
    with pytest.raises(ValueError, match="Unknown section name"):
        prompt_layout.assemble({"not_a_section": "x"}, "v2a")


def test_empty_sections_are_skipped_without_blank_runs():
    out = prompt_layout.assemble(
        {prompt_layout.ROLE_TASK: "ROLE", prompt_layout.SCHEMA: "",
         prompt_layout.QUESTION: "Q"}, "v2a",
    )
    assert out == "ROLE\n\nQ"


def test_every_layout_places_the_question():
    """A layout that omits the question would produce confident SQL for
    nothing in particular."""
    for name, order in prompt_layout.LAYOUTS.items():
        assert prompt_layout.QUESTION in order, f"{name} omits the question"
        assert prompt_layout.SCHEMA in order, f"{name} omits the schema"
