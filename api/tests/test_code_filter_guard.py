"""Regression: an executable guessed status code must not become a false zero."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.nl_query.code_filter_guard import ungrounded_lookup_filters, lookup_filter_issues, missing_lookup_tables
from app.modules.nl_query.agent.nodes import syntax_validator as sv
from app.modules.nl_query.agent.edges import route_syntax
from app.modules.nl_query.agent.state import MAX_SYNTAX_RETRIES

ANNOTATIONS = {("PYEMPMAS", "PYSTATUS"):
    "Employee status code, ST-prefixed — cross-references PYCODMAS PYHDRCDE='ST'. "
    "Join PYCODMAS using PYHDRCDE || PYSOFCDE = PYSTATUS."}
BAD = "SELECT COUNT(*) FROM ORBHRM.PYEMPMAS WHERE UPPER(PYSTATUS)=UPPER('ST03')"


def test_exact_incident_code_guess_is_rejected():
    issues = ungrounded_lookup_filters(BAD, "How many employees are resigned?", ANNOTATIONS)
    assert len(issues) == 1 and "ST03" in issues[0] and "lookup" in issues[0]


@pytest.mark.parametrize("value,question", [("RS%", "How many employees are resigned?"),
    ("ACTIVE", "Count ACTIVE employees")])
def test_like_prefixes_and_labels_cannot_bypass_code_resolution(value, question):
    sql = f"SELECT COUNT(*) FROM PYEMPMAS WHERE PYSTATUS LIKE '{value}'"
    assert ungrounded_lookup_filters(sql, question, ANNOTATIONS)


def test_conditional_aggregate_cannot_hide_the_same_code_guess():
    sql = "SELECT SUM(CASE WHEN PYSTATUS='ST03' THEN 1 ELSE 0 END) FROM PYEMPMAS"
    assert ungrounded_lookup_filters(sql, "How many employees are resigned?", ANNOTATIONS)


def test_bare_lookup_suffix_cannot_match_a_composite_status_reference():
    bad = "SELECT COUNT(*) FROM PYEMPMAS e JOIN PYCODMAS s ON s.PYSOFCDE=e.PYSTATUS WHERE s.PYCODDES='RESIGNED'"
    issues = ungrounded_lookup_filters(bad, "How many employees are resigned?", ANNOTATIONS)
    assert issues and "composite" in issues[0]


def test_lookup_subquery_must_also_return_the_composite_reference():
    sql = "SELECT COUNT(*) FROM PYEMPMAS WHERE PYSTATUS IN "
    sql += "(SELECT PYSOFCDE FROM PYCODMAS WHERE PYHDRCDE='ST' AND PYCODDES='RESIGNED')"
    assert ungrounded_lookup_filters(sql, "How many employees are resigned?", ANNOTATIONS)


def test_model_rewrite_does_not_authorize_a_code_literal(monkeypatch):
    guard = AsyncMock(return_value=[])
    monkeypatch.setattr(sv, "lookup_filter_issues", guard)
    monkeypatch.setattr(sv.context_builder, "get_known_columns", AsyncMock(return_value={"PYEMPMAS": {"PYSTATUS"}}))
    monkeypatch.setattr(sv, "_sparse_filters", AsyncMock(return_value=[]))
    s = {"question": "How many employees are resigned?", "effective_question": "Count status ST03",
         "generated_sql": BAD, "db_config": {"engine": "oracle"}, "datasource_id": "test",
         "tenant_id": "test", "schema_name": "ORBHRM"}
    asyncio.run(sv.syntax_validator_node(s, {"configurable": {"db": None}}))
    assert "ST03" not in guard.call_args.kwargs["question"]


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(*) FROM PYEMPMAS e JOIN PYCODMAS s ON 'ST'||s.PYSOFCDE=e.PYSTATUS "
    "WHERE s.PYHDRCDE='ST' AND s.PYCODDES='RESIGNED'",
    "SELECT COUNT(*) FROM PYEMPMAS e JOIN PYCODMAS s ON s.PYHDRCDE||s.PYSOFCDE=e.PYSTATUS "
    "WHERE s.PYHDRCDE='ST' AND UPPER(s.PYCODDES)='RESIGNED'",
    "SELECT COUNT(*) FROM PYEMPMAS WHERE PYSTATUS IN "
    "(SELECT PYHDRCDE||PYSOFCDE FROM PYCODMAS WHERE PYCODDES='RESIGNED')",
])
def test_label_lookup_resolution_is_allowed(sql):
    assert not ungrounded_lookup_filters(sql, "How many employees are resigned?", ANNOTATIONS)


def test_user_supplied_code_is_allowed_but_substring_is_not():
    assert not ungrounded_lookup_filters(BAD, "Count employees with status ST03", ANNOTATIONS)
    assert ungrounded_lookup_filters(BAD, "Count employees with status ST030", ANNOTATIONS)


def test_alias_shadowing_does_not_attach_another_tables_annotation():
    sql = "SELECT * FROM PYEMPMAS e WHERE EXISTS (SELECT 1 FROM OTHER e WHERE e.PYSTATUS='ST03')"
    assert not ungrounded_lookup_filters(sql, "How many are resigned?", ANNOTATIONS)


def test_only_annotated_lookup_codes_are_constrained():
    assert not ungrounded_lookup_filters(BAD, "How many are resigned?", {})
    assert not ungrounded_lookup_filters(BAD, "How many are resigned?",
                                        {("PYEMPMAS", "PYSTATUS"): "Status flag"})


def test_example_type_code_does_not_establish_an_annual_to_earned_mapping():
    annotations = {("PYLEVAPR", "PYLEVTYP"): "Leave Type Code. Business type/category, such as "
                   "Casual Leave (CL001), Earned Leave (EL001), Sick Leave (SL001)."}
    sql = "SELECT COUNT(*) FROM PYLEVAPR WHERE PYLEVTYP='EL001'"
    assert ungrounded_lookup_filters(sql, "Who took most annual leave in 2024?", annotations)
    assert not ungrounded_lookup_filters(sql, "Who took most leave with code EL001 in 2024?", annotations)


def test_masked_column_annotation_does_not_reach_feedback():
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [
        ("PYEMPMAS", "PYSTATUS", ANNOTATIONS[("PYEMPMAS", "PYSTATUS")])
    ])))
    issues = asyncio.run(lookup_filter_issues(sql=BAD, question="How many are resigned?",
        datasource_id="test", tenant_id="test", schema_name="ORBHRM", engine="oracle",
        known_columns={"PYEMPMAS": {"PYEMPCDE"}}, db=db))
    assert not issues


@pytest.mark.parametrize("allowed,expected", [(None, ["PYCODMAS"]), ({"PYCODMAS"}, ["PYCODMAS"]),
    ({"OTHER"}, []), (set(), []), ([], [])])
def test_lookup_context_repair_obeys_grants_and_annotation_identity(allowed, expected):
    result = SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: ["PYCODMAS", "OTHER_LOOKUP"]))
    db = SimpleNamespace(execute=AsyncMock(return_value=result))
    issues = ungrounded_lookup_filters(BAD, "How many are resigned?", ANNOTATIONS)
    out = asyncio.run(missing_lookup_tables(issues, datasource_id="test", tenant_id="test", schema_name="S",
        selected_tables=["PYEMPMAS"], allowed_tables=allowed, db=db))
    assert out == expected
    if allowed is not None and not allowed:
        db.execute.assert_not_awaited()


@pytest.mark.parametrize("retry", [0, MAX_SYNTAX_RETRIES - 1])
def test_rejected_literal_retries_then_stops_without_execution(monkeypatch, retry):
    monkeypatch.setattr(sv.context_builder, "get_known_columns", AsyncMock(return_value={"PYEMPMAS": {"PYSTATUS"}}))
    monkeypatch.setattr(sv, "lookup_filter_issues", AsyncMock(return_value=["Ungrounded ST03; use lookup"]))
    s = {"question": "How many are resigned?", "generated_sql": BAD, "db_config": {"engine": "oracle"},
         "datasource_id": "test", "tenant_id": "test", "schema_name": "ORBHRM", "retry_count": retry}
    out = asyncio.run(sv.syntax_validator_node(s, {"configurable": {"db": None}}))
    assert not out["syntax_passed"]
    assert route_syntax({**s, **out}) == ("failed" if retry + 1 >= MAX_SYNTAX_RETRIES else "retry")
    if out.get("error_message"):
        assert not out["generated_sql"]
