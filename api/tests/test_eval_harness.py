"""
tests/test_eval_harness.py
──────────────────────────
ORBHRM accuracy plan, Phase A — the measurement layer: grades, caveat grading,
repeat statistics (noise floor), gold footprints, retrieval metrics, failure
taxonomy, reference fingerprints and the ORBHRM dataset's own integrity.

Pure — no database, no LLM.
"""
from __future__ import annotations

import pytest

from eval import matcher
from eval.datasets import get_suite
from eval.fingerprint import drift, fingerprint_rows
from eval.footprint import extract_footprint
from eval.retrieval_metrics import (
    aggregate, bridge_recall, column_recall, compute_all, ddl_columns, table_mrr, table_recall_at_k,
)
from eval.runner import _trial_accuracy
from eval.taxonomy import classify_failure, filtered_columns


# ── A2 grades ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("outcome,grade", [
    (matcher.PASS, "PASS"), (matcher.FAIL_ROWS, "EXEC_OK_VALUES_WRONG"),
    (matcher.FAIL_COLUMNS, "EXEC_OK_VALUES_WRONG"), (matcher.FAIL_EXEC, "EXEC_FAIL"),
    (matcher.FAIL_NO_SQL, "EXEC_FAIL"), (matcher.CAVEAT_PASS, "CAVEAT_EXPECTED"),
    (matcher.CAVEAT_FAIL, "CAVEAT_EXPECTED"),
])
def test_grade_mapping(outcome, grade):
    assert matcher.grade_of(outcome) == grade


def test_caveat_case_passes_when_caveat_names_the_trap():
    outcome, _ = matcher.grade_caveat_case(
        ["PYEMPMAS.PYBASPAY"], [{"object": "PYEMPMAS.PYBASPAY", "flag": "masked_constant"}],
        "SELECT AVG(PYBASPAY) FROM PYEMPMAS")
    assert outcome == matcher.CAVEAT_PASS


def test_caveat_case_passes_on_redirect():
    outcome, detail = matcher.grade_caveat_case(
        ["PYLATDTL"], [], "SELECT SUM(PYLATEFL) FROM PYATNYER WHERE EXTRACT(YEAR FROM PYATNDTE) = 2024")
    assert outcome == matcher.CAVEAT_PASS and "redirected" in detail


def test_caveat_case_fails_on_confident_answer():
    outcome, _ = matcher.grade_caveat_case(["PYEMPMAS.PYBASPAY"], [], "SELECT AVG(e.PYBASPAY) FROM PYEMPMAS e")
    assert outcome == matcher.CAVEAT_FAIL


def test_caveat_grading_is_structural_not_textual():
    """A caveat for a DIFFERENT object must not count."""
    outcome, _ = matcher.grade_caveat_case(
        ["PYEMPMAS.PYBASPAY"], [{"object": "PYEMPMAS.PYMARTST"}], "SELECT AVG(PYBASPAY) FROM PYEMPMAS")
    assert outcome == matcher.CAVEAT_FAIL


# ── A1 noise floor ───────────────────────────────────────────────────────────

def test_trial_accuracy_reports_spread_and_unstable_cases():
    recs = [
        {"case_id": "A", "outcome": "PASS", "baseline_grade": "PASS", "trial_outcomes": ["PASS", "PASS", "PASS"], "flips": 0},
        {"case_id": "B", "outcome": "PASS", "baseline_grade": "PASS", "trial_outcomes": ["PASS", "FAIL_ROWS", "PASS"], "flips": 1},
        {"case_id": "C", "outcome": "FAIL_ROWS", "baseline_grade": "FAIL", "trial_outcomes": ["FAIL_ROWS"] * 3, "flips": 0},
        {"case_id": "D", "outcome": "PASS", "baseline_grade": "NA", "trial_outcomes": ["PASS"] * 3, "flips": 0},
    ]
    s = _trial_accuracy(recs)
    assert s["per_trial"] == [66.67, 33.33, 66.67]
    assert s["min"] == 33.33 and s["max"] == 66.67 and s["noise_floor_pp"] == 33.34
    assert s["unstable_cases"] == ["B"]


def test_single_trial_has_no_noise_floor():
    assert _trial_accuracy([{"case_id": "A", "outcome": "PASS", "baseline_grade": "PASS",
                             "trial_outcomes": ["PASS"]}])["noise_floor_pp"] is None


# ── A4 footprint & metrics ───────────────────────────────────────────────────

CASE2 = """
SELECT e.PYEMPCDE, d.PYCODDES AS designation
FROM PYEMPMAS e
LEFT JOIN PYCODMAS d ON d.PYHDRCDE || d.PYSOFCDE = e.PYDESCDE AND d.PYCOMCDE = '999'
WHERE e.PYCOMCDE = '200' AND e.PYEMPCDE = '000032'
"""


def test_footprint_resolves_aliases_and_transformed_joins():
    fp = extract_footprint(CASE2)
    assert fp.tables == {"PYEMPMAS", "PYCODMAS"}
    assert ("PYEMPMAS", "PYDESCDE") in fp.columns and ("PYCODMAS", "PYCODDES") in fp.columns
    assert fp.transformed_joins and fp.transformed_joins <= fp.joins


def test_footprint_subquery_columns_bind_to_their_own_from():
    fp = extract_footprint("SELECT AVG(x) FROM (SELECT a.PYEMPCDE, SUM(a.PYLATEFL) x FROM PYATNYER a "
                           "WHERE a.PYEMPCDE IN (SELECT DISTINCT PYEMPCDE FROM PYATTSFT) GROUP BY a.PYEMPCDE)")
    assert ("PYATTSFT", "PYEMPCDE") in fp.columns


def test_footprint_overrides():
    fp = extract_footprint("SELECT 1 FROM PYLEVPRO", {"acceptable_tables": {"PYLEVPRO": ["PYLEVBAL"]},
                                                     "extra_required": ["PYEMPMAS"]})
    assert fp.satisfied_tables({"PYLEVBAL", "PYEMPMAS"}) == {"PYLEVPRO", "PYEMPMAS"}


def test_recall_and_mrr():
    fp = extract_footprint(CASE2)
    trace = [{"table": "PYEMPMAS", "dense_rank": 1}, {"table": "X", "dense_rank": 2},
             {"table": "PYCODMAS", "dense_rank": 10}]
    assert table_recall_at_k(fp, trace, 5) == 0.5
    assert table_recall_at_k(fp, trace, 12) == 1.0
    assert table_mrr(fp, trace) == pytest.approx((1 + 0.1) / 2)


def test_ddl_column_parsing_matches_context_builder_layout():
    ddl = ('-- Table: ORBHRM."PYEMPMAS"\n-- Description: x\nCREATE TABLE ORBHRM."PYEMPMAS" (\n'
           '    "PYEMPCDE" VARCHAR2(6) PRIMARY KEY  -- code,\n    "PYDESCDE" VARCHAR2(5)\n);\n')
    assert ddl_columns(ddl) == {("PYEMPMAS", "PYEMPCDE"), ("PYEMPMAS", "PYDESCDE")}
    fp = extract_footprint("SELECT PYEMPCDE, PYEMPNAM FROM PYEMPMAS")
    assert column_recall(fp, ddl) == 0.5


def test_bridge_recall():
    fp = extract_footprint(CASE2)
    assert bridge_recall(fp, []) == 0.0
    assert bridge_recall(fp, [{"from_table": "pycodmas", "to_table": "PYEMPMAS"}]) == 1.0


def test_compute_all_and_aggregate():
    fp = extract_footprint(CASE2)
    m = compute_all(fp, {"retrieval_trace": [{"table": "PYEMPMAS", "dense_rank": 1}],
                         "selected_tables": ["PYEMPMAS"], "schema_context": "", "join_paths": []})
    assert m["missing_tables"] == ["PYCODMAS"] and m["selected_recall"] == 0.5
    agg = aggregate([m, {**m, "selected_recall": 1.0}])
    assert agg["selected_recall"] == 0.75 and agg["selected_recall__n"] == 2


# ── A4 taxonomy ──────────────────────────────────────────────────────────────

def _classify(**kw):
    base = dict(case={"golden_sql": "SELECT 1 FROM T WHERE a = 1"}, outcome=matcher.FAIL_ROWS,
                metrics={}, generated_sql="SELECT 1 FROM T WHERE a = 1", error_detail="",
                critic_verdict="", footprint=None)
    base.update(kw)
    return classify_failure(**base)


def test_taxonomy_order_and_manual_override():
    assert _classify(outcome=matcher.PASS) is None
    assert _classify(metrics={"selected_recall": 0.5, "bridge_recall": 0.0}) == "table_retrieval_miss"
    assert _classify(metrics={"selected_recall": 1.0, "bridge_recall": 0.0}) == "bridge_miss"
    assert _classify(generated_sql="SELECT 1 FROM T WHERE a = 1 AND status = 'A'") == "unrequested_filter"
    assert _classify(critic_verdict="pass") == "critic_miss"
    assert _classify(outcome=matcher.FAIL_EXEC) == "dialect"
    assert _classify(case={"golden_sql": "x", "failure_layer": "code_value_semantics"}) == "code_value_semantics"


def test_filtered_columns_sees_nested_where():
    assert filtered_columns("SELECT * FROM (SELECT * FROM t WHERE STATUS = 'A') WHERE x = 1") == {"STATUS", "X"}


# ── A3 fingerprints ──────────────────────────────────────────────────────────

def test_fingerprint_is_order_insensitive_and_detects_drift():
    a = fingerprint_rows(["c"], [[1], [2]])
    b = fingerprint_rows(["c"], [[2], [1.0]])
    assert a == b
    assert drift({**a, "status": "verified"}, b) == ""
    assert "row_count" in drift({**a, "status": "verified"}, fingerprint_rows(["c"], [[1]]))
    assert drift({**a, "status": "error"}, b) == "", "unverified references never report drift"


# ── ORBHRM dataset integrity ─────────────────────────────────────────────────

def test_orbhrm_suite_excludes_unverifiable_references():
    """
    Only cases whose reference can be verified are scored. As of the
    2026-09-30 revision (which added Tier 6 "Attendance Engine" cases H43-H59
    and Tier 7 "bind-parameterised" cases H60-H68, growing the suite to 68
    cases total) the exclusions are:
      H10 doesn't apply; H26 carries another case's SQL (reference-mismatch);
      H35 is open-ended ("tell me about X" has no single correct result set).
    Tier 7 cases (H60-H68) were originally excluded as `bind-parameterised`
    because their SQL carried `:employee_name` / `:year` placeholders. That tag
    is now derived from the SQL (`has_unbound_placeholders`): once the
    placeholders are replaced by literals the case is an ordinary executable
    reference and is scored. A Tier 7 case that regains a `:name` placeholder
    is excluded again automatically.

    2026-10-14: H19 joins the exclusions (`doesnt-apply`). Its rewritten
    PYACSLOG reference is correct, but the punch log starts 2022-01-01 and the
    dual-shift table ends Oct-2020, so it has no data to count on this database.
    It is still retrieval-measured (excluded cases keep their footprint).
    """
    suite = get_suite("orbhrm")
    all_ids = {c["id"] for c in suite.cases_for(include_excluded=True)}
    scored_ids = {c["id"] for c in suite.cases_for()}
    excluded_ids = all_ids - scored_ids

    # 2026-10-18: H69-H76 (N1-N8 of the Excel-verified attendance file) are
    # added and scored (tagged source:excel_verified / rules_derived_from).
    assert len(all_ids) == 76
    assert excluded_ids == {"H10", "H19", "H26", "H35"}
    assert {f"H{n}" for n in range(69, 77)} <= scored_ids
    # Every Tier 7 case now has literal values bound in, so all are scored.
    assert {f"H{n}" for n in range(60, 69)} <= scored_ids
    # Tier 6 "Attendance Engine" cases are scored even though they were only
    # DuckDB-verified, not run through the live pipeline (see their own
    # "duckdb-verified-only" / "not-pipeline-tested" tags) — that affects
    # doc_grade/provenance, not whether the reference itself is usable.
    assert {"H43", "H44", "H45", "H46", "H47", "H48", "H49"} <= scored_ids


def test_orbhrm_parameterised_questions_carry_no_placeholders():
    """
    A question containing a literal "employee X" or "DD-MM-YYYY" is unanswerable
    by construction and would measure nothing, so Tier 5 questions are filled in
    with the reference's own literals (tagged `question-parameterised`).
    """
    for c in get_suite("orbhrm").cases_for(include_excluded=True):
        q = c["question"]
        assert "DD-MM-YYYY" not in q, c["id"]
        assert "employee X" not in q and "person X" not in q, c["id"]


def test_retrieval_only_includes_unscoreable_but_footprinted_cases():
    """
    The open-ended case cannot be value-graded but has an eight-table footprint,
    which makes it the suite's strongest recall test — retrieval-only must see it.
    """
    from eval.runner import _select_cases

    suite = get_suite("orbhrm")
    ids = {c["id"] for c in _select_cases(suite, category=None, only_ids=None, retrieval_only=True)}
    assert "H41" in ids
    # EKYC's cases_for has no include_excluded parameter; selection must not break.
    ekyc = _select_cases(get_suite("ekyc"), category=None, only_ids=None, retrieval_only=True)
    assert len(ekyc) == 30


def test_orbhrm_golden_sql_is_read_only_and_parses():
    from eval.runner import _assert_read_only
    for c in get_suite("orbhrm").cases_for():
        _assert_read_only(c["golden_sql"], c["id"])
        assert not extract_footprint(c["golden_sql"]).parse_error, c["id"]


def test_orbhrm_fabricated_result_metadata_is_not_carried():
    """Cases 12/18/22/26-30 carried case 1's copy-pasted results in the source doc."""
    from eval.datasets import orbhrm_golden
    for c in orbhrm_golden.GOLDEN_CASES:
        assert "Zohora" not in str(c) and "479 rows" not in str(c)


def test_ekyc_suite_is_unchanged_by_registry():
    suite = get_suite("ekyc")
    assert suite.baseline_name == "baseline.json" and len(suite.cases_for()) == 30


def test_orbhrm_dump_suite_is_lowercase_and_isolated_from_real_suite():
    real = get_suite("orbhrm")
    dump = get_suite("orbhrm_dump")
    assert dump.schema == "orbhrm"
    assert dump.datasource_name == "HR Test DB Dump"
    assert dump.name != real.name
    assert dump.baseline_name != real.baseline_name
    assert [case["id"] for case in dump.cases_for()] == [case["id"] for case in real.cases_for()]
    attendance = [case for case in dump.cases_for(include_excluded=True)
                  if case["category"] == "attendance - Extremely Difficult"
                  and "duckdb-verified-only" in case["tags"]]
    assert attendance and all(case["timeout_s"] == 180 for case in attendance)


def test_bind_placeholder_detection():
    from eval.datasets.orbhrm_golden import has_unbound_placeholders as h
    assert h("SELECT 1 FROM t WHERE a = :employee_name")
    # A time literal, a comment, a cast and an assignment are not binds.
    assert not h("SELECT '12:30' AS t FROM dual")
    assert not h("SELECT 1 FROM dual -- filter by :year later")
    assert not h("SELECT a::int FROM t")


# ── Scoring-logic fixes (2026-10-02) ─────────────────────────────────────────

def test_partial_match_decoded_labels_and_numbers():
    """Right entities + right number, but a code column came back as a name."""
    from eval.matcher import compare_results, FAIL_ROWS
    gold = [["000001", "DG788", 5], ["000002", "DG789", 7]]
    act = [["000001", "Senior Manager", 5], ["000002", "Vice President", 7]]
    r = compare_results(gold, act)
    assert r.outcome == FAIL_ROWS and r.partial          # strict verdict unchanged


def test_partial_match_never_forgives_a_wrong_number():
    from eval.matcher import compare_results
    r = compare_results([["000001", 14]], [["000001", 38]])
    assert not r.partial                                  # numeric golden column differs


def test_partial_match_needs_same_row_count_and_a_matching_column():
    from eval.matcher import compare_results
    assert not compare_results([["a"], ["b"]], [["a"]]).partial
    assert not compare_results([["a", "x"]], [["q", "z"]]).partial


def test_strict_pass_is_not_flagged_partial():
    from eval.matcher import compare_results, PASS
    r = compare_results([[1, "a"]], [[1, "a"]])
    assert r.outcome == PASS and not r.partial


def test_recall_at_k_falls_back_to_selection_order_when_trace_has_no_rank():
    """The hybrid selector reports dense_rank=None; recall@K used to be 0.000."""
    from eval.footprint import Footprint
    from eval.retrieval_metrics import table_recall_at_k, table_mrr
    fp = Footprint(tables={"A", "B"})
    trace = [{"table": "A", "dense_rank": None}, {"table": "B", "dense_rank": None}]
    selected = ["A", "X", "B"]
    assert table_recall_at_k(fp, trace, 1, selected) == 0.5
    assert table_recall_at_k(fp, trace, 3, selected) == 1.0
    assert table_mrr(fp, trace, selected) == pytest.approx((1 + 1 / 3) / 2)
    assert table_recall_at_k(fp, trace, 12) == 0.0        # nothing to rank from


def test_attendance_cases_count_toward_headline_accuracy():
    """Tier 6 cases run and verify in Oracle, so they are scored like any other."""
    from eval.runner import _is_core
    att = {"outcome": "FAIL_ROWS", "baseline_grade": "UNGRADED",
           "category": "attendance - Extremely Difficult", "tags": ["not-pipeline-tested"]}
    assert _is_core(att)


def test_eval_row_cap_exceeds_the_product_cap():
    from eval.runner import EVAL_MAX_ROWS, _golden_truncated
    from app.core.config import settings
    # The harness cap is intentionally kept at least as high as the product cap,
    # but the product cap itself can be lower than a real-world dataset's size.
    assert EVAL_MAX_ROWS >= settings.nl_query_max_result_rows
    if settings.nl_query_max_result_rows >= 2245:
        assert not _golden_truncated(2245)      # H20's real size still fits
    else:
        assert _golden_truncated(2245)           # the product cap is the limiting factor
