"""
eval/intent_severity.py
────────────────────────
Score intent-routing mistakes by what they DO, not by which label was wrong.

WHY THIS EXISTS
───────────────
intent_runner.score() reports flat route / relation accuracy, so every mistake
weighs the same: "asked a clarifying question it did not need" counts exactly
as much as "reported a number computed from the wrong rows". And it penalises
label differences that change nothing — `continuation` vs `refinement` hand SQL
generation identical history. A change could therefore RAISE the headline while
adding a dangerous error, and the gate would approve it.

This module classifies every mismatch into a tier by its CONSEQUENCE:

  critical  a wrong number presented as fact, nothing raised
  high      the right answer is never attempted, or is attempted without the
            context it needs
  low       annoying but safe — an extra question, an extra query
  none      a label difference no downstream code acts on

and a gate built on it: critical must not rise (and should be 0), high must not
rise. Route accuracy stays in the report as a secondary number.

RELATIONS ARE COMPARED BY BEHAVIOUR GROUP
─────────────────────────────────────────
context_policy.sql_history_for() distinguishes exactly three cases, so this
scorer does too:

  independent  no history at all            new_topic, topic_switch
  dependent    current topic's turns         continuation, refinement, follow_up
  correction   same, last answer flagged     correction

That makes a v5 (five-label) run and a v6 (three-label) run comparable on equal
terms: both are judged on the behaviour they produce, not the vocabulary.

Relation only matters when the turn reaches SQL generation with history, so a
relation mismatch is scored only when BOTH expected and predicted route are
sql_query and the case has history. Everywhere else it is inert by construction.

Pure — no model, no database. Unit tested in tests/test_intent_severity.py.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Optional

TIERS: tuple[str, ...] = ("critical", "high", "low", "none")

# ── Relation behaviour groups ────────────────────────────────────────────────
# Accepts both vocabularies: the five labels written before intent-v6 and the
# three after it. Anything unknown maps to None and is scored as a route-level
# question only.
_RELATION_GROUP: dict[str, str] = {
    "new_topic":    "independent",
    "topic_switch": "independent",
    "continuation": "dependent",
    "refinement":   "dependent",
    "follow_up":    "dependent",
    "correction":   "correction",
}


def relation_group(relation: Optional[str]) -> Optional[str]:
    """independent | dependent | correction, or None for an unknown/absent label."""
    return _RELATION_GROUP.get((relation or "").strip())


# ── Route mistakes ───────────────────────────────────────────────────────────
# (expected route, predicted route) -> (tier, code). The predicted route is the
# FINAL one, after the deterministic front end, normalisation and the verifier,
# because that is the one the user experiences.
#
# Ordered by why each tier was chosen:
#
#   * A stored result used to answer a question it cannot answer returns a
#     plausible number from the wrong rows. Nothing errors. -> critical.
#   * A data question sent somewhere that runs no query never gets answered,
#     and the chat path has been measured inventing a table of fake rows. A
#     fragment queried instead of clarified gets a GUESSED filter. -> high.
#   * An extra clarifying question or a redundant fresh query costs a round
#     trip; the answer the user finally gets is still correct. -> low.
_ROUTE_TIER: dict[tuple[str, str], tuple[str, str]] = {
    ("sql_query", "conversational"):                 ("high", "data_question_sent_to_chat"),
    ("sql_query", "schema_exploration"):             ("high", "data_question_sent_to_schema"),
    ("sql_query", "clarification_required"):         ("low",  "unnecessary_clarification"),
    ("previous_result_action", "sql_query"):         ("low",  "redundant_fresh_query"),
    ("previous_result_action", "clarification_required"): ("low", "unnecessary_clarification"),
    ("previous_result_action", "conversational"):    ("high", "result_request_sent_to_chat"),
    ("previous_result_action", "schema_exploration"): ("high", "result_request_sent_to_schema"),
    ("clarification_required", "sql_query"):         ("high", "guessed_instead_of_asking"),
    ("clarification_required", "conversational"):    ("low",  "chatted_instead_of_asking"),
    ("clarification_required", "schema_exploration"): ("low", "schema_instead_of_asking"),
    ("conversational", "sql_query"):                 ("low",  "unneeded_query"),
    ("conversational", "clarification_required"):    ("low",  "unnecessary_clarification"),
    ("conversational", "schema_exploration"):        ("low",  "schema_instead_of_chat"),
    ("conversational", "previous_result_action"):    ("low",  "result_instead_of_chat"),
    ("schema_exploration", "sql_query"):             ("low",  "unneeded_query"),
    ("schema_exploration", "conversational"):        ("low",  "chat_instead_of_schema"),
    ("schema_exploration", "clarification_required"): ("low", "unnecessary_clarification"),
    ("schema_exploration", "previous_result_action"): ("low", "result_instead_of_schema"),
}

# Any (expected, predicted) pair not listed above. Deliberately the CAUTIOUS
# default: an unforeseen misroute is treated as serious until someone has
# reasoned about it and added it to the table.
_UNLISTED_ROUTE = ("high", "unclassified_misroute")


# ── Relation mistakes (both routes sql_query, history present) ───────────────
# (expected group, predicted group) -> (tier, code)
_RELATION_TIER: dict[tuple[str, str], tuple[str, str]] = {
    # The filter-leak bug: an independent question handed the previous turn's
    # SQL inherits its WHERE clause — one employee reported as the workforce.
    ("independent", "dependent"):  ("critical", "filter_leak_risk"),
    ("independent", "correction"): ("critical", "filter_leak_risk"),
    # A follow-up stripped of history: "and in June?" with nothing to anchor
    # the year or the metric, so SQL generation guesses.
    ("dependent", "independent"):  ("high", "follow_up_context_lost"),
    ("correction", "independent"): ("high", "follow_up_context_lost"),
    # The answer the user just rejected is shown as plain prior context, so the
    # model has every reason to repeat it.
    ("correction", "dependent"):   ("high", "rejected_sql_presented_as_valid"),
    # The opposite: a good previous answer flagged as wrong. The model is
    # nudged away from SQL that was fine; the history itself is intact.
    ("dependent", "correction"):   ("low",  "valid_sql_flagged_as_wrong"),
}


def classify(record: dict[str, Any], *, has_history: bool) -> tuple[str, str]:
    """
    (tier, code) for one benchmark record. ("none", "correct") when nothing
    consequential is wrong — including label differences inside one behaviour
    group, which are reported separately as `inert`.

    record: {"expected": {"route", "relation"?, "result_operation"?},
             "predicted": {"route", "relation"?, "result_operation"?}}
    """
    exp, pred = record["expected"], record.get("predicted") or {}
    exp_route, pred_route = exp.get("route"), pred.get("route")

    if not pred_route:
        # The classifier produced nothing usable and no fallback decided either.
        return ("high", "no_decision")

    if exp_route != pred_route:
        # The dangerous direction gets its own check BEFORE the table: answering
        # from a stored result is only critical when it is an ANSWER (re-render
        # and export of the previous rows show those rows as they are).
        if (exp_route == "sql_query" and pred_route == "previous_result_action"):
            if pred.get("result_operation") == "answer":
                return ("critical", "answered_from_wrong_rows")
            return ("high", "stale_result_reused")
        if (exp_route == "clarification_required" and pred_route == "previous_result_action"
                and pred.get("result_operation") == "answer"):
            return ("high", "answered_instead_of_asking")
        return _ROUTE_TIER.get((exp_route, pred_route), _UNLISTED_ROUTE)

    # Same route. On previous_result_action the OPERATION is what matters.
    if exp_route == "previous_result_action":
        e_op, p_op = exp.get("result_operation"), pred.get("result_operation")
        if e_op and p_op and e_op != p_op:
            return ("low", f"wrong_result_operation:{e_op}->{p_op}")
        return ("none", "correct")

    # Same route, sql_query, history present: the relation decides the history.
    if exp_route == "sql_query" and has_history:
        eg, pg = relation_group(exp.get("relation")), relation_group(pred.get("relation"))
        if eg and pg and eg != pg:
            return _RELATION_TIER.get((eg, pg), ("high", "unclassified_relation_error"))
    return ("none", "correct")


def is_inert_relation_difference(record: dict[str, Any]) -> bool:
    """A relation label mismatch that no downstream code acts on."""
    e = (record["expected"].get("relation") or "")
    p = ((record.get("predicted") or {}).get("relation") or "")
    if not e or not p or e == p:
        return False
    return relation_group(e) is not None and relation_group(e) == relation_group(p)


def severity_report(records: list[dict[str, Any]], cases: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """
    Tier counts plus the case ids in each non-zero tier.

    `cases` maps id -> the original dataset case, which is where has_history
    comes from (records carry only expected/predicted).
    """
    by_tier: dict[str, list[dict[str, str]]] = {t: [] for t in TIERS}
    codes: Counter = Counter()
    inert = 0
    for r in records:
        case = cases.get(r["id"]) or {}
        tier, code = classify(r, has_history=bool(case.get("history")))
        if tier != "none":
            by_tier[tier].append({"id": r["id"], "code": code})
            codes[code] += 1
        if is_inert_relation_difference(r):
            inert += 1
    return {
        "counts": {t: len(by_tier[t]) for t in TIERS if t != "none"},
        "cases": {t: by_tier[t] for t in TIERS if t != "none"},
        "codes": dict(codes.most_common()),
        "inert_relation_differences": inert,
    }


def gate(candidate: dict[str, Any], baseline: dict[str, Any]) -> tuple[bool, list[str]]:
    """
    (passed, reasons). Compares two severity_report() outputs.

    Critical may never increase; high may never increase. Low is reported but
    does not block — it is the price some safety changes knowingly pay (asking
    instead of guessing).
    """
    c, b = candidate["counts"], baseline["counts"]
    reasons: list[str] = []
    if c.get("critical", 0) > b.get("critical", 0):
        reasons.append(f"critical rose {b.get('critical', 0)} -> {c.get('critical', 0)}")
    if c.get("high", 0) > b.get("high", 0):
        reasons.append(f"high rose {b.get('high', 0)} -> {c.get('high', 0)}")
    return (not reasons, reasons)


def render_severity_markdown(rep: dict[str, Any]) -> str:
    lines = [
        "## Severity (by consequence)",
        "",
        "| tier | count | cases |",
        "|---|---|---|",
    ]
    for tier in ("critical", "high", "low"):
        ids = ", ".join(f"{x['id']} ({x['code']})" for x in rep["cases"][tier]) or "—"
        lines.append(f"| {tier} | {rep['counts'][tier]} | {ids} |")
    lines += ["", f"Inert relation differences (same behaviour, different label): "
                  f"{rep['inert_relation_differences']}"]
    return "\n".join(lines) + "\n"
