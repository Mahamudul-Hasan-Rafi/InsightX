"""The log reader works from any directory without API credentials."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import inspect_intent_diagnostics as inspector


@pytest.mark.parametrize("working_directory", [inspector._API_DIR.parent, inspector._API_DIR])
def test_cli_reads_rotated_logs_without_initializing_settings(tmp_path, working_directory):
    query_id = "test-query"
    old = {"timestamp": "2026-10-09T10:00:00", "diagnostic_id": query_id, "event": "classification_start"}
    new = {"timestamp": "2026-10-09T10:00:01", "diagnostic_id": query_id, "event": "classification_decision"}
    (tmp_path / "intent-diagnostics-123.jsonl.1").write_text(json.dumps(old) + "\n", encoding="utf-8")
    (tmp_path / "intent-diagnostics-123.jsonl").write_text(
        json.dumps(new) + '\n{"incomplete":\n', encoding="utf-8")
    env = dict(os.environ, INTENT_DIAGNOSTICS_DIR=str(tmp_path), CREDENTIAL_ENCRYPTION_KEY="")
    # An invalid API setting proves the reader does not instantiate Settings.
    env["INTENT_DIAGNOSTICS_MAX_BYTES"] = "invalid-integer"
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(Path(inspector.__file__)), "--query-id", query_id, "--full"],
        cwd=working_directory, env=env, capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.index("classification_start") < result.stdout.index("classification_decision")
    assert result.stderr == ""


def test_default_directory_uses_api_env_relative_to_api(monkeypatch, tmp_path):
    api_dir = tmp_path / "api"
    api_dir.mkdir()
    (api_dir / ".env").write_text("INTENT_DIAGNOSTICS_DIR=custom-logs\n", encoding="utf-8")
    monkeypatch.setattr(inspector, "_API_DIR", api_dir)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("INTENT_DIAGNOSTICS_DIR", raising=False)
    assert inspector.default_directory() == api_dir / "custom-logs"
    monkeypatch.setenv("INTENT_DIAGNOSTICS_DIR", str(tmp_path / "override"))
    assert inspector.default_directory() == tmp_path / "override"


def test_summary_shows_decisions_and_failures_without_dumping_prompts(capsys):
    def event(name, **data):
        return {"diagnostic_id": "q", "event": name, "data": data}

    inspector.print_summary([
        event("classification_start", question="Count employees", history=[{"content": "long history"}]),
        event("classifier_context", has_history=True, answering_clarification=False, current_turn_clipped=False),
        event("domain_rejection_deferred", reason="missing_profile", next_edge="classify"),
        event("model_request", stage="lightweight", attempt=1, model="granite", messages=[{"content": "large prompt"}]),
        event("model_error", stage="lightweight", attempt=1, error_type="TimeoutError", latency_ms=12000),
        event("classification_decision", route="sql_query", relation="follow_up", source="verifier",
              notes=["normalized"], escalations=["lightweight_timeout"]),
        event("normalization", updates={"relation": "follow_up"}),
        event("routing", next_edge="sql_pipeline"),
        event("sql_context", included_history_count=2, input_history_count=6, previous_filters="keep", prompt_chars=9000,
              prompt="large SQL prompt"),
    ])
    output = capsys.readouterr().out
    assert "route=sql_query relation=follow_up source=verifier" in output
    assert "TimeoutError (12000ms)" in output
    assert "lightweight_timeout" in output
    assert 'relation: None -> follow_up' in output
    assert "history=2/6" in output
    assert "Routing steps:" in output and "-> sql_pipeline" in output
    assert "Domain refusal deferred: missing_profile -> classify" in output
    assert "large prompt" not in output and "large SQL prompt" not in output and "long history" not in output
    assert len(output.splitlines()) <= 30


def test_summary_handles_gate_shortcut_and_multiple_queries(capsys):
    inspector.print_summary([
        {"diagnostic_id": "q1", "event": "gate_result", "data": {"gate": "conversation", "label": "GREETING"}},
        {"diagnostic_id": "q1", "event": "routing", "data": {"next_edge": "chat", "state": {"route": "conversational", "relation": "new_topic"}}},
        {"diagnostic_id": "q2", "event": "model_resolution_error", "data": {"stage": "verifier", "error_message": "unavailable"}},
    ])
    output = capsys.readouterr().out
    assert "Query: q1" in output and "Query: q2" in output
    assert "final route=conversational" in output
    assert "conversation=GREETING" in output
    assert "model_resolution_error (verifier): unavailable" in output


def test_descriptive_summary_explains_evidence_validation_and_context(capsys):
    def event(name, **data):
        return {"diagnostic_id": "q", "event": name, "data": data}

    contract = {"route": "sql_query", "relation": "new_topic", "previous_filters": None,
                "analytical_operations": ["aggregation"], "presentation_action": "none",
                "evidence": ["Question asks for an employee count."]}
    inspector.print_summary([
        event("classification_start", question="Count employees", history=[],
              previous_result={"available": False, "row_count": 0, "columns": []}),
        event("classifier_context", has_history=False, history_turn_limit=3, user_char_limit=300,
              summary_char_limit=200, question_chars=15),
        event("model_request", stage="lightweight", attempt=1, model="granite", timeout_seconds=12),
        event("model_response", stage="lightweight", attempt=1, latency_ms=500),
        event("model_validation", stage="lightweight", attempt=1, contract=contract, error=""),
        event("normalization", before={"previous_filters": "drop"}, updates={"previous_filters": None},
              winners={"previous_filters": {"rank": "FACT", "note": "previous_filters_cleared_no_history"}}),
        event("classification_decision", route="sql_query", relation="new_topic", source="lightweight",
              contract=contract, verifier=None, prompt_version="intent-v6"),
        event("retrieval_context", topic_question="Count employees", selected_tables=["employees"],
              reranker={"used": True, "reason": "ok"}),
        event("routing", router="route_intent", next_edge="sql_pipeline"),
    ])
    output = capsys.readouterr().out
    assert "Independent question" in output
    assert "Model evidence: Question asks for an employee count." in output
    assert "validation=valid; predicted route=sql_query relation=new_topic" in output
    assert "timeout budget=12s" in output
    assert "rule priority=FACT, reason=previous_filters_cleared_no_history" in output
    assert "Previous result: available=False; rows=0" in output
    assert "Limits: 3 history turns" in output
    assert "verifier=not used" in output
    assert "route_intent -> sql_pipeline" in output
    assert "Recorded failures: none." in output
    assert len(output.splitlines()) < 40


def test_summary_identifies_duckdb_and_database_fallback(capsys):
    inspector.print_summary([
        {"diagnostic_id": "q", "event": "previous_result_context", "data": {"engine": "duckdb", "source_row_count": 4, "max_rows": 1000}},
        {"diagnostic_id": "q", "event": "previous_result_outcome", "data": {"engine": "duckdb", "answered": False, "refusal": "limited_query", "computed_row_count": 0, "latency_ms": 1}},
        {"diagnostic_id": "q", "event": "previous_result_fallback", "data": {"reason": "in-memory: limited_query"}},
    ])
    output = capsys.readouterr().out
    assert "Previous-result engine: duckdb" in output
    assert "DuckDB outcome: declined" in output
    assert "Refusal reason: limited_query" in output
    assert "Main database fallback: in-memory: limited_query" in output


def test_summary_shows_the_standalone_question_and_reused_details(capsys):
    inspector.print_summary([{
        "diagnostic_id": "q", "event": "question_rewrite_decision",
        "data": {"validation": "resolved", "effective_question": "Is Rafi active or resigned?",
                 "carried_context": [{"value": "Rafi", "source_quote": "Tell me about Rafi"}]},
    }])
    output = capsys.readouterr().out
    assert "Question rewrite: resolved" in output
    assert "Standalone question: Is Rafi active or resigned?" in output
    assert "Reused details:" in output and "Rafi" in output


def test_summary_reports_when_rewrite_changes_the_final_route(capsys):
    inspector.print_summary([
        {"diagnostic_id": "q", "event": "classification_decision", "data": {"route": "sql_query"}},
        {"diagnostic_id": "q", "event": "node_end", "data": {"state": {"route": "clarification_required"}}},
    ])
    assert "Final route: clarification_required" in capsys.readouterr().out


def test_summary_reports_relation_reconciliation(capsys):
    inspector.print_summary([{"diagnostic_id": "q", "event": "question_relation_reconciled",
        "data": {"previous_relation": "follow_up", "relation": "new_topic", "reason": "self_contained_rewrite"}}])
    assert "Relation after rewrite: follow_up -> new_topic (self_contained_rewrite)" in capsys.readouterr().out
