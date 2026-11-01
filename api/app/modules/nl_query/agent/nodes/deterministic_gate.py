"""
agent/nodes/deterministic_gate.py
──────────────────────────────────
The FIRST node of every turn: decides the turns whose outcome is certain from
the message alone, with no model call, so they never pay for classification.

  greeting / assistant introduction / acknowledgement -> conversational
  a clear out-of-domain request                   -> conversational refusal
  a bare reference with no history ("do the same") -> clarification_required
  a request too vague to act on ("show me data")  -> clarification_required
  criticism with nothing actionable ("wrong")     -> clarification_required
  "show that as a pie chart" with a prior result  -> re-rendered here, END

Everything else falls through to export_detector_node and then to the
classifier.

WHY THIS IS ITS OWN NODE
────────────────────────
All of the above used to live inside export_detector_node, together with export
format detection, an LLM "is this export-only?" call and prior-result reloading
— five unrelated jobs under a name describing one of them, at 465 lines. Its own
docstring conceded it "keeps its historical name". The split puts each job in
the node its name describes:

  deterministic_gate  certain decisions from the message alone (this file)
  export_detector     export FORMAT detection + the deterministic export path

The active-mode guard is unchanged: in legacy/shadow mode only the chart
re-render is decided here, exactly as before, so legacy remains a true rollback.

Node NAMES are load-bearing beyond the graph: chat/service.py dispatches socket
events on them and the reasoning trace keys on them (see graph.py).
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.nl_query.agent.nodes.export_detector import (
    _clarify,
    _reuse,
    _unavailable_reason,
    _what_went_wrong,
)
from app.modules.nl_query.agent.state import NLQueryState
from app.modules.nl_query.intent.conversational_gate import (
    classify_conversational,
    domain_blurb,
    domain_rejection_supported,
    is_in_domain,
    trim_blurb_for_reply,
)
from app.modules.nl_query.intent.deterministic import (
    deterministic_conversational,
    is_negative_feedback,
    is_pure_reference,
    is_vague_request,
    strip_schema_exploration_token,
)
from app.modules.nl_query.intent.domain_context import (
    DomainContext, RECORD_REFERENCE, build_domain_context, is_pending_detail_reply,
)
from app.modules.nl_query.visualization_builder import build_visualization
from app.modules.nl_query.viz_request import detect_viz_only_request

logger = logging.getLogger(__name__)


def _domain_needs_reference_resolution(state: NLQueryState, context: DomainContext) -> bool:
    """A domain verdict over an unresolved record reference is provisional.

    This only defers a refusal; it does not pick SQL or resolve an entity. The
    classifier and resolver still distinguish corrections, ambiguity and new
    topics. Topic segmentation prevents unrelated older results enabling this.
    """
    question = state["question"]
    return bool((context.confirmed_turns and RECORD_REFERENCE.search(question))
                or is_pending_detail_reply(question, context))


def _last_assistant_summary(state: NLQueryState) -> str:
    """
    The gist of the assistant's last reply, for the gate's prompt.

    `narrative_summary` rather than the full narrative: the gate only needs to
    know what the user is reacting TO, and a long answer would dominate a prompt
    whose whole point is to be small. Empty on the first turn, which the prompt
    renders as "(none)".
    """
    from langchain_core.messages import AIMessage

    for message in reversed(state.get("messages") or []):
        if isinstance(message, AIMessage):
            kwargs = getattr(message, "additional_kwargs", None) or {}
            return str(kwargs.get("narrative_summary") or message.content or "")[:300]
    return ""


_MAX_BLURB_IN_REPLY = 140


def _out_of_domain_message(blurb: str, profile=None) -> str:
    """
    "Sorry", then what this assistant IS for — the user needs to know whether to
    rephrase or to switch datasource, and a bare refusal tells them neither.

    SHIPPED AND WRONG TWICE, which is why it looks like this:

      1. "…in this source: employee, payroll, …, provident fund, leadershi." —
         a character slice severing the last tag. Fixed by trimming at an item
         boundary.
      2. On EKYC: "…in this source: Static reference data for Bangladesh's
         top-level administrative; Represents the actual bank product/account
         being opened through the." That is the per-table description collage
         the old blurb produced on a datasource with no business_domain tags.
         A user reading it learns nothing about what they CAN ask.

    So the message now prefers the generated datasource profile: one business
    sentence plus the model's own example questions for THIS schema. The example
    questions are the part that makes it actionable — generic shapes ("counts
    and totals", "comparisons over time") describe SQL, not the user's business,
    and hardcoded examples are how "How many face verifications were done this
    month?" ended up on an HR datasource.

    Markdown, because the chat renderer handles `**bold**` and `•` bullets
    (web/lib/utils/markdown.utils.tsx). Returned via `conversational_message`, NOT
    `clarification_question`: the latter is gated by is_usable_question(), whose
    300-character ceiling and "must contain ?" rule exist to contain MODEL
    output and would silently replace this with the generic template.
    """
    summary = (getattr(profile, "summary", "") or "").strip()
    questions = list(getattr(profile, "questions", None) or [])
    subjects = trim_blurb_for_reply(blurb, _MAX_BLURB_IN_REPLY) if blurb else ""

    if not summary and not subjects:
        return ""                      # nothing to say -> the fixed template

    parts = ["Sorry — I can't answer that from this data source.", ""]
    parts.append(f"**What this source holds** — {summary or subjects}")

    if questions:
        parts += ["", "**Try asking**"]
        parts += [f"• **{q.get('topic', '').strip()}** — {q.get('question', '').strip()}"
                  for q in questions if q.get("question")]
    elif subjects and summary:
        # No examples yet (an unprofiled datasource). Naming the subjects is
        # still more use than nothing, and is never wrong the way an invented
        # example question would be.
        parts += ["", f"**Subjects covered** — {subjects}"]

    parts += ["", "What would you like to know?"]
    return "\n".join(parts)


async def deterministic_gate_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """LangGraph node — certain decisions only; {} when nothing here applies."""
    question = state.get("question", "")
    db: AsyncSession = config["configurable"]["db"]
    active = settings.intent_classifier_mode == "active"

    # An explicit product mode must beat every conversational/domain heuristic.
    # The export detector keeps the same check as a compatibility seam for
    # direct callers, but graph turns are decided here first.
    tagged, cleaned = strip_schema_exploration_token(question)
    if tagged:
        return {
            "question": cleaned,
            "intent": "schema_exploration",
            "intent_reason": "deterministic: @schema-exploration token",
            "route": "schema_exploration",
            "intent_source": "deterministic",
            "schema_exploration_mode": True,
            "export_format": "",
            "export_only": False,
        }

    # ── Active mode: decided from the message alone ──────────────────────────
    if active:
        kind = deterministic_conversational(question)
        if kind:
            return {
                "intent":        "conversational",
                "intent_reason": f"deterministic: {kind}",
                "route":         "conversational",
                "intent_source": "deterministic",
                "intent_notes":  [f"deterministic:conversational:{kind}"],
                "intent_escalations": [],
                "export_format": "",
                "export_only":   False,
            }
        if not state.get("messages") and is_pure_reference(question):
            return _clarify("unresolved_reference")
        if is_vague_request(question):
            return _clarify("vague_request")
        if is_negative_feedback(question):
            return _clarify("negative_feedback", question=_what_went_wrong(state))

    # ── A pure chart re-render of the previous result ────────────────────────
    # Needs no SQL, no execution and no narrative: the previous rows are drawn
    # again with the requested chart type and the turn ends here.
    viz_requested = detect_viz_only_request(question)
    if viz_requested:
        outcome = await _reuse(state, db)
        prev = outcome.result
        cols = (prev or {}).get("columns") or []
        rows = (prev or {}).get("rows") or []
        if prev and cols and rows:
            viz = await build_visualization(
                question=question, columns=cols, rows=rows,
                row_count=len(rows),
                tenant_id=state["tenant_id"], db=db,
            )
            actual = (viz or {}).get("vizType", "")
            logger.info(
                "Visualization-only follow-up: re-rendering %d rows as %s (requested %s).",
                len(rows), actual or "?", viz_requested,
            )
            return {
                "viz_only":         True,
                "intent":           "previous_result_action",
                "intent_reason":    "deterministic: chart re-render of the previous result",
                "route":            "previous_result_action",
                "relation":         "follow_up",
                "result_operation": "rerender",
                "intent_source":    "deterministic",
                "intent_notes":     ["deterministic:viz_rerender"],
                "intent_escalations": [],
                "columns":          cols,
                "rows":             rows,
                "row_count":        len(rows),
                "visualization":    viz,
                "narrative": (
                    f"Here is the same result shown as a {actual.replace('_', ' ')}."
                    if actual == viz_requested else
                    f"A {viz_requested.replace('_', ' ')} does not suit this data, "
                    f"so it is shown as a {actual.replace('_', ' ')} instead."
                ),
                "narrative_summary": f"Re-rendered the previous result as a {actual.replace('_', ' ')}.",
                "export_format": "", "export_only": False,
            }
        if active:
            return _clarify(_unavailable_reason(outcome))
        logger.info("Visualization-only phrasing but no reusable prior result — treating as a new question.")

    # ── The small-model gate, AFTER every regex above ────────────────────────
    # The free layer keeps the turns it already decides; the model is only asked
    # about the remainder. See intent/conversational_gate.py for the measured
    # reason it exists ("Very good" reaching SQL generation) and for why NEUTRAL
    # means "undecided, hand it on" rather than "greeting".
    #
    # Active mode only, like every other decision in this node, so legacy stays a
    # true rollback. Fails open by construction: the gate returns NEUTRAL on a
    # timeout or an error, and NEUTRAL falls through exactly as if it were off.
    if active and settings.conversational_gate_enabled:
        label, took_ms = await classify_conversational(
            question=question,
            previous_answer=_last_assistant_summary(state),
            tenant_id=state["tenant_id"],
            db=db,
        )
        logger.info("Conversational gate: %s in %dms.", label, took_ms)
        if label in ("ACK", "PLATFORM"):
            return {
                "intent":        "conversational",
                "intent_reason": "gate: acknowledgement" if label == "ACK" else "gate: platform conversation",
                "route":         "conversational",
                "intent_source": "gate",
                "intent_notes":  ["gate:ack" if label == "ACK" else "gate:platform"],
                "intent_escalations": [],
                "export_format": "",
                "export_only":   False,
            }
        if label == "NEGATIVE":
            # The SAME destination the is_negative_feedback regex produces — a
            # clarification quoting the user's own question back, never a chatty
            # reply from chat_node.
            out = _clarify("negative_feedback", question=_what_went_wrong(state))
            out["intent_source"] = "gate"
            out["intent_notes"] = ["gate:negative"]
            return out
        # ── Is it about THIS datasource? ─────────────────────────────────────
        # A SECOND, separate call, reached only when the first did not divert —
        # so reactions never pay for it. Separate on purpose: folding the
        # datasource description into the prompt above was tried and measurably
        # broke it ("very good" / "exactly" / "that's wrong" all came back
        # DOMAIN, 0/3), because on a 3B whichever class is described most
        # vividly wins. Two small prompts each doing one job is the only shape
        # that has held.
        #
        # SECOND, not first, and that was measured rather than assumed: the
        # reaction gate above passes out-of-domain questions through (DATA 10/10,
        # 0 swallowed), so nothing is hidden from this check, while this check
        # has no opinion about a reaction (DOMAIN 6/6 on both live datasources).
        # Reversing the two costs a ~600 ms call on every reaction and decides
        # nothing extra. See conversational_gate._DOMAIN_PROMPT's comment.
        #
        # MEASURED after the prompt was reframed from "could this database hold
        # it" to "can a query over these tables answer it", on a 20-question
        # probe across two live datasources: 17-19/20 out-of-domain caught, up
        # from 11/20, with 0 of 15 real questions refused either way. The
        # committed, re-runnable version of this is eval/gate_runner.py
        # --domain-only (14/19 caught, 0 refused, stable over three runs); it
        # scores a harder set and is the number to trust.
        if settings.conversational_gate_domain_check:
            from app.modules.nl_query.intent.diagnostics import emit

            domain_context = build_domain_context(state.get("messages") or [])
            emit("domain_context_selection", conversation_context=domain_context.text,
                 confirmed_turns=domain_context.confirmed_turns, pending_turns=domain_context.pending_turns,
                 excluded=domain_context.excluded)
            blurb = await domain_blurb(
                datasource_id=state.get("datasource_id", ""),
                tenant_id=state["tenant_id"],
                schema_name=state.get("schema_name", ""),
                db=db,
            )
            verdict = await is_in_domain(
                # Domain evidence excludes refusals/ambiguity. The reaction
                # gate deliberately keeps its separate latest-reply context.
                question=question, previous_answer="", conversation_context=domain_context.text,
                blurb=blurb, tenant_id=state["tenant_id"], db=db,
            )
            logger.info("Domain check: %s.", verdict or "no judgement")
            # ONLY an explicit OUTSIDE ends the turn. DOMAIN and None fall
            # through, because refusing a real question is far worse than one
            # wasted pipeline run — and an empty blurb (a datasource with no
            # annotations) returns None, which disables the check rather than
            # guessing against nothing.
            if verdict == "OUTSIDE":
                if _domain_needs_reference_resolution(state, domain_context):
                    # A broad subject summary cannot establish absence of a
                    # specific attribute before "his" or a correction has
                    # been connected to the current record. In live testing,
                    # Granite refused blood-group questions at exactly here.
                    from app.modules.nl_query.intent.diagnostics import emit

                    emit("domain_rejection_deferred", question=question,
                         reason="unresolved_data_reference", verdict=verdict, next_edge="classify")
                    logger.info("Domain OUTSIDE deferred — current record reference needs resolution.")
                    return {}
                supported, coverage_reason = await domain_rejection_supported(
                    datasource_id=state.get("datasource_id", ""), tenant_id=state["tenant_id"],
                    schema_name=state.get("schema_name", ""), blurb=blurb, db=db,
                )
                if not supported:
                    # A list of the first twelve descriptions is not a closed
                    # inventory. Let the classifier/resolver/retrieval handle
                    # the request instead of turning absent context into refusal.
                    from app.modules.nl_query.intent.diagnostics import emit

                    logger.info("Domain OUTSIDE deferred (%s) — continuing to the classifier.", coverage_reason)
                    emit("domain_rejection_deferred", question=question, reason=coverage_reason,
                         verdict=verdict, next_edge="classify")
                    return {}
                # Read-only: the profile is written by the indexing path, never
                # on a user's turn. None here simply means a less specific
                # refusal, built from the subject list alone.
                from app.modules.nl_query.datasource_profile import ensure_profile

                profile = await ensure_profile(
                    datasource_id=state.get("datasource_id", ""),
                    tenant_id=state["tenant_id"],
                    schema_name=state.get("schema_name", ""),
                    db=db, allow_generate=False,
                )
                # A clear unsupported request is a conversational refusal,
                # not ambiguity. Compose a grounded draft for the chat model
                # to phrase naturally, and retain it for a model-failure fallback.
                from app.modules.nl_query.intent.clarification import clarification_text

                return {
                    "intent": "conversational",
                    "intent_reason": "gate: out of domain for the selected datasource",
                    "route": "conversational",
                    "intent_source": "gate",
                    "intent_notes": ["gate:out_of_domain"],
                    "intent_escalations": [],
                    "conversational_message": _out_of_domain_message(blurb, profile)
                        or clarification_text(None, "out_of_domain"),
                    "export_format": "",
                    "export_only": False,
                }

        # DATA and NEUTRAL both mean "let the classifier decide", so this turn
        # is NOT decided here and must not stamp provenance — the classifier
        # owns intent_notes for it and would overwrite anything written now
        # (test_intent_provenance.py asserts exactly that). The label is on the
        # logger.info above, which is where a shadow comparison reads it from.

    # Nothing certain: export_detector and then the classifier decide.
    return {}
