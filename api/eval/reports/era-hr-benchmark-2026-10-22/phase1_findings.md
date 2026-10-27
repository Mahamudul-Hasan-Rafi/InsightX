# Phase 1 — Stage contracts and discrepancies (2026-10-22)

Method: one real question (`"How many employees are currently active?"`) driven
through the compiled graph against ERA HR DB, with intent diagnostics capturing
the exact prompt bytes of every generation attempt, plus targeted metadata and
live-DB probes. No fallbacks were added; failures were surfaced.

## D1 — BLOCKER (fixed): intent classification dead, whole pipeline unreachable

`resolve_model()` forwards `**kwargs` into `get_chat()`. Three call sites passed
`timeout_seconds=`; `get_chat()` declares the parameter as `timeout`. Every
intent call raised `TypeError: get_chat() got an unexpected keyword argument
'timeout_seconds'`, the lightweight model AND the verifier both reported
"unavailable", and the turn fell through to `clarification_required`. Observed:
`route=clarification_required`, `selected_tables=[]`, no prompt, no SQL — for an
ordinary data question. **Every data question was failing.**

Provenance: `origin/main` and the merged PR `24fdb8b` both declare `timeout`;
commit `7b83884` renamed it to `timeout_seconds`; the conflict-resolution commit
`6f8f5b0` kept `llm_factory`'s `timeout` while keeping the callers'
`timeout_seconds`. A pure merge artifact.

Sites: `intent/classifier.py:241` (lightweight), `:877` (verifier),
`agent/nodes/question_resolver.py:378` (follow-up rewrite).

Fix applied: renamed the kwarg to `timeout` at all three sites. Re-verified —
`route=sql_query`, 17 tables, SQL generated, 1 row returned.

## D2 — The per-datasource dialect never reaches the prompt

`context_builder.build_sql_prompt` assigns **`rules_block` twice**: line 3137
(the dialect — "### Datasource Rules — {schema}") and line 3317 (the query-rules
block). Python keeps the last binding, so the dialect block is discarded before
any template interpolates it. `prompt_layout.DATASOURCE_RULES` (line 3365) maps
to the same clobbered name, so the v2 layouts lose it too.

Evidence: `state["dialect_rules"]` = 10,848 chars and
`prompt_composition["dialect"]` = 11,223, yet none of the dialect's distinctive
strings (`THE FOUR MISTAKES`, `PYLEVSTS IN ('APR','CLO')`, `HISTORICAL master`)
appear in either captured attempt (102,909 ch and 164,136 ch).

The composition figure is computed from `prompt_arguments` lengths, not from the
emitted prompt, which is why the loss was invisible. `prompt_layout.py`'s own
docstring warns that collapsing these blocks "would silently drop one".

Impact: the entire curated dialect is inert on the live path. Any earlier
measurement attributing a result to dialect content is void for this tree.

## D3 — Generator and reviewer receive different dialects

`semantic_critic.py:1102` passes `state['dialect_rules'][:6000]` — the first
6,000 of 10,848 chars. Combined with D2 the asymmetry is inverted and total: the
**generator sees 0 chars of dialect, the critic sees 6,000**. The reviewer is
therefore held to rules the author was never shown.

## D4 — Two conflicting definitions of "active employee" in one prompt
(business decision required — not changed)

- Dialect (seeded v10): current headcount = `PYSTATUS = 'ST001'` gives **164**.
- Query rule "Current employees": `PYSTATUS` decodes to an ST row with
  `PYCODMAS.PYDOPPRO = 'Y'` gives **166**.

Measured on ERA HR DB: `PYDOPPRO='Y'` covers ST001 ACTIVE (164), ST008 NEW
JOINED (2), plus ST002/003/009/011 (0 rows each) = 166. `PYDOPPRO='N'` covers
RESIGNED (336), TERMINATED (3), ON HOLD (6), SUSPENDED (0).

The live run answered **166**: the critic raised MISSING FILTER citing the query
rule, the generator revised, and the critic returned `verified_fix`. So the query
rule currently wins. A previous session recorded the owner ruling that ST001/164
is correct, so these two now disagree and one must be retired.

## D5 — Query-rules budget silently drops rules

12 of 14 rules applied; **2 dropped** over `query_rules_max_chars = 8000`:
"Evening and overtime days" and "Leave days and leave categories"
(`query_rules_context` = 7,599 chars). Both dropped rules are leave/overtime
definitions, i.e. exactly the guidance a leave question needs. Dropping is by
design (whole rules only, logged) but the budget is binding at 14 rules.

## D6 — Prompt size and retrieval precision

Attempt 1: 102,909 chars. Attempt 2 (critic retry, `context_mode=full`):
**164,136 chars, about 41k tokens**, of which `schema` = 135,854. 17 tables were
sent. The LLM reranker reported `picked: ["PYEMPMAS"]`, `promoted: []` — one
table actually needed — while 12 were "protected" as the baseline window and
further tables were appended by join hubs / rule `required_tables`. So a
single-table question carried 17 tables of full DDL. End-to-end latency
**122.4 s** for one question.

Section order (legacy layout): role at 0, DDL from 548, numbered RULES at 89,429,
`### DATA SOURCE RULES` at 141,385, `QUESTION:` at 163,309. The 135k of DDL
occupies the middle of the context.

## D7 — Critic schema-context cap overrun

Logged twice in one turn: "mandatory sections exceed the 24000-char cap by 7,743
chars / 4,622 chars — included anyway." Intended behaviour (mandatory sections
are never dropped) but the configured cap is not holding at this table count.

## D8 — Alembic stamp behind the code

`alembic current` = `0025_datasource_dialect`; on-disk head =
`0026_merge_dialect_query_rules`. Unapplied: `0023_error_kind_companions`,
`0024_query_rules`, `0025_rule_required_tables`, `0026_merge...`. The DDL those
add is nevertheless present (`m3_query_rules` exists **with** `required_tables`;
`nl_query_history.error_kind` exists), so the schema is usable and the stamp is
merely stale — but `alembic upgrade head` has not been run against this DB and
the revisions' idempotency is now load-bearing.

## D9 — Statement timeout regressed 150s to 30s

`settings.nl_query_statement_timeout_seconds = 30`. `origin/main` and `24fdb8b`
both set **150**; `7b83884` reverted it to 30 and `6f8f5b0` kept that. CLAUDE.md
documents 150 and notes "a correct attendance reference takes ~73 s".
Reference-side risk is bounded (slowest reference measured 16.3 s), but generated
SQL is routinely less efficient than the reference, and the attendance-engine
references already sit at 8.7-16.3 s.

## D10 — Test tooling drifted; async tests cannot run

`requirements.txt` pins `pytest==8.3.4` + `pytest-asyncio==0.24.0`,
`pytest-benchmark`, `pytest-codspeed`, `pytest-recording`, `pytest-socket`. The
venv has **pytest 9.1.1** and **none of the five plugins**. Result: 4 modules fail
collection and 241 tests report "async def functions are not natively supported".
Baseline on the current tree: **2,373 passed / 241 failed / 5 skipped**, with all
241 failures attributable to the missing plugin rather than to product defects.
Async-path unit coverage is currently unverifiable.

## D11 — The code-filter guard rejected the documented lookup join itself
(found during Phase 3, fixed)

`code_filter_guard._categorical_code()` treated any column whose annotation
contained the word `lookup` plus the word `code` as a guessable categorical
code. That caught the lookup master's **own** key columns:

- `PYCODMAS.PYHDRCDE` — "Discriminator identifying which business code domain
  this lookup row belongs to"
- `PYCODMAS.PYCOMCDE` — "Lookup-master namespace or company code"

A literal on either was reported as an ungrounded guess. But `PYHDRCDE = 'ST'`
is the domain selector that makes the lookup resolve at all, and
`PYCOMCDE = '999'` is **mandated by the dialect on every lookup join** ("a
filter they require — `PYCOMCDE = '999'` on a PYCODMAS lookup especially — is a
correctness condition … and must not be removed on review"). So the guard
refused the only correct way to resolve a code.

`lookup_filter_issues()` consults only the column annotations and the question
text — the sole exemption is `_user_supplied_code()`, i.e. the literal must
appear in the user's own question. Nobody types `PYCOMCDE = '999'`, and
`m3_code_domains` / `glossary_terms.resolves_to` are not consulted at all, so
configuring B1/B2 value grounding (both empty for this datasource) could not
have exempted it either. The rejection was unconditional.

Measured on H43: three syntax retries, then the turn died with "Could not
reliably resolve the requested code values." **22 of the 30 selected cases**
need one of these literals.

Fixed by requiring the annotation to NAME its lookup target. Guarded columns
go 21 → 19, losing exactly those two; all 19 referencing columns keep the guard.
88 guard/grounding tests pass. H04 went from `EXEC_ERROR` after 188 s to 16 rows
(matching the reference) in 33.8 s.

**This is pre-existing, but D2's fix aggravated it** — an inert dialect did not
instruct the model to write `PYCOMCDE = '999'`; a working one does.

## Contracts that DID hold

- Normalized annotation fields (0021) are present in the live prompt —
  `Synonyms:` x205, `Role:` x288, `Value semantics:` x57, `Temporal role:` x53,
  `Grain:` x16, `Domains:` x16, `Extended table semantics` x16, `Unit:` x14.
  `business_description` is rendered as the description text itself (no label),
  which is why a label search for it returns nothing — it is not dropped.
- Retrieval produced a populated 3-channel trace with per-channel ranks
  (`document_dense_rank`, `identity_dense_rank`, `lexical_rank`, `fused_rank`,
  `final_rank`) and `retrieval_status="ready"`, `retrieval_diagnostics=[]`.
- Golden-set ids and the live datasource resolve correctly; 72/72 references run.
- Oracle read-only execution, quoting and pooling all worked unmodified.

## Empty-but-correct (not bugs on this datasource)

`few_shot_examples` = 0 chars and `known_mistakes` = 0 chars because ERA HR DB
has no feedback corpus yet: `nl_query_examples` 0 rows, `nl_query_history` 9 rows
with 0 thumbs-up and 0 failures, `m3_known_mistakes` 0, `glossary_terms` 0.
`grounded_semantic_contract` is `{bindings: [], unresolved: []}` because
`retrieval_plan_mode="off"` and `plan_critic`/`sufficiency` are both False, so
`resolve_semantic_requirements()` is never invoked — the enriched semantic
grounding stage is gated off by configuration, not broken.

## Architecture note on the brief's assumptions

The brief describes "BM25 + dense, EnsembleRetriever weights". This codebase does
not use LangChain's `EnsembleRetriever` or BM25. Retrieval is three channels
fused by **Reciprocal Rank Fusion** (`_RRF_K = 60`): two dense pgvector cosine
channels (whole-table document vector, identity/heading vector) and one
PostgreSQL full-text `ts_rank_cd` lexical channel over `embedded_text`. There are
no tunable ensemble weights — RRF deliberately uses ranks, not calibrated scores,
because cosine distance and `ts_rank_cd` are not comparable quantities. "BM25-only
vs dense-only vs hybrid" in Phase 4 therefore maps onto lexical-only vs
dense-only vs RRF-fused.
