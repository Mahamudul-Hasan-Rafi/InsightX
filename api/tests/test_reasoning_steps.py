"""
tests/test_reasoning_steps.py
──────────────────────────────
Tests for U1 — the reasoning trace.

The property that matters most: the trace is PURE PRESENTATION. It must never
be able to alter pipeline behaviour, and it must make a retry cycle visible.
"""
from __future__ import annotations

from app.modules.chat.reasoning_steps import ReasoningTrace


def test_disabled_schema_sufficiency_does_not_change_user_trace():
    assert ReasoningTrace().observe("retrieval_sufficiency", {
        "retrieval_sufficiency": {"status": "disabled"}}) is None


def test_schema_retrieval_retry_is_visible_without_internal_evidence():
    step = ReasoningTrace().observe("retrieval_sufficiency", {
        "retrieval_sufficiency": {"status": "retry", "reasons": [{"table": "PRIVATE_DEBUG_NAME"}]}})
    assert step["status"] == "retry" and step["label"] == "Checking schema coverage"
    assert "PRIVATE_DEBUG_NAME" not in step["detail"]


def test_unknown_nodes_emit_no_step():
    """Internal plumbing is noise in a reasoning trace."""
    t = ReasoningTrace()
    assert t.observe("visualization", {"visualization": {}}) is None
    assert t.observe("export_detector", {"export_format": "pdf"}) is None


def test_retry_cycle_is_visible_as_attempt_numbers():
    """The whole point: a silent self-correction becomes legible."""
    t = ReasoningTrace()
    first = t.observe("sql_generator", {"generated_sql": "SELECT 1"})
    t.observe("syntax_validator", {"syntax_error": "no such column x"})
    second = t.observe("sql_generator", {"generated_sql": "SELECT 2"})
    assert first["attempt"] == 1 and first["status"] == "ok"
    assert second["attempt"] == 2 and second["status"] == "retry"
    assert "take 2" in second["detail"]


def test_syntax_error_marks_retry_with_reason():
    t = ReasoningTrace()
    s = t.observe("syntax_validator", {"syntax_error": 'column "u.branchCode" does not exist'})
    assert s["status"] == "retry"
    assert "branchCode" in s["detail"]


def test_critic_verdicts_are_distinguishable():
    """
    'reviewed and approved' vs 'never reviewed' are different claims about how
    much to trust a result, so they must not render identically.
    """
    t = ReasoningTrace()
    assert "answers what you asked" in t.observe("semantic_critic", {"critic_verdict": "pass"})["detail"]
    assert "not needed" in t.observe("semantic_critic", {"critic_verdict": "skipped_simple"})["detail"]
    assert "unavailable" in t.observe("semantic_critic", {"critic_verdict": "skipped_error"})["detail"]
    fail = t.observe("semantic_critic",
                     {"critic_verdict": "fail", "critic_issues": ["grain: extra GROUP BY column"]})
    assert fail["status"] == "retry" and "grain" in fail["detail"]


def test_table_selection_summarises_without_flooding():
    t = ReasoningTrace()
    s = t.observe("table_selector", {"selected_tables": [f"t{i}" for i in range(12)]})
    assert "most relevant" in s["detail"]
    assert "and 9 more" in s["detail"]


def test_no_tables_is_an_error_step():
    t = ReasoningTrace()
    assert t.observe("table_selector", {"selected_tables": []})["status"] == "error"


def test_execution_reports_rows_and_time():
    t = ReasoningTrace()
    s = t.observe("sql_executor", {"row_count": 95, "exec_ms": 812})
    assert s["status"] == "ok" and s["detail"] == "got 95 rows back in 812 ms"


def test_singular_row_wording():
    t = ReasoningTrace()
    assert "1 row back" in t.observe("sql_executor", {"row_count": 1, "exec_ms": 5})["detail"]


def test_error_message_wins_over_normal_description():
    t = ReasoningTrace()
    s = t.observe("sql_executor", {"error_message": "ORA-00942: table or view does not exist"})
    assert s["status"] == "error" and "ORA-00942" in s["detail"]


def test_sequence_numbers_are_monotonic():
    t = ReasoningTrace()
    seqs = [t.observe(n, {})["seq"] for n in
            ("intent_classifier", "table_selector", "sql_generator", "sql_executor")]
    assert seqs == sorted(seqs) and len(set(seqs)) == 4


def test_observe_never_mutates_the_node_output():
    """Pure presentation: the trace must not touch graph state."""
    t = ReasoningTrace()
    out = {"selected_tables": ["a", "b"], "row_count": 2}
    snapshot = dict(out)
    t.observe("table_selector", out)
    assert out == snapshot


def test_reverification_verdicts_are_described():
    """ORBHRM plan B3 — a confirmed fix and a still-failing revision read differently."""
    t = ReasoningTrace()
    assert "fixed" in t.observe("semantic_critic", {"critic_verdict": "verified_fix"})["detail"]
    s = t.observe("semantic_critic", {"critic_verdict": "fail_final", "critic_issues": ["grain"]})
    assert "concerns remain" in s["detail"] and "grain" in s["detail"]
