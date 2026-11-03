# Schema Exploration (`@schema-exploration`)

How the feature works end to end: from the moment a user types `@schema-exploration` in the chat
composer to the moment the answer cards and relationship diagram appear on screen. It covers which
parts of InsightX are reused, which are new, which models are called, where each piece of code
lives, and exactly what is read from and written to the database.

> Operator-facing summary (config knobs, measurements, limitations) is also in
> [`api/README.md`](../../api/README.md#schema-exploration-schema-exploration). This document is the
> complete technical walkthrough.

---

## 1. What the feature does

A user adds the token `@schema-exploration` to a chat message and asks a question **about the
schema** rather than about the data:

- *"where is branch information stored?"*
- *"which tables hold applicant data and how do they relate to accounts?"*
- *"what does PYLEVAPR contain?"*

The answer lists the relevant tables and columns (types, keys, nullability, descriptions, PII
status), the relationships between them, and the join paths that connect them, each with a short
plain-language description of what data the join returns.

Three rules hold for every answer:

| Rule | How it is enforced |
| --- | --- |
| **Metadata only.** The connected (target) database is never contacted: no connection, no SQL, no sampling. | The package has no import path to any connection or executor code. A test walks the import graph and fails if that changes. |
| **The user sees only what they may already see.** | The existing M10 grants are applied inside every SQL query, and re-checked on the final answer. |
| **Every fact comes from stored metadata, never from the model.** | The model only *chooses* tables and *explains* them. A grounding step rebuilds every name, type, key and PII flag from the database. |

### 1.1 What changed on 2026-10-28

After the first release, the rest of InsightX gained structured annotations, data-quality flags,
an M3 column index, declared lookup tables and an authoritative join graph. The mode now reads
all of them. Every change keeps the three rules above.

| Area | Before | Now |
| --- | --- | --- |
| Session safety | Six channels launched with `asyncio.gather` on one session, no savepoints. One failing query aborted the PostgreSQL transaction, so every later read failed and the whole turn errored. | Channels run one at a time, each in its own SAVEPOINT. A failing channel contributes nothing. The asyncpg adapter already serialised statements, so no parallelism was lost. |
| Column vectors | `kg_column_embeddings` only, which is empty unless Knowledge-Graph discovery ran. | `m3_column_embeddings`, which every index run refreshes and whose cards include business description, synonyms, role, unit and code domain. KG vectors are the fallback. |
| Embedding provenance | Question vector compared with stored vectors of any model. | Same model only (`embed_model`). Legacy `NULL` rows are kept on the table index. |
| Lexical matching | Column name and annotation; table names only. Plural questions missed singular names. | Also synonyms, `business_description`, `business_domains` and word-start description matches. Every term also searches its singular, and a term and its variant count as one hit. |
| Named tables | "what does PYEMPMAS contain?" could rank another table first. | A table the question names is pinned first and always seeds the graph. |
| Structured metadata | Legacy `description` / `annotation` only. | Business description as the fallback (same precedence as the SQL pipeline), plus synonyms, grain, role, unit, code domain and lookup declarations. |
| Data quality | Ignored. | Stale / deprecated / masked flags and coverage notes go to the model, onto the card, and always into the caveats. |
| Relationships | Its own query: any `discovery_method`, endpoint columns never checked, `join_condition` shown unvetted. | `trusted_graph.load_trusted_relationships`: approved methods only, both join columns visible to the caller, and a curated condition that names a hidden identifier rejects the edge. |
| Join conditions | `via` always showed `A.x = B.y`, which is wrong for transformed keys. | `via` shows the curated condition; its `NOTE` becomes a caveat. |
| Budget | A table that did not fit was named only. | It is first retried as a compact block (keys and matched columns). |
| Empty cards | A table named without columns showed "No specific columns". | Filled from metadata: its join columns, matched columns and primary keys. |
| Follow-ups | Each turn stood alone. | A dependent question ("how does it relate to payroll?") is searched together with the previous exploration question, which the model also sees. |
| Model | Always the `narrative` purpose. | `SCHEMA_EXPLORATION_LLM_PURPOSE` (`narrative` default, or `sql`). |

### 1.2 What changed on 2026-10-29: table selection and annotation-aware retrieval

**The failure.** On HR Test DB Dump, *"in which table i can find an employee's leave balance,
number of leaves taken, number of times they were late along with their designation"* sometimes
came back without `PYACSLOG`, the punch log that is the only source for late days. Retrieval did
find it (1st on column matching, 3rd on table matching) but fusion ranked it 8th, behind five
leave tables. The context is spent in rank order, so the leave tables took the full blocks,
`PYACSLOG` became a compact block, and `PYCODMAS` (designation labels) and the other attendance
tables were listed by name only. Whether the model then named `PYACSLOG` varied from run to run.
The cause is general: one topic of a multi-topic question crowds out the others.

**How the chat pipeline handles the same problem.** Its `table_selector` fuses the same kind of
channels, then asks an LLM re-ranker (`nl_query/table_reranker.py`) to choose. The model reads a
compact catalogue of up to 36 candidates and names the tables needed. Each candidate shows its
`heading_text` (built from the business description, synonyms, grain, role and business domains),
its trusted joins, and the datasource's reviewed conventions.

**What schema exploration now does.**

1. **Selection** (`selection.py`, step [3b]). The same `rerank_tables` runs over the fused and
   graph-reached candidates, with the caller's grants and clearance and the exact mentions
   protected. The picked tables come first, so they get full blocks. They also replace the fused
   head as graph seeds, so join paths reach them. It only reorders: at most six tables are
   promoted, an invented name is dropped, and any failure keeps the fused order.
   `rerank_tables` gained an optional `purpose` argument for this caller; chat passes none.
2. **Annotations in retrieval.** The column channel also matches the semantic role, unit and
   temporal role, plus the extended annotation and value semantics at a word start. The table
   channel's prose now includes grain, semantic role and extended annotation, still at word starts.
3. **Annotations in the context.** A full table block adds the business description when it says
   something the legacy description does not (`distinct_text`). It also adds the extended
   annotation as `notes:`, clipped to 400 characters. A compact block keeps the role and
   business-domain lines. A question-matched column adds its business description and extended
   `Notes:`. Other columns render as before: adding the business description to every column
   cost enough budget to push needed tables out (measured below). Prompt rule 11 explains the
   new lines. `extended_annotation` stays inside `<desc>`, and the validator, not the prose,
   decides what an answer may name.

**Measured** on HR Test DB Dump (62 annotated tables), using the ERA HR validation set
(`docs/ERA HR DB Schema Exploration Accuracy Validation Dataset.docx`, 30 cases, 80 expected
tables). Admin scope, read-only, real models (`gpt-oss-120b` selecting, `glm-5.3-flash`
answering). *Context* = whether each expected table reached the model as a full block, with the
answer call stubbed. *Answer* = whether the final answer returned it; one run per variant.

| Variant | Context: full / compact / name only | Answer recall | Cases fully answered | Mean / p90 s per question |
| --- | --- | --- | --- | --- |
| Before (commit `ae066ae`) | 50 / 6 / 24 | 66 / 80 | 20 / 30 | 17.3 / 41.9 |
| Selection only (`sql` model) | 73 / 0 / 7 | — | — | +6.4 s on the context path |
| Selection, `narrative` model | 69 / 1 / 10 | — | — | +4.1 s on the context path |
| Selection + business description on **every** column | 67 / 3 / 10 | — | — | — |
| **Shipped**: selection + annotation retrieval and context | 70 / 3 / 7 | **68 / 80** | **22 / 30** | 19.7 / 27.9 |

- Five of the 80 expected entries are `PYATNYER`, which this datasource flags **stale** and leaves
  undocumented, while the dataset (written for ERA HR DB) calls it authoritative. Without them,
  answer recall is 66 → 68 of 76 and fully answered cases 22 → 24 of 30.
- The answer-level gain is small and within run-to-run noise (8 tables gained, 6 lost, one run
  each). The context-level gain is large: tables the model sees in full go from 50 to 70, and
  `PYCODMAS` goes from name-only in all 16 cases that need it to a full block in 15 of 16.
- **Latency.** The selection call adds about 6 s on average. The total rose only 2.4 s, because the
  answering model needs its expansion round less often, and the p90 fell from 41.9 s to 27.9 s.
- **The reported question**, three runs each: before, `PYACSLOG` was missing once (the answer was
  leave tables only, at low confidence); after, it was returned 3 / 3, together with `PYCODMAS`.
- Not tuned against the set beyond two budget decisions: column additions only on matched
  columns, and table notes clipped at 400 rather than 600 characters (69 → 70 full blocks).

---


### 1.3 PR 12018 review fixes (2026-11-01)

Unit-tested with mocked models. **None of this has been measured against a live model or datasource.**

**Model prose is grounded (`validator._ProseGuard`).** Structured facts were already rebuilt from the
catalog, but `summary`, `purpose`, `why_relevant`, `explanation`, `caveats` and join-path descriptions only
had their formatting cleaned. Extended annotations reach the model and can name any object, so a note naming
an ungranted table could be repeated in a summary, then stored, shown and copied into PDFs. Each sentence is
now checked, and removed if it names an identifier that fails: anything in backticks, dotted names, snake_case
words and ALL-CAPS words of four or more characters.

- A name passes if it is a catalog table or column, or a granted table. `T.C` must be a column of `T` itself.
- Common SQL and English words pass, as do words from stored fields the caller can already read.
- A word from the question passes, so "there is no EMP_SALARY" survives, unless it appears only in a usage
  note: a name known only from a note must not be confirmed to someone who guessed it.
- Removed sentences count as dropped items: they lower confidence and add the usual caveat. A card whose whole
  purpose was removed falls back to the stored description, and an empty summary to "See the tables below."

**Table pairs keep all their relationships (`graph.joins_between`).** `edges_along` kept the first edge per
pair, so `PYEMPMAS` to `PYCODMAS` always showed `PYCATCDE`, even for a division question, and a composite key
showed only one condition. Now a composite key is one `AND`-ed join, and different relationships become
`JoinPathOut.alternatives`. `via` shows the relationship the model named, else one using a column the question
matched, else the first, with a caveat saying nothing pointed to it. Every relationship is also listed.

**Untagged schema questions use this pipeline.** The old `chat_node` table list ignored the question, so the
same question got two different answers depending on the token. Note a broad "what tables do we have?" now
returns the most relevant tables rather than all of them, and costs a model call rather than one SELECT.

**A failed metadata read leaves the session usable.** See `NL_QUERY_PIPELINE.md`. The savepoints are per read
inside `rerank_tables`, not one around the call in `selection.py`, so the chat pipeline gets them too and none is
held open across the model call. `ensure_index_fresh` gained the same protection.

**The live-data note fires only for values (`service.asks_for_live_data`).** `requests_data_values` was written
for the SQL classifier, where "list ..." signals a data request. Here "list the columns of PYEMPMAS" is a schema
question, as are "how many columns ...", "which table holds the total ..." and "where is ... stored".

**Second round, from a code review of the same PR.**

- **Audit.** A refused or empty question now writes an activity row (`details.outcome`). REST and the external
  API write their own row, so they pass `audit_schema_exploration=False` and add `activity_details()` to it: one
  call, one row. MCP keeps the service's row, as it writes none of its own.
- **One reasoning budget.** The expansion round gets what is left of `llm_timeout_seconds`, and if it fails or no
  time is left, the first valid answer is kept with a caveat. Table selection has its own deadline,
  `SCHEMA_EXPLORATION_RERANK_TIMEOUT_SECONDS` (45 s), so the step stays under the chat page's 180 s stall timer.
- **Index freshness.** `explore()` calls `ensure_index_fresh` as `context_loader` does, and a caveat says when
  documented tables are missing from the index. The count covers granted tables only.
- **SQL turns.** `_load_recent_history` strips the token, and `without_schema_turns` keeps schema turns out of SQL
  generation and table ranking. `question_resolver` still reads them, so "how many are there?" can resolve.
- **PDF.** Model-written `purpose` and column text render their Markdown, and report headings drop the token.

### 1.4 "The language model was unavailable" was a timeout (2026-11-01)

**Symptom.** Some answers opened with "The language model was unavailable, so this answer was assembled directly from
the data dictionary". They were low confidence, with no model judgement behind them. Asking the same question again
usually gave a normal answer.

**Cause.** The model was not down. The message came from `validator.deterministic_output()`, which runs for three
different failures: `timeout`, `invalid` and `unavailable`. All three used the same wording. All five fallback turns
stored from 27 October onward took 60-64 s against a 60 s budget, so they were timeouts. An outage would fail quickly.

**Why the call ran out of time.** Reasoning spend, on long multi-table questions. Three of those questions, 24 first
calls per effort on `openai/gpt-oss-120b`:

| Effort | p50 | p90 | Max | Over 60 s | Mean reasoning tokens | Failed |
| --- | --- | --- | --- | --- | --- | --- |
| `medium` (the call's setting) | 18.5 s | 49.8 s | 106.4 s | 1 | 880 | 1 (token limit) |
| `low` | 10.6 s | 13.0 s | 14.0 s | 0 | 108 | 0 |

The OpenRouter token ceiling is 2,000 + 8,192 headroom, which cannot be used up inside 60 s at the speeds measured.
One replayed call spent all 10,192 tokens in 142 s and wrote no answer. A single call that runs long therefore took
the whole budget, and nothing retried it.

**Fix.**

- The first attempt is unchanged (`medium`, 60 s), so an answer that works today does not change.
- A timeout, a token runaway or a transient provider fault gets one more attempt at `low` effort with its own
  deadline, `SCHEMA_EXPLORATION_LLM_RECOVERY_SECONDS` (30 s). A permanent failure such as a missing API key is not
  retried. Neither is a failed expansion round, because a valid answer is already in hand.
- The fallback message now names the cause, and `stats.model_fallback` counts these turns without matching on wording.
- The step's worst case is about 138 s (retrieval 3 + selection 45 + 60 + 30), under the chat page's 180 s stall timer.

**Related bug, same call.** `LLMOutput` is lenient, so a reply whose tables carried no usable `table_name` still
validated. Grounding dropped them all and the user was told no table matches, although the model had listed tables.
This happened on 2 of about 57 replayed replies; the raw replies were not captured, so what the model wrote instead is
unknown. `parse_output` now rejects such a reply, which sends it through the existing repair retry. A reply with an
empty `tables` list is still an honest "nothing matches".

**Limits.** `low` is the recovery path and not the default, because its answer quality has not been measured. Table
counts looked similar across the sample, but counts do not show the answers were right. Only the latency sample above
was measured live. The retry path is covered by mocked-model tests, and the fallback rate after this change has not
been re-measured. On Ollama the effort setting has no effect, so there the retry is the same request with a fresh
deadline.

## 2. The whole journey at a glance

```mermaid
flowchart LR
    A["User types<br/>@schema-exploration ..."] --> B["Socket.IO<br/>send_message"]
    B --> C["run_message_pipeline<br/>(existing chat pipeline)"]
    C --> D["LangGraph: deterministic_gate<br/>(first node, token check first)"]
    D -- "token found" --> E["schema_exploration node<br/>(NEW)"]
    D -- "no token" --> F["existing routes:<br/>export_detector, intent_classifier,<br/>SQL pipeline, chat_node ..."]
    E --> G["schema_exploration.service.explore()<br/>(NEW package)"]
    G --> H["validated SchemaExplorationResponse"]
    H --> I["socket events:<br/>schema_exploration + narrative + done"]
    I --> J["SchemaExplorationCard<br/>+ Relationship diagram (NEW UI)"]
    C --> K[("chat_messages.schema_exploration<br/>JSONB (NEW column)")]
```

---

## 3. Sequence diagram (one tagged chat turn)

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant UI as Chat page<br/>(web/app/insight/page.tsx)
    participant SIO as Socket handler<br/>(chat/socket_handlers.py)
    participant PIPE as run_message_pipeline<br/>(chat/service.py)
    participant G as LangGraph<br/>(agent/graph.py)
    participant ED as deterministic_gate_node
    participant N as schema_exploration_node
    participant S as explore()<br/>(schema_exploration/service.py)
    participant DB as Metadata DB<br/>(PostgreSQL + pgvector)
    participant EMB as Embedding model<br/>(M9 get_embeddings)
    participant LLM as Narrative LLM<br/>(M9 get_chat)
    participant ACT as activity_log<br/>(log_activity)

    U->>UI: types "@schema-exploration where is branch info stored?"
    Note over UI: composer shows "Schema only. Live data is not queried"
    UI->>SIO: emit send_message {conversation_id, question, glossary_term_ids}
    Note over UI: built-in glossary ids are never sent
    SIO->>DB: load conversation, resolve datasource name
    SIO->>SIO: grants: get_allowed_tables, get_data_clearance,<br/>get_allowed_datasources (feat:{ds}:read)
    SIO->>PIPE: run_message_pipeline(..., allowed_datasources)

    PIPE->>DB: INSERT chat_messages (role=user), flush
    PIPE-->>UI: start {message_id, question}
    PIPE->>DB: INSERT nl_query_history (question)
    PIPE->>PIPE: resolve glossary terms, result-cache lookup (misses)
    PIPE->>G: astream(initial state)

    G->>ED: first node (START -> deterministic_gate)
    ED->>ED: strip_schema_exploration_token() finds the token,<br/>strips it from the question
    ED-->>G: route=schema_exploration, schema_exploration_mode=True
    G-->>PIPE: node update
    PIPE-->>UI: intent {intent: schema_exploration}
    G->>N: route_after_turn_detection, then "schema_exploration"

    N->>DB: SELECT name FROM datasources (local lookup)
    N->>N: previous_exploration_question(state.messages)
    N->>S: explore(question, scope = AccessScope from state, previous_question)

    Note over S: [2] access: refuse if feat:{ds}:read is missing
    S->>DB: list_known_tables (non-stale, granted tables with metadata)
    S->>S: followup_context(): search with the previous question?
    S->>EMB: embed the question (once; with the previous one on a follow-up)
    S->>DB: embedding fingerprint (provider:model) for provenance
    loop six retrieval channels, ONE AT A TIME, each in its own SAVEPOINT
        S->>DB: m3_table_embeddings: document vector (same embed_model)
        S->>DB: m3_table_embeddings: heading vector (same embed_model)
        S->>DB: m3_column_embeddings: column vector<br/>(kg_column_embeddings if empty)
        S->>DB: m3_table_embeddings: full-text
        S->>DB: column_annotations: name / synonym / description match
        S->>DB: table_annotations: name / synonym / domain / description match
    end
    S->>S: Reciprocal Rank Fusion (existing rank_fusion),<br/>then pin tables the question names
    S->>DB: trusted_graph: column visibility + trusted relationships (savepoint)
    S->>S: bounded BFS from seeds (named tables always seeds), shortest join paths
    S->>DB: load_catalog: table_annotations + column_annotations<br/>+ m3_code_lookup_sources (allowlisted fields, restricted columns excluded)
    S->>S: render token-budgeted context (compact block before omitting),<br/>human text delimited as data

    S->>LLM: reason(): JSON-schema output (+1 repair retry if invalid)
    LLM-->>S: chosen tables, reasons, relationships, join paths
    opt model asks for one expansion round
        S->>DB: expand + reload catalog for the requested (granted) tables
        S->>LLM: final round
    end
    alt model unavailable, timed out or invalid twice
        S->>S: deterministic_output() from retrieval
    end
    S->>S: ground(): drop anything not in the catalog or not granted,<br/>overwrite is_pii from stored pii_flag, clean model text,<br/>fill column-less cards, add data-quality and join-note caveats
    S->>ACT: query_executed, details.source=schema_exploration, tables
    S-->>N: SchemaExplorationResponse
    N-->>G: narrative (markdown), schema_exploration (dict), selected_tables
    G-->>PIPE: node update
    PIPE-->>UI: step "Reading the data dictionary"
    PIPE-->>UI: schema_exploration {structured answer}
    PIPE-->>UI: narrative {markdown summary}

    PIPE->>DB: INSERT chat_messages (role=assistant,<br/>content, schema_exploration JSONB, tables_used)
    PIPE->>DB: UPDATE nl_query_history, conversation title, COMMIT
    PIPE-->>UI: done {message_id, query_id}

    UI->>UI: onDone: build the message from the pending turn<br/>(refs are written synchronously)
    alt nothing of the turn reached the tab
        UI->>PIPE: GET /chat/conversations/{id}?limit=5 (saved message by id)
    end
    UI->>U: SchemaExplorationCard: summary, table cards,<br/>relationships table, ERD diagram, join paths
```

**On reload**, the page calls `GET /api/v1/chat/conversations/{id}`. Each assistant message
carries `schema_exploration` (the stored JSONB), and `chatMessageToLocal()` renders the same card.
Messages come back in question-before-answer order through `message_order()` (see §10).

---

## 4. Step by step, with the code that does it

### 4.1 Typing the message (frontend)

| What | Where | New / existing |
| --- | --- | --- |
| The "@" picker lists a built-in entry **schema-exploration** on every datasource. Selecting it inserts the text `@schema-exploration` and **no chip**, and its id is never sent. | `web/app/component/glossary/GlossaryMentionPicker.tsx` (marks built-ins), `web/app/insight/page.tsx` `handleAttachGlossaryTerm` (skips the chip) and `send()` (filters `is_builtin`) | Picker existing, built-in handling **new** |
| The entry comes from the API like any term, but is defined in code, not in a DB row. | `api/app/modules/glossary/builtin_terms.py`, merged in `glossary/service.py::list_terms` | **New** |
| The glossary page shows built-ins read-only ("Built-in · all data sources", no Edit/Delete). | `web/app/glossary/page.tsx` | **New** behaviour on an existing page |
| While the token is in the text, the composer shows **"Schema only. Live data is not queried"**. | `page.tsx` (`SCHEMA_EXPLORATION_TOKEN_RE`, `SchemaOnlyIndicator compact`) | **New** |
| The message is sent over Socket.IO as `send_message`. | `page.tsx` `useChatSocket().sendMessage` | Existing |

A user can also just type the token by hand. Detection is purely on the **text**, so the picker
is a convenience, not a requirement.

### 4.2 Socket handler (backend, existing + one addition)

`api/app/modules/chat/socket_handlers.py` → `send_message`

- Existing: validates the conversation id and ownership, resolves the datasource **name**, and
  computes `get_allowed_tables(user, ds_name)` and `get_data_clearance(user, ds_name)`.
- **New:** also passes `allowed_datasources = get_allowed_datasources(user)`, the
  `feat:{datasource}:read` grants. The SQL pipeline never needed this; schema exploration enforces it.

### 4.3 Chat pipeline (backend, existing, lightly extended)

`api/app/modules/chat/service.py` → `run_message_pipeline`

| Step | New / existing |
| --- | --- |
| Load recent history; INSERT the user `chat_messages` row; emit `start`. | Existing |
| INSERT an `nl_query_history` row (used by the feedback endpoint). | Existing |
| Resolve attached glossary terms. Built-in ids are not UUIDs, so they are skipped. | Existing |
| Result-cache lookup. It always misses, because nothing ever writes the cache (a known dead path). | Existing |
| Build the initial graph state (`nl_query/service.py::_initial_state`), now including `allowed_datasources`, `schema_exploration_mode=False`, `schema_exploration=None`. | Existing function, **new keys** |
| Pass `user_name` and `ip_address` in the run config so the node can write the audit row. | **New** |
| Stream graph updates. **New:** when node `schema_exploration` finishes, emit the `schema_exploration` event, then `narrative`. | **New** branch |
| Persist the assistant message. **New:** `schema_exploration=` JSONB column. | **New** column |
| Skip the generic `query_executed` activity row for these turns, because the service writes a richer one itself. | **New** condition |
| Commit, glossary `mark_applied`, long-running notification, emit `done`. | Existing |

### 4.4 Routing inside the LangGraph (existing graph, new node and edge)

```mermaid
flowchart TD
    START((START)) --> DG["deterministic_gate<br/>(first node, token check first)"]
    DG -- "@schema-exploration token" --> SE["schema_exploration<br/>(NEW node)"]
    SE --> END1((END))
    DG -- "viz_only" --> END2((END))
    DG -- "greeting or clarification" --> CN[chat_node]
    DG -- "everything else" --> ED["export_detector<br/>(keeps the same token check<br/>for direct callers)"]
    ED -- "token (direct callers)" --> SE
    ED -- "export_only" --> EX[export_tool]
    ED -- "everything else" --> IC[intent_classifier]
    IC -- "sql_query" --> CL["question_resolver / context_loader, then the SQL pipeline"]
    IC -- "schema_exploration, untagged, LLM-classified" --> SE
    IC -- "previous_result_action" --> PR[previous_result]
    style SE fill:none,stroke-width:3px
```

| What | Where |
| --- | --- |
| Token detector `strip_schema_exploration_token()`. It is case-insensitive, accepts `@schema-exploration`, `@schema_exploration` and `@schemaexploration` anywhere in the message, ignores e-mail addresses, and returns the question with the token removed. | `api/app/modules/nl_query/intent/deterministic.py` (`strip_schema_exploration_token`) |
| The check is the **first** thing `deterministic_gate_node` (the graph's first node, `START -> deterministic_gate`) does, in **every** classifier mode (legacy, shadow, active). So it beats greeting, vague-request, chart re-render and export detection, and costs no model call. `export_detector_node` keeps the identical check as a compatibility seam for direct callers. | `agent/nodes/deterministic_gate.py`, `agent/nodes/export_detector.py` |
| `route_after_turn_detection` sends `schema_exploration_mode=True` to the new node before any other branch. Both `deterministic_gate` and `export_detector` route through it. | `agent/edges.py` (`route_after_turn_detection`) |
| Node registered with the existing `_traced()` wrapper (OpenTelemetry span and latency metric for free). Its only outgoing edge is END, so it can never reach the SQL pipeline or the exporter. | `agent/graph.py` |
| Reasoning-trace label "Reading the data dictionary", with the detail "these tables look relevant: …". | `chat/reasoning_steps.py` |
| New state keys: `allowed_datasources`, `schema_exploration_mode`, `schema_exploration`. | `agent/state.py` |

> **Untagged questions:** when the classifier routes an untagged question to `schema_exploration`
> ("which tables contain employee information?"), `route_intent` sends it to this same node, so the
> answer no longer depends on knowing the token. The old `chat_node` table list was removed. A
> broad "what tables do we have?" therefore returns the most relevant tables, not all of them.

### 4.5 The graph node (new, thin adapter)

`api/app/modules/nl_query/agent/nodes/schema_exploration_node.py`

1. Looks up the datasource name with a one-line SELECT (`access.lookup_datasource_name`). It deliberately does **not** import `datasources.service`, which loads the connection pool.
2. Builds an `AccessScope` from the state (`access.scope_from_state`).
3. Finds `previous_question` with `previous_exploration_question(state["messages"])`. This is the user
   question of the last turn, but only when that turn's assistant message carries
   `route="schema_exploration"`, with the token stripped. After a SQL or chat turn it is `None`,
   so a schema question never mixes with a SQL topic.
4. Calls `service.explore(..., previous_question=...)`.
5. Returns `narrative` (markdown fallback text), `narrative_summary`, `schema_exploration` (the validated answer as a dict), and `selected_tables`, which is stored as `tables_used`.

### 4.6 The new package: `api/app/modules/nl_query/schema_exploration/`

`service.explore()` is the only entry point. It runs these steps in order.

| Step | Module | What it does |
| --- | --- | --- |
| Config | `config.py` | Frozen `SchemaExplorationConfig` read from `settings.schema_exploration_*` (§9), including `llm_purpose`. |
| **[2] Access** | `access.py` | `AccessScope` bundles the **existing** helpers: `get_allowed_datasources`, `get_allowed_tables`, `get_data_clearance` (`core/guards.py`) and `hide_restricted_columns` (`nl_query/column_governance.py`). It supplies an SQL predicate `UPPER(table_name) = ANY(:allowed_upper)`, the restricted-column predicate, and a Python check `table_allowed()`. A missing `feat:{ds}:read` means the request is refused before anything is read. |
| Catalog of known tables | `context_builder.list_known_tables` | Every non-stale, granted table that has any annotation row, in stored casing. Relationships may only point into this set, and exact table mentions are matched against it. |
| Follow-up | `retrieval.followup_context` | When there is a `previous_question` and the current one reads as dependent (a back-reference such as *it / its / they / them / these / those / same*, a leading *and / also / what about / how about / then*, or no search term of its own), the previous question is searched together with this one. *this* and *that* deliberately do not count. A standalone question is never mixed with the previous topic. |
| **[3] Retrieval** | `retrieval.py::retrieve` | Embeds the search text once, resolves the embedding fingerprint (`llm_factory.get_embed_fingerprint`), then runs **six channels one at a time, each in its own SAVEPOINT**, each with the grant filter inside the SQL: (1) document vector, (2) heading vector and (3) full-text on `m3_table_embeddings`, excluding rows whose table is now stale; (4) column vectors on **`m3_column_embeddings`** (joined to live `column_annotations`, so a newly restricted or stale column cannot vote), or `kg_column_embeddings` when the M3 index is disabled or empty; (5) column match on `column_annotations`: name, curated synonyms, annotation, business description, semantic role, unit or temporal role, an underscore part of the name that prefixes the term (finds `BR_CD` for "branch"), and, at a **word start** only, the extended annotation and value semantics (since 2026-10-29); (6) table match: name, synonyms and business domains as substrings, and description, business description, grain, semantic role and extended annotation at a **word start** only. Every lexical term also searches its singular (`singular()`, `term_variants()`), and both count as one hit. Dense channels compare only vectors of the same `embed_model`; on the table index `NULL` (pre-027 rows) is kept. Results are fused with the **existing** `context_builder.rank_fusion`, columns voting for their parent table. Then **tables the question names** (`exact_table_mentions`: case-insensitive, or matching singulars, never a stopword or a token under 3 characters) are pinned first in mention order. A failing channel rolls back only its savepoint and is recorded in `degraded`. |
| **[3b] Selection** (2026-10-29) | `selection.py::select_tables` | When more than 12 candidates exist (fused tables, then graph-reached ones), the top `SCHEMA_EXPLORATION_RERANK_CANDIDATES` (36) go to the chat pipeline's **existing** `table_reranker.rerank_tables`, called with the caller's grants and clearance and the exact mentions protected. A model reads each candidate's `heading_text` (business description, synonyms, grain, role, domains), its trusted joins and the datasource's reviewed conventions, and names the tables the question needs. Those move to the front (at most six promoted, invented names dropped, nothing added or removed) and **replace the fused head as graph seeds**, so join paths reach them. Any failure keeps the fused order. See §1.2. |
| **[4] Graph** | `graph.py` | `load_edges` goes through the SQL pipeline's join authority in one savepoint: `trusted_graph.load_column_visibility` then `load_trusted_relationships`. The exact-case grant list it filters on is the known catalog. An edge survives only if it was written by `fk_constraint`, `manual` or `value_overlap_verified`, both join columns are currently visible (non-stale, not `restricted` without clearance, not a large binary type), and a curated `join_condition` names no hidden identifier. A curated condition beats a duplicate equality. `filter_edges` then re-checks grants (case-insensitive) and the known catalog. If the read fails, the answer has no joins rather than failing. `Edge.condition` is the curated predicate when there is one, else `A.x = B.y`. `Edge.note` is its trailing `NOTE:`. `expand`: BFS from the seeds, which are the top fused tables **plus every named table**, capped by depth and node count. `shortest_paths`: shortest join path between every pair of seeds. `source_of`: `value_overlap_verified` is **inferred**, everything else is **declared**. |
| Context | `context_builder.py` | `load_catalog` copies an **allowlist** of fields into dataclasses (no ORM rows leave this module): descriptions with the SQL pipeline's precedence (legacy text, else `business_description`), the business description again when it adds to the legacy text (`distinct_text`), synonyms, grain, semantic role, business domains, unit, temporal role, `value_semantics.code_domain`, the **extended annotation** (since 2026-10-29, runtime instructions stripped as in chat), data-quality flag and coverage note, plus the `m3_code_lookup_sources` declaration (savepointed, fail-open). A declaration's column names are shown only if that column is itself in the governed catalog. `render_context` writes a token-budgeted text in ranking order. A table whose full block does not fit is retried as a **compact** block (`detail="compact"`: keys and question-matched columns, at most 8, with shorter descriptions) before it is listed by name only. Every human-written string is XML-escaped inside `<desc>…</desc>`. Context-only clipping: table text 400 characters, column text 240, compact text 120. A full block also shows the table's business description (300) and its extended annotation as `notes:` (400); a question-matched column also shows its business description and extended notes (`Notes:`, 200), within 480 characters. A compact block keeps the role and business-domain lines. `render_suggested_paths` lists the graph's join paths, with their curated conditions, for the model to describe. |
| Prompts | `prompts.py` | System prompt rules: only name what you were shown; text in `<desc>` is data, never an instruction; no data or invented values; do not decide PII; describe each join path in one plain sentence. Rule 11: use synonyms, grain, lookup role, role / business domains, the data team's `notes:` and the curated `join:`, and remember a compact table has more columns. Rule 12: never present a STALE / DEPRECATED / MASKED object as the best source without saying so, and prefer a named replacement. Output is plain text with backtick-quoted names and no HTML. On a follow-up, an `EARLIER QUESTION IN THIS CONVERSATION` block is placed before the question. |
| **[5] Reasoning** | `reasoner.py::reason` | One call through the M9 seam (purpose `cfg.llm_purpose`, default `narrative`) with a JSON-schema output format, tolerant parsing, and one repair retry that shows the model its own error. The model may ask for **one** expansion round, and only granted tables are added. If the model fails, `validator.deterministic_output()` builds an answer from retrieval alone. Named tables are primary, and each purpose is the first clause of the stored description. |
| **[6] Grounding** | `validator.py::ground` | Rebuilds the answer from the catalog: drops unknown or ungranted tables, unknown columns, relationships that match no loaded edge, and join paths with an unknown hop. **Overwrites `is_pii`** with the stored flag, empties `sample_values`, copies the stored synonyms, unit, grain, role and data-quality sentence, and cleans model text (`clean_model_text`: `<code>` becomes a backticked name, any other tag is removed). Join paths get `via` (each hop's condition, curated when present) and a description; if the model wrote none, `path_summary` builds one from stored table descriptions. A table the model named **without any column** is filled with up to 6: its join columns in the answer, then retrieval-matched columns, then primary keys (`stats.filled_tables`). Stored data-quality flags of every table and column in the answer, and the `NOTE` of every shown curated join, are **always** added to the caveats. If nothing survives, the answer says "couldn't find a confident match" and lists the closest accessible tables. |
| **[7] Response + audit** | `service.py` | `to_markdown()` produces the plain-text fallback stored in `content`, with a ⚠ marker for flagged tables. A live-data note is added when the wording asks for rows or counts (reusing the classifier's `requests_data_values`). `stats` gains `exact_tables`, `compact_tables` and `followup`. The audit row is written through the **existing** `log_activity`. |
| Contract | `schemas.py` | `SchemaExplorationResponse`, a strict `extra="forbid"` allowlist, and the lenient `LLMOutput` the model writes, plus its JSON schema. The new fields (`synonyms`, `unit`, `data_quality` on columns; `synonyms`, `grain`, `role`, `data_quality` on tables) are optional with defaults, so answers stored earlier still validate. |

### 4.7a Saved as an insight (PDF report)

"Save as insight" builds the report server-side (`insights/service.py` → `report_generator.build_report_pdf`).
A schema-exploration turn is rendered from its stored `chat_messages.schema_exploration` answer: schema
details, then **Relationships**, then join paths, caveats and the live-data note.

Since 2026-10-28 the Relationships section opens with the same **ERD-style diagram** the chat shows,
followed by a one-line legend and then the relationship list as before. It is drawn by
`app/core/erd_renderer.py`, a port of `web/lib/utils/erd-layout.utils.ts`. The PDF has no browser, so
the chat's SVG cannot be reused.

- **Same layout as the chat:** BFS layers from the primary tables, barycenter order, tables placed
  level with their neighbours, one lane per line, and the same lane-order rule, so two lines never
  share a segment. A same-layer join loops through the gap on the right.
- **Same encoding as the chat:** joined columns shaded; crow's-foot bar for *one* and prongs for
  *many*; inferred joins dashed; tables that are only a join's far end have a dashed outline;
  primary tables have a blue header; PK, FK and PII badges; "+N more" for collapsed columns.
- **How it is drawn:** native ReportLab vector graphics, so it stays sharp when zoomed or printed and
  needs no new dependency.
- **Size:** scaled down uniformly to at most 6.8 × 6.5 in (never enlarged), and kept on one page
  with its heading. Three layers print at about 89% scale, with column text near 6pt. Wider
  diagrams get smaller.
- **Content:** only the validated stored answer is drawn, so it adds no facts. A turn without
  relationships, or an old or partial payload that cannot be laid out, keeps the list only. The
  renderer logs a warning and never fails the save.

### 4.7 Back in the browser (frontend)

| What | Where | New / existing |
| --- | --- | --- |
| Socket listener `schema_exploration` stores the answer on the pending turn. `onDone` builds a message with `schemaExploration` instead of a query result. | `web/app/insight/page.tsx` | **New** event, existing hook |
| The pending-turn state is written through `setPendingTurn` / `setStreamingNarrative` wrappers that update a ref **synchronously** (fixes the blank "0 rows" card, §10). If `done` arrives with nothing received, the saved message is fetched by id. | `page.tsx` (≈ line 1155 and `onDone`) | **New** (bug fix) |
| Render branch: a message with `schemaExploration` renders `SchemaExplorationCard`; otherwise the existing `QueryResultCard`. Reload uses `chatMessageToLocal()`, which reads `m.schema_exploration`. | `page.tsx` | **New** branch |
| `SchemaExplorationCard`: summary with "Schema only" and confidence pills, live-data note, collapsible table cards (column name, PK/FK, type, NOT NULL, PII badge, description, why relevant; header shows "N PII columns" and an amber **data quality** pill when the table is flagged), relationships table, **relationship diagram**, join paths (chain, plain-language description, join conditions), caveats. Since 2026-10-28 the card body shows the stored role (e.g. a declared lookup table), grain and "Also called" synonyms, and an amber data-quality note; each column shows its unit, synonyms and data-quality note. Every one of these is optional, so answers saved earlier render unchanged. | `web/app/component/insight/SchemaExplorationCard.tsx` | **New** (extended) |
| Relationship diagram: SVG ERD with one box per table, joined columns shaded, column-to-column lines with crow's-foot ends, inferred joins dashed, hover to trace, "Fit to width". | `web/app/component/insight/SchemaRelationshipDiagram.tsx` | **New** |
| ERD layout: BFS layers, barycenter ordering, neighbour-aligned placement, one lane per line, and a lane-order rule so two lines never share a segment. Pure functions, no library. | `web/lib/utils/erd-layout.utils.ts` | **New** |
| Inline formatting: `` `name` `` renders as a grey monospace label (`.md-code`), `**bold**` still works, and HTML tags are never shown (old saved `<code>` text is converted). | `web/lib/utils/markdown.utils.tsx`, `web/app/design.css` | Existing util, **extended** |
| Types mirroring the backend contract, including the optional `synonyms` / `unit` / `data_quality` (column) and `synonyms` / `grain` / `role` / `data_quality` (table). | `web/lib/types/interface/features/chat.interface.ts` (`SchemaExplorationResponse` and friends), `glossary.interface.ts` (`is_builtin`, nullable `datasource_id`) | **New** types |

---

## 5. Models used

| Purpose | Model | Called through | When |
| --- | --- | --- | --- |
| **Embed the question** | The tenant's **embedding model**, the same one that built `m3_table_embeddings`, `m3_column_embeddings` and `kg_column_embeddings` (Ollama or OpenRouter per `tenant_model_config.provider_embed`, 1024-dim allow-list). Its fingerprint (`get_embed_fingerprint`, "provider:model") filters the dense channels to vectors of that model. | `app/core/llm_factory.py::get_embeddings`, `get_embed_fingerprint` | Once per turn (on a follow-up, the earlier and current question are embedded together) |
| **Reason over the metadata** | By default the tenant's **narrative model** (`tenant_model_config.provider_narrative` → `ollama_narrative_model` or `openrouter_narrative_model`; bootstrap default `OLLAMA_NARRATIVE_MODEL`, e.g. `llama3.1:8b`). `SCHEMA_EXPLORATION_LLM_PURPOSE=sql` routes the call to the tenant's SQL model instead, the same switch the semantic critic has. Temperature 0, JSON-schema output, `num_predict` = `SCHEMA_EXPLORATION_LLM_MAX_TOKENS`, context capped by the purpose's `num_ctx`, `reasoning_effort="medium"` on OpenRouter. | `llm_factory.get_chat(purpose=cfg.llm_purpose)` | 1 call normally. Plus 1 repair retry if the JSON is invalid, and one more round if the model asks for an expansion. **At most 4 calls**, all inside `SCHEMA_EXPLORATION_LLM_TIMEOUT_SECONDS` per round. |

| **Select the tables** (since 2026-10-29) | The tenant's **SQL model** by default (`SCHEMA_EXPLORATION_RERANK_PURPOSE`), through the chat pipeline's own `table_reranker.rerank_tables`: the same prompt, catalogue (`heading_text` + trusted joins + reviewed conventions) and validation. `reasoning_effort="low"`, `num_predict=256`. | `llm_factory.get_chat(purpose=cfg.rerank_purpose)` | 1 call per turn when more than 12 candidates exist; skipped when `SCHEMA_EXPLORATION_RERANK_ENABLED=false`. A failure keeps the fused order. |

**Not used** on a tagged turn: the intent classifier models (`granite4.1:3b` lightweight and the
verifier), SQL generation, the semantic critic, and the export detector's LLM check. The token
is detected before any of them run.

Why the narrative model by default: choosing and explaining tables is reading comprehension, not
SQL writing. The context grew richer in 2026-10-28 (structured fields, data-quality lines, lookup
roles, curated join conditions), and a small local narrative model may struggle with it. That is
why the purpose is now a setting. No measurement exists yet for either choice, so the default was
not changed. Admins can switch the model behind each purpose in the Settings modal (M9) with no
restart. Every call is recorded by the existing M9 taps (see §7).

---

## 6. New vs existing: complete inventory

### 6.1 Existing functionality reused as-is

| Existing piece | File | Used for |
| --- | --- | --- |
| Socket.IO chat transport, `run_message_pipeline`, persistence, `done` | `chat/socket_handlers.py`, `chat/service.py` | Carrying the turn end to end |
| LangGraph graph, `_traced` spans and metrics | `nl_query/agent/graph.py` | Hosting the new node |
| `export_detector_node` as the first node | `agent/nodes/export_detector.py` | Where the token check lives |
| M10 grants: `get_allowed_tables`, `get_allowed_datasources`, `get_data_clearance` | `core/guards.py` | Access scope |
| Column governance `hide_restricted_columns` and its SQL predicate | `nl_query/column_governance.py` | Hiding `restricted` columns |
| `rank_fusion`, `_TSQUERY_OR` / `_TSQUERY_AND` | `nl_query/context_builder.py` | Fusing retrieval channels, full-text query |
| M3 index `m3_table_embeddings` (built by `index_schema`) | migrations 003, 026, 027 | Table vectors and full-text; `embed_model` for provenance |
| M3 column identity index `m3_column_embeddings` (built by `column_retrieval.index_columns` during indexing) | `nl_query/column_retrieval.py` | Column vectors (primary source) |
| Knowledge-Graph column vectors `kg_column_embeddings` | `knowledge_graph/column_embedder.py` | Column vectors, fallback when the M3 column index is disabled or empty |
| Trusted join authority `load_column_visibility`, `load_trusted_relationships` | `nl_query/trusted_graph.py` | Every relationship the answer can contain |
| M2 annotations (incl. structured fields of migration 0021 and data-quality flags of 0015) and `table_relationships` | `annotations/*` | All facts in the answer |
| Lookup declarations `m3_code_lookup_sources` | `code_domains/*` | The "lookup table (code → label)" role; never any lookup value |
| M9 seam `get_chat`, `get_embeddings`, `get_embed_fingerprint`, token-usage and span taps | `core/llm_factory.py`, `core/token_usage_tap.py` | Models, embedding provenance and cost tracking |
| `_DATA_REQUEST_RE`, `_FETCH_DATA_RE` | `nl_query/intent/classifier.py` | Live-data note (wrapped as `requests_data_values`) |
| `log_activity` | `notifications/activity_service.py` | Audit row |
| Reasoning trace | `chat/reasoning_steps.py` | Step label |
| Chat page, socket hook, `renderMarkdown`, design tokens and classes | `web/app/insight/page.tsx`, `web/lib/utils/markdown.utils.tsx`, `web/app/design.css` | Rendering |

### 6.2 New code

| New piece | File(s) |
| --- | --- |
| Token detector | `api/app/modules/nl_query/intent/deterministic.py` (`SCHEMA_EXPLORATION_TOKEN_RE`, `strip_schema_exploration_token`) |
| Graph node | `api/app/modules/nl_query/agent/nodes/schema_exploration_node.py` |
| Pipeline package | `api/app/modules/nl_query/schema_exploration/` (`access`, `config`, `context_builder`, `graph`, `prompts`, `reasoner`, `retrieval`, `schemas`, `selection` (2026-10-29), `service`, `validator`) |
| Built-in glossary entries | `api/app/modules/glossary/builtin_terms.py` |
| Shared message ordering | `api/app/db/models/chat.py::message_order` |
| Persistence column | `api/alembic/versions/0029_chat_schema_exploration.py` |
| Settings | `api/app/core/config.py` (`schema_exploration_*`, incl. `schema_exploration_llm_purpose`) |
| Answer card | `web/app/component/insight/SchemaExplorationCard.tsx` |
| ERD in "Save as Insight" PDF reports (2026-10-28) | `api/app/core/erd_renderer.py`, used by `api/app/core/report_generator.py::_schema_exploration_flowables` |
| ERD diagram and layout | `web/app/component/insight/SchemaRelationshipDiagram.tsx`, `web/lib/utils/erd-layout.utils.ts` |
| Types | `web/lib/types/interface/features/chat.interface.ts`, `glossary.interface.ts` |

### 6.3 Existing files modified

| File | Change |
| --- | --- |
| `agent/state.py` | 3 new state keys |
| `agent/nodes/deterministic_gate.py` | Token check first (graph entry) |
| `agent/nodes/export_detector.py` | Same token check, kept for direct callers |
| `agent/edges.py` | `schema_exploration` branch in `route_after_turn_detection` |
| `agent/graph.py` | Node and edge registration |
| `nl_query/service.py` | `_initial_state` new keys; `run_query` passes `allowed_datasources` and returns `schema_exploration` |
| `nl_query/router.py` | `/query` passes `allowed_datasources` |
| `nl_query/schemas.py` | `NLQueryResponse.schema_exploration` |
| `nl_query/intent/classifier.py` | `requests_data_values()` helper |
| `nl_query/table_reranker.py` | 2026-10-29: optional `purpose` argument on `rerank_tables` (default unchanged), so schema exploration can reuse it |
| `chat/socket_handlers.py` | Passes `allowed_datasources` |
| `chat/service.py` | New event, persistence, audit skip, `message_order` |
| `chat/schemas.py` | `MessageResponse.schema_exploration` |
| `chat/reasoning_steps.py` | Step label |
| `db/models/chat.py` | `schema_exploration` column, `clock_timestamp()` default, `message_order()` |
| `insights/service.py` | Report turn pairing uses `message_order()` |
| `core/report_generator.py` | Schema-exploration turns: under "Relationships", the ERD diagram plus a legend, then the relationship list |
| `glossary/service.py`, `glossary/schemas.py` | Built-ins merged; `is_builtin`; optional `datasource_id` |
| `web/app/insight/page.tsx` | Event, render branch, composer indicator, synchronous refs, `onDone` fallback |
| `api/README.md` | Operator summary (config, access, limitations) — updated 2026-10-28 |
| `web/app/component/glossary/GlossaryMentionPicker.tsx`, `web/app/glossary/page.tsx` | Built-in display |
| `web/lib/utils/markdown.utils.tsx`, `web/app/design.css` | `` `name` `` rendering, tag safety |

---

## 7. Data model

### 7.1 No new tables, one new column

| Change | Table | Why |
| --- | --- | --- |
| **New column** `schema_exploration JSONB NULL` | `chat_messages` | Stores the validated structured answer so a reload shows the same cards. `NULL` for every other kind of turn. Alembic `0029_chat_schema_exploration`. |
| **Changed default** for `created_at` (ORM-side `clock_timestamp()`, no migration) | `chat_messages` | The question and answer of a turn used to share one timestamp (§10). |
| **No row** for the built-in glossary entry | (none) | `@schema-exploration` is defined in code (`builtin_terms.py`) so it appears for every tenant and datasource without seeding. |

> The shared dev database already has this column, added by hand. The revision is idempotent,
> so running it there only records the stamp.

### 7.2 ERD: tables schema exploration reads and writes

```mermaid
erDiagram
    datasources ||--o{ table_annotations : "annotated by"
    datasources ||--o{ column_annotations : "annotated by"
    datasources ||--o{ table_relationships : "relationships of"
    datasources ||--o{ m3_table_embeddings : "M3 index of"
    datasources ||--o{ kg_column_embeddings : "column vectors of"
    datasources ||--o{ m3_column_embeddings : "M3 column index of"
    datasources ||--o{ m3_code_lookup_sources : "lookup declarations of"
    column_annotations ||--o| m3_column_embeddings : "column_annotation_id"
    table_annotations |o--o{ column_annotations : "soft link table_annotation_id"
    chat_conversations ||--o{ chat_messages : contains
    datasources |o..o{ chat_conversations : "datasource_id (no FK)"
    chat_messages |o..o| nl_query_history : "query_id (soft FK)"
    datasources |o..o{ activity_log : "resource_id"
    tenant_model_config ||..o{ token_usage_log : "same tenant_id"

    datasources {
        uuid id PK
        string tenant_id
        string name "key of the feat read grants"
        string default_schema
    }
    table_annotations {
        uuid id PK
        uuid datasource_id FK
        string schema_name
        string table_name
        text description "READ: shown to the model as data"
        text business_description "READ: fallback description; lexical"
        jsonb synonyms "READ: also called; lexical"
        text grain "READ"
        string semantic_role "READ: role"
        jsonb business_domains "READ: lexical"
        string data_quality_flag "READ: caveat"
        text coverage_note "READ: caveat"
        bool is_stale "READ: stale tables excluded"
    }
    column_annotations {
        uuid id PK
        uuid datasource_id FK
        string table_name
        string column_name
        text annotation "READ: column description"
        text business_description "READ: fallback description; lexical"
        jsonb synonyms "READ: also called; lexical"
        string semantic_role "READ"
        string unit "READ"
        string temporal_role "READ"
        jsonb value_semantics "READ: code_domain key only"
        string data_quality_flag "READ: caveat"
        text coverage_note "READ: caveat"
        string data_type "READ"
        bool is_nullable "READ"
        bool is_primary_key "READ"
        bool is_foreign_key "READ"
        bool pii_flag "READ: the ONLY source of is_pii"
        string sensitivity_tag "READ: restricted hidden without clearance"
        bool is_stale "READ: stale columns excluded"
    }
    table_relationships {
        uuid id PK
        uuid datasource_id FK
        string from_table
        string from_column
        string to_table
        string to_column
        string relationship_type "READ: cardinality"
        string discovery_method "READ: trusted methods only; declared vs inferred"
        text join_condition "READ: vetted by trusted_graph; becomes via + note"
    }
    m3_table_embeddings {
        uuid id PK
        uuid datasource_id FK
        string table_name
        vector embedding "READ: document channel"
        vector heading_embedding "READ: heading channel"
        text embedded_text "READ: full-text channel"
        string embed_model "READ: provenance filter (NULL kept)"
    }
    kg_column_embeddings {
        uuid id PK
        uuid datasource_id FK
        string table_name
        string column_name
        vector embedding "READ: column channel fallback"
    }
    m3_column_embeddings {
        uuid id PK
        uuid datasource_id FK
        uuid column_annotation_id FK
        string table_name
        string column_name
        vector embedding "READ: column channel"
        string embed_model "READ: provenance filter"
    }
    m3_code_lookup_sources {
        uuid id PK
        uuid datasource_id FK
        string table_name "READ"
        string code_column "READ: role, if visible"
        string label_column "READ: role, if visible"
        string discriminator_column "READ: role, if visible"
        string parent_column "READ: role, if visible"
    }
    chat_conversations {
        uuid id PK
        uuid datasource_id
        string schema_name
        string user_id
        string title "WRITTEN: auto-title on first turn"
    }
    chat_messages {
        uuid id PK
        uuid conversation_id FK
        string role "user / assistant"
        text content "WRITTEN: question, or markdown answer"
        string intent "WRITTEN: schema_exploration"
        string route "WRITTEN: schema_exploration"
        text_array tables_used "WRITTEN: tables in the answer"
        uuid query_id "WRITTEN"
        jsonb schema_exploration "NEW COLUMN: structured answer"
        timestamp created_at "clock_timestamp() for new rows"
    }
    nl_query_history {
        uuid id PK
        uuid datasource_id
        text question "WRITTEN"
        text_array tables_selected "WRITTEN: tables in the answer"
        text generated_sql "empty: no SQL"
    }
    activity_log {
        uuid id PK
        string user_id
        string action "WRITTEN: query_executed"
        string resource_id "datasource id"
        jsonb details "source=schema_exploration, question, tables"
    }
    tenant_model_config {
        uuid id PK
        string tenant_id
        string provider_narrative "READ: which LLM"
        string provider_embed "READ: which embedder"
    }
    token_usage_log {
        uuid id PK
        string tenant_id
        string use_case "WRITTEN by the M9 tap"
        int total_tokens
        float estimated_cost_usd
    }
```

### 7.3 What one tagged turn writes

| # | Table | Row | Written by | New / existing |
| --- | --- | --- | --- | --- |
| 1 | `chat_messages` | User row: `role=user`, `content` = the original text including the token | `run_message_pipeline` | Existing |
| 2 | `nl_query_history` | One row: `question`; at the end `tables_selected` = answer tables, `generated_sql` empty | `run_message_pipeline` | Existing |
| 3 | `activity_log` | `action=query_executed`, `resource_type=datasource`, `details = {source: "schema_exploration", schema_name, question, tables, confidence, elapsed_seconds}`. Written on its own session from inside the node. The generic chat row is skipped for these turns. | `service._audit` → `log_activity` | **New** usage of an existing table |
| 4 | `token_usage_log` | One row per LLM call (1–4), plus the embedding call | M9 taps in `llm_factory` | Existing |
| 5 | `chat_messages` | Assistant row: `content` = markdown summary, `narrative_summary`, **`schema_exploration` JSONB**, `intent`/`route` = `schema_exploration`, `tables_used`, `query_id` | `run_message_pipeline` | Existing row, **new column** |
| 6 | `chat_conversations` | `title` set from the first question if still "New conversation" | `run_message_pipeline` | Existing |

Nothing else is written. No artifacts, no export files, no result-cache entry, no embeddings, and no
annotation or relationship rows.

### 7.4 The stored answer (`chat_messages.schema_exploration`)

```json
{
  "mode": "schema_only",
  "question": "where is branch information stored?",
  "summary": "Branch information lives in `BRANCH`. `ACCOUNTS.BR_CD` links each account to it.",
  "tables": [
    {
      "table_name": "BRANCH", "schema_name": "CBS", "purpose": "branch master",
      "relevance": "primary", "pii_column_count": 0,
      "synonyms": ["service outlet"], "grain": "one row per branch office",
      "role": null, "data_quality": null,
      "columns": [
        { "column_name": "BR_CD", "data_type": "VARCHAR2(5)", "is_primary_key": true,
          "is_foreign_key": false, "nullable": false, "description": "Branch code",
          "is_pii": false, "sensitivity_tag": "public", "sample_values": [],
          "why_relevant": "branch key",
          "synonyms": ["sol id"], "unit": null, "data_quality": null }
      ]
    }
  ],
  "relationships": [
    { "from_table": "ACCOUNTS", "from_column": "BR_CD", "to_table": "BRANCH", "to_column": "BR_CD",
      "relationship_type": "many-to-one", "source": "declared",
      "explanation": "each account belongs to one branch" }
  ],
  "join_paths": [
    { "path": ["ACCOUNTS", "BRANCH"],
      "description": "each account with the branch that holds it",
      "via": ["ACCOUNTS.BR_CD = BRANCH.BR_CD"] }
  ],
  "confidence": "high",
  "caveats": [],
  "live_data_note": null,
  "candidate_tables": [],
  "stats": { "retrieved_tables": 8, "dropped_tables": 0, "pii_overwrites": 0,
             "filled_tables": 0, "exact_tables": 0, "compact_tables": 1, "followup": 0 }
}
```

`synonyms`, `grain`, `role` and `data_quality` (tables) and `synonyms`, `unit` and `data_quality`
(columns) were added on 2026-10-28. They are optional with defaults, so a stored answer without
them still validates against the strict model and renders in the card and PDF report.

---

## 8. Access control in detail

| Level | Grant (existing M10) | Applied where |
| --- | --- | --- |
| Datasource | `feat:{datasource_name}:read` (`get_allowed_datasources`) | `explore()` refuses before any read. **New** for chat: the SQL pipeline only enforces this indirectly. |
| Table | `{datasource_name}:table:{table}:read` (`get_allowed_tables`) | `UPPER(table_name) = ANY(:allowed_upper)` **inside** every retrieval, catalog and relationship query, so the top-k fills with permitted rows. Case-insensitive, matching `sql_validator.find_unauthorized_tables`, because Oracle grants are uppercase. |
| Column | Sensitivity (M2): `restricted` hidden unless `{datasource_name}:column:restricted:read`, or administrator clearance (`hide_restricted_columns`) | Same predicate the SQL pipeline uses, in the catalog and in both column-vector sources and the identifier channel (the M3 column index never holds restricted columns, and its live join also catches a column restricted after its last index run). PII and confidential columns are **listed and labelled**. No values exist to mask, because nothing reads values. A lookup declaration names a column only if that column is in the governed catalog. |
| Relationship / join path | Both ends granted and known; **both join columns visible**; a curated condition naming no hidden identifier | Loaded through `trusted_graph.load_trusted_relationships`, the SQL pipeline's join authority. A join on a `restricted` column (without clearance), on a stale column, or with a curated `join_condition` that mentions a hidden column or an unbindable identifier is dropped whole, never shown partially. It is then dropped **before** the BFS if an endpoint is ungranted, so a restricted table is never a node, a hop or a gap in a path. |
| Final answer | All of the above | `validator.ground()` re-checks every table, relationship and path (defence in depth). |

`insightx-admin` bypasses grants as everywhere else, and, as everywhere else, does **not** grant
data clearance.

---

## 9. Configuration (`api/.env`, all optional)

| Setting | Default | Meaning |
| --- | --- | --- |
| `SCHEMA_EXPLORATION_TABLE_TOP_K` | 20 | Fused tables kept after RRF |
| `SCHEMA_EXPLORATION_COLUMN_TOP_K` | 40 | Column candidates voting for tables |
| `SCHEMA_EXPLORATION_CHANNEL_DEPTH` | 30 | Rows per retrieval channel before fusion |
| `SCHEMA_EXPLORATION_SEED_TABLES` | 6 | BFS seeds (top fused tables) |
| `SCHEMA_EXPLORATION_GRAPH_MAX_DEPTH` | 2 | BFS hop limit |
| `SCHEMA_EXPLORATION_GRAPH_MAX_NODES` | 40 | Cap on tables reached by expansion |
| `SCHEMA_EXPLORATION_CONTEXT_TOKEN_BUDGET` | 8000 | Approximate tokens of metadata shown to the model |
| `SCHEMA_EXPLORATION_MAX_COLUMNS_PER_TABLE` | 30 | Per-table column cap in the context |
| `SCHEMA_EXPLORATION_LLM_TIMEOUT_SECONDS` | 60 | Budget per reasoning round |
| `SCHEMA_EXPLORATION_LLM_RECOVERY_SECONDS` | 30 | Deadline of the one low-effort retry after a timeout, token runaway or transient provider fault, on top of the budget above; 0 turns it off |
| `SCHEMA_EXPLORATION_LLM_MAX_TOKENS` | 2000 | Model output ceiling |
| `SCHEMA_EXPLORATION_LLM_PURPOSE` | `narrative` | M9 purpose of the reasoning call: `narrative` or `sql` (the tenant's strongest configured model). Unmeasured either way. |
| `SCHEMA_EXPLORATION_RERANK_ENABLED` | `true` | Table selection by the SQL pipeline's re-ranker before the context is built (§1.2). `false` skips the extra model call and restores the fused order. |
| `SCHEMA_EXPLORATION_RERANK_CANDIDATES` | 36 | Candidates the re-ranker sees (`table_reranker` caps it at 36). |
| `SCHEMA_EXPLORATION_RERANK_PURPOSE` | `sql` | M9 purpose of the selection call: `sql` (the chat pipeline's choice) or `narrative` (faster, measured slightly worse, §1.2). |

Settings that are not this mode's own but change what it reads: `M3_COLUMN_INDEX_ENABLED`
(default `true`). When off, the column-vector channel uses `kg_column_embeddings` only.
`RETRIEVAL_LEXICAL_OR_ENABLED` sets the full-text query form, the same as in the SQL pipeline.
`COLUMN_GOVERNANCE_ENABLED` is the governance kill switch, read through
`hide_restricted_columns`.

There is no feature flag, role or permission for this feature.

---

## 10. Fixes made while building it

| Problem the user saw | Cause | Fix |
| --- | --- | --- |
| A blank "0 rows · 0.00s" answer that appeared correctly only after a refresh | The chat page copied the in-flight turn into a ref inside a `useEffect`, which runs after paint. When `schema_exploration`, `narrative` and `done` arrived milliseconds apart, `onDone` read an old, empty copy. Reproduced 40/40 in a harness; 0/40 after the fix. | Write-through setters update the ref synchronously (`page.tsx`). If nothing of the turn arrived, `onDone` loads the saved message by id. |
| After a reload, an answer sometimes appeared **above** its question | Question and answer are written in one transaction, and Postgres `now()` is the transaction start, so all 1,001 stored turns had identical timestamps. 164 answers rendered above their question in 66 of 212 conversations. | New rows use `clock_timestamp()`. Every reader orders through `message_order()`, which breaks ties as question-first; this also fixes PDF report turn pairing. |
| `<code>applicant</code>` shown literally in answers | The model chose HTML to mark identifiers; the UI renders no HTML. | The prompt asks for backticks; `clean_model_text` converts tags on every model field; the UI renders `` `name` `` as a monospace label and converts old saved tags. |
| (2026-10-28, latent) One unavailable index could fail the whole turn | All retrieval channels ran on one session with no savepoints. A database-level error in any of them (a missing table on a DB stamped from another branch, a vector dimension mismatch) put the PostgreSQL transaction into the aborted state, so the catalog reads after it failed too. | One channel at a time, each in `db.begin_nested()`; relationships and lookup declarations are savepointed as well and fail open. |
| (2026-10-28) A join on a restricted column could show its name | Relationships were filtered by table grants only. A relationship whose key was a `restricted` column, or whose curated `join_condition` mentioned one, still appeared, with the column name in the relationships table and in `via`. | Relationships come from `trusted_graph.load_trusted_relationships`, which requires both join columns to be visible and parses curated conditions for hidden identifiers. |
| (2026-10-28) Transformed joins shown as a join that matches nothing | `via` was always `A.x = B.y`. For ORBHRM's prefixed codes (`PYHDRCDE \|\| PYSOFCDE = PYDIVCDE AND PYHDRCDE = 'DV'`) that equality returns no rows. | `Edge.condition` is the curated predicate when one is stored. Its `NOTE:` becomes a caveat. |
| (2026-10-28) Structured-only documentation invisible | Tables and columns documented only through the Structured metadata editor or AI generation (`business_description`, `synonyms`) rendered as "(none)" and could not be found by their business names. | Same description precedence as the SQL pipeline, synonyms in the lexical channels, and the M3 column index (whose cards include them) as the column-vector source. |
| (2026-10-28) A named table not returned first | "what does PYEMPMAS contain?" depended on fusion to rank `PYEMPMAS`. | Exact mentions are pinned first and always seed the graph. Measured on the dev DB: `PYEMPMAS` is now first for that question on both HR datasources. |

---

## 11. Tests

All backend tests are pure, with no database and no model: a `FakeDB` applies the same predicates
the SQL encodes, and fake `get_chat` and embedder functions are injected.

| File | Covers |
| --- | --- |
| `api/tests/test_schema_exploration_intent.py` | Token variants, stripping, priority over every other detector, all three classifier modes, graph topology |
| `api/tests/test_schema_exploration_access.py` | Grant filter inside every SQL statement, datasource refusal, restricted columns, BFS never crossing an ungranted table, validator removing out-of-scope items, case-insensitive grants |
| `api/tests/test_schema_exploration_graph.py` | Depth and node caps, cycles, islands, shortest paths, duplicate edges, declared/inferred mapping |
| `api/tests/test_schema_exploration_validator.py` | Hallucinated tables, columns and sample values removed; `is_pii` overwritten both ways; field allowlist; join-path `via`, descriptions and cap |
| `api/tests/test_schema_exploration_e2e.py` | The branch question end to end with a mocked model; live-data note; prompt-injection delimiting; repair retry; expansion round; fallbacks; audit row; node adapter |
| `api/tests/test_schema_exploration_isolation.py` | **Proof of the metadata-only rule:** import-graph walk, run with pool and executor patched to raise, node is a dead end |
| `api/tests/test_schema_exploration_text_format.py` | HTML-to-backtick cleaning on every model field |
| `api/tests/test_schema_exploration_metadata.py` | The 2026-10-28 upgrade: per-channel savepoints and fail-open channels, relationships unavailable, M3 column index preferred over KG, embedding provenance filter (and its absence when unknown), singular/term variants, table and column synonyms, business descriptions, word-start prose matching, exact table pins (incl. never an ungranted one), structured metadata in the context and the answer, lookup declarations naming only visible columns, data-quality flags in prompt/card/caveats, joins on restricted columns hidden without clearance, untrusted discovery methods, curated conditions as `via` with their note, curated conditions naming hidden columns dropped, compact rendering before omission, column-less cards filled, follow-up detection and use, the node's previous-question lookup, configurable model purpose, fallback purpose from the stored description |
| `api/tests/test_schema_exploration_selection.py` | The 2026-10-29 upgrade: selection off / nothing to choose (no model call), picked tables moved first with the rest in order and invented names dropped, grants / clearance / purpose / depth passed to the re-ranker, fail-open on a raising re-ranker and on a failing model, picked tables rendered first and used as graph seeds, ungranted tables never reaching the re-ranker; `distinct_text`; table business description and notes in full blocks only, role and domains kept compact; column business description and notes on matched columns only (unmatched columns render as before); the new lexical fields in the SQL and a table / column found only through its extended annotation or semantic role |
| `api/tests/test_chat_message_order.py` | `clock_timestamp()` default and question-first ordering in every reader |
| `api/tests/test_insight_schema_exploration.py` | Schema-exploration turns rendered in PDF reports |
| `api/tests/test_erd_renderer.py` | The PDF diagram: nothing to draw → none; joined tables at most one layer apart; boxes never overlap; joined columns always shown; every line ends on its column's row at a box edge; no two lines share a horizontal segment; dashed inferred joins and crow's-foot kinds; scaled to fit and never enlarged; malformed payloads never raise; the report PDF carries it |
| `api/tests/schema_exploration_fakes.py` | Shared fake schema, FakeDB (now also mirroring savepoints, `trusted_graph`'s two queries, the M3 column index, lookup declarations, both lexical channels, and injectable channel failures), users and model doubles |

Run them with `cd api && pytest tests/test_schema_exploration_*.py tests/test_chat_message_order.py tests/test_insight_schema_exploration.py`
(136 tests on 2026-10-28).

Beyond the fakes, the new SQL was executed read-only (one transaction, rolled back, fake embedder
and model, audit off) against the shared dev metadata DB on 2026-10-28 for the three largest
datasources (340, 118 and 62 annotated tables). Every channel ran with no degraded channel, the
column-vector channel was served by `m3_column_embeddings`, and the provenance filter resolved
`ollama:snowflake-arctic-embed2:latest`. Retrieval, graph and context took about 200–500 ms per
question, with the embedding call excluded because the embedder was faked. This proves the SQL is
valid and the plumbing works. It is **not** an accuracy measurement: with a fake vector, the
dense rankings mean nothing.
The frontend has no test runner; it is verified with `npm run build`, `npm run lint` and rendered
screenshots.

---

## 12. Known limitations

- **A column is visible only if `column_annotations` has a row for it.** Coverage is complete after an M2 reconcile and partial before. Type and nullability may be unknown for never-introspected rows, and the answer says so.
- **No sample values.** No annotation table stores them, so `sample_values` is always empty and the model may not invent any.
- **Column vectors come from the M3 column index**, which is refreshed by index runs, not by a question. A column annotated since the last index run is found lexically until the next run. The KG vectors are used only when the M3 index has nothing for the datasource.
- **No confidence score on relationships.** `table_relationships` stores none. "Inferred" means value-overlap discovery plus human approval.
- **A relationship is shown only when both join columns have a `column_annotations` row** (the trusted-graph rule). Before an M2 reconcile has created stub rows, an FK between two partly documented tables can be missing from the answer.
- **Lexical matching is substring-based** for names, synonyms and annotations (word-start for table prose). A short, common term can still pull in loosely related columns; the vector channels and RRF dilute that but do not remove it.
- **Follow-ups look back one turn**, and only when that turn was also `@schema-exploration`. The previous answer's tables are not reused directly; they come back because its question is searched again.
- **Table selection costs one more model call** (§1.2): about 6–7 s on average with the SQL model on OpenRouter, more in the slow tail. `SCHEMA_EXPLORATION_RERANK_ENABLED=false` removes it; `SCHEMA_EXPLORATION_RERANK_PURPOSE=narrative` makes it faster and slightly less accurate. It can promote at most six tables, so a question that needs more (H10 needs ten) still relies on the fused order for the rest.
- **Extended annotations are clipped** to 400 characters per table and 200 per matched column in the context. They are matched in full by retrieval, but a note whose useful part comes later is shown only in part.
- **Query rules are not shown.** Datasource query rules (`m3_query_rules`) are free text that can name any table, so they could reveal ungranted names. They stay in the SQL pipeline only.
- **Model prose is checked by shape.** Sentences naming an identifier the caller may not see are removed (`validator._ProseGuard`), but a bare lower-case single word cannot be told apart from English, so an ungranted table named `salaries` is caught only when the model backticks it, as it is told to.
- **Composite keys are inferred structurally.** `table_relationships` stores no constraint name, so plain equalities between one table pair count as one key when each side's columns all differ (`graph._is_composite_key`). Two independent relationships with that exact shape would read as one key.
- **Measured cost** on ORBHRM (118 tables, 2,095 annotated columns) before 2026-10-28: retrieval, graph and context took a p50 of about 210 ms, of which about 57 ms was the embedding call. The 2026-10-28 dev-DB check (fake embedder, so the embedding call is excluded; medians of 5 runs from a developer machine to the shared DB) measured these stages. ORBHRM, 118 tables and 73 trusted edges: known tables 4 ms, retrieval 163 ms, trusted edges 48 ms, catalog 33 ms. A 340-table schema with 810 edges: 8 / 270 / 95 / 25 ms. Retrieval is the largest part: six channels one after another, each with a SAVEPOINT/RELEASE round trip, plus the embedding-fingerprint read. That is the price of making one failing channel harmless. These were not measured on the same machine as the earlier figure, so the two are not a like-for-like comparison. The model call still dominates the total. No accuracy before/after measurement has been made for this change.
