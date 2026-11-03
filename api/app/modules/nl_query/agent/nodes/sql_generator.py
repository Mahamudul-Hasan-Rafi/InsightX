"""
agent/nodes/sql_generator.py
─────────────────────────────
Generates a SQL SELECT statement from the assembled schema context.

Pipeline within this node
──────────────────────────
1. Fetch few-shot examples (past correct queries for this datasource/schema).
2. Build CREATE TABLE DDL context from selected tables + annotations.
3. Discover join paths (direct FK relations + Apache AGE multi-hop).
4. Assemble the final LLM prompt (model-specific format: sqlcoder / codellama
   / llama3.1 / generic fallback).
5. Call ChatOllama (sqlcoder:7b by default) — temperature 0 for determinism.
6. Return raw LLM output; syntax/safety validation happen in downstream nodes.

Retry behaviour
───────────────
Two independent retry cycles can send control back here, and both get their
previous error injected into the prompt so the model can self-correct:
  - syntax_validator (retry_count / syntax_error) — grammar mistakes, or a
    hallucinated column/table caught by the pre-execution existence check.
  - sql_executor (exec_retry_count / execution_error) — SQL that parsed fine
    but the REAL database rejected (e.g. a column that doesn't actually
    exist despite being syntactically valid to reference).
Both can theoretically be non-zero across a single request's lifetime, but
in practice only one is ever "active" at a time — syntax_error is cleared
back to "" the moment syntax_validator succeeds, so a later execution retry
never re-injects a stale syntax complaint alongside the fresh DB one.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import langfuse_tracing
from app.core.config import settings
from app.core.llm_factory import get_chat, resolve_model_name
from app.core.clearance import Clearance
from app.core.provider_errors import is_transient_provider_error, provider_error_category
from app.db.models.nl_query import ERROR_KIND_OBJECT_NOT_FOUND, ERROR_KIND_TIMEOUT
from app.modules.nl_query import context_builder
from app.modules.nl_query import code_grounding
from app.modules.nl_query.dialect import load_dialect
from app.modules.nl_query.execution_errors import object_not_found_guidance
from app.modules.nl_query.retrieval_errors import metadata_savepoint, RetrievalIndexUnavailable
from app.modules.nl_query.agent.state import (
    MAX_EXECUTION_RETRIES,
    MAX_SYNTAX_RETRIES,
    NLQueryState,
)
from app.modules.nl_query.intent.context_policy import sql_history_for
from app.modules.nl_query.intent.diagnostics import emit, message_view
from app.modules.nl_query.agent.sql_prompt_contract import generation_messages, system_instructions
from app.modules.nl_query.intent.history import clarification_asked
from app.modules.nl_query.intent.interpretation import history_withheld_reason, request_interpretation
from app.modules.nl_query.knowledge_base.few_shot import fetch_few_shot_examples
from app.modules.nl_query.knowledge_base.known_mistakes import fetch_known_mistakes
from app.modules.nl_query.review_evidence import freeze

logger = logging.getLogger(__name__)


def execution_retry_block(kind: str, error: str, attempt: int, max_attempts: int, engine: str) -> str:
    """
    The prompt block appended after the database rejected the previous attempt.

    Chosen by `kind` (execution_errors.classify_execution_error), because the
    one-size-fits-all block below gave the WRONG advice for two measured cases:

      * timeout — the database ACCEPTED the query; it was merely too slow.
        Telling the model it "invented a column" made it rewrite correct logic
        (and drop business-rule conditions) instead of making it faster. The
        speed guidance is generic SQL practice, not a schema rule: it never
        asks the model to remove a condition, only to evaluate the same
        conditions more cheaply.
      * object_not_found — the plain object-not-found wording, shared with the
        executor's error text so the two never disagree.

    Any other kind ("db_error", "permission", "" for the result-shape check)
    keeps today's block byte-for-byte.
    """
    header = (
        f"\n\n-- PREVIOUS ATTEMPT FAILED WHEN RUN AGAINST THE REAL DATABASE "
        f"(attempt {attempt}/{max_attempts}):\n"
        f"-- Database error: {error}\n"
    )
    from app.modules.nl_query.calendar_grain import PREFIX
    if error.startswith(PREFIX):
        return (f"\n\n-- VERIFIED CALENDAR GRAIN ERROR (attempt {attempt}/{max_attempts}):\n"
                f"-- {error}\n-- Generate a corrected query at one row per working date before SUM.\n")
    if kind == ERROR_KIND_TIMEOUT:
        return header + (
            "-- The database ACCEPTED this query but it ran too long and was stopped.\n"
            "-- Keep the same tables, the same joins and EVERY filter or business-rule\n"
            "-- condition. Never drop a condition to make the query faster. Rewrite it\n"
            "-- for speed instead:\n"
            "--   * restrict the largest table to the requested entities and period\n"
            "--     BEFORE joining or aggregating;\n"
            "--   * compare raw date columns against date ranges instead of wrapping\n"
            "--     the column in a function inside WHERE;\n"
            "--   * pre-aggregate in a subquery or CTE before joining;\n"
            "--   * avoid correlated subqueries over large tables.\n"
            "-- Generate the faster, equivalent query:\n"
        )
    if kind == ERROR_KIND_OBJECT_NOT_FOUND:
        return header + f"-- {object_not_found_guidance(engine)}\n-- Generate a corrected query:\n"
    return header + (
        "-- This SQL was grammatically valid but the database rejected it. "
        "Two distinct possibilities — check BOTH before regenerating:\n"
        "--   1. The column/table was invented and doesn't exist anywhere "
        "in the schema above — do NOT reuse it.\n"
        "--   2. The column IS real but you referenced it on the WRONG "
        "table (a very common mistake, e.g. 'gender' living on the "
        "applicant/customer table, not on a transaction/verification "
        "table). If so, find which table in the schema above actually "
        "has it and ADD A JOIN to that table instead of dropping the "
        "requirement or guessing a different wrong column.\n"
        "-- Generate a corrected query:\n"
    )


async def sql_generator_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    db: AsyncSession = config["configurable"]["db"]

    datasource_id  = state["datasource_id"]
    schema_name    = state["schema_name"]
    tenant_id      = state["tenant_id"]
    question       = state.get("effective_question") or state["question"]
    selected_tables = state.get("selected_tables") or []
    db_config       = state.get("db_config") or {}
    engine          = db_config.get("engine", "postgresql")
    retry_count      = state.get("retry_count", 0)
    prev_error       = state.get("syntax_error", "")
    exec_retry_count = state.get("exec_retry_count", 0)
    prev_exec_error  = state.get("execution_error", "")
    prev_exec_kind   = state.get("execution_error_kind", "")
    empty_result_hint = state.get("empty_result_hint", "")

    if not selected_tables:
        return {
            "generated_sql": "",
            "error_message": "No tables selected — cannot generate SQL.",
        }
    # Part 6 A/B switches (2026-10-18): measure whether these blocks help on a
    # datasource. Off skips the block's database and embedding work entirely.
    if settings.few_shot_enabled:
        few_shot = await fetch_few_shot_examples(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=tenant_id,
            question=question,
            db=db,
            # The manifest the prompt is about to declare. Examples naming
            # tables outside it contradict the "only use these tables" rule in
            # the same prompt, so they are filtered rather than shown.
            selected_tables=selected_tables,
            engine=engine,
            # Tables the QUESTION supports (reranker picks, exact pins,
            # grounded lookups — not retrieval filler). The relevance gate
            # drops an example only when it shares none of these AND its
            # question is dissimilar; empty falls back to the manifest.
            anchor_tables=state.get("rule_trigger_tables") or None,
        )
    else:
        few_shot = ""
        logger.info("Few-shot examples disabled (FEW_SHOT_ENABLED=false) — block skipped.")
    if settings.known_mistakes_enabled:
        known_mistakes = await fetch_known_mistakes(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=tenant_id,
            selected_tables=selected_tables,
            db=db,
            # Used to drop past mistakes that share no topical term with THIS
            # question — the block claims to show mistakes "on a similar
            # question" and nothing was checking that.
            question=question,
            engine=engine,
        )
    else:
        known_mistakes = ""
        logger.info("Known mistakes disabled (KNOWN_MISTAKES_ENABLED=false) — block skipped.")
    # Phase 3 ESCALATION: prune only the FIRST attempt. Any retry sees the
    # full DDL, so a column pruning removed can never cause the same
    # failure twice. syntax_validator makes the IDENTICAL decision from the
    # same any_generation_retry(state), which is what keeps the two sets in
    # parity. That predicate also counts execution / critic / empty-result
    # retries, not only syntax retries (retry_count). The pruning question is
    # the RESOLVED one (effective_question, via `question` above), so a
    # follow-up prunes against the complete request it stands for.
    from app.modules.nl_query.hierarchical_retrieval import (
        any_generation_retry, generation_context_mode, RetrievalOptions,
    )
    _prune_question = question if not any_generation_retry(state) else None
    # Hierarchical retrieval (Phase D): an optional context mode (e.g.
    # "selective") with its column evidence, and graph-first trusted join
    # paths. Both stay empty when those experiments are off, which leaves
    # build_schema_context's arguments exactly as before. context_metrics is
    # filled by build_schema_context and returned for the eval harness.
    context_options: dict[str, Any] = {}
    context_metrics: dict[str, Any] = {}
    mode = generation_context_mode(state)
    if mode:
        context_options.update(context_mode=mode, column_evidence=state.get("column_evidence"),
                               diagnostics=context_metrics)
    if RetrievalOptions.resolve(state.get("retrieval_options")).graph_first:
        context_options["trusted_join_paths"] = state.get("trusted_join_paths") or []

    schema_ctx, join_paths = await context_builder.build_schema_context(
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=tenant_id,
        table_names=selected_tables,
        db=db,
        engine=engine,
        # MUST match what syntax_validator passes to get_known_columns for this
        # same turn. If the two disagree, a cleared caller's legitimate
        # reference to a restricted column is reported as a hallucination.
        clearance=Clearance.from_state(state),
        question=_prune_question,
        **context_options,
    )
    # Relation-aware history (intent/context_policy.py): a new topic or topic
    # switch gets NO prior SQL, a refinement gets only the current topic's
    # turns, and a correction flags the answer being corrected. With no
    # relation (legacy/shadow mode) the history is passed through unchanged.
    messages = state.get("messages") or []
    scoped_messages = sql_history_for(messages, state.get("relation", ""))
    if state.get("followup_resolved"):
        # Entity/filter/period are restored. Earlier requests must not compete
        # with the resolved question or invite re-execution of previous SQL.
        scoped_messages = []
    conversation_history = context_builder.format_conversation_history(
        scoped_messages
    )

    # The previous turn asked the user something and THIS message answers it.
    # The history block alone leaves that to inference — three lines where the
    # last one is a bare fragment ("May 2023") — so the relationship is stated
    # outright. Without it, the model either asks again (the pair loops) or
    # tries to build a query out of the fragment alone.
    asked = clarification_asked(scoped_messages)
    if asked and state["question"]:
        conversation_history = (
            f"{conversation_history}\n" if conversation_history else ""
        ) + (
            f"[The assistant asked the user: {asked}]\n"
            f"[The user answered: {state['question']}]\n"
            f"Answer the user's EARLIER question, using this answer to fill in "
            f"what was missing. The answer on its own is not the question."
        )

    # Resolve the effective SQL model name for THIS tenant right now — used
    # for model-specific prompt formatting (sqlcoder/qwen/llama3.x heuristics
    # in build_sql_prompt). Cloud models fall through to the generic path.
    effective_sql_model = await resolve_model_name(
        purpose="sql", tenant_id=tenant_id, db=db,
    )
    # Curated, per-datasource instructions (Alembic 0025). Fail-open: a
    # datasource with no reviewed dialect, or an unreachable metadata read,
    # yields empty strings and the engine defaults apply unchanged.
    dialect = await load_dialect(
        datasource_id=str(datasource_id),
        schema_name=schema_name,
        tenant_id=tenant_id,
        db=db,
    )
    # Layout for THIS call. The eval harness may override per run via state so
    # one process can measure every variant; nothing user-facing can set it.
    layout = state.get("sql_prompt_layout") or settings.sql_prompt_layout

    # Every input build_sql_prompt needs, held in ONE dict so every prompt this
    # node builds is built from identical arguments: the first attempt, the
    # v2-layout rebuild and the non-streamed recovery below (_assemble_prompt).
    # Building any of them from a hand-copied argument list would let one path
    # silently lose a block the others carry.
    prompt_arguments = {
        "question": question,
        "schema_name": schema_name,
        "schema_context": schema_ctx,
        "join_paths": join_paths,
        "sql_model": effective_sql_model,
        "engine": engine,
        "conversation_history": conversation_history,
        # Curated per-datasource dialect (load_dialect above): the engine's
        # syntax notes and the reviewed business rules. Both "" for a
        # datasource with no reviewed dialect, leaving the engine defaults.
        "dialect_syntax": dialect.syntax,
        "dialect_rules": dialect.business_rules,
        # Value grounding (ORBHRM plan B1/B2), computed once by
        # table_selector_node. Both are "" for a datasource with no declared
        # lookup sources / bound glossary terms, which leaves the prompt
        # byte-identical to before.
        "code_domain_context": state.get("code_domain_context", "") or "",
        "resolved_terms_context": state.get("resolved_terms_context", "") or "",
        # Datasource query rules (table_selector_node). Part of
        # prompt_arguments, so EVERY prompt this node builds carries it: the
        # first attempt, every syntax / execution / critic retry (each re-runs
        # this node from state) and the non-streamed recovery below (which
        # rebuilds from these same arguments). "" when no rule applies.
        "query_rules_context": state.get("query_rules_context", "") or "",
    }
    # Keep annotation provenance and verified requirements on EVERY generation
    # path, including layout rebuilding and nonstreamed recovery.
    from app.modules.nl_query.retrieval_semantics import render_semantic_contract
    definition_blocks=[state.get('definitions_context') or '',
                       render_semantic_contract(state.get('answer_requirements') or {})]
    if state.get('query_as_of'):
        definition_blocks.insert(0,'### Request reference clock\nUTC: '+state['query_as_of']+
            '\nResolve relative calendar periods using this reference, applying any explicit datasource timezone convention. '
            'Do not copy dates from historical examples.')
    prompt_arguments['query_rules_context']='\n\n'.join(filter(None,
        [prompt_arguments['query_rules_context'],*definition_blocks]))
    base_prompt = context_builder.build_sql_prompt(**prompt_arguments)
    prompt = base_prompt
    # M3 code-domain grounding - what the code columns' VALUES are.
    #
    # Prepended BEFORE few_shot/known_mistakes/glossary so it ends up
    # CLOSEST to the DDL and the question. Deliberate: this block is about
    # the very columns rendered below it, while the three blocks above it
    # are general guidance.
    #
    # Unlike DDL column pruning this ADDS information rather than removing
    # it, so it applies on retries too - there is no "a retry sees the full
    # context" escalation to honour, because nothing was withheld.
    #
    # Returns "" when the feature is off or nothing grounded, which is the
    # common case today, leaving the prompt byte-identical to before.
    grounding = await code_grounding.grounding_for_question(
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=tenant_id,
        question=question,
        selected_tables=selected_tables,
        db=db,
    )
    if grounding:
        prompt = grounding + "\n\n" + prompt

    if few_shot:
        prompt = few_shot + "\n\n" + prompt
    if known_mistakes:
        prompt = known_mistakes + "\n\n" + prompt
    # M8 — glossary terms the user explicitly attached via the "@" picker.
    # Placed closest to the actual question (last thing prepended) so it's
    # the most prominent context immediately before the SQL prompt itself —
    # these are terms the user went out of their way to disambiguate, which
    # deserves more weight than the automatically-retrieved few-shot/
    # known-mistakes blocks above.
    glossary_ctx = state.get("glossary_context", "")
    if glossary_ctx:
        prompt = glossary_ctx + "\n\n" + prompt

    # Capture the composed blocks by their construction boundaries. An internal
    # retry can rebuild schema/join content without replacing coincidentally
    # identical text in examples, grounding or the user's question.
    prompt_prefix = prompt[:len(prompt) - len(base_prompt)]

    # Part 0 — everything appended from here on until the critic block is a
    # retry/error block; measured as one figure for the composition record.
    len_before_retry_blocks = len(prompt)
    # Inject previous error on retry so the model can self-correct
    if retry_count > 0 and prev_error:
        prompt = (
            prompt.rstrip()
            + f"\n\n-- PREVIOUS ATTEMPT FAILED (attempt {retry_count}/{MAX_SYNTAX_RETRIES}):\n"
            f"-- Error: {prev_error}\n"
            "-- Generate a corrected SQL query that avoids this error:\n"
        )
        logger.info(
            "SQL retry %d/%d for: %.80s | error: %s",
            retry_count, MAX_SYNTAX_RETRIES, question, prev_error[:120],
        )
    # A join that matched nothing (sql_executor.empty_join_hint). Distinct
    # from the two blocks above: nothing FAILED here — the SQL was valid and
    # the database accepted it — so the model is told what is suspicious, not
    # what is broken.
    if empty_result_hint:
        prompt = (
            prompt.rstrip()
            + "\n\n-- PREVIOUS ATTEMPT RETURNED NO ROWS:\n"
            + f"-- {empty_result_hint}\n"
            + "-- Generate a corrected query. If you conclude the join was "
              "right and the data really is empty, return the same query "
              "unchanged.\n"
        )
        logger.info("Regenerating after an empty joined result for: %.80s", question)
    if exec_retry_count > 0 and prev_exec_error:
        # Kind-specific advice — see execution_retry_block(). The default
        # ("db_error", "permission", or "" for the result-shape check) is
        # today's block unchanged.
        prompt = prompt.rstrip() + execution_retry_block(
            prev_exec_kind, prev_exec_error, exec_retry_count, MAX_EXECUTION_RETRIES, engine,
        )
        logger.info(
            "SQL exec-retry %d/%d (%s) for: %.80s | db error: %s",
            exec_retry_count, MAX_EXECUTION_RETRIES, prev_exec_kind or "unclassified",
            question, prev_exec_error[:120],
        )
    # V2 — semantic critic feedback. Appended LAST so it is the final thing the
    # model reads before generating: these are concrete, named defects a
    # reviewer found in the immediately-preceding attempt, which deserves more
    # weight than the retrieved few-shot/known-mistakes blocks above.
    #
    # Note this is deliberately additive to the prompt and does NOT bypass or
    # replace any part of generation — sql_generator remains the sole author of
    # every statement this system executes.
    retry_chars = max(0, len(prompt) - len_before_retry_blocks)
    critic_feedback = state.get("critic_feedback", "")
    critic_chars = 0
    if critic_feedback:
        before_critic = len(prompt)
        prompt = prompt.rstrip() + "\n\n" + critic_feedback
        critic_chars = max(0, len(prompt) - before_critic)
        logger.info("Regenerating SQL with semantic-critic feedback.")
    for name in ('requirements_feedback','result_judge_feedback'):
        if state.get(name):prompt=prompt.rstrip()+'\n\n'+state[name]
    prompt_suffix = prompt[len(prompt_prefix) + len(base_prompt):]

    def _assemble_prompt() -> str:
        """
        The full prompt for THIS call's layout, built from the CURRENT
        prompt_arguments plus the prepended blocks (prompt_prefix's parts) and
        the appended retry/critic text (prompt_suffix). Used by the v2-layout
        rebuild below and by the non-streamed recovery, which may first swap
        the schema/join context in prompt_arguments — so both paths always
        produce the same layout from the same inputs.

        legacy: prefix + base + suffix, i.e. exactly how `prompt` was composed
                above (and how the recovery path rebuilt it before layouts).
        v2:     every block is handed to build_sql_prompt so the registry
                decides where each goes. The retry/critic text is
                prompt_suffix — the exact characters the appends added, in
                their order. (Slicing it as prompt[len(base_prompt):] would be
                wrong whenever a block was PREPENDED, which is the common case
                once few-shot examples exist.)
        """
        if layout == "legacy":
            return (prompt_prefix
                    + context_builder.build_sql_prompt(**prompt_arguments)
                    + prompt_suffix)
        return context_builder.build_sql_prompt(
            **prompt_arguments,
            layout=layout,
            grounding=grounding,
            glossary=glossary_ctx,
            few_shot=few_shot,
            known_mistakes=known_mistakes,
            retry_blocks=prompt_suffix.strip(),
        )

    # ── v2 layouts: rebuild with the blocks placed by the registry ──────────
    #
    # Everything above ran unchanged, so `legacy` is byte-identical to the
    # pre-refactor prompt by CONSTRUCTION rather than by a fixture that might
    # be wrong. For a v2 layout that work is discarded and the prompt is built
    # once more, this time handing every block to build_sql_prompt so the
    # registry decides where each one goes. It is built from prompt_arguments,
    # so a v2 layout carries the same value grounding, resolved terms, query
    # rules and dialect blocks as legacy does.
    #
    # Building twice costs a few string formats on a path that is about to
    # spend seconds in an LLM call. Paying that to keep the control arm
    # provably untouched is the right trade for an experiment whose entire
    # value rests on the control being honest.
    if layout != "legacy":
        prompt = _assemble_prompt()

    # ── Prompt composition (observability only, nothing branches on it) ──────
    #
    # Part 0 (2026-10-18). First attempts measured 87-109k characters and every
    # regeneration 134-161k, with nothing logging how those characters split
    # between blocks; until this existed the only recorded figure was the
    # total, so a change that moved thousands of characters from one block to
    # another was invisible in every scorecard and every captured trace. Each
    # figure comes from the block value this node already holds (no re-parse of
    # the prompt). Measured AFTER the layout rebuild, so `total` is what the
    # model actually receives.
    #
    # `base` is build_sql_prompt's own legacy output (role, task, schema,
    # joins, dialect notes, datasource rules, RULES, history, answer) measured
    # BEFORE the prepends and appends around it, which is what makes the
    # arithmetic check meaningful under legacy: the parts add up to the whole.
    prompt_composition = {
        "system": len(system_instructions(engine)) if layout == "context_v3" else 0,
        "schema":         len(schema_ctx or ""),
        "joins":          len(context_builder.render_join_block(join_paths, schema_name, engine)),
        "rules":          len(prompt_arguments.get("query_rules_context") or ""),
        "dialect":        (len(prompt_arguments.get("dialect_syntax") or "")
                           + len(prompt_arguments.get("dialect_rules") or "")),
        "grounding":      (len(prompt_arguments.get("code_domain_context") or "")
                           + len(prompt_arguments.get("resolved_terms_context") or "")
                           + len(grounding or "")),
        "few_shot":       len(few_shot or ""),
        "known_mistakes": len(known_mistakes or ""),
        "glossary":       len(glossary_ctx or ""),
        "history":        len(conversation_history or ""),
        "retry":          retry_chars,
        "critic":         critic_chars,
        "base":           len(base_prompt or ""),
        "total":          len(prompt),
        "context_mode":   mode or "full",
        "selected_tables": len(selected_tables),
    }
    # The layout that ordered those blocks.
    prompt_layout = layout
    logger.info("Prompt composition (%s): %s", prompt_layout, prompt_composition)

    emit("sql_context", route=state.get("route"), relation=state.get("relation"),
         previous_filters=(state.get("intent_contract") or {}).get("previous_filters"),
         input_history_count=len(messages), included_history_count=len(scoped_messages),
         included_history=message_view(scoped_messages), assembled_history=conversation_history,
         clarification_asked=asked, selected_tables=selected_tables,
         model=effective_sql_model, retry_count=retry_count, exec_retry_count=exec_retry_count,
         prompt=prompt, prompt_chars=len(prompt), schema_chars=len(schema_ctx),
         context_components={"grounding": bool(grounding), "few_shot": bool(few_shot),
                             "known_mistakes": bool(known_mistakes), "glossary": bool(glossary_ctx)})

    # M9 — LLM factory picks Ollama or OpenRouter (ChatOllama or ChatOpenAI)
    # based on this tenant's `provider_sql`. Streaming/tool-binding/cancel
    # semantics are identical to the pre-M9 inline ChatOllama construction.
    # Anchored to a leading newline (not bare "###"/"---") — the prompt
    # itself is built out of "### Task" / "### Database Schema" / etc.
    # section headers ending in "### Answer\n", so a bare "###" stop token
    # can fire on the VERY FIRST tokens the model emits if it continues that
    # heading pattern instead of writing SQL, producing an empty completion
    # before any real content is generated (observed as "No SQL was
    # generated." downstream in safety_validator.py). Requiring a preceding
    # newline still cuts off a runaway response that trails into a
    # hallucinated new section, just not before it's written anything.
    llm = await get_chat(
        purpose="sql",
        tenant_id=tenant_id,
        db=db,
        temperature=0,
        num_predict=1024,
        stop=["\n###", "\n---", "\n\n\n"],
    )

    # A1 — log the temperature the built client ACTUALLY carries, not the
    # literal passed above. Both ChatOllama and ChatOpenAI expose it as
    # `.temperature`. Note this proves what we SENT, not what the provider
    # honoured: some OpenRouter-hosted models floor or ignore temperature, which
    # is why the eval harness measures determinism empirically (per-case flip
    # counts under --repeat) instead of trusting this value.
    effective_temperature = getattr(llm, "temperature", None)
    logger.info(
        "Generating SQL via %s (retry=%d, temperature=%s, client=%s): %.80s",
        effective_sql_model, retry_count, effective_temperature,
        type(llm).__name__, question,
    )

    # Streamed (not .ainvoke()) even though no token is surfaced to the UI —
    # a non-streaming Ollama call only writes its response back at the very
    # end, so if the caller's asyncio.Task is cancelled mid-generation (the
    # chat "Stop" button), Ollama has no chance to notice the client
    # disconnected until it's already finished the whole response. Streaming
    # writes each chunk as it's generated, so a broken connection is caught
    # much sooner — not a 100% guarantee (depends on the Ollama version),
    # but the best available mechanism. See socket_handlers.py's
    # cancel_message / chat/service.py's CancelledError handling.
    parts: list[str] = []
    chunk_count = 0
    reasoning_chars = 0
    finish_reason = ""
    usage: dict[str, Any] = {}
    # Set when the stream died on a TRANSIENT provider error (see below). It
    # changes one thing downstream: if the single non-streamed retry also
    # raises, that error is re-raised instead of being swallowed into an empty
    # completion — so a provider outage costs one retry, never a loop.
    stream_error: Exception | None = None

    # ── Transient provider errors mid-stream ─────────────────────────────────
    # The loop below used to be unguarded: any provider fault while streaming
    # ended the whole turn. Measured on ORBHRM — a retry generation died with
    # OpenRouter's "Upstream idle timeout exceeded". A TRANSIENT fault (idle
    # timeout, HTTP 429/502/503/504, connection reset — app/core/
    # provider_errors.py) now falls into the non-streamed recovery that
    # already existed for empty streams: exactly one extra call. Anything else
    # is re-raised immediately, exactly as before; retrying a bad request or an
    # auth failure would only double the latency of a certain failure.
    # Langfuse: name this generation and attach how its prompt was assembled —
    # the per-section sizes (the template "variables": schema, joins, rules,
    # dialect, grounding, few-shot, known mistakes, glossary, history, retry and
    # critic feedback) beside the exact system/user messages the trace records.
    # No effect on the request.
    # request_interpretation / history_withheld (2026-10-29): stored with the
    # captured prompt so it says WHICH request this was (raw or rewritten,
    # relation, follow-up resolution) and why history is absent when it is.
    langfuse_tracing.label_next_call(
        "sql_generation", streamed=True, prompt_layout=layout,
        prompt_composition=prompt_composition, selected_tables=selected_tables,
        retry_count=retry_count, exec_retry_count=exec_retry_count,
        critic_feedback_present=bool(state.get("critic_feedback")),
        request_interpretation=request_interpretation(state),
        history_withheld=history_withheld_reason(state, len(conversation_history)))
    try:
        async for chunk in llm.astream(generation_messages(prompt, engine) if layout == "context_v3" else [HumanMessage(content=prompt)]):
            chunk_count += 1
            text = chunk.content if hasattr(chunk, "content") else ""
            if text:
                parts.append(text)

            # ── Empty-output diagnostics ────────────────────────────────────
            # Reasoning models split their output across two channels: the visible
            # answer (`content`) and hidden chain-of-thought. LangChain surfaces the
            # latter in additional_kwargs/response_metadata rather than `.content`,
            # so a run that reasons but never commits to an answer looks identical
            # to a dead stream from `.content` alone. Capturing both is what makes
            # an empty completion diagnosable instead of a mystery — this class of
            # bug cost several speculative fixes before it was instrumented.
            meta = getattr(chunk, "response_metadata", None) or {}
            if meta.get("finish_reason"):
                finish_reason = meta["finish_reason"]
            if meta.get("token_usage"):
                usage = meta["token_usage"]
            extra = getattr(chunk, "additional_kwargs", None) or {}
            r = extra.get("reasoning") or extra.get("reasoning_content") or ""
            if isinstance(r, str):
                reasoning_chars += len(r)
    except Exception as exc:
        if not is_transient_provider_error(exc):
            raise
        stream_error = exc
        # Class + category only: provider exception strings can carry request
        # data (see the matching note on the non-streamed retry below).
        logger.warning(
            "Streamed SQL generation hit a transient provider error (%s, %s) — "
            "retrying once non-streamed.",
            type(exc).__name__, provider_error_category(exc),
        )
        # Whatever arrived before the stream broke is an unfinished statement;
        # it is discarded, never executed.
        parts = []

    raw_output: str = "".join(parts).strip()

    # ── Self-heal an empty stream, in place ─────────────────────────────────
    # An empty completion used to cost a FULL graph retry: safety_validator
    # fails, control returns to this node, and the entire prompt (~25k chars)
    # is rebuilt and re-sent — tens of seconds of user-visible latency, twice,
    # before the third attempt happens to succeed.
    #
    # Streaming is what this node uses so a cancelled client is noticed early
    # (see the comment above), but it is also the fragile path: an upstream
    # provider that ends the stream without ever emitting a content delta
    # yields nothing, while the same request non-streamed returns fine.
    #
    # So before surrendering the turn to the retry machinery, re-issue ONCE
    # non-streamed. It costs one extra call only on the failure path, is
    # dramatically cheaper than a full node re-entry, and converts the most
    # common user-visible failure into an invisible hiccup. If it also comes
    # back empty, we fall through to the existing retry cycle unchanged — this
    # adds a recovery path, it never removes one.
    #
    # The same single retry also serves a stream that died on a TRANSIENT
    # provider error (stream_error, above).
    if not raw_output:
        if stream_error is None:
            logger.warning(
                "Empty streamed completion (prompt %d chars, %d chunks, finish=%r) "
                "— retrying once non-streamed before falling back to a graph retry.",
                len(prompt), chunk_count, finish_reason,
            )
        try:
            if mode == "selective":
                # The in-node nonstreamed retry is a generation retry too.
                # Preserve all authorized columns and enrich their full detail,
                # using the same model, history, grounding and guidance blocks.
                async with metadata_savepoint(db):
                    schema_ctx, join_paths = await context_builder.build_schema_context(
                        datasource_id=datasource_id, schema_name=schema_name,
                        tenant_id=tenant_id, table_names=selected_tables, db=db,
                        engine=engine, clearance=Clearance.from_state(state), question=None,
                        **{**context_options, "context_mode": "full"},
                    )
                prompt_arguments.update(schema_context=schema_ctx, join_paths=join_paths)
                # Same layout as the attempt that failed (legacy or v2).
                prompt = _assemble_prompt()
                context_metrics["detail_escalation_reason"] = "empty_stream"
            langfuse_tracing.label_next_call(
                "sql_generation (non-streamed recovery)", streamed=False,
                prompt_layout=layout, prompt_composition=prompt_composition,
                recovery_reason=context_metrics.get("detail_escalation_reason"),
                request_interpretation=request_interpretation(state),
                history_withheld=history_withheld_reason(state, len(conversation_history)))
            resp = await llm.ainvoke(generation_messages(prompt, engine) if layout == "context_v3" else [HumanMessage(content=prompt)])
            raw_output = (getattr(resp, "content", "") or "").strip()
            if raw_output:
                logger.info(
                    "Non-streamed retry recovered %d chars — turn saved without "
                    "a graph retry.", len(raw_output),
                )
        except RetrievalIndexUnavailable:
            return {"generated_sql": "", "schema_context": schema_ctx,
                    "error_message": "Full authorized schema context is temporarily unavailable.",
                    "context_metrics": context_metrics}
        except Exception as exc:
            if stream_error is not None:
                # The stream already failed transiently and this WAS the one
                # retry. Surface the provider failure — swallowing it here would
                # turn it into an empty completion and a graph-level retry loop.
                logger.warning(
                    "Non-streamed retry after a transient stream error also failed (%s, %s).",
                    type(exc).__name__, provider_error_category(exc),
                )
                raise
            # Provider/driver exception strings can contain request data or
            # connection parameters. The exception class is enough here.
            logger.warning("Non-streamed retry failed (%s).", type(exc).__name__)

    if not raw_output:
        # WARNING, not DEBUG: this is the failure the user actually experiences
        # (a retry cycle, tens of seconds of extra latency, sometimes a dead
        # turn). It must be visible in default production logs with enough
        # context to attribute the cause without a reproduction.
        logger.warning(
            "EMPTY SQL COMPLETION — model=%s attempt=%d prompt_chars=%d "
            "chunks=%d reasoning_chars=%d finish_reason=%r usage=%s tables=%d",
            effective_sql_model, retry_count + 1, len(prompt), chunk_count,
            reasoning_chars, finish_reason, usage, len(selected_tables),
        )
    else:
        logger.info(
            "SQL generated — %d chars in %d chunks (prompt %d chars, finish=%r).",
            len(raw_output), chunk_count, len(prompt), finish_reason,
        )

    logger.debug("Raw SQL output (first 300): %s", raw_output[:300])
    # Build from the FINAL local variables: selective non-streamed recovery may
    # have escalated schema/join detail after the first model call. No reviewer
    # refetches examples/rules or reconstructs an earlier generation attempt.
    generation_evidence = freeze(state, raw_output, {
        "question": question, "schema": schema_ctx,
        "joins": context_builder.render_join_block(join_paths, schema_name, engine),
        "dialect_syntax": dialect.syntax, "dialect_rules": dialect.business_rules,
        "query_rules": prompt_arguments.get("query_rules_context") or "",
        "code_domains": prompt_arguments.get("code_domain_context") or "",
        "resolved_terms": prompt_arguments.get("resolved_terms_context") or "",
        "grounding": grounding, "glossary": glossary_ctx, "few_shot": few_shot,
        "known_mistakes": known_mistakes, "history": conversation_history,
        "retry": prompt_suffix.strip(),
        "generation_contract": system_instructions(engine) if layout == "context_v3" else "",
    }, engine=engine, model=effective_sql_model, layout=layout)
    return {
        "generation_evidence": generation_evidence,
        "critic_review_gate": {},
        "result_judge_review_gate": {},
        "schema_context":    schema_ctx,
        "join_paths":        join_paths,
        # Carried to the semantic critic — see state.dialect_rules.
        "dialect_rules":     dialect.business_rules,
        # Observability only (state.py) — lets a scorecard row say what the
        # model was actually shown, and under which ordering. Nothing in the
        # pipeline branches on either.
        "prompt_composition": prompt_composition,
        "prompt_layout":      prompt_layout,
        "few_shot_examples": few_shot,
        "generated_sql":     raw_output,
        # Publish the resolved model so the caller can persist it as
        # nl_query_history.model_used. Already computed above for prompt
        # formatting; it just wasn't reaching the graph's output state, which
        # is why chat-originated history rows had a NULL model regardless of
        # whether the tenant was on Ollama or OpenRouter.
        "sql_model":         effective_sql_model,
        # A4 — retrieval/prompt observability for the eval harness. Nothing in
        # the pipeline branches on these.
        "prompt_chars":      len(prompt),
        "join_trace":        _join_trace(join_paths),
        "context_metrics":   context_metrics,
        # Reviewer concerns describe ONE statement (semantic_critic,
        # critic_fail_final_action="warn"). A new statement — e.g. after an
        # execution retry — was never reviewed, so they must not stay attached.
        "review_caveats":    [],
        "requirements_feedback": "", "result_judge_feedback": "", "result_judge_warning": "",
        # 2d (2026-10-18) — critic notes are used ONCE. They describe the
        # statement the critic reviewed; once they have been put into this
        # prompt, a later syntax / execution / empty-result retry must not
        # re-inject them (measured: an execution retry was still logged as
        # "Regenerating SQL with semantic-critic feedback" and carried the
        # stale notes). Safe: route_critic reads critic_feedback only right
        # after the critic node sets it, the verification pass uses
        # critic_prior_issues / critic_prior_sql, and any_generation_retry
        # stays True through the critic_retry_count / exec_retry_count counters.
        **({"critic_feedback": ""} if critic_feedback else {}),
    }


def _join_trace(join_paths: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compact, JSON-safe provenance record of every join edge shown to the model."""
    return [
        {
            "from_table":    p.get("from_table", ""),
            "from_column":   p.get("from_column", ""),
            "to_table":      p.get("to_table", ""),
            "to_column":     p.get("to_column", ""),
            "source":        p.get("source", ""),
            "has_join_rule": bool(p.get("join_condition")),
            "relationship_id": p.get("id"),
            "graph_source": p.get("graph_source"),
            "path_hops": p.get("path_hops"),
        }
        for p in join_paths or []
    ]
