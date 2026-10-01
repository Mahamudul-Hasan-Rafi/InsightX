"""
agent/nodes/semantic_critic.py
───────────────────────────────
V2 — semantic critic. Runs between syntax_validator and sql_executor and asks
the one question no other gate asks:

    "This SQL is safe and parses. But does it actually answer what was asked?"

WHY THIS EXISTS (grounded in measured failures, not theory)
──────────────────────────────────────────────────────────
Every existing gate checks a property of the SQL in isolation:
  safety_validator  — is it a write?          (DML regex)
  syntax_validator  — does it parse? do the columns exist?  (sqlglot + schema)
  sql_executor      — does the database accept it?          (real execution)

None of them compares the SQL back against the QUESTION. So a query can be
safe, valid, executable — and confidently wrong. Three of the five known
baseline failures are exactly that shape, and all three execute cleanly:

  P13  "how many logs exceeded 1 second"  -> WHERE executionTime > 1000
       (assumed milliseconds; the column's unit is seconds)
  P24  "for each profession ... by count"  -> joined the profession lookup and
       grouped by displayName, and dropped the requested 30-row limit
  P27  "for each upazila, how many unions" -> GROUP BY upazilaCode, upazilaName
       (a finer grain than asked for)

These are NOT retrieval or context-assembly defects. Verified directly: given a
bare two-table schema with no annotations and no InsightX context at all, the
same model still produced P27's `GROUP BY upazilaCode, upazilaName`. So no
amount of better table selection (R1/R2), join pruning (B1/B2/J1) or richer DDL
(B3) can reach them — they need a reviewer that reads the question.

DESIGN CONSTRAINTS
──────────────────
* **Gated, never global.** Running a second LLM call on every query would blow
  the latency budget for the ~simple majority that never needed it. See
  `is_hard_query()` for the provisional gate, which A1 (the planner) is meant
  to supersede in Phase 2.
* **One revision, not a loop.** MAX_CRITIC_RETRIES=1. A critic that can bounce
  a query repeatedly turns a 55s p95 into minutes. One pass captures most of
  the value; the existing syntax/execution retry cycles remain untouched and
  keep their own independent budgets.
* **Fails OPEN.** If the critic errors, times out, or returns unparseable
  output, the SQL proceeds to execution unchanged. A broken reviewer must never
  be able to block a query that would otherwise have succeeded — that would
  convert an accuracy feature into an availability regression.
* **Advisory, never an author.** The critic returns prose issues that are fed
  back to sql_generator. It never rewrites SQL itself, so `sql_generator`
  remains the single author of every statement this system executes
  (implementation spec §2, "insert, never replace").
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.nl_query.sql_validator import dropped_filters
from app.core.llm_factory import get_chat
from app.modules.nl_query.agent.state import MAX_CRITIC_RETRIES, NLQueryState
from app.modules.nl_query.intent.contract import DEPENDENT_RELATIONS
from app.modules.nl_query.result_shape import check_cartesian_join

logger = logging.getLogger(__name__)


# ── Hard-path gate (provisional; superseded by A1's planner in Phase 2) ──────
#
# Chosen from the measured failure set rather than intuition. The three
# semantic failures span all three complexity categories — P13 is classified
# `simple` — so a naive "2+ joins" gate would miss a third of them. What they
# actually share is a GRAIN or AGGREGATION decision, which is precisely where a
# model's freedom to add a column or invent a filter changes the answer.
#
# Queries with no aggregation, no grouping and at most one join have almost no
# room for that class of error: they project rows a human can eyeball. Those
# skip the critic and keep today's latency exactly.
_GROUP_BY_RE = re.compile(r"\bGROUP\s+BY\b", re.IGNORECASE)
_HAVING_RE   = re.compile(r"\bHAVING\b", re.IGNORECASE)
_WINDOW_RE   = re.compile(r"\bOVER\s*\(", re.IGNORECASE)
_JOIN_RE     = re.compile(r"\bJOIN\b", re.IGNORECASE)
_AGG_RE      = re.compile(r"\b(COUNT|SUM|AVG|MIN|MAX|MEDIAN|PERCENTILE_CONT)\s*\(", re.IGNORECASE)
_SUBQUERY_RE = re.compile(r"\(\s*SELECT\b", re.IGNORECASE)


def is_hard_query(sql: str) -> bool:
    """
    Whether this SQL is complex enough to warrant a semantic review.

    Deliberately a cheap regex check on the generated SQL, not an LLM call:
    spending a model round-trip to decide whether to spend a model round-trip
    would defeat the point of gating.
    """
    if not sql or not sql.strip():
        return False
    return bool(
        _GROUP_BY_RE.search(sql)
        or _HAVING_RE.search(sql)
        or _WINDOW_RE.search(sql)
        or _AGG_RE.search(sql)
        or _SUBQUERY_RE.search(sql)
        or len(_JOIN_RE.findall(sql)) >= 2
    )


_CRITIC_PROMPT = """You are reviewing a SQL query against the question it is meant to answer.

QUESTION:
{question}

SQL:
{sql}

SCHEMA CONTEXT (the only tables/columns that exist):
{schema_context}
{glossary}
Check ONLY these seven things. Do not comment on style, formatting, aliases, or
column naming — those never make an answer wrong.

0. MISSING FILTERS — is every restriction the question states present in the
   WHERE clause? Three kinds go missing in practice:
     * a STATE or STATUS word — "present", "absent", "late", "on leave",
       "approved", "active" — which must become a condition on the column
       that records it, not be ignored;
     * a TIME PERIOD — a year, month, quarter or date range, including on a
       "top N" or "who had the most" ranking;
     * a NAMED entity — a person, branch or product the question names.
   A restriction in the question with no matching condition is a defect: the
   query silently answers a broader question and the number looks plausible.

1. GRAIN — does GROUP BY match exactly what the question asked to group by?
   Adding an extra column to GROUP BY (e.g. grouping by both a code and its
   name when only the code was asked for) SPLITS the groups and changes the
   numbers. This is a defect.
2. UNREQUESTED FILTERS — does the SQL add a WHERE condition the question never
   asked for (a status/active/deleted flag, a date restriction)? Filtering rows
   the user wanted included is a defect.
3. UNREQUESTED JOINS — does it join a lookup table purely to show a friendlier
   label, when the question only needed the value already present on the main
   table? Extra joins can drop or duplicate rows.
4. UNITS AND LITERALS — do numeric comparisons match the units implied by the
   question and the column's description? (e.g. "more than 1 second" against a
   column measured in seconds must compare to 1, not 1000.)
5. LIMITS — if the question asked for a specific number of rows ("top 10",
   "first 30"), does the SQL actually limit to that?
6. PLACEHOLDER VALUES — does the SQL select a CONSTANT (0, 1, NULL, 'N/A')
   where the question asked for something computed? A model that cannot find
   the right column sometimes substitutes a literal to make the query valid.
   The result looks fine and is entirely wrong — every row reports the same
   fabricated number. This is the most dangerous defect in this list: report it
   whenever an aggregate the question asked for is not actually computed from a
   column.

Work through this procedure literally before answering:

STEP A. Write down the exact grouping the question asks for. The phrase
        "for each X" means the result has ONE row per X — nothing finer.
STEP B. Read the SQL's GROUP BY. If it contains any column beyond what STEP A
        listed, that is a GRAIN defect — report it. (Adding a descriptive
        name column alongside its code column still counts: the question asked
        for one row per code.)
STEP C. Read every condition in WHERE. For each one, point to the words in the
        question that requested it. Any condition you cannot trace back to the
        question is an UNREQUESTED FILTER defect — report it.
STEP C2. Now go the other way: list every restriction the question states — a
        state/status word, a period, a named entity — and find the condition
        that implements each. Any restriction with no condition is a MISSING
        FILTER defect — report it. A follow-up question ("what about April?")
        inherits the previous turn's restrictions: those must still be there.
STEP D. Check numeric literals against the units in the question and the
        column's description in the schema context.
STEP E. Check that any row limit the question stated is present in the SQL.
STEP F. Check every selected expression the question asked to be COMPUTED is
        actually computed. If the question says "how many"/"count"/"total"/
        "average" and the corresponding column is a bare literal rather than
        COUNT/SUM/AVG over a real column, that is a PLACEHOLDER defect.

Worked examples of the defects you are hunting:

  Q: "for each region, show order count"
  BAD:  SELECT r.code, r.name, COUNT(*) FROM ... GROUP BY r.code, r.name
  WHY:  grain — the question asked for one row per region, GROUP BY has two
        columns. Report it even though the counts may look plausible.

  Q: "show total sales per store"
  BAD:  SELECT ... WHERE UPPER(s.status) = UPPER('A') ...
  WHY:  unrequested filter — nothing in the question asked to exclude
        inactive stores; this silently drops rows the user wanted.

  Q: "how many days was X present in April 2023"  (a present flag column exists)
  BAD:  SELECT COUNT(DISTINCT attendance_date) ... WHERE name LIKE '%X%'
          AND EXTRACT(MONTH FROM attendance_date) = 4
  WHY:  missing filter — "present" was dropped, so this counts every day the
        person has a row, including absences and holidays. Measured: 30
        instead of 18.

  Q: "who had the most absences in 2023"
  BAD:  SELECT employee_code, COUNT(*) ... GROUP BY employee_code
          ORDER BY 2 DESC FETCH FIRST 1 ROWS ONLY
  WHY:  missing filter — no year restriction, so this ranks by lifetime totals
        and reports one as the 2023 figure.

  Q: "how many jobs took longer than 1 minute"  (column documented in minutes)
  BAD:  WHERE duration > 60
  WHY:  units — the column is already in minutes, so the literal must be 1.

  Q: "show the top 20 customers"
  BAD:  SELECT ... ORDER BY total DESC        (no row limit)
  WHY:  limit — the requested 20-row restriction is missing.

  Q: "number of distinct professions per division"
  BAD:  SELECT d.name, 0 AS distinct_professions FROM division d ...
  WHY:  placeholder — the count is a hardcoded literal, not COUNT(DISTINCT ...)
        over a real column. Every row would report zero. If the column needed
        to compute it is not in the schema context above, say so explicitly.

Reply with ONLY a JSON object, no other text:
{{"verdict": "pass" | "fail", "issues": ["short specific problem", ...]}}

Report EVERY defect you find from the seven categories. Do not withhold a
finding because the query "looks reasonable" or because the numbers seem
plausible — a wrong grain or an extra filter produces plausible-looking
numbers that are simply not what was asked for. Only answer "pass" when you
have completed steps A-F (C2 included) and found nothing."""


def _parse_verdict(raw: str) -> tuple[str, list[str]]:
    """
    Extract {verdict, issues} from the model's reply.

    Tolerant by design — a critic whose OUTPUT parsing is brittle would fail
    open constantly and provide no value. Falls back to locating the first
    JSON object in the text, then to a bare keyword scan.
    """
    if not raw or not raw.strip():
        return "pass", []
    text = raw.strip()
    # Strip markdown fences if the model wrapped its JSON.
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.MULTILINE).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if not m:
            # No JSON at all — fail open unless it clearly said "fail". Worth
            # a log regardless of which branch: this means the critic model
            # ignored its own output-format instruction, which is exactly the
            # kind of provider/prompt regression that's otherwise invisible
            # until someone notices the critic never seems to catch anything.
            logger.warning(
                "Semantic critic returned no parseable JSON at all "
                "(reply preview: %r)", text[:150],
            )
            return ("fail", ["critic reported a problem"]) if re.search(
                r'"?verdict"?\s*[:=]\s*"?fail', text, re.IGNORECASE
            ) else ("pass", [])
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            # Looked like it contained a JSON object (matched braces) but
            # still failed to parse — malformed JSON, not merely extra prose
            # around it. A closer miss than the no-JSON-at-all case above,
            # and worth distinguishing in the log for exactly that reason.
            logger.warning(
                "Semantic critic's JSON-like reply failed to parse "
                "(extracted preview: %r)", m.group(0)[:150],
            )
            return "pass", []
    if not isinstance(obj, dict):
        return "pass", []
    verdict = str(obj.get("verdict", "pass")).strip().lower()
    issues = obj.get("issues") or []
    if not isinstance(issues, list):
        issues = [str(issues)]
    issues = [str(i).strip() for i in issues if str(i).strip()]
    # A "fail" with no stated issue is not actionable — sql_generator would get
    # no guidance on what to change, so treat it as a pass rather than burn a
    # retry regenerating blind.
    if verdict != "fail" or not issues:
        return "pass", []
    return "fail", issues


def _sql_dialect(state: NLQueryState) -> str:
    """sqlglot dialect for this datasource; Oracle quoting differs enough to matter."""
    engine = (state.get("db_config") or {}).get("engine", "postgresql")
    return "oracle" if engine == "oracle" else "postgres"


def _previous_turn_sql(state: NLQueryState) -> str:
    """
    The SQL the assistant ran on the most recent PRIOR turn, or "".

    Read from additional_kwargs rather than message content: chat/service.py's
    _load_recent_history deliberately keeps SQL out of content so chat_node
    never echoes it back to the user. Only turns of the CURRENT topic reach
    here, because sql_history_for() already scoped state["messages"].

    Returns "" for an independent turn, which disables the check - a new topic
    has no filters to carry over, and comparing against an unrelated question's
    query would invent a defect.
    """
    if (state.get("relation") or "") not in DEPENDENT_RELATIONS:
        return ""
    for msg in reversed(list(state.get("messages") or [])):
        sql = (getattr(msg, "additional_kwargs", None) or {}).get("sql")
        if sql:
            return str(sql)
    return ""


async def semantic_critic_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """
    LangGraph node. Sets `critic_verdict` and, on failure, `critic_feedback`
    (injected into the next sql_generator prompt) plus an incremented
    `critic_retry_count`.
    """
    db: AsyncSession = config["configurable"]["db"]

    sql       = state.get("generated_sql", "") or ""
    question  = state.get("question", "") or ""
    retries   = state.get("critic_retry_count", 0)

    # Budget exhausted — accept whatever we have and let execution decide.
    if retries >= MAX_CRITIC_RETRIES:
        return {"critic_verdict": "skipped_budget"}

    # ── V1 — deterministic Cartesian check, BEFORE the LLM critic ───────────
    # Runs on every query, not just the hard path: a cross product is a
    # catastrophic error (plausible-looking numbers from unrelated tables) and
    # costs nothing to detect. Placed ahead of the LLM call so an obvious defect
    # never spends a model round-trip, and so it fires even for queries the
    # hard-path gate would skip.
    cartesian = check_cartesian_join(sql)
    if cartesian and retries < MAX_CRITIC_RETRIES:
        logger.info("Cartesian join detected — requesting a rewrite.")
        return {
            "critic_verdict":     "fail",
            "critic_feedback":    (
                "-- A CHECK FOUND A PROBLEM WITH YOUR SQL:\n"
                f"--   * {cartesian}\n"
                "-- Regenerate the query fixing this.\n"
            ),
            "critic_issues":      ["Cartesian join: " + cartesian[:120]],
            "critic_retry_count": retries + 1,
        }

    # ── V2 - deterministic FILTER CARRY-OVER check, also before the LLM ─────
    #
    # MEASURED on a real two-turn conversation:
    #
    #   T1  "How many late arrivals were recorded in May 2023?"
    #       WHERE PYLATEFL = 1 AND EXTRACT(YEAR FROM PYATNDTE) = 2023
    #                          AND EXTRACT(MONTH FROM PYATNDTE) = 5
    #   T2  "and in June?"
    #       WHERE PYLATEFL = 1 AND EXTRACT(MONTH FROM PYATNDTE) = 6   -> 3,916
    #
    # The month moved and the YEAR predicate silently vanished, so it counted
    # every June in the table and the narrative reported it as June's figure.
    # Measured rate: 1 of 6 judgeable refinements, and NON-DETERMINISTIC - the
    # same question kept the year on one run and dropped it on another.
    #
    # Not a context defect: format_conversation_history() renders the previous
    # SQL into the prompt verbatim and sql_history_for() scoped it correctly.
    # The model had the right statement in front of it and dropped a conjunct
    # while editing.
    #
    # Deterministic, and placed beside the Cartesian check rather than inside
    # the LLM critic, for a measured reason: the LLM critic's single most common
    # complaint was literally "MISSING FILTERS", and it was NET HARMFUL (+25
    # points from disabling it) because it guessed from the question text alone.
    # Here both statements exist, so "did this predicate survive?" is arithmetic
    # over two parse trees. It therefore runs even when the LLM critic is off.
    #
    # Keys on the COLUMN, never the value: a refinement is SUPPOSED to change
    # "2023" to "2022". A column that had a predicate and now has none is the
    # defect; a column whose value changed is the feature.
    previous_sql = _previous_turn_sql(state)
    if previous_sql and retries < MAX_CRITIC_RETRIES:
        lost = dropped_filters(previous_sql, sql, question,
                               dialect=_sql_dialect(state))
        if lost:
            logger.info("Filter carry-over: %s dropped on a follow-up - "
                        "requesting a rewrite.", lost)
            return {
                "critic_verdict":  "fail",
                "critic_feedback": (
                    "-- A CHECK FOUND A PROBLEM WITH YOUR SQL:\n"
                    "--   * The previous query filtered on "
                    + "; ".join(lost)
                    + ", and your new query does not.\n"
                    "--     The user did not ask for that filter to be removed, so it\n"
                    "--     must be kept. Change only what the user asked to change.\n"
                    "-- Regenerate the query with that filter restored.\n"
                ),
                "critic_issues":      ["Dropped filter: " + ", ".join(lost)[:120]],
                "critic_retry_count": retries + 1,
            }

    # A/B SWITCH: the LLM critic only.
    #
    # Placed AFTER the deterministic Cartesian check on purpose. That check is
    # free, has never produced a spurious complaint, and catches a failure mode
    # (a cross product returning plausible numbers from unrelated tables) that
    # nothing else detects. Disabling 'the critic' should not disable it.
    #
    # What this DOES skip is the LLM review measured firing on 18 of 20 golden
    # questions with frequently wrong complaints, each 'fail' costing a full
    # regeneration of SQL that may already have been correct.
    if not settings.semantic_critic_enabled:
        return {"critic_verdict": "skipped_disabled"}

    if not is_hard_query(sql):
        # Fast path: the ~simple majority never pays for a second LLM call.
        return {"critic_verdict": "skipped_simple"}

    glossary = state.get("glossary_context", "") or ""
    prompt = _CRITIC_PROMPT.format(
        question=question,
        sql=sql,
        schema_context=(state.get("schema_context", "") or "")[:6000],
        glossary=f"\nBUSINESS TERM DEFINITIONS:\n{glossary}\n" if glossary else "",
    )

    try:
        # Uses the "narrative" purpose deliberately: this is a reading-
        # comprehension judgment, not code generation, and the SQL-specialised
        # model is a poor reviewer of intent.
        llm = await get_chat(
            purpose="narrative",
            tenant_id=state["tenant_id"],
            db=db,
            temperature=0,
            num_predict=500,
            # The critic REASONS — it works through a 5-step procedure over the
            # question, the SQL, and the schema. The global default of "low"
            # (correct for generation, which is grounded by explicit context)
            # leaves it ~7 reasoning tokens, which is why a carefully-structured
            # review prompt had no measurable effect until this was raised.
            reasoning_effort="high",
        )
        reply = await llm.ainvoke([HumanMessage(content=prompt)])
        verdict, issues = _parse_verdict(getattr(reply, "content", "") or "")
    except Exception as exc:
        # FAIL OPEN — see the module docstring. A critic outage must not become
        # a query outage.
        logger.warning("Semantic critic unavailable (%s) — passing SQL through.", exc)
        return {"critic_verdict": "skipped_error"}

    if verdict == "pass":
        logger.info("Semantic critic: pass.")
        return {"critic_verdict": "pass"}

    logger.info(
        "Semantic critic: FAIL (attempt %d/%d) — %s",
        retries + 1, MAX_CRITIC_RETRIES, "; ".join(issues)[:200],
    )
    feedback = (
        "-- A REVIEWER CHECKED YOUR PREVIOUS SQL AGAINST THE QUESTION AND FOUND:\n"
        + "\n".join(f"--   * {i}" for i in issues)
        + "\n-- Regenerate the query fixing ONLY these issues. Do not change\n"
          "-- anything else, and do not add filters, joins, or GROUP BY columns\n"
          "-- that the question did not ask for.\n"
    )
    return {
        "critic_verdict":      "fail",
        "critic_feedback":     feedback,
        "critic_issues":       issues,
        "critic_retry_count":  retries + 1,
    }
