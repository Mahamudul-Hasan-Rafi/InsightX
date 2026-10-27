"""
tests/test_context_audit_2026_10_23.py
───────────────────────────────────────
Regression gates for five defects found by running the pipeline end to end
against ERA HR DB on 2026-10-23.

The question was "How many employees are in the ADMINISTRATION division?" and
it could not be answered. Each defect below was found by the run, not by
reading: three of them only appear when a real question meets real metadata.

    1  get_chat() named its per-call deadline `timeout`, but every call site
       (intent/classifier.py, agent/nodes/question_resolver.py,
       intent/diagnostics.py) and tests/test_intent_timeouts.py pass
       `timeout_seconds`. TypeError on EVERY intent classification; every
       question fell through to clarification_required. The parameter was
       renamed to the name the callers and the existing test already used.
    2  code_filter_guard rejected PYCODMAS.PYHDRCDE = 'GR' as an "ungrounded
       code" — the discriminator from the system's OWN curated join_condition.
       The only correct way to write the join was the one thing refused, so no
       regeneration could ever satisfy it: three identical rejections, then a
       hard RuntimeError.
    3  OPENROUTER_PINNED_PROVIDER=Parasail applied to every model. Parasail
       does not serve google/gemini-2.5-flash, and the pin sets
       allow_fallbacks=false, so both gates and the lightweight classifier 404'd
       — 90 of 120 model calls in one benchmark run.
    4  (data, no test here) ERA HR DB had 0 of 1055 column_annotations.data_type
       populated, so every column rendered "/* type unknown */". Fixed by
       scripts/backfill_column_types.py; the renderer was already correct.
    5  select_domains ranked candidate domains by value_count ASC and capped on
       (table, column). Size is a COST signal, not a relevance one: the division
       domain DV (376 values, containing 'ADMINISTRATION') sorted last and was
       cut, while GR took three of the four slots through three referencing
       columns. The model joined grade instead of division and reported 0.

No database, no LLM, no network.
"""
from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

import pytest

from app.core import llm_factory
from app.modules.nl_query import code_grounding as cg
from app.modules.nl_query.code_filter_guard import (
    structural_literals,
    ungrounded_lookup_filters,
)

API_ROOT = Path(__file__).resolve().parents[1]


# ── 1. the classifier must not pass kwargs get_chat cannot accept ───────────

def _get_chat_keywords() -> set[str]:
    return {
        name
        for name, p in inspect.signature(llm_factory.get_chat).parameters.items()
        if p.kind in (p.KEYWORD_ONLY, p.POSITIONAL_OR_KEYWORD)
    }


def _keywords_passed_to_get_chat(path: Path) -> set[str]:
    """Every keyword any get_chat(...) call in `path` passes."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    passed: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        # resolve_model(get_chat, stage=..., **kwargs) forwards everything but
        # `stage` straight to get_chat, so its keywords are get_chat's too.
        if name == "get_chat":
            passed |= {kw.arg for kw in node.keywords if kw.arg}
        elif name == "resolve_model":
            passed |= {kw.arg for kw in node.keywords if kw.arg} - {"stage"}
    return passed


@pytest.mark.parametrize("module", [
    "app/modules/nl_query/intent/classifier.py",
    "app/modules/nl_query/intent/conversational_gate.py",
    "app/modules/nl_query/agent/nodes/sql_generator.py",
])
def test_every_get_chat_keyword_is_one_the_factory_accepts(module):
    """
    The defect: classifier.py:241 and :877 passed `timeout_seconds=budget`.
    get_chat() has no such parameter, so both the lightweight classifier and the
    verifier raised TypeError and intent fell back to clarification_required on
    every single question.

    Asserted against the real signature rather than against the literal name, so
    ANY future keyword drift fails here instead of in production.
    """
    path = API_ROOT / module
    if not path.exists():          # module renamed — not this test's business
        pytest.skip(f"{module} not present")
    unknown = _keywords_passed_to_get_chat(path) - _get_chat_keywords()
    assert not unknown, (
        f"{module} passes {sorted(unknown)} to get_chat(), which accepts "
        f"{sorted(_get_chat_keywords())}"
    )


def test_timeout_seconds_is_the_name_the_factory_exposes():
    """
    Named explicitly so the incident stays findable from the symptom
    ("TypeError: get_chat() got an unexpected keyword argument
    'timeout_seconds'"). The per-call deadline is real and tested by
    tests/test_intent_timeouts.py; only the parameter NAME was wrong, and
    `timeout` is what it must not go back to being called.
    """
    keywords = _get_chat_keywords()
    assert "timeout_seconds" in keywords
    assert "timeout" not in keywords
    assert "timeout_seconds" in _keywords_passed_to_get_chat(
        API_ROOT / "app/modules/nl_query/intent/classifier.py"
    )


# ── 2. a discriminator from our own join rule is grounded, not invented ─────

REAL_CONDITION = (
    'ORBHRM.PYCODMAS.PYHDRCDE || ORBHRM.PYCODMAS.PYSOFCDE = ORBHRM.PYEMPMAS.PYDIVCDE '
    "AND ORBHRM.PYCODMAS.PYHDRCDE = 'DV' AND ORBHRM.PYCODMAS.PYCOMCDE = '999'"
)

CODE_ANNOTATIONS = {
    ("PYCODMAS", "PYHDRCDE"): "Discriminator code identifying the lookup domain. JOIN PYCODMAS.",
    ("PYCODMAS", "PYCOMCDE"): "Company code for the lookup master. JOIN PYCODMAS.",
}

JOIN_SQL = (
    "SELECT COUNT(*) FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS c "
    "ON c.PYHDRCDE || c.PYSOFCDE = e.PYDIVCDE AND c.PYHDRCDE = 'DV' "
    "AND c.PYCOMCDE = '999' WHERE c.PYCODDES = 'ADMINISTRATION'"
)
QUESTION = "How many employees are in the ADMINISTRATION division?"


def test_structural_literals_are_extracted_from_a_join_condition():
    assert structural_literals([REAL_CONDITION]) == {("PYHDRCDE", "DV"), ("PYCOMCDE", "999")}


def test_a_malformed_or_empty_condition_yields_nothing_rather_than_raising():
    assert structural_literals([None, "", "no equality here"]) == set()


def test_the_guard_rejects_our_own_join_rule_without_the_exemption():
    """The bug, pinned. Remove the exemption and this is what comes back."""
    issues = ungrounded_lookup_filters(JOIN_SQL, QUESTION, CODE_ANNOTATIONS, "oracle")
    assert len(issues) == 2
    assert any("PYHDRCDE" in i and "'DV'" in i for i in issues)


def test_the_exemption_clears_it():
    grounded = structural_literals([REAL_CONDITION])
    assert ungrounded_lookup_filters(JOIN_SQL, QUESTION, CODE_ANNOTATIONS, "oracle", grounded) == []


def test_an_invented_discriminator_is_still_rejected():
    """
    The exemption is keyed on (column, literal), not on the column. Pinning
    PYHDRCDE to a domain the metadata documents is structural; inventing a
    different value for the same column is still a guess, and must still fail.
    """
    grounded = structural_literals([REAL_CONDITION])
    invented = JOIN_SQL.replace("'DV'", "'ZZ'")
    issues = ungrounded_lookup_filters(invented, QUESTION, CODE_ANNOTATIONS, "oracle", grounded)
    assert any("'ZZ'" in i for i in issues)


def test_the_exemption_defaults_to_off_so_the_guard_is_unchanged_without_metadata():
    assert ungrounded_lookup_filters(JOIN_SQL, QUESTION, CODE_ANNOTATIONS, "oracle", None) != []


# ── 3. the provider pin applies only to the models it was validated for ─────

@pytest.fixture
def pinned(monkeypatch):
    monkeypatch.setattr(llm_factory.settings, "openrouter_pinned_provider", "Parasail")
    return llm_factory.pin_applies_to


def test_no_provider_pinned_means_no_pin(monkeypatch):
    monkeypatch.setattr(llm_factory.settings, "openrouter_pinned_provider", None)
    assert llm_factory.pin_applies_to("anything") is False


def test_an_empty_model_list_pins_everything_which_is_the_old_behaviour(pinned, monkeypatch):
    monkeypatch.setattr(llm_factory.settings, "openrouter_pinned_models", "")
    assert pinned("z-ai/glm-5.3-flash") is True
    assert pinned("google/gemini-2.5-flash") is True


def test_a_listed_model_is_pinned_and_an_unlisted_one_is_not(pinned, monkeypatch):
    """
    The incident: Parasail serves z-ai/glm-5.3-flash and openai/gpt-oss-120b
    but NOT google/gemini-2.5-flash, which the gates and the intent classifier
    both use. With allow_fallbacks=false that is zero endpoints and a 404 —
    every gate call, every question.
    """
    monkeypatch.setattr(llm_factory.settings, "openrouter_pinned_models",
                        "z-ai/glm-5.3-flash,openai/gpt-oss-120b")
    assert pinned("z-ai/glm-5.3-flash") is True
    assert pinned("openai/gpt-oss-120b") is True
    assert pinned("google/gemini-2.5-flash") is False


def test_matching_ignores_case_and_surrounding_space(pinned, monkeypatch):
    monkeypatch.setattr(llm_factory.settings, "openrouter_pinned_models",
                        " Z-AI/GLM-5.3-Flash , openai/gpt-oss-120b ")
    assert pinned("z-ai/glm-5.3-flash") is True


def test_the_builder_asks_the_helper_rather_than_reimplementing_it():
    src = inspect.getsource(llm_factory)
    assert "if pin_applies_to(model_name):" in src
    assert '"allow_fallbacks": False' in src


def test_require_parameters_is_still_not_used():
    """Guarded because it lives in the same JSON object and 404'd everything."""
    src = inspect.getsource(llm_factory)
    assert '"require_parameters": True' not in src


# ── 5. domains are ranked by match quality, not by how small they are ───────

def _domain(disc, label, values, n=None):
    return {
        "discriminator_value": disc,
        "domain_label": label,
        "values_json": [{"code": f"{i:03d}", "label": v} for i, v in enumerate(values)],
        "value_count": n if n is not None else len(values),
    }


# The four ORBHRM domains reachable from the selected tables for this question.
DV = _domain("DV", "Divisions and departments",
             ["ACCOUNTS DIVISION", "ADMINISTRATION", "CREDIT DIVISION"], n=376)
GR = _domain("GR", "Grade, team or product group",
             ["ADMIN", "MARKETING DIVISION", "INFRASTRUCTURE DIVISION"], n=48)
FD = _domain("FD", "Functional head and headship roles",
             ["TEAM LEADER", "HEAD OF DIVISION", "C.E.O"], n=4)
BN = _domain("BN", "Bank branches", ["GULSHAN", "MOTIJHEEL"], n=111)

TERMS = {"administration", "division", "employees"}


def test_the_domain_the_question_names_ranks_first():
    """
    DV holds a value labelled exactly 'ADMINISTRATION'. GR and FD only share
    the common word 'division'. Before this fix DV sorted LAST — it is the
    biggest — and was cut by _MAX_DOMAINS, so the model joined grade instead of
    division and returned 0 employees as fact.
    """
    ranked = sorted([FD, GR, BN, DV], key=lambda r: cg.domain_rank(r, TERMS))
    assert ranked[0]["discriminator_value"] == "DV"


def test_size_alone_no_longer_decides():
    """The old key was value_count ASC, which is a cost signal, not relevance."""
    assert cg.domain_rank(DV, TERMS) < cg.domain_rank(FD, TERMS)
    assert DV["value_count"] > FD["value_count"]


def test_more_matching_terms_beats_fewer_when_neither_matches_exactly():
    two = _domain("X", "x", ["MARKETING DIVISION EMPLOYEES"], n=500)
    one = _domain("Y", "y", ["HEAD OF DIVISION"], n=5)
    assert cg.domain_rank(two, TERMS) < cg.domain_rank(one, TERMS)


def test_a_domain_matching_nothing_ranks_below_one_that_matches():
    assert cg.domain_rank(GR, TERMS) < cg.domain_rank(BN, TERMS)


def test_size_is_still_the_tiebreak_for_equally_relevant_domains():
    """A small domain renders in full, so it wins an otherwise equal race."""
    small = _domain("S", "s", ["HEAD OF DIVISION"], n=4)
    large = _domain("L", "l", ["HEAD OF DIVISION"], n=900)
    assert cg.domain_rank(small, TERMS) < cg.domain_rank(large, TERMS)


def test_ranking_survives_a_domain_with_no_values():
    assert cg.domain_rank({"discriminator_value": "E", "domain_label": "e",
                           "values_json": None, "value_count": 0}, TERMS)


def test_one_domain_cannot_claim_every_slot():
    """
    GR was reachable from three referencing columns and took three of the four
    slots, crowding out the domain the question actually named. `seen` was keyed
    on (table, column); the cap is per-domain as well now.
    """
    assert cg._MAX_PER_DOMAIN < cg._MAX_DOMAINS
    src = inspect.getsource(cg.select_domains)
    assert "per_domain" in src and "_MAX_PER_DOMAIN" in src


def test_selection_still_orders_by_rank_rather_than_the_raw_query_order():
    src = inspect.getsource(cg.select_domains)
    assert "domain_rank" in src
    assert re.search(r"sorted\(\s*rows", src)
