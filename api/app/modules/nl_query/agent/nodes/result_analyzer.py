"""
agent/nodes/result_analyzer.py
───────────────────────────────
Generates a plain-English narrative summarising the query result.

Uses LangChain ChatOllama (llama3.1:8b by default — good instruction
following, runs on consumer hardware).

The narrative is non-critical: if LLM generation fails, a safe fallback
message is returned so the user still gets the raw result data.

Prompt strategy
───────────────
- Role: domain-aware financial data analyst
- Shows first 5 rows as a sample (avoids huge context for large result sets)
- Intent-aware: adjusts focus based on the classified intent
  (aggregation → highlight totals; trend → highlight change over time; etc.)

Data-quality caveats (ORBHRM accuracy plan, Phase C1)
─────────────────────────────────────────────────────
Before anything else, the EXECUTED SQL is checked against human-set
data-quality flags (masked / stale / deprecated tables and columns — see
nl_query/data_quality.py). If it touched a flagged object, a caveat is:
  * published structurally as `data_quality_caveats` (graders and the UI never
    parse prose),
  * streamed as the FIRST narrative chunk and prepended to `narrative` — on
    every exit path, including the empty-result and LLM-failure paths, since
    "no rows from a stale table" needs the caveat most of all,
  * given to the narrative model, so it does not describe a masked "average
    base pay of 1" as a real figure.
No flag touched -> no caveat -> behaviour identical to before.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional

import sqlglot
from sqlglot import exp

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import langfuse_tracing
from app.core.config import settings
from app.core.llm_factory import get_chat
from app.modules.nl_query.agent.state import NLQueryState
from app.modules.nl_query.agent.nodes.semantic_critic import render_review_caveat_text
from app.modules.nl_query.data_quality import compute_caveats, render_caveat_text
from app.modules.nl_query.executor import execute_sql
from app.modules.nl_query.sql_validator import _DIALECT_MAP

logger = logging.getLogger(__name__)

_INTENT_FOCUS: dict[str, str] = {
    "aggregation":       "Highlight the key totals, counts, or averages. Note the top/bottom values.",
    "trend_analysis":    "Describe the trend direction and magnitude. Note any significant change points.",
    "comparison":        "Compare the groups directly. State which is higher/lower and by how much.",
    "anomaly_detection": "Flag any values that stand out as unusual. Quantify how far they deviate.",
    "data_retrieval":    "Summarise what was returned. Note the record count and any notable patterns.",
}

# Plain prose, no JSON envelope — this is streamed to the user token-by-token
# (see get_stream_writer() below), so the raw model output must already be
# exactly what the user should see. Mixing in a JSON wrapper would mean
# streaming literal `{"narrative": "` syntax into the chat bubble.
_NARRATIVE_SYSTEM_PROMPT = (
    "You are a concise financial data analyst. Write 2-4 sentences "
    "summarising the SQL query results. Be factual, specific, and mention "
    "key numbers. Do not reproduce the full table. Respond with ONLY the "
    "narrative prose — no preamble, no JSON, no markdown fences. You may "
    "use markdown formatting for emphasis (**bold**).\n"
    # Measured hallucinations, all from rows that contained no such
    # information: "a significant increase compared to previous months" (one
    # month was queried), "nearly half of all absences" (one employee was
    # returned), "the highest single-day attendance" (one day was returned),
    # "no other employees were absent that day" (the query never asked).
    "STATE ONLY WHAT THESE ROWS SHOW. You are seeing the result of ONE query: "
    "you cannot see other periods, other people, or the rest of the table. "
    "Never compare with an unqueried period, never call a value high, low, a "
    "spike, a record or unusual, never give a share of a total that was not "
    "returned, never explain why, and never state that something did NOT "
    "happen unless a row says so.\n"
    # The "0 present days in October 2024" answer: the month had no attendance
    # rows at all, and the model read the 0 as a fact about the person.
    "A count or total of 0 means NO MATCHING RECORDS WERE FOUND. Say exactly "
    "that. Never conclude that the person was absent, that nothing happened, "
    "or that the real value is zero."
)

# A separate, non-streamed, small call — this one-line recap is never shown
# to the user, only stored so a later turn can recall what happened here
# without re-reading the full narrative (see chat/service.py's
# _load_recent_history). Kept as its own call so the narrative above can
# stream as plain text instead of being trapped inside a JSON envelope.
_SUMMARY_SYSTEM_PROMPT = (
    "Respond with ONLY valid JSON, no markdown fences, no prose outside the "
    "JSON, in exactly this shape:\n"
    '{"summary": "..."}\n\n'
    "summary: ONE short sentence (under 15 words) capturing just the key "
    "finding from the narrative below. Don't write \"the query\" or \"the "
    "results\"; state the actual finding, so it stands alone out of context."
)


async def result_analyzer_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """
    LangGraph node — generates the narrative summary.

    Returns narrative: str (never raises; uses fallback on LLM error).
    """
    question  = state.get("question", "")
    sql       = state.get("generated_sql", "")
    columns   = state.get("columns") or []
    rows      = state.get("rows") or []
    row_count = state.get("row_count", 0)
    intent    = state.get("intent", "data_retrieval")
    tenant_id = state["tenant_id"]
    db: AsyncSession = config["configurable"]["db"]

    # Set by visualization_node when the chart the user NAMED was swapped for
    # one the data actually supports. Appended to whichever narrative this node
    # ends up returning — including the empty-result and fallback paths, since
    # a substitution is just as silent there. deterministic_gate already says
    # this on a re-render; without it, the same wording on a FRESH question got
    # a different chart and no explanation.
    note = (state.get("viz_substitution_note") or "").strip()

    def answered(narrative: str, summary: str | None = None) -> dict:
        full = f"{narrative}\n\n{note}" if note else narrative
        if state.get('result_judge_warning'):
            full=state['result_judge_warning']+'\n\n'+full
        # The SUMMARY deliberately omits the note: narrative_summary is what a
        # later turn's history shows the classifier, and "a pie chart does not
        # suit this data" is about rendering, not about what was answered.
        return {"narrative": full, "narrative_summary": summary or narrative}

    # ── Phase C1 — data-quality caveats for the SQL that actually ran ──────
    caveats = await compute_caveats(
        sql=sql,
        engine=(state.get("db_config") or {}).get("engine", "postgresql"),
        datasource_id=state["datasource_id"],
        tenant_id=tenant_id,
        schema_name=state.get("schema_name", ""),
        db=db,
    )
    # Unresolved reviewer concerns (semantic critic, critic_fail_final_action=
    # "warn") are folded into the SAME prefix, after the data-quality caveat,
    # so they inherit its every-exit-path guarantee below. The structured copy
    # stays in state["review_caveats"], as data_quality_caveats does.
    caveat_text = ((state.get('result_judge_warning') or '')+'\n\n' if state.get('result_judge_warning') else '')
    # Each banner is written into the answer only when its display setting is
    # on (both off by default since 2026-11-02 — see config.py). The checks
    # above still ran: `caveats` is still returned as data_quality_caveats on
    # every exit path below, and review_caveats stays in state.
    if settings.narrative_show_data_quality_caveats:
        caveat_text += render_caveat_text(caveats)
    if settings.narrative_show_review_caveats:
        caveat_text += render_review_caveat_text(state.get("review_caveats"))
    writer = get_stream_writer()
    if caveat_text:
        # First chunk, so the warning reaches the user BEFORE any number does.
        writer({"chunk": caveat_text})

    if row_count == 0:
        # An empty result is not evidence that SQL was correct. This exit must
        # retain both data-quality and unresolved-review caveats assembled above.
        # Keep the warning out of narrative_summary used as later chat history.
        empty = await empty_result_message(question, sql, tenant_id=tenant_id, db=db)
        return {
            "narrative": caveat_text + empty,
            "narrative_summary": empty,
            "data_quality_caveats": caveats,
        }

    # A zero aggregate is not an answer until we know the period HAS data —
    # see no_data_for_period() below.
    if is_zero_aggregate(rows):
        missing = await no_data_for_period(sql, state.get("db_config") or {})
        if missing:
            get_stream_writer()({"chunk": missing})
            # The caveat prefix (data-quality + reviewer concerns) applies here
            # too: this exit used to drop it, contradicting this module's
            # "every exit path" contract — and the final `narrative` event
            # replaces the streamed text, so the streamed caveat was lost.
            return {
                "narrative": caveat_text + missing,
                "narrative_summary": missing,
                "data_quality_caveats": caveats,
            }

    focus = _INTENT_FOCUS.get(intent, _INTENT_FOCUS["data_retrieval"])

    user_prompt = (
        f"Question: {question or '(direct SQL execution)'}\n"
        f"SQL: {sql}\n"
        f"{format_result_preview(columns, rows, row_count)}\n\n"
        f"Analysis focus: {focus}\n"
        + (
            # Tell the narrative model too, so its prose does not contradict
            # the caveat shown directly above it — or, with the banner hidden,
            # so it still never states a masked placeholder as a real value.
            "DATA-QUALITY WARNING"
            + (" (already shown to the user above your text)"
               if settings.narrative_show_data_quality_caveats else "")
            + ": "
            + "; ".join(f"{c['object']} is {c['flag'].replace('_', ' ')}" for c in caveats)
            + ". Do NOT present values from these objects as real facts.\n"
            if caveats else ""
        )
        + "Summary:"
    )

    try:
        narrative_llm = await get_chat(
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0.3,
            num_predict=512,
        )

        # Stream the narrative token-by-token onto the "custom" channel —
        # chat/service.py forwards each chunk to the client immediately as a
        # "narrative_chunk" socket event, instead of waiting for this whole
        # node to finish.
        narrative_parts: list[str] = []
        # Names this model call in Langfuse traces (no effect on the request).
        langfuse_tracing.label_next_call("narrative")
        async for chunk in narrative_llm.astream([
            SystemMessage(content=_NARRATIVE_SYSTEM_PROMPT),
            HumanMessage(content=user_prompt),
        ]):
            text = chunk.content if hasattr(chunk, "content") else ""
            if text:
                narrative_parts.append(text)
                writer({"chunk": text})

        narrative = "".join(narrative_parts).strip()
        # Degenerate output is not an exception, so it has to be caught here.
        # The chunks have already streamed by this point - the client shows them
        # live - but chat/service.py's final `narrative` event replaces the
        # streamed text, so the user ends up with the fallback rather than the
        # word `null`. Buffering instead would cost the streaming that makes an
        # answer feel immediate.
        if is_degenerate_narrative(narrative):
            raise ValueError(f"Model returned a degenerate narrative: {narrative[:40]!r}")

        summary = await _generate_summary(narrative, tenant_id=tenant_id, db=db)
        return {
            "narrative": caveat_text + narrative,
            "narrative_summary": summary,
            "data_quality_caveats": caveats,
        }

    except Exception as exc:
        logger.warning("Narrative generation failed: %s", exc)
        # "Query returned 1 rows." is a poor thing to show someone who asked a
        # counting question, and this path now fires for degenerate output as
        # well as for errors - so a single scalar answer states the value.
        fallback = f"Query returned {row_count} rows."
        try:
            if row_count == 1 and len(columns) == 1 and rows:
                first = rows[0]
                value = first[columns[0]] if isinstance(first, dict) else first[0]
                fallback = f"{columns[0]}: {value}"
        except Exception:
            pass
        writer({"chunk": fallback})
        return {
            "narrative": caveat_text + fallback,
            "narrative_summary": fallback,
            "data_quality_caveats": caveats,
        }


# ── The result, written so a small model cannot misread it ────────────────────
#
# The old preview was a header line plus bare pipe-joined values:
#
#     Result: 1 rows total. Showing first 1:
#     Columns: late_arrivals
#     563
#
# Measured, three times in one run, llama3.1:8b answered with the ROW COUNT
# instead of the value: "There was one late arrival in May 2023" (the true
# answer was 563), "One employee was present on 15 May 2023, with a unique
# employee code of 160" (160 WAS the count of employees), "One matching record
# was found, showing 511 employees". A single number under a header is easy to
# mistake for the header's number, so each value now carries its own column
# name and the row count is labelled as bookkeeping.

# Rows shown in full. Measured: asked for one employee's May attendance, the
# result was 31 day-rows, only 5 were shown, and the narrative counted THOSE —
# "2 days marked as 'Present', 3 days marked as 'Holiday'" — against a真 16
# present and 10 holiday. Showing every row of a small result removes the
# guess entirely; above this, counting is refused outright (see below).
_FULL_RESULT_ROWS = 50
_PREVIEW_ROWS = 5


def format_result_preview(columns: list, rows: list, row_count: int) -> str:
    shown = _FULL_RESULT_ROWS if row_count <= _FULL_RESULT_ROWS else _PREVIEW_ROWS
    preview = rows[:shown]
    names = [str(c) for c in columns]
    lines: list[str] = []

    if len(preview) == 1:
        # The single-row case is where the misreads happened: name every value.
        lines.append("The query returned ONE row. Its values are:")
        lines += [f"  {name} = {value}" for name, value in zip(names, preview[0])]
    else:
        lines.append(f"The query returned {row_count} rows"
                     f"{f' (first {len(preview)} shown)' if row_count > len(preview) else ''}:")
        for position, row in enumerate(preview, start=1):
            pairs = ", ".join(f"{name} = {value}" for name, value in zip(names, row))
            lines.append(f"  row {position}: {pairs}")
    lines.append(
        f"({row_count} is how many ROWS came back — it is bookkeeping, never the answer. "
        f"The answer is in the values above.)"
    )
    if row_count > len(preview):
        # The measured failure: 31 day-rows came back, 5 were shown, and the
        # narrative reported "2 days Present, 3 days Holiday" — the counts of
        # the SAMPLE — where the truth was 16 and 10.
        lines.append(
            f"You are seeing {len(preview)} of {row_count} rows. Do NOT count, total or "
            f"take proportions of them: those numbers describe the sample, not the "
            f"result. Describe what the visible rows contain, and say the rest were not "
            f"shown."
        )
    return "\n".join(lines)


# ── Empty results ─────────────────────────────────────────────────────────────
#
# "The query returned no results." answered "who is Rivu?" correctly but
# unhelpfully: the user could not tell whether the name was misspelled, the
# person does not exist, or the question was misunderstood. The reply should
# say WHAT was searched for — "No employee named Rivu was found."
#
# The model phrases it (it can tell an employee lookup from an account lookup
# from the question and the SQL's column names); when the model is unavailable
# a deterministic message still names the searched value, read from the SQL's
# own filter, so an outage never degrades this back to the generic sentence.

_EMPTY_RESULT_SYSTEM_PROMPT = (
    "The database query below returned ZERO rows. In ONE short sentence, tell the "
    "user that nothing was found, naming the kind of record and the value that was "
    'searched for (for example: "No employee named Karim Hossain was found."). Do '
    "not guess reasons, do not suggest that the record exists, and do not mention "
    "SQL. Respond with only that sentence."
)
_EMPTY_RESULT_TIMEOUT_SECONDS = 20
_LIKE_WILDCARDS = re.compile(r"^[%_\s]+|[%_\s]+$")


def searched_values(sql: str) -> list[str]:
    """
    String literals the query FILTERED on (WHERE / HAVING), wildcards stripped.
    `UPPER(name) LIKE '%' || UPPER('Rivu') || '%'` yields ["Rivu"]. Literals in
    the SELECT list or JOIN conditions are ignored — those are lookup codes such
    as 'DG', not something the user searched for.
    """
    try:
        parsed = sqlglot.parse_one(sql or "", read="oracle")
    except Exception:
        return []
    if parsed is None:
        return []
    values: list[str] = []
    for clause in list(parsed.find_all(exp.Where)) + list(parsed.find_all(exp.Having)):
        for lit in clause.find_all(exp.Literal):
            if not lit.is_string:
                continue
            value = _LIKE_WILDCARDS.sub("", lit.this or "")
            if len(value) >= 2 and value not in values:
                values.append(value)
    return values[:3]


def _as_typed_in_question(value: str, question: str) -> str:
    """The value in the user's own casing when it appears in the question."""
    idx = (question or "").lower().find(value.lower())
    return question[idx : idx + len(value)] if idx >= 0 else value


def deterministic_empty_message(question: str, sql: str) -> str:
    values = [_as_typed_in_question(v, question) for v in searched_values(sql)]
    if values:
        shown = " and ".join(f"“{v}”" for v in values)
        return (
            f"No matching records were found for {shown}. Check the spelling, "
            "or try searching with part of the name or value."
        )
    return (
        "No records matched your question. Try widening the filters, or check the "
        "spelling of any names or values."
    )


def _is_usable_empty_message(text: str) -> bool:
    t = (text or "").strip()
    return 10 <= len(t) <= 220 and "\n" not in t and "select" not in t.lower()


async def empty_result_message(question: str, sql: str, *, tenant_id: str, db: AsyncSession) -> str:
    try:
        llm = await get_chat(purpose="narrative", tenant_id=tenant_id, db=db, temperature=0, num_predict=60)
        # Names this model call in Langfuse traces (no effect on the request).
        langfuse_tracing.label_next_call("empty_result_message")
        reply = await asyncio.wait_for(
            llm.ainvoke([
                SystemMessage(content=_EMPTY_RESULT_SYSTEM_PROMPT),
                HumanMessage(content=f"Question: {question}\nSQL: {sql}"),
            ]),
            timeout=_EMPTY_RESULT_TIMEOUT_SECONDS,
        )
        text = str(getattr(reply, "content", "") or "").strip().strip('"')
        if _is_usable_empty_message(text):
            return text
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Empty-result message generation failed (%s) — deterministic fallback.", type(exc).__name__)
    return deterministic_empty_message(question, sql)


# ── Zero aggregates over a period with no data ────────────────────────────────
#
# "How many days was Mahamudul Hasan present in October 2024?" answered "0 days
# — indicating no recorded attendance, a complete absence from work". The real
# story: the attendance table holds nothing at all for October 2024, for any of
# the 340 employees. COUNT(*) returned one row containing 0, so the empty-result
# path above never ran, and a zero was read as a fact about the person.
#
# The check is one extra query, only when the result really is a single all-zero
# aggregate: does the table this query read hold ANY rows in the period the
# query filtered on? If not, the zero means missing data and the reply says so
# instead of reasoning about it.

_COVERAGE_PROBE_TIMEOUT_SECONDS = 15

# A predicate is about TIME when it mentions a date-ish column or a date
# function. Deliberately generous on names (Oracle HR uses PYATNDTE, banking
# schemas use VALUE_DATE / TRN_DT): a false positive only widens the probe,
# while a miss just skips it and the normal narrative runs.
_DATE_NAME_RE = re.compile(r"(DATE|DTE|_DT$|DT_|DAY|MONTH|YEAR|PERIOD|TIME)", re.IGNORECASE)


def is_zero_aggregate(rows: list) -> bool:
    """One row, every value zero or NULL — the shape a count/sum takes when
    nothing matched. A single genuine 0 is indistinguishable from missing data
    without the probe below, which is exactly the problem."""
    if len(rows) != 1:
        return False
    values = [v for v in rows[0] if v is not None]
    return bool(values) and all(isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0 for v in values)


def _is_time_predicate(node: "exp.Expression") -> bool:
    if list(node.find_all(exp.Extract)) or list(node.find_all(exp.Cast)):
        return True
    if any(_DATE_NAME_RE.search(col.name or "") for col in node.find_all(exp.Column)):
        return True
    return any(
        isinstance(fn, (exp.CurrentDate, exp.DateAdd, exp.DateSub, exp.DateTrunc, exp.StrToDate))
        for fn in node.find_all(exp.Func)
    )


def build_coverage_probe(sql: str, dialect: str) -> Optional[str]:
    """
    `SELECT COUNT(CASE WHEN <the query's own time filters> THEN 1 END), COUNT(*)
     FROM <the query's main table>`

    Reuses the generated SQL's own predicates rather than re-deriving a period
    from the question — whatever the model filtered on is what produced the
    zero. Returns None when there is no single main table or no time filter, in
    which case no probe runs.
    """
    try:
        parsed = sqlglot.parse_one(sql or "", read=dialect)
    except Exception:
        return None
    if parsed is None:
        return None
    from_clause = parsed.find(exp.From)
    where = parsed.find(exp.Where)
    if from_clause is None or where is None or not isinstance(from_clause.this, exp.Table):
        return None
    # A join means the zero could come from the join itself, not from missing
    # rows in one table — too ambiguous to report as a coverage gap.
    if list(parsed.find_all(exp.Join)):
        return None

    condition = where.this
    conjuncts = list(condition.flatten()) if isinstance(condition, exp.And) else [condition]
    time_filters = [c for c in conjuncts if _is_time_predicate(c)]
    if not time_filters:
        return None

    combined = time_filters[0].copy()
    for extra in time_filters[1:]:
        combined = exp.And(this=combined, expression=extra.copy())

    in_period = exp.Count(this=exp.Case(ifs=[exp.If(this=combined, true=exp.Literal.number(1))]))
    probe = (
        exp.select(in_period.as_("in_period"), exp.Count(this=exp.Star()).as_("total"))
        .from_(from_clause.this.copy())
    )
    return probe.sql(dialect=dialect)


async def no_data_for_period(sql: str, db_config: dict) -> str:
    """
    The reply to use when the period carries no rows at all, or "" to let the
    normal narrative run (rows exist, so the zero is a real zero).

    Best effort: any failure returns "" — a missing note costs an explanation,
    a failed probe must never cost the answer.
    """
    dialect = _DIALECT_MAP.get(db_config.get("engine", ""), "postgres")
    probe_sql = build_coverage_probe(sql, dialect)
    if not probe_sql:
        return ""
    try:
        result = await asyncio.wait_for(
            execute_sql(db_config, probe_sql, max_rows=1), timeout=_COVERAGE_PROBE_TIMEOUT_SECONDS,
        )
        in_period, total = (result.get("rows") or [[None, None]])[0][:2]
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Coverage probe failed (%s) — reporting the zero as-is.", type(exc).__name__)
        return ""
    if in_period is None or int(in_period) > 0:
        return ""
    logger.info("Zero aggregate with no rows in the filtered period (table holds %s rows overall).", total)
    return (
        "There are no records at all for the period in your question, so this is "
        "missing data rather than a count of zero. Try a period the data covers, "
        "or ask what range is available."
    )


# Output that is technically a string but says nothing.
#
# MEASURED, running the real pipeline: "no I meant April 2023" routed correctly,
# generated correct SQL, executed it - and the narrative model returned the
# literal four-character string "null", which reached the user's screen as the
# word `null`.
#
# The existing guard was `if not narrative: raise`, which catches "" and nothing
# else. A successful call returning garbage is not an exception, so no fallback
# fired. The check has to be on the CONTENT, not on whether the call threw.
_DEGENERATE_NARRATIVES = frozenset({
    "null", "none", "nil", "undefined", "n/a", "na", "nan",
    "{}", "[]", "()", "...", "-", "--", "error", "no data", "no result",
    "no results", "empty", "true", "false",
})


def is_degenerate_narrative(text: str) -> bool:
    """
    True when the model returned something that is not a narrative.

    Three shapes, all observed or adjacent to what was observed:
      * a null-ish token           "null", "none", "n/a"
      * a bare JSON value          "{}", "[...]" - the model answering in the
        wrong format despite the prompt saying no JSON
      * too little to be a summary of anything

    Deliberately conservative about the last one: rejecting a valid-but-terse
    narrative costs the user a generic fallback sentence, while accepting a
    degenerate one puts the word `null` on their screen. So the length rule fires
    only when the text is BOTH very short and fewer than three words.
    """
    t = (text or "").strip().strip('"').strip("'").strip()
    if not t:
        return True
    low = t.lower().rstrip(".!").strip()
    if low in _DEGENERATE_NARRATIVES:
        return True
    if (t.startswith("{") and t.endswith("}")) or (t.startswith("[") and t.endswith("]")):
        return True
    if not any(c.isalpha() for c in t):
        return True
    if len(t) < 20 and len(t.split()) < 3:
        return True
    return False


async def _generate_summary(narrative: str, *, tenant_id: str, db: AsyncSession) -> str:
    """
    Small call for the durable one-line recap (see module docstring above).
    Not streamed to the UI (nothing shown for this one — see module
    docstring), but still consumed via .astream() internally rather than
    .ainvoke(), purely so a cancellation lands somewhere Ollama can actually
    notice — see sql_generator.py's node for the fuller explanation.
    """
    try:
        summary_llm = await get_chat(
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0.2,
            num_predict=64,
            format="json",
        )
        parts: list[str] = []
        # Names this model call in Langfuse traces (no effect on the request).
        langfuse_tracing.label_next_call("narrative_summary")
        async for chunk in summary_llm.astream([
            SystemMessage(content=_SUMMARY_SYSTEM_PROMPT),
            HumanMessage(content=narrative),
        ]):
            text = chunk.content if hasattr(chunk, "content") else ""
            if text:
                parts.append(text)
        parsed = json.loads("".join(parts).strip())
        summary = str(parsed.get("summary", "")).strip()
        return summary or narrative[:150]
    except Exception as exc:
        logger.warning("Summary generation failed: %s", exc)
        return narrative[:150]
