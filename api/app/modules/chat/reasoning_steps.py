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
# no step: internal plumbing (deterministic_gate / export_detector routing, the
# visualization builder) is noise in a reasoning trace, not a reasoning step.
_STEP_LABELS: dict[str, tuple[str, str]] = {
    "intent_classifier": ("understand", "Reading your question"),
    "question_resolver": ("resolve",    "Understanding the complete question"),
    "context_loader":    ("connect",    "Opening the datasource"),
    "table_selector":    ("retrieve",   "Searching the schema for relevant tables"),
    "query_requirements": ("definitions", "Resolving business definitions"),
    "requirements_check": ("requirements", "Checking verified question requirements"),
    "result_judge": ("judge", "Reviewing the result against your question"),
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
    # @schema-exploration mode — answered from the data dictionary, no SQL.
    "schema_exploration": ("explore",   "Reading the data dictionary"),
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
    "follow_up":    "that builds on your last question",
    "correction":   "correcting the previous answer",
    # Pre-intent-v6 labels, kept so a trace rebuilt from an older turn still reads.
    "continuation": "that builds on your last question",
    "refinement":   "that refines your last question",
    "topic_switch": "on a new subject",
}

# `new_topic` carries no phrase of its own: on a first question "on a new
# subject" would be noise. It is shown only when a rule actually detected the
# user CHANGING subject mid-conversation — which intent-v6 records as a note
# rather than as a separate `topic_switch` label.
_SUBJECT_CHANGE_NOTES = frozenset({
    "relation_forced_new_topic_marker",            # "forget that", "switching gears"
    "relation_forced_new_topic_filters_dropped",   # the earlier restriction no longer applies
})


# ── What runs NEXT — so a slow node shows a pending row instead of freezing ──
#
# LangGraph's astream only yields when a node FINISHES, so with no prediction the
# trace sits frozen on the last completed step for the whole of a slow one (SQL
# generation against a cloud reasoning model runs 20-60s) and the UI looks hung.
# The frontend has drawn a predicted row for a while — it just had to GUESS the
# topology from a static map written in a different language from agent/edges.py,
# with nothing keeping the two in sync.
#
# MEASURED CONSEQUENCE (2026-10-07): that map predicted context_loader after the
# classifier UNCONDITIONALLY. On a conversational turn the graph goes
# intent_classifier -> chat_node and context_loader never runs, so the UI spun on
# "Opening the datasource" — a node already ruled out — until chat_node finished.
# Wrong on every non-SQL route: conversational, schema_exploration,
# previous_result_action and clarification_required.
#
# A prediction is still a prediction: a retry cycle sends sql_generator round
# again, and semantic_critic is skipped for a simple query, so this is sometimes
# wrong and that is fine — the real event replaces it the moment it lands. What
# it must never do is name a node the ROUTE has already excluded.
_NEXT_NODE: dict[str, str] = {
    "question_resolver": "context_loader",
    "context_loader":   "table_selector",
    "table_selector":   "query_requirements",
    "query_requirements": "sql_generator",
    "sql_generator":    "safety_validator",
    "safety_validator": "syntax_validator",
    "syntax_validator": "requirements_check",
    "requirements_check": "semantic_critic",
    "semantic_critic":  "sql_executor",
    "sql_executor":     "result_judge",
    "result_judge":     "result_analyzer",
}

# The fork. `route` is decided by the classifier and is on its own node output.
_NEXT_AFTER_CLASSIFIER: dict[str, str] = {
    "sql_query":              "question_resolver",
    "previous_result_action": "previous_result",
    "schema_exploration":     "schema_exploration",
    "conversational":         "chat_node",
    "clarification_required": "chat_node",
}

# previous_result REROUTES rather than continues: route_previous_result() sends
# the turn to the SQL pipeline when the stored rows cannot answer it, and
# otherwise to "done" — including the clarification case, which that node writes
# its own narrative for. So there is exactly one successor worth predicting.
_NEXT_AFTER_PREVIOUS_RESULT: dict[str, str] = {"sql_query": "question_resolver"}


def _next_label(node: str, out: dict[str, Any]) -> str:
    """
    The LABEL of the node expected to run next, or "" when none is.

    "" is the honest answer for a terminal node (result_analyzer, chat_node), for
    an errored one, and for any route with nothing labelled after it — the UI then
    draws no pending row rather than inventing a step past the end of the turn.
    """
    if out.get("error_message"):
        return ""
    route = str(out.get("route") or "")
    if node in {"requirements_check","result_judge"} and (
        out.get('requirements_verdict')=='revise' or out.get('result_judge_verdict')=='revise'
    ):
        return _STEP_LABELS['sql_generator'][1]
    if node == "intent_classifier":
        nxt = _NEXT_AFTER_CLASSIFIER.get(route, "")
    elif node == "question_resolver" and out.get("route") == "clarification_required":
        nxt = "chat_node"
    elif node == "previous_result":
        nxt = _NEXT_AFTER_PREVIOUS_RESULT.get(route, "")
    else:
        nxt = _NEXT_NODE.get(node, "")
    entry = _STEP_LABELS.get(nxt)
    return entry[1] if entry else ""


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

    if node == "question_resolver":
        if out.get("route") == "clarification_required":
            return "error", "Couldn't resolve the follow-up — asking you to clarify"
        return "ok", "Resolved the follow-up" if out.get("followup_resolved") else "Question is self-contained"
    if node == 'requirements_check':
        if out.get('requirements_verdict')=='revise':return 'retry','A verified requirement needs revision'
        return 'ok','No proven violation in the supported checks'
    if node == 'result_judge':
        verdict=out.get('result_judge_verdict')
        if verdict=='revise':return 'retry','Review found concerns; revising the query'
        if verdict in {'unavailable','unchanged','low_score_final','advisory'}:return 'ok','Review concerns remain; see the result warning'
        return 'ok','Result review completed'
    if node == "intent_classifier" and out.get("intent_contract"):
        route_text = _ROUTE_PHRASES.get(out.get("route", ""), "")
        relation_text = _RELATION_PHRASES.get(out.get("relation", ""), "")
        if out.get("relation") == "new_topic" and _SUBJECT_CHANGE_NOTES & set(out.get("intent_notes") or ()):
            relation_text = "on a new subject"
        return "ok", " ".join(p for p in (route_text, relation_text) if p)

    if node == "schema_exploration":
        payload = out.get("schema_exploration") or {}
        tables = payload.get("tables") or []
        if not tables:
            return "ok", "no confident match in the data dictionary"
        names = ", ".join(str(t.get("table_name", "")) for t in tables[:3])
        more = f" and {len(tables) - 3} more" if len(tables) > 3 else ""
        return "ok", f"these tables look relevant: {names}{more} (schema only, no query run)"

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
        if verdict == "advisory":
            caveats = out.get("review_caveats") or []
            why = str(caveats[0].get("why", "")) if caveats else ""
            return "ok", ("Reviewer concern was not confirmed; SQL was not revised on that basis. " + why)[:200]
        # Phase B3 — the re-verification pass over a revised query.
        if verdict == "verified_fix":
            return "ok", "re-checked — the revision fixed the issue"
        if verdict == "fail_final":
            # Surfaced as a warning-toned "ok": the query still runs (the loop
            # is bounded), but the user should know the reviewer still had
            # concerns rather than being told it was approved.
            issues = out.get("critic_issues") or []
            caveats = out.get("review_caveats") or []
            why = str(caveats[0].get("why", "")) if caveats else ""
            return "ok", ("re-checked — concerns remain: "
                          + "; ".join(str(i) for i in issues)
                          + (". " + why if why else ""))[:200]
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
            # The label the UI should show as in-flight until the next real step
            # arrives. "" means "nothing follows" — draw no pending row.
            "next":    _next_label(node_name, node_out),
        }
