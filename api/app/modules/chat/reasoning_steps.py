"""
app/modules/chat/reasoning_steps.py
────────────────────────────────────
U1 — turns raw LangGraph node visits into the "reasoning trace" the chat UI
renders live, ChatGPT-style:

    Understood question (data lookup)
    Selected 12 tables
    Drafted SQL
    Syntax repair — attempt 2
    Reviewed against your question — found 1 issue
    Revised SQL
    Checks passed
    Executed — 95 rows

WHY THIS IS PURE PRESENTATION
─────────────────────────────
`chat/service.py` already streams `graph.astream(..., stream_mode=["updates"])`,
which yields EVERY node visit — including repeat visits when a retry cycle
sends control back to `sql_generator`. The self-correction loop is therefore
already observable; it was simply never surfaced. This module only formats what
is already flowing.

That matters for a specific reason: it must be impossible for the trace to
change what the pipeline does. Nothing here writes to graph state, and the
caller only ever yields the returned dicts to the socket. If this module raised
on every call, the SQL and the results would be byte-for-byte identical.

WHY IT IS MORE THAN A NICETY
────────────────────────────
For a financial reporting tool the trace doubles as an audit record: it shows
which tables were consulted, that the SQL was reviewed, whether it had to be
revised, and why. "The number came from somewhere I can inspect" is a
materially different product from "the number appeared".
"""

from __future__ import annotations

from typing import Any

# node name -> (stable step id, human label). Nodes absent from this map emit
# no step: internal plumbing (export_detector's routing decision, the
# visualization builder) is noise in a reasoning trace, not a reasoning step.
_STEP_LABELS: dict[str, tuple[str, str]] = {
    "intent_classifier": ("understand", "Reading your question"),
    "context_loader":    ("connect",    "Opening the datasource"),
    "table_selector":    ("retrieve",   "Searching the schema for relevant tables"),
    "retrieval_sufficiency": ("coverage", "Checking schema coverage"),
    "sql_generator":     ("draft",      "Working out the SQL"),
    "safety_validator":  ("safety",     "Making sure it only reads data"),
    "syntax_validator":  ("syntax",     "Checking the columns and syntax exist"),
    "semantic_critic":   ("review",     "Re-reading it against what you asked"),
    "sql_executor":      ("execute",    "Querying the database"),
    "result_analyzer":   ("summarise",  "Making sense of the results"),
    "chat_node":         ("reply",      "Thinking about how to answer"),
    "export_tool":       ("export",     "Putting your file together"),
    "previous_result":   ("reuse",      "Working from your previous result"),
}

# Wording for the structured intent decision (active mode). Legacy decisions,
# which carry no contract, keep their original "looks like a … question" text.
_ROUTE_PHRASES = {
    "sql_query":              "a data question",
    "schema_exploration":     "a question about what data exists",
    "previous_result_action": "about the result you already have",
    "conversational":         "a conversational message",
    "clarification_required": "unclear — I'll ask you to clarify",
}
_RELATION_PHRASES = {
    "continuation": "that builds on your last question",
    "refinement":   "that refines your last question",
    "correction":   "correcting the previous answer",
    "topic_switch": "on a new subject",
}


def _describe(node: str, out: dict[str, Any], attempt: int) -> tuple[str, str]:
    """
    Return (status, detail) for one node visit.

    `status` is one of ok | retry | error and drives the icon the UI shows.
    `detail` is the short human explanation shown beside the label — the part
    that makes the trace worth reading rather than a spinner with extra steps.
    """
    # A node that reports an error is terminal for this turn.
    if out.get("error_message"):
        return "error", str(out["error_message"])[:200]

    if node == "intent_classifier" and out.get("intent_contract"):
        route_text = _ROUTE_PHRASES.get(out.get("route", ""), "")
        relation_text = _RELATION_PHRASES.get(out.get("relation", ""), "")
        return "ok", " ".join(p for p in (route_text, relation_text) if p)

    if node == "previous_result":
        if out.get("route") == "sql_query":
            return "retry", "your previous result can't answer that — running a new query"
        if out.get("route") == "clarification_required":
            return "ok", "there is no previous result I can reuse, so I'll ask"
        return "ok", ""

    if node == "intent_classifier":
        intent = out.get("intent", "")
        return "ok", (
            f"looks like a {intent.replace('_', ' ')} question" if intent else ""
        )

    if node == "table_selector":
        tables = out.get("selected_tables") or []
        if not tables:
            return "error", "no accessible tables matched"
        shown = ", ".join(tables[:3])
        more = f" and {len(tables) - 3} more" if len(tables) > 3 else ""
        return "ok", f"these look most relevant: {shown}{more}"

    if node == "retrieval_sufficiency":
        status = (out.get("retrieval_sufficiency") or {}).get("status")
        if status == "retry":
            return "retry", "checking a wider schema search for missing required objects"
        if out.get("route") == "clarification_required":
            return "ok", "a schema reference needs clarification"
        return "ok", "required schema objects are available"

    if node == "sql_generator":
        # attempt > 1 means a validator or the critic sent it back.
        if attempt > 1:
            return "retry", f"that didn't hold up — rewriting it (take {attempt})"
        return "ok", "drafted the query"

    if node == "syntax_validator":
        err = out.get("syntax_error", "")
        if err:
            return "retry", f"that won't work — {str(err)[:150]}"
        return "ok", "everything checks out"

    if node == "semantic_critic":
        verdict = out.get("critic_verdict", "")
        if verdict == "fail":
            issues = out.get("critic_issues") or []
            return "retry", "; ".join(str(i) for i in issues)[:200] or "issue found"
        if verdict == "pass":
            return "ok", "this answers what you asked"
        # Phase B3 — the re-verification pass over a revised query.
        if verdict == "verified_fix":
            return "ok", "re-checked — the revision fixed the issue"
        if verdict == "fail_final":
            # Surfaced as a warning-toned "ok": the query still runs (the loop
            # is bounded), but the user should know the reviewer still had
            # concerns rather than being told it was approved.
            issues = out.get("critic_issues") or []
            return "ok", ("re-checked — concerns remain: "
                          + "; ".join(str(i) for i in issues))[:200]
        # skipped_simple / skipped_budget / skipped_error — say which, because
        # "not reviewed" and "reviewed and approved" are different claims about
        # how much to trust the answer.
        return "ok", {
            "skipped_simple": "not needed for this query",
            "skipped_budget": "revision limit reached",
            "skipped_error":  "reviewer unavailable",
        }.get(verdict, "")

    if node == "sql_executor":
        err = out.get("execution_error", "")
        if err:
            return "retry", f"the database rejected it — {str(err)[:140]}"
        n = out.get("row_count", 0)
        ms = out.get("exec_ms", 0)
        return "ok", f"got {n} row{'s' if n != 1 else ''} back in {ms} ms"

    if node == "export_tool":
        n = len(out.get("export_artifacts_pending") or [])
        return "ok", f"{n} file{'s' if n != 1 else ''}"

    return "ok", ""


class ReasoningTrace:
    """
    Accumulates node visits across one turn and formats each into a step event.

    Stateful only in the sense of counting visits per node — that count is what
    turns a silent retry cycle into a visible "revision 1", which is the single
    most useful thing the trace conveys.
    """

    def __init__(self) -> None:
        self._visits: dict[str, int] = {}
        self._seq = 0

    def observe(self, node_name: str, node_out: dict[str, Any]) -> dict[str, Any] | None:
        """
        Return a `step` event payload for this node visit, or None if this node
        is not part of the user-facing narrative.
        """
        if node_name == "retrieval_sufficiency" and (
                node_out.get("retrieval_sufficiency") or {}).get("status") == "disabled":
            return None
        label_entry = _STEP_LABELS.get(node_name)
        if label_entry is None:
            return None

        step_id, label = label_entry
        attempt = self._visits.get(node_name, 0) + 1
        self._visits[node_name] = attempt
        self._seq += 1

        status, detail = _describe(node_name, node_out, attempt)
        return {
            "seq":     self._seq,
            "id":      step_id,
            "node":    node_name,
            "label":   label,
            "status":  status,     # ok | retry | error
            "attempt": attempt,    # >1 means this node ran again (a correction)
            "detail":  detail,
        }
