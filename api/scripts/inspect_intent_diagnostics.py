"""Summarize intent diagnostics; use --full for complete JSON event records."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from dotenv import dotenv_values

_API_DIR = Path(__file__).resolve().parents[1]


def default_directory() -> Path:
    """Read only the log location, without initializing the API or credentials."""
    directory = os.environ.get("INTENT_DIAGNOSTICS_DIR")
    if directory is None:
        env_file = Path.cwd() / ".env"
        if not env_file.is_file():
            env_file = _API_DIR / ".env"
        directory = dotenv_values(env_file).get("INTENT_DIAGNOSTICS_DIR")
    path = Path(directory or "logs")
    return path if path.is_absolute() else _API_DIR / path


def compact(value, limit=180) -> str:
    if isinstance(value, dict) and (value.get("text_omitted") or value.get("truncated")):
        value = value.get("text", "[text omitted]")
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def items(value) -> list:
    """Unwrap bounded lists without trying to reconstruct omitted text."""
    if isinstance(value, list):
        return value
    return value.get("items", []) if isinstance(value, dict) else []


def print_summary(records) -> None:
    queries = {}
    for record in records:
        queries.setdefault(record.get("diagnostic_id", "unknown"), []).append(record)
    for index, (query_id, events) in enumerate(queries.items()):
        if index:
            print()
        print(f"Query: {query_id} ({len(events)} events)")
        question = next((r["data"].get("question") or r["data"].get("state", {}).get("question")
                         for r in events if r.get("data", {}).get("question")
                         or r.get("data", {}).get("state", {}).get("question")), None)
        if question:
            print(f"Question: {compact(question)}")
        decisions = [r["data"] for r in events if r["event"] == "classification_decision"]
        decision = {}
        if decisions:
            decision = decisions[-1]
            contract = decision.get("contract") or {}
            print(f"Decision: route={decision.get('route', '?')} relation={decision.get('relation', '?')} "
                  f"source={decision.get('source', '?')}")
            route_meaning = {
                "sql_query": "Generate and execute a database query.",
                "schema_exploration": "Explore database structure and available fields.",
                "previous_result_action": "Use the previous result instead of generating a new query.",
                "conversational": "Respond conversationally.",
                "clarification_required": "Ask for clarification before proceeding.",
            }.get(decision.get("route"))
            relation_meaning = {
                "new_topic": "Independent question; SQL generation excludes previous topic history.",
                "follow_up": "Depends on the current topic; SQL generation may use its history.",
                "correction": "Corrects the previous answer; history flags that answer as wrong.",
            }.get(decision.get("relation"))
            if route_meaning:
                print(f"  Route meaning: {route_meaning}")
            if relation_meaning:
                print(f"  Relation meaning: {relation_meaning}")
            if contract:
                print(f"  Analysis: {compact(contract.get('analytical_operations', []))}; "
                      f"presentation={contract.get('presentation_action', 'none')}; "
                      f"result operation={contract.get('result_operation') or 'none'}")
                filters = contract.get("previous_filters")
                filter_meaning = {"keep": "retain previous restrictions", "drop": "discard previous restrictions"}.get(filters, "not specified/applicable")
                print(f"  Previous filters: {filters or 'none'} ({filter_meaning})")
                for evidence in items(contract.get("evidence"))[:3]:
                    print(f"  Model evidence: {compact(evidence, 240)}")
                if contract.get("clarification_question"):
                    print(f"  Clarification question: {compact(contract['clarification_question'], 300)}")
            print(f"  Prompt version: {decision.get('prompt_version', 'not recorded')}; "
                  f"verifier={'used' if decision.get('verifier') else 'not used'}")
            for key in ("notes", "escalations", "clarification_reason"):
                if decision.get(key):
                    print(f"{key.replace('_', ' ').capitalize()}: {compact(decision[key])}")
        else:
            states = [r["data"].get("state", {}) for r in events]
            state = next((s for s in reversed(states) if s.get("route")), {})
            print(f"Decision: no classifier decision recorded; final route={state.get('route', '?')} "
                  f"relation={state.get('relation', '?')}")
        final_state = next((r["data"].get("state", {}) for r in reversed(events)
                            if r["data"].get("state", {}).get("route")), {})
        if decision and final_state.get("route") and final_state["route"] != decision.get("route"):
            print(f"Final route: {final_state['route']} (after later pipeline checks)")
        for record in events:
            if record["event"] == "domain_rejection_deferred":
                data = record["data"]
                print(f"Domain refusal deferred: {data.get('reason', '?')} -> {data.get('next_edge', 'classify')}")
        gates = [r["data"] for r in events if r["event"] == "gate_result"]
        if gates:
            print("Gates:")
            for gate in gates:
                print(f"  {gate.get('gate', '?')}={gate.get('label', '?')}" +
                      (f" ({gate['latency_ms']}ms)" if gate.get("latency_ms") is not None else ""))
        attempts = []
        for record in events:
            data = record.get("data", {})
            if record["event"] == "model_request":
                stage, attempt = data.get("stage"), data.get("attempt", 1)
                response_record = next((r for r in events if r["event"] in ("model_response", "model_error", "model_cancelled")
                                 and r["data"].get("stage") == stage
                                 and r["data"].get("attempt", 1) == attempt), {})
                response = response_record.get("data", {})
                outcome = response.get("error_type", "cancelled" if response_record.get("event") == "model_cancelled"
                                       else "response" if response else "no response")
                description = (f"{stage}#{attempt}: {data.get('model') or data.get('client', '?')} "
                               f"{outcome}" + (f" ({response['latency_ms']}ms)" if "latency_ms" in response else "") +
                               f"; timeout budget={data.get('timeout_seconds', '?')}s")
                validation = next((r["data"] for r in events if r["event"] == "model_validation"
                                   and r["data"].get("stage") == stage
                                   and r["data"].get("attempt", 1) == attempt), None)
                if validation is not None:
                    description += "; validation=" + (compact(validation["error"]) if validation.get("error") else "valid")
                    prediction = validation.get("contract") or {}
                    if prediction:
                        description += f"; predicted route={prediction.get('route', '?')} relation={prediction.get('relation', '?')}"
                attempts.append(description)
        if attempts:
            print("Models:")
            for attempt in attempts:
                print(f"  {attempt}")
        for record in events:
            data = record.get("data", {})
            if record["event"] == "normalization" and data.get("updates"):
                print("Overrides:")
                for field, value in data["updates"].items():
                    winner = data.get("winners", {}).get(field, {})
                    print(f"  {field}: {compact(data.get('before', {}).get(field))} -> {compact(value)} "
                          f"(rule priority={winner.get('rank', '?')}, reason={winner.get('note') or 'not recorded'})")
            elif record["event"] == "classifier_context":
                print(f"Context: history={data.get('has_history', '?')} "
                      f"clarification reply={data.get('answering_clarification', '?')} "
                      f"question clipped={data.get('current_turn_clipped', '?')}")
                print(f"  Limits: {data.get('history_turn_limit', '?')} history turns; "
                      f"user text={data.get('user_char_limit', '?')} chars; "
                      f"answer summary={data.get('summary_char_limit', '?')} chars; "
                      f"original question={data.get('question_chars', '?')} chars")
                start = next((r["data"] for r in events if r["event"] == "classification_start"), {})
                previous = start.get("previous_result") or {}
                print(f"  Previous result: available={previous.get('available', '?')}; "
                      f"rows={previous.get('row_count', '?')}; columns={compact(previous.get('columns', []))}")
                history = items(start.get("history"))
                user_turns = [m for m in history if m.get("role") in ("human", "user")]
                if user_turns:
                    print(f"  Previous user question: {compact(user_turns[-1].get('content', ''), 240)}")
            elif record["event"] == "question_rewrite_decision":
                print(f"Question rewrite: {data.get('validation', '?')}")
                if data.get("effective_question"):
                    print(f"  Standalone question: {compact(data['effective_question'], 400)}")
                if data.get("carried_context"):
                    print(f"  Reused details: {compact(data['carried_context'], 350)}")
                if data.get("clarification_question"):
                    print(f"  Clarification: {compact(data['clarification_question'])}")
                if data.get("error_message"):
                    print(f"  Reason: {compact(data['error_message'])}")
            elif record["event"] == "sql_context":
                print(f"SQL context: history={data.get('included_history_count', '?')}/"
                      f"{data.get('input_history_count', '?')} turns, "
                      f"filters={data.get('previous_filters', '?')}, prompt={data.get('prompt_chars', '?')} chars")
                print(f"  Model={data.get('model', '?')}; schema={data.get('schema_chars', '?')} chars; "
                      f"generation retries={data.get('retry_count', 0)}; execution retries={data.get('exec_retry_count', 0)}")
                if data.get("context_components"):
                    print("  Prompt components: " + "; ".join(f"{k}={'included' if v else 'absent'}"
                                                             for k, v in data["context_components"].items()))
            elif record["event"] == "question_relation_reconciled":
                print(f"Relation after rewrite: {data.get('previous_relation', '?')} -> "
                      f"{data.get('relation', '?')} ({data.get('reason', '?')})")
            elif record["event"] == "retrieval_context":
                print(f"Retrieval question: {compact(data.get('topic_question') or data.get('question', ''), 240)}")
                tables = items(data.get("selected_tables"))
                print(f"Tables ({len(tables)} shown): {compact(tables, 350)}")
                if data.get("reranker"):
                    print(f"  Reranker: {compact(data['reranker'], 280)}")
            elif record["event"] == "previous_result_context":
                print(f"Previous-result engine: {data.get('engine', '?')}; "
                      f"saved rows={data.get('source_row_count', '?')}; max rows={data.get('max_rows', '?')}")
            elif record["event"] == "previous_result_outcome":
                print(f"  DuckDB outcome: {'answered' if data.get('answered') else 'declined'}; "
                      f"computed rows={data.get('computed_row_count', '?')}; "
                      f"duration={data.get('latency_ms', '?')}ms")
                if data.get("sql"):
                    print(f"  DuckDB SQL: {compact(data['sql'], 400)}")
                if data.get("refusal"):
                    print(f"  Refusal reason: {compact(data['refusal'])}")
            elif record["event"] == "previous_result_phrasing":
                print(f"  Answer wording: {data.get('source', '?')} ({data.get('reason', '?')})")
            elif record["event"] == "previous_result_fallback":
                print(f"  Main database fallback: {compact(data.get('reason', '?'))}")
        edges = [r["data"] for r in events if r["event"] == "routing"]
        if edges:
            print("Routing steps:")
            for edge in edges:
                print(f"  {edge.get('router', '?')} -> {edge.get('next_edge', '?')}")
        issues = []
        for record in events:
            event, data = record["event"], record.get("data", {})
            if event.endswith(("_error", "_cancelled")) or event == "verifier_rejected" or (
                    event == "model_validation" and data.get("error")):
                issues.append(f"{event} ({data.get('stage') or record.get('node', '?')}): "
                              f"{compact(data.get('error_message') or data.get('error') or data.get('reason') or data.get('error_type', 'cancelled'))}")
        for issue in issues[:5]:
            print(f"Issue: {issue}")
        if len(issues) > 5:
            print(f"Issues: {len(issues) - 5} more (use --full)")
        elif not issues:
            print("Recorded failures: none.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--query-id", help="query_id from chat/NL query history or the console diagnostic id")
    selector.add_argument("--conversation-id")
    parser.add_argument("--directory", type=Path, default=default_directory())
    parser.add_argument("--full", action="store_true", help="print complete JSON records, including prompts and context")
    args = parser.parse_args()
    key = "diagnostic_id" if args.query_id else "conversation_id"
    value = args.query_id or args.conversation_id
    records = []
    for path in args.directory.glob("intent-diagnostics-*.jsonl*"):
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue  # rotation / a process interrupted midway through a write
                if record.get(key) == value:
                    records.append(record)
    if not records:
        print("No diagnostic records found for that ID.", file=sys.stderr)
        return 1
    records.sort(key=lambda r: r.get("timestamp", ""))
    if args.full:
        for record in records:
            print(json.dumps(record, indent=2, ensure_ascii=False))
    else:
        print_summary(records)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
