"""
tests/test_result_shape.py
───────────────────────────
Tests for the result-shape sanity check.

This heuristic is designed to UNDER-fire: a false positive regenerates a query
that was already correct, costing the user a full round-trip for nothing. Most
of the tests below therefore assert that it stays SILENT — the negative cases
are the ones that protect production.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.result_shape import asks_for_per_group, check_result_shape


# ── The failures this exists to catch (from the measured baseline) ───────────
def test_p06_is_NOT_caught_by_this_check():
    """
    HONEST NEGATIVE. P06's real question is "List branches that have zero
    pending applicants" — it contains no per-group phrasing ("for each", "per"),
    so this check does not and should not fire, even though the answer is wrong
    (39 rows -> 1).

    An earlier version of this test appended "for each branch" to the question
    to make it pass. That validated the implementation against an invented
    input and hid the fact that the real case is still failing. Pinned as a
    negative so the gap stays visible: catching P06 needs a PLURAL-LISTING
    signal ("list <plural>" implies many rows), which is a distinct and more
    false-positive-prone heuristic — see the module docstring.
    """
    assert check_result_shape(
        question="List branches that have zero pending applicants.",
        sql='SELECT COUNT(*) FROM EKYC."account"',
        row_count=1,
    ) == ""


def test_p16_shape_is_flagged():
    """P16: 'number of nominees per applicant ...' 23 rows -> 1."""
    issue = check_result_shape(
        question="Show me the number of nominees per applicant, only for applicants with more than 2 nominees.",
        sql='SELECT COUNT(n."id") FROM EKYC."nominee" n',
        row_count=1,
    )
    assert issue


def test_feedback_is_actionable_not_just_a_rejection():
    """The string is injected into the regeneration prompt — it must say what to do."""
    issue = check_result_shape(
        question="For each district, show the applicant count.",
        sql="SELECT COUNT(*) FROM applicant",
        row_count=1,
    )
    assert "GROUP BY" in issue and "select that column" in issue


# ── Must stay silent: the false positives that would hurt ────────────────────
def test_grouped_query_returning_one_row_is_trusted():
    """
    THE most important negative case. A query that DOES group and returns one
    row is almost certainly right — the data simply has one group (e.g. a schema
    with a single product type). Flagging it would regenerate correct SQL.
    """
    assert check_result_shape(
        question="For each product type, show the total amount.",
        sql='SELECT "productType", SUM(x) FROM t GROUP BY "productType"',
        row_count=1,
    ) == ""


def test_window_function_returning_one_row_is_trusted():
    assert check_result_shape(
        question="For each branch show the running total.",
        sql='SELECT b, SUM(x) OVER (ORDER BY b) FROM t',
        row_count=1,
    ) == ""


def test_zero_rows_is_never_flagged():
    """
    An empty result is a legitimate answer — "branches with no pending
    applicants" may genuinely be none. Only a COLLAPSE to one row is suspicious.
    """
    assert check_result_shape(
        question="For each branch, show pending applicants.",
        sql="SELECT COUNT(*) FROM t",
        row_count=0,
    ) == ""


def test_many_rows_is_never_flagged():
    assert check_result_shape(
        question="For each branch, show the count.",
        sql="SELECT COUNT(*) FROM t",
        row_count=39,
    ) == ""


def test_single_value_question_is_not_flagged():
    """
    'What is the average number of nominees per applicant' contains "per" but
    legitimately returns ONE row. The single-value opener must dominate.
    """
    assert check_result_shape(
        question="What is the average number of nominees per applicant?",
        sql="SELECT AVG(c) FROM t",
        row_count=1,
    ) == ""


def test_total_question_is_not_flagged():
    assert check_result_shape(
        question="How many total accounts are there across all branches?",
        sql="SELECT COUNT(*) FROM account",
        row_count=1,
    ) == ""


def test_plain_lookup_is_not_flagged():
    assert check_result_shape(
        question="How many accounts were opened in the last 90 days?",
        sql="SELECT COUNT(*) FROM account WHERE d > SYSDATE - 90",
        row_count=1,
    ) == ""


# ── Phrase detection ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("q", [
    "For each district, show the applicant count.",
    "Show the count per branch.",
    "For every product type, show revenue.",
    "Show applicant counts grouped by division.",
])
def test_per_group_phrases_detected(q):
    assert asks_for_per_group(q) is True


@pytest.mark.parametrize("q", [
    "How many applicants are there?",
    "List the 10 most recent applicants.",
    "What is the total maturity amount?",
    "Show me applicants whose risk score is in the top 10 percent.",
    "",
])
def test_non_grouping_questions_not_detected(q):
    assert asks_for_per_group(q) is False


def test_check_is_pure_and_handles_missing_sql():
    """Must never raise on degenerate input — it runs on the hot path."""
    assert check_result_shape("For each x, show y.", "", 1) != ""     # no SQL == no GROUP BY
    assert check_result_shape("", "", 1) == ""
    assert check_result_shape("For each x", None, 5) == ""


# ── Wiring ───────────────────────────────────────────────────────────────────
def test_executor_routes_the_issue_through_the_existing_retry_budget():
    """
    The check must reuse execution_error/exec_retry_count rather than inventing
    a new loop, so it is bounded by MAX_EXECUTION_RETRIES and cannot spin.
    """
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "app" / "modules" / "nl_query"
           / "agent" / "nodes" / "sql_executor.py").read_text(encoding="utf8")
    assert "check_result_shape" in src
    assert "MAX_EXECUTION_RETRIES" in src
    assert '"exec_retry_count": retries + 1' in src
    # And when the budget is spent it must RETURN the result, not fail the turn.
    assert "returning" in src.lower()


# ── V1: Cartesian / fan-out detection ────────────────────────────────────────
from app.modules.nl_query.result_shape import check_cartesian_join  # noqa: E402


def test_p10_cross_join_is_caught():
    """
    The historical P10 failure: division CROSS JOIN profession. Executes fine,
    returns 8 plausible rows, entirely wrong — the tables are unrelated.
    """
    issue = check_cartesian_join(
        'SELECT d."divisionName", COUNT(DISTINCT p."code") '
        'FROM EKYC."division" d CROSS JOIN EKYC."profession" p GROUP BY d."divisionName"'
    )
    assert issue and "CROSS JOIN" in issue


def test_join_without_on_is_caught():
    assert check_cartesian_join("SELECT a FROM x JOIN y") != ""


@pytest.mark.parametrize("sql", [
    'SELECT a FROM x JOIN y ON x.id = y.xid',
    'SELECT a FROM x LEFT JOIN y ON x.id = y.xid',
    'SELECT a FROM x JOIN y USING (id)',
    'SELECT COUNT(*) FROM x',
    'SELECT a FROM x JOIN y ON x.id=y.xid JOIN z ON z.yid=y.id',
])
def test_legitimate_joins_are_not_flagged(sql):
    """False positives here regenerate correct SQL — must stay silent."""
    assert check_cartesian_join(sql) == ""


def test_feedback_tells_the_model_what_to_do():
    issue = check_cartesian_join("SELECT a FROM x CROSS JOIN y")
    assert "foreign-key" in issue


@pytest.mark.parametrize("sql", ["", "   ", None])
def test_degenerate_sql_is_safe(sql):
    assert check_cartesian_join(sql) == ""


def test_unparseable_sql_still_catches_the_keyword():
    """Parse failure must not suppress detection of an explicit CROSS JOIN."""
    assert check_cartesian_join("SELECT $$ bad ¬ syntax CROSS JOIN y") != ""


def test_v1_runs_before_the_llm_critic():
    """
    A cross product must be caught deterministically, without spending a model
    round-trip, and regardless of whether the hard-path gate would have run.
    """
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "app" / "modules" / "nl_query"
           / "agent" / "nodes" / "semantic_critic.py").read_text(encoding="utf8")
    # The call now also passes primary keys and the engine (2026-10-18).
    assert src.index("cartesian = check_cartesian_join(") < src.index("if not is_hard_query(sql)")


# ── Few-shot sizing (example-query context lever) ────────────────────────────
def test_few_shot_sizing_is_widened_and_verified_only():
    """
    Example queries are the best-evidenced context lever (LinkedIn +13pp), and
    this pipeline was running the mechanism at its narrowest setting.

    The `is_correct = TRUE` filter is asserted deliberately: 367 history rows
    executed cleanly but only 40 are user-verified, and "the database accepted
    it" is not evidence of correctness — most failures in this project ran
    perfectly and returned wrong numbers. Relaxing that filter would feed the
    model its own mistakes as exemplars.
    """
    from pathlib import Path
    from app.modules.nl_query.knowledge_base import few_shot

    assert 1 <= few_shot._TOP_K_EXAMPLES <= 4  # concise, diverse patterns; no forced minimum
    assert few_shot._CANDIDATE_POOL >= 60
    assert few_shot._CANDIDATE_POOL > few_shot._TOP_K_EXAMPLES

    src = Path(few_shot.__file__).read_text(encoding="utf8")
    assert "is_correct = TRUE" in " ".join(src.split()), "unverified history must not become exemplars"
