"""
tests/test_value_grounding.py
─────────────────────────────
ORBHRM accuracy plan, Phases B1/B2/C2 — value grounding, resolved business
terms and join rules.

The property tested hardest is the one that protects EKYC: with no grounding
metadata, the SQL-generation prompt is BYTE-IDENTICAL to the pre-grounding
prompt. Everything else here is additive and only matters once a datasource
declares lookup sources, binds glossary terms or writes join rules.

Pure — no database, no LLM.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.modules.code_domains import rendering
from app.modules.code_domains.indexer import build_lookup_sql, group_rows
from app.modules.code_domains.retrieval import GroundingResult
from app.modules.code_domains.schemas import CodeLookupSourceCreate
from app.modules.glossary.resolution import binding_to_resolved, term_matches_question
from app.modules.glossary.schemas import ResolvesTo
from app.modules.nl_query import context_builder
from app.modules.nl_query.value_checks import check_resolved_codes


LV_VALUES = [
    {"code": "001", "label": "ANNUAL LEAVE"},
    {"code": "002", "label": "SPECIAL LEAVE WITH PAY"},
    {"code": "003", "label": "MEDICAL LEAVE"},
    {"code": "004", "label": "SICK LEAVE WITH HALF PAY"},
    {"code": "005", "label": "SICK LEAVE WITHOUT PAY"},
]
SICK_LEAVE = {
    "term_id": "t1", "keyword": "sick leave", "table": "PYCODMAS", "discriminator": "PYHDRCDE",
    "discriminator_value": "LV", "code_column": "PYSOFCDE", "codes": ["003"],
    "note": "Org convention: sick leave means Medical Leave (003).",
}


# ── EKYC no-op guard ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("model", ["sqlcoder:7b", "codellama", "llama3.1:8b", "qwen2.5-coder", "z-ai/glm-5.3"])
@pytest.mark.parametrize("engine", ["oracle", "postgresql"])
def test_prompt_is_byte_identical_without_grounding(model, engine):
    kwargs = dict(
        question="How many applicants per district?", schema_name="EKYC",
        schema_context="CREATE TABLE EKYC.applicant (\n    id NUMBER\n);\n",
        join_paths=[{"from_table": "a", "from_column": "x", "to_table": "b", "to_column": "y"}],
        sql_model=model, engine=engine, conversation_history="",
    )
    before = context_builder.build_sql_prompt(**kwargs)
    after = context_builder.build_sql_prompt(**kwargs, code_domain_context="", resolved_terms_context="")
    assert before == after


def test_grounding_blocks_follow_the_ddl_and_precede_joins():
    prompt = context_builder.build_sql_prompt(
        question="q", schema_name="ORBHRM", schema_context="-- DDL HERE\n",
        join_paths=[], sql_model="z-ai/glm", engine="oracle",
        code_domain_context="### CODE DOMAINS — x\n", resolved_terms_context="### RESOLVED BUSINESS TERMS — y\n",
    )
    assert prompt.index("-- DDL HERE") < prompt.index("### CODE DOMAINS") \
        < prompt.index("### RESOLVED BUSINESS TERMS") < prompt.index("JOIN RELATIONSHIPS")


def test_append_grounding_blocks_returns_the_same_object_when_empty():
    ctx = "CREATE TABLE t (\n);\n"
    assert context_builder.append_grounding_blocks(ctx, "", "") is ctx


# ── B1 — size rule & rendering ───────────────────────────────────────────────

def test_small_domain_is_injected_in_full():
    shown, partial = rendering.select_values_for_prompt(LV_VALUES, "who took the most sick leave")
    assert shown == LV_VALUES and partial is False


def test_large_domain_injects_only_label_matches_capped():
    big = [{"code": f"{i:04d}", "label": f"INSTITUTION {i}"} for i in range(200)]
    big.append({"code": "9999", "label": "DHAKA UNIVERSITY"})
    shown, partial = rendering.select_values_for_prompt(big, "employees educated at Dhaka University")
    assert partial is True
    assert {"code": "9999", "label": "DHAKA UNIVERSITY"} in shown
    assert len(shown) <= rendering.LARGE_DOMAIN_MATCH_CAP


def test_pinned_codes_survive_the_large_domain_cap():
    big = [{"code": f"{i:04d}", "label": "SICK THING"} for i in range(100)]
    big.append({"code": "7777", "label": "UNRELATED"})
    shown, _ = rendering.select_values_for_prompt(big, "sick", always_include_codes=["7777"])
    assert shown[0]["code"] == "7777" and len(shown) == rendering.LARGE_DOMAIN_MATCH_CAP


def test_question_tokens_fold_plurals_and_drop_stopwords():
    toks = rendering.question_tokens("How many leaves did the employees take?")
    assert "leave" in toks and "how" not in toks and "employee" not in toks


def test_join_idiom_always_carries_the_discriminator():
    concat = rendering.join_idiom("PYCODMAS", "PYHDRCDE", "CT", "PYSOFCDE", "concatenated")
    assert "PYHDRCDE || PYCODMAS.PYSOFCDE" in concat and "PYHDRCDE = 'CT'" in concat
    bare = rendering.join_idiom("L", "D", "X", "C", "code_only")
    assert "||" not in bare and "D = 'X'" in bare


def test_unapproved_label_is_never_rendered():
    doc = rendering.build_domain_document(
        table="PYCODMAS", discriminator_column="PYHDRCDE", discriminator_value="LV",
        code_column="PYSOFCDE", label_column="PYCODDES", reference_format="concatenated",
        approved_label=None, values=LV_VALUES,
    )
    assert doc.startswith("CODE DOMAIN: PYHDRCDE=LV (unlabelled)")
    assert "VALUES (5): ANNUAL LEAVE" in doc


def test_code_domain_block_lists_codes_and_stored_form():
    block = rendering.render_code_domain_block([{
        "table": "PYCODMAS", "discriminator_column": "PYHDRCDE", "discriminator_value": "LV",
        "code_column": "PYSOFCDE", "label_column": "PYCODDES", "reference_format": "concatenated",
        "domain_label": "Leave Type", "values": LV_VALUES,
    }], "sick leave", "ORBHRM")
    assert "CODE DOMAIN: Leave Type" in block
    assert "003 = MEDICAL LEAVE" in block and "'LV001'" in block
    assert rendering.render_code_domain_block([], "q", "S") == ""


def test_resolved_terms_block():
    block = rendering.render_resolved_terms_block([{**SICK_LEAVE, "reference_format": "concatenated"}], "ORBHRM")
    assert "### RESOLVED BUSINESS TERMS" in block
    assert "PYSOFCDE IN ('003')" in block and "'LV003'" in block


def test_grounding_result_empty():
    assert GroundingResult().is_empty()
    assert not GroundingResult(appended_tables=["PYCODMAS"]).is_empty()


# ── B1 — indexer safety ──────────────────────────────────────────────────────

def test_lookup_sql_quotes_identifiers_and_validates_filter():
    sql = build_lookup_sql({"table_name": "PYCODMAS", "discriminator_column": "PYHDRCDE",
                            "code_column": "PYSOFCDE", "label_column": "PYCODDES",
                            "filter_column": "PYCOMCDE", "filter_value": "999"}, "oracle")
    assert '"PYCODMAS"' in sql and "\"PYCOMCDE\" = '999'" in sql
    with pytest.raises(ValueError):
        build_lookup_sql({"table_name": "X; DROP TABLE y", "discriminator_column": "a",
                          "code_column": "b", "label_column": "c"}, "oracle")
    with pytest.raises(ValueError):
        build_lookup_sql({"table_name": "T", "discriminator_column": "a", "code_column": "b",
                          "label_column": "c", "filter_column": "f", "filter_value": "1' OR '1'='1"}, "oracle")


def test_group_rows_trims_and_keeps_first_label():
    grouped = group_rows([["LV ", "003", "MEDICAL LEAVE "], ["LV", "003", "DUP"], ["CT", "002", "OFFICER"],
                          [None, "1", "x"]])
    assert grouped == {"LV": [{"code": "003", "label": "MEDICAL LEAVE"}],
                       "CT": [{"code": "002", "label": "OFFICER"}]}


def test_source_filter_must_be_a_pair():
    with pytest.raises(ValidationError):
        CodeLookupSourceCreate(schema_name="S", table_name="T", discriminator_column="D",
                               code_column="C", label_column="L", filter_column="F")


# ── B2 — glossary bindings ───────────────────────────────────────────────────

def test_resolves_to_validation():
    ResolvesTo.model_validate({k: v for k, v in SICK_LEAVE.items() if k not in ("term_id", "keyword")})
    with pytest.raises(ValidationError):
        ResolvesTo.model_validate({"table": "PYCODMAS; --", "discriminator": "D", "discriminator_value": "V",
                                   "code_column": "C", "codes": ["1"]})
    with pytest.raises(ValidationError):
        ResolvesTo.model_validate({"table": "T", "discriminator": "D", "discriminator_value": "V",
                                   "code_column": "C", "codes": ["  "]})


@pytest.mark.parametrize("question,expected", [
    ("Who took the most sick leave in 2024?", True),
    ("Total SICK LEAVES per division", True),
    ("sick-leave count", False),          # hyphenated is a different phrase
    ("show homesick leaves", False),      # not a whole phrase
])
def test_phrase_matching(question, expected):
    assert term_matches_question("sick leave", None, question) is expected


def test_short_keyword_does_not_match_inside_words():
    assert term_matches_question("CL", None, "list every clerk") is False
    assert term_matches_question("CL", None, "how many CL were taken") is True


def test_malformed_binding_is_ignored_not_raised():
    assert binding_to_resolved("t", "k", {"table": "T"}) is None


# ── B2 — deterministic critic check ──────────────────────────────────────────

def test_correct_code_passes():
    sql = ("SELECT COUNT(*) FROM PYLEVDTL d JOIN PYCODMAS cm ON cm.PYHDRCDE || cm.PYSOFCDE = d.PYLEVTYP "
           "AND cm.PYHDRCDE = 'LV' WHERE cm.PYSOFCDE = '003'")
    assert check_resolved_codes(sql, [SICK_LEAVE], "oracle") == []
    assert check_resolved_codes("SELECT COUNT(*) FROM PYLEVDTL WHERE PYLEVTYP = 'LV003'", [SICK_LEAVE]) == []


def test_literally_named_wrong_code_fails():
    issues = check_resolved_codes("SELECT COUNT(*) FROM PYLEVDTL WHERE PYLEVTYP IN ('LV004', 'LV005')", [SICK_LEAVE])
    assert len(issues) == 1 and "LV004" in issues[0] and issues[0].startswith("RESOLVED BUSINESS TERM")


def test_label_filter_instead_of_codes_fails():
    sql = "SELECT COUNT(*) FROM PYCODMAS cm WHERE UPPER(cm.PYCODDES) LIKE '%SICK%'"
    issues = check_resolved_codes(sql, [SICK_LEAVE])
    assert issues and "does not use them" in issues[0]


def test_unparseable_sql_fails_open():
    assert check_resolved_codes("SELEC FROM WHERE ((", [SICK_LEAVE]) == []
    assert check_resolved_codes("SELECT 1", []) == []


# ── C2 — join rules ──────────────────────────────────────────────────────────

def test_attach_join_rules_is_case_and_direction_insensitive():
    edges = [{"from_table": "PYCODMAS", "from_column": "PYSOFCDE", "to_table": "PYEMPMAS", "to_column": "PYCATCDE"},
             {"from_table": "A", "from_column": "x", "to_table": "B", "to_column": "y"}]
    rels = [{"from_table": "pyempmas", "from_column": "pycatcde", "to_table": "pycodmas",
             "to_column": "pysofcde", "join_condition": "cm.PYHDRCDE || cm.PYSOFCDE = e.PYCATCDE"}]
    out = context_builder.attach_join_rules(edges, rels)
    assert out[0]["join_condition"] == "cm.PYHDRCDE || cm.PYSOFCDE = e.PYCATCDE"
    assert "join_condition" not in out[1]


def test_attach_join_rules_without_rules_returns_edges_unchanged():
    edges = [{"from_table": "a", "from_column": "b", "to_table": "c", "to_column": "d"}]
    assert context_builder.attach_join_rules(edges, [{"join_condition": None}]) is edges


def test_join_rule_replaces_the_plain_equality_line():
    prompt = context_builder.build_sql_prompt(
        question="q", schema_name="ORBHRM", schema_context="", sql_model="gpt", engine="oracle",
        join_paths=[{"from_table": "PYEMPMAS", "from_column": "PYCATCDE", "to_table": "PYCODMAS",
                     "to_column": "PYSOFCDE", "join_condition": "RULE LINE 1\nRULE LINE 2"}],
    )
    assert "JOIN RULE PYEMPMAS <-> PYCODMAS" in prompt
    assert "    RULE LINE 1" in prompt and "    RULE LINE 2" in prompt
    assert '"PYCATCDE" = ORBHRM."PYCODMAS"."PYSOFCDE"' not in prompt


# ── C1 — DDL warning text ────────────────────────────────────────────────────

def test_data_quality_warning():
    assert context_builder.data_quality_warning(None, "note") == ""
    w = context_builder.data_quality_warning("masked_constant", "constant 1")
    assert w.startswith("⚠ MASKED") and w.endswith("constant 1")
    assert "DATA QUALITY (weird)" in context_builder.data_quality_warning("weird", None)
