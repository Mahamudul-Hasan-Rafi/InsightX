"""
tests/test_code_grounding.py
─────────────────────────────
Code-domain grounding: telling the SQL model what a code column's values are.

Everything here is a pure function over data shapes taken from the live ORBHRM
metadata, so the whole file runs without a database or a model. The two
behaviours most worth protecting are both about being WRONG QUIETLY:

  * reference_format decides whether the literal is 'LV003' or '003'. Backwards,
    the SQL parses, runs, and returns zero rows — reported to a user as "there
    were no sick leave applications".
  * a small domain's value list is rendered IN FULL, never filtered to the
    question's terms, because ORBHRM's "sick leave" is 003 MEDICAL LEAVE while
    004 and 005 are the ones literally named "SICK LEAVE". Filtering to the
    question's words drops the correct answer and keeps two wrong ones.
"""
from __future__ import annotations

import pytest

from app.core.config import settings
from app.modules.nl_query import code_grounding as cg


# Verbatim from table_relationships.join_condition on the live ORBHRM schema.
REAL_CONDITION = (
    'ORBHRM."PYCODMAS"."PYHDRCDE" || ORBHRM."PYCODMAS"."PYSOFCDE" '
    '= ORBHRM."PYEMPMAS"."PYDIVCDE" AND ORBHRM."PYCODMAS"."PYHDRCDE" = \'DV\''
)

# Verbatim from m3_code_domains.values_json for the LV domain.
LV_VALUES = [
    {"code": "001", "label": "ANNUAL LEAVE"},
    {"code": "002", "label": "SPECIAL LEAVE WITH PAY"},
    {"code": "003", "label": "MEDICAL LEAVE"},
    {"code": "004", "label": "SICK LEAVE WITH HALF PAY"},
    {"code": "005", "label": "SICK LEAVE WITHOUT PAY"},
]


def _domain(**over):
    d = {
        "from_table": "PYLEVAPR", "from_column": "PYLEVTYP",
        "lookup_table": "PYCODMAS", "domain_label": "Leave Code",
        "discriminator_column": "PYHDRCDE", "discriminator_value": "LV",
        "code_column": "PYSOFCDE", "label_column": "PYCODDES",
        "reference_format": "concatenated", "value_count": len(LV_VALUES),
        "values": list(LV_VALUES), "column_annotation": "Leave Type Code.",
        "join_idiom": ("PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE "
                       "= <referencing column> AND PYCODMAS.PYHDRCDE = 'LV'"),
    }
    d.update(over)
    return d


# ── extract_discriminator ────────────────────────────────────────────────────

def test_the_discriminator_comes_from_the_equality_not_the_concatenation():
    """
    PYHDRCDE appears TWICE in a real condition: once inside the concatenation on
    the left, once in the equality that names the domain. Only the second is the
    discriminator, and matching the first would return None or garbage.
    """
    assert cg.extract_discriminator(REAL_CONDITION, "PYHDRCDE") == "DV"


def test_an_ordinary_fk_carries_no_discriminator_and_that_is_not_an_error():
    plain = 'ORBHRM."PYATNYER"."PYEMPCDE" = ORBHRM."PYEMPMAS"."PYEMPCDE"'
    assert cg.extract_discriminator(plain, "PYHDRCDE") is None


@pytest.mark.parametrize("bad", ["", None])
def test_missing_inputs_return_none_rather_than_raising(bad):
    assert cg.extract_discriminator(bad, "PYHDRCDE") is None
    assert cg.extract_discriminator(REAL_CONDITION, bad) is None


def test_matching_is_case_insensitive_because_oracle_folds_identifiers():
    assert cg.extract_discriminator(REAL_CONDITION, "pyhdrcde") == "DV"


# ── reference_literal — the correctness-critical one ─────────────────────────

def test_concatenated_format_prefixes_the_discriminator():
    assert cg.reference_literal("LV", "003", "concatenated") == "LV003"


def test_code_only_format_is_the_bare_code():
    assert cg.reference_literal("LV", "003", "code_only") == "003"


def test_an_unknown_format_defaults_to_concatenated():
    """
    ORBHRM is 'concatenated' on every registered source, and the CHECK
    constraint permits only the two values. Defaulting to the observed majority
    keeps a future third value from silently producing bare codes that match
    nothing.
    """
    assert cg.reference_literal("LV", "003", "") == "LV003"
    assert cg.reference_literal("LV", "003", "something_new") == "LV003"


def test_the_rendered_literal_uses_the_format_not_the_bare_code():
    out = cg._render_domain(_domain(), {"sick", "leave"})
    assert "LV003=MEDICAL LEAVE" in out
    assert "003=MEDICAL LEAVE" in out          # substring of the above
    assert "=MEDICAL LEAVE" in out
    # The bare code must never appear as the thing to compare against.
    assert "PYLEVTYP to one of:\n    003=" not in out


# ── relevance ────────────────────────────────────────────────────────────────

def test_a_question_naming_a_value_reaches_the_domain():
    terms = cg.question_terms("How many sick leave applications in April 2023?")
    assert cg.is_relevant(terms, "Leave Code", "Leave Type Code.", LV_VALUES)


def test_a_question_naming_nothing_in_the_domain_does_not():
    """
    The measured noise case: 'holidays in March' reached three domains through
    structural reachability alone and could offer a literal for none of them.
    """
    terms = cg.question_terms("How many holidays were there in March 2023?")
    assert not cg.is_relevant(terms, "Leave Code", "Leave Type Code.", LV_VALUES)


def test_the_domain_label_alone_is_enough():
    terms = cg.question_terms("break down by leave code")
    assert cg.is_relevant(terms, "Leave Code", "", [])


def test_the_referencing_columns_annotation_is_enough():
    """
    'DV' is labelled "Department Names" while the referencing column is
    PYDIVCDE, annotated "Division code". A question about divisions matches the
    annotation and nothing else — this is the measured naming trap that made
    ranking on domain_label unusable.
    """
    terms = cg.question_terms("late arrivals by division")
    assert cg.is_relevant(terms, "Department Names", "Division code.", [])


def test_no_terms_means_not_relevant_rather_than_everything_relevant():
    assert not cg.is_relevant(set(), "Leave Code", "x", LV_VALUES)


def test_stopwords_and_short_tokens_do_not_carry_relevance():
    terms = cg.question_terms("how many of all the")
    assert terms == set()


# ── rendering ────────────────────────────────────────────────────────────────

def test_a_small_domain_renders_every_value_including_the_unmatched_one():
    """
    THE TRAP THIS MODULE EXISTS FOR. "sick leave" means 003 MEDICAL LEAVE here.
    Filtering the list to the question's terms would keep 004/005 — both
    literally named "SICK LEAVE" — and drop the correct answer, so a small
    domain is never filtered.
    """
    out = cg._render_domain(_domain(), {"sick", "leave"})
    assert "LV003=MEDICAL LEAVE" in out, "the correct value was filtered out"
    for code in ("LV001", "LV002", "LV004", "LV005"):
        assert code in out
    assert f"all {len(LV_VALUES)} values" in out


def test_a_large_domain_renders_only_matching_values_and_says_so():
    big = [{"code": f"{i:03d}", "label": f"DIVISION {i}"} for i in range(200)]
    big.append({"code": "900", "label": "MARKETING DIVISION"})
    out = cg._render_domain(
        _domain(domain_label="Department Names", discriminator_value="DV",
                value_count=len(big), values=big),
        {"marketing"},
    )
    assert "DV900=MARKETING DIVISION" in out
    assert "of 201" in out                      # honest about being partial
    assert "all 201 values" not in out


def test_the_join_idiom_substitutes_the_real_referencing_column():
    """
    join_idiom is stored with a literal '<referencing column>' placeholder. The
    first version of this module rendered it verbatim, so the model was shown a
    placeholder where a column name belonged.
    """
    out = cg._render_domain(_domain(), {"leave"})
    assert "<referencing column>" not in out
    assert "= PYLEVAPR.PYLEVTYP AND PYCODMAS.PYHDRCDE = 'LV'" in out


def test_a_domain_with_no_join_idiom_still_renders_its_values():
    out = cg._render_domain(_domain(join_idiom=None), {"leave"})
    assert "LV003=MEDICAL LEAVE" in out


# ── the block ────────────────────────────────────────────────────────────────

def test_no_domains_means_no_block_at_all():
    assert cg.build_grounding_block([], "anything") == ""


def test_the_block_names_the_hazard_it_is_preventing():
    block = cg.build_grounding_block([_domain()], "sick leave in April")
    assert "store CODES" in block
    assert "do not invent a code" in block
    assert block.startswith("-- CODE VALUES")


def test_the_ceiling_drops_whole_domains_rather_than_truncating_one():
    """
    A half-rendered value list reads as complete and invites the model to
    conclude a value does not exist — the same hazard embedded_text's own
    '... (5761 more)' marker carries.
    """
    fat = _domain(values=[{"code": f"{i:03d}", "label": "X" * 200}
                          for i in range(40)], value_count=40)
    block = cg.build_grounding_block([fat, fat, fat, fat], "x")
    assert len(block) < cg._MAX_BLOCK_CHARS + 1_000
    # Nothing is cut mid-pair: every rendered literal is followed by '='.
    assert not block.rstrip().endswith("=")


# ── singular/plural matching ─────────────────────────────────────────────────

def test_a_plural_question_word_reaches_a_singular_value_label():
    """
    The regression this fixes: containment is asymmetric, and English puts the
    plural on the side we search WITH. "Who are the executives?" grounded
    nothing while CT was structurally reachable and held the literal EXECUTIVE.
    """
    ct = [{"code": "001", "label": "EXECUTIVE"},
          {"code": "002", "label": "OFFICER"},
          {"code": "003", "label": "SUPPORT STAFF"}]
    assert cg.is_relevant(cg.question_terms("Who are the executives?"),
                          "Employee categories", "", ct)
    assert cg.is_relevant(cg.question_terms("List all the officers"),
                          "Employee categories", "", ct)


def test_variants_do_not_apply_to_the_label_or_the_annotation():
    """
    Withheld on purpose. "employees" appears in nearly every question against
    an HR schema, so depluralising it on the heading channel matches the label
    or annotation of every employee-referencing domain by construction —
    measured as "How many employees joined in 2023?" going from one grounded
    domain to four. The value channel keeps the broader match because naming a
    VALUE is the signal that a literal is needed.
    """
    # 'employees' must NOT reach the singular heading text...
    assert not cg.is_relevant({"employees"}, "Employee categories", "", [])
    # ...while an exact heading term still does, exactly as before.
    assert cg.is_relevant({"employee"}, "Employee categories", "", [])


def test_term_variants_is_plain_english_morphology_not_a_stemmer():
    assert cg._term_variants("executives") == ("executives", "executive")
    assert cg._term_variants("classes") == ("classes", "class")
    # -es only after a sibilant/-o, so 'status' does not decay to 'statu'
    # via that rule, and a word with no plural suffix is left alone.
    assert cg._term_variants("gender") == ("gender",)
    assert cg._term_variants("boss") == ("boss",)
    # Never trimmed below three characters.
    assert all(len(v) >= 3 for v in cg._term_variants("ads"))


# ── the flag ─────────────────────────────────────────────────────────────────

def test_it_is_on_by_default():
    """
    Turned ON 2026-10-22, on request, after the COVERAGE limit the module
    docstring records was lifted: relationship rows reaching a registered
    lookup source went 6 -> 13, PYLEVAPR.PYLEVCDE -> LV among them, which is
    the row whose absence made every leave question ground nothing. The
    docstring's "+1 case is why this stays OFF" measurement predates that.

    This asserts the shipped default only. It is NOT an accuracy claim — no
    paid before/after run has been made against the 13-row coverage.
    """
    assert settings.code_domain_grounding_enabled is True


@pytest.mark.asyncio
async def test_the_flag_short_circuits_before_any_database_work(monkeypatch):
    """
    Off must cost nothing — not a query, not a session. Passing db=None proves
    the guard returns before touching it.

    The flag is forced here rather than read from the global default, so this
    keeps testing the short-circuit regardless of which way the default is set.
    """
    monkeypatch.setattr(settings, "code_domain_grounding_enabled", False)
    out = await cg.grounding_for_question(
        datasource_id="x", schema_name="s", tenant_id="t",
        question="q", selected_tables=["T"], db=None,
    )
    assert out == ""


@pytest.mark.asyncio
async def test_no_tables_grounds_nothing_even_with_the_flag_on(monkeypatch):
    monkeypatch.setattr(settings, "code_domain_grounding_enabled", True)
    out = await cg.grounding_for_question(
        datasource_id="x", schema_name="s", tenant_id="t",
        question="sick leave", selected_tables=[], db=None,
    )
    assert out == ""


# ── the wiring ───────────────────────────────────────────────────────────────

def test_the_generator_prepends_grounding_closest_to_the_ddl():
    """
    Order matters: grounding is about the columns rendered immediately below it,
    while few_shot / known_mistakes / glossary are general guidance. It is
    therefore prepended FIRST, leaving it nearest the schema and the question.
    """
    import inspect

    from app.modules.nl_query.agent.nodes import sql_generator

    src = inspect.getsource(sql_generator.sql_generator_node)
    assert "code_grounding.grounding_for_question(" in src
    assert src.index("grounding_for_question(") < src.index("if few_shot:")


def test_grounding_is_not_suppressed_on_retries():
    """
    DDL column pruning escalates — a retry sees the full context, signalled by
    question=None. Grounding must NOT copy that: it ADDS information, so there
    is nothing withheld for a retry to restore, and suppressing it would remove
    the code literals exactly when the model has already failed once.
    """
    import inspect

    from app.modules.nl_query.agent.nodes import sql_generator

    src = inspect.getsource(sql_generator.sql_generator_node)
    call = src[src.index("grounding_for_question("):]
    call = call[:call.index(")")]
    assert "retry_count" not in call
    assert "question=question" in call
