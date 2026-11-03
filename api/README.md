# InsightX API

FastAPI backend. Dev commands, architecture, auth and per-module notes live in the repository
root's `CLAUDE.md`; this file holds operator-facing sections for individual features.

## Schema exploration (`@schema-exploration`)

Write `@schema-exploration` anywhere in a chat message and the question is answered **about the
schema** instead of from the data: which tables and columns hold a concept, their types, keys,
nullability, descriptions and PII status, and how the tables relate (declared vs inferred
relationships, join paths). The answer is built only from InsightX's own metadata — the M2 data
dictionary, `table_relationships`, and the M3/Knowledge-Graph embedding indexes. **The target
database is never contacted: no connection, no SQL, no sampling.** The token is also offered by
the chat composer's "@" picker as a built-in glossary entry on every datasource.

### How a turn flows

```
message with @schema-exploration
  │  export_detector_node (first graph node, every classifier mode): deterministic token check,
  │  token stripped, route = schema_exploration, no LLM spent on recognising it
  ▼
schema_exploration_node → schema_exploration/service.explore()
  [2] access     AccessScope from the EXISTING M10 helpers (feat:{ds}:read, {ds}:table:{t}:read,
                 data clearance, restricted-column rule) — resolved once, reused by every step
  [3] retrieval  six channels run concurrently, grant filter INSIDE every SQL statement:
                 table document / heading vectors + full-text (m3_table_embeddings),
                 column vectors (kg_column_embeddings, when discovery has populated it),
                 identifier + annotation matching on columns (name, synonyms, descriptions,
                 semantic role, unit, temporal role, extended notes; finds BR_CD for "branch")
                 and tables (name, synonyms, domains, descriptions, grain, role, extended notes),
                 fused with the SQL pipeline's own Reciprocal Rank Fusion; columns vote for tables
  [3b] selection the SQL pipeline's LLM table re-ranker (table_reranker.py) reads the top 36
                 candidates' annotation cards + trusted joins and names the tables the question
                 needs; they are rendered first and seed the join paths (fails open to [3]'s order)
  [4] graph      ONE query over table_relationships, edges to unpermitted or unknown tables dropped,
                 bounded BFS from the top seeds, shortest join paths between seeds
  [5] reasoning  one call through the M9 LLM seam (tenant's "narrative" model, JSON schema output,
                 one repair retry, at most ONE expansion round the model may request)
  [6] grounding  every table / column / relationship / path re-checked against the loaded,
                 access-filtered metadata; is_pii overwritten from the stored flag; anything
                 else dropped and logged; empty survivor set → honest "no confident match"
  [7] response   SchemaExplorationResponse (socket event `schema_exploration`, persisted in
                 chat_messages.schema_exploration JSONB, rendered as table cards) + a markdown
                 summary in `content` for any client without the card; activity-log row with
                 source=schema_exploration and the returned tables
```

### What the answer shows

* **Table cards** — columns with type, PK/FK, NOT NULL, description, and a PII badge from the
  stored flag; the collapsed header counts PII columns. Since 2026-10-28 also the curated
  structured metadata (business description as the fallback description, synonyms, grain, unit,
  the role of a declared lookup table) and any data-quality flag (stale / deprecated / masked),
  which is also always repeated as a caveat. A table the model named without any column is
  filled with its join and key columns.
* **Relationships** — the table (from / to column, cardinality, declared vs inferred), and
  directly under it an **ERD-style diagram** of the same relationships: one box per table, the
  joined columns shaded, a line from column to column with crow's-foot ends (bar = one,
  prongs = many, none = unknown), inferred joins dashed, tables that are only the far end of a
  relationship drawn with a dashed outline. Hover or focus a table to trace its joins; "Fit to
  width" scales a wide diagram into the chat column. "Save as insight" PDF reports carry the same
  diagram as native vector graphics (`app/core/erd_renderer.py`, a port of the layout below,
  scaled to the page; since 2026-10-28). Plain SVG, no library
  (`web/lib/utils/erd-layout.utils.ts` + `web/app/component/insight/SchemaRelationshipDiagram.tsx`).
  Layout: tables in columns by breadth-first distance from the answer's primary tables (so a
  line only ever spans adjacent columns and never crosses a box), each table placed level with
  the tables it joins to, one vertical lane per line in each gap, ordered so two lines never share
  a horizontal segment.
* **Join paths** — the table chain, a **short plain-language description of what data the join
  returns** ("each account with the name and region of the branch that holds it"), and under it
  the join condition of every hop (`via`, from `table_relationships`). The graph's shortest paths
  are listed in the prompt (`<suggested_join_paths>`) so the model describes them; a path the
  model did not describe gets one built from the stored table descriptions
  (`validator.path_summary`). Paths found only by the graph walk are shown only when both ends are
  tables of the answer, at most `validator.MAX_JOIN_PATHS` (8) per answer.

Package: `app/modules/nl_query/schema_exploration/` (`access`, `retrieval`, `graph`,
`context_builder`, `prompts`, `reasoner`, `validator`, `schemas`, `service`, `config`). Graph
adapter: `agent/nodes/schema_exploration_node.py`. Token detector:
`intent/deterministic.py::strip_schema_exploration_token`.

### Config knobs (`.env`, all optional)

| Setting | Default | Meaning |
| --- | --- | --- |
| `SCHEMA_EXPLORATION_TABLE_TOP_K` | 20 | fused tables kept after RRF |
| `SCHEMA_EXPLORATION_COLUMN_TOP_K` | 40 | column candidates voting for tables |
| `SCHEMA_EXPLORATION_CHANNEL_DEPTH` | 30 | rows per channel before fusion |
| `SCHEMA_EXPLORATION_SEED_TABLES` | 6 | BFS seeds (top fused tables) |
| `SCHEMA_EXPLORATION_GRAPH_MAX_DEPTH` | 2 | BFS hop limit |
| `SCHEMA_EXPLORATION_GRAPH_MAX_NODES` | 40 | hard cap on tables reached |
| `SCHEMA_EXPLORATION_CONTEXT_TOKEN_BUDGET` | 8000 | ≈tokens of metadata shown to the model (chars/4) |
| `SCHEMA_EXPLORATION_MAX_COLUMNS_PER_TABLE` | 30 | per-table column cap in the context |
| `SCHEMA_EXPLORATION_LLM_TIMEOUT_SECONDS` | 60 | wall-clock budget for the reasoning call(s) |
| `SCHEMA_EXPLORATION_LLM_RECOVERY_SECONDS` | 30 | deadline of the one low-effort retry after a timeout, token runaway or transient provider fault, on top of the budget above; 0 turns it off |
| `SCHEMA_EXPLORATION_LLM_MAX_TOKENS` | 2000 | output ceiling |
| `SCHEMA_EXPLORATION_LLM_PURPOSE` | `narrative` | M9 model purpose for the reasoning call (`narrative` or `sql`); unmeasured either way |
| `SCHEMA_EXPLORATION_RERANK_ENABLED` | `true` | table selection by the SQL pipeline's re-ranker before the context is built ([3b]); `false` skips the extra model call |
| `SCHEMA_EXPLORATION_RERANK_CANDIDATES` | 36 | candidates the re-ranker sees (its own maximum) |
| `SCHEMA_EXPLORATION_RERANK_PURPOSE` | `sql` | M9 purpose of the selection call (`sql`, as in chat, or the faster `narrative`) |

These are sizing knobs. There is no feature flag, no new role and no new permission: any
signed-in user can use the mode and sees exactly what M10 already lets them see.

### How access control is applied

* **Datasource**: `feat:{datasource_name}:read` (`guards.get_allowed_datasources`) is enforced
  outright — a missing grant refuses the request before any metadata is read. (Chat enforces it
  only indirectly for SQL turns; a mode whose output *is* the table list cannot rely on that.)
* **Tables**: `{datasource_name}:table:{table}:read` (`guards.get_allowed_tables`), applied as
  `UPPER(table_name) = ANY(:allowed_upper)` inside every retrieval, catalog and relationship query,
  so `top_k` fills with accessible rows instead of being post-filtered down to nothing. Comparison
  is case-insensitive, matching `sql_validator.find_unauthorized_tables` (the authoritative gate)
  rather than retrieval's exact-case match — Oracle roles are uppercase.
* **Columns**: there is no per-column grant in InsightX; column governance is the M2 sensitivity
  rule. `restricted` columns are excluded with the same predicate `context_builder` uses unless the
  caller holds `{datasource_name}:column:restricted:read` (administrators have full clearance).
  PII and confidential columns are *listed* (names, types,
  descriptions — the same information the SQL pipeline's prompt already carries) and labelled;
  no values exist to mask because nothing here reads values.
* **Relationships and paths**: loaded through the SQL pipeline's own join authority,
  `nl_query/trusted_graph.load_trusted_relationships` (since 2026-10-28): approved discovery
  methods only, both join columns currently visible to the caller (non-stale, not `restricted`
  without clearance), and a curated `join_condition` that names a hidden identifier rejects the
  whole edge. On top of that, an edge with either endpoint outside the grant set (or outside the
  non-stale metadata catalog) is dropped *before* the BFS, so a restricted table is never a node,
  a hop, or a gap in a path.
* **Defence in depth**: `validator.ground()` re-checks every item in the final answer against the
  same scope and drops violations with a log line. Admin bypass (`insightx-admin`) applies to
  grants exactly as elsewhere; as elsewhere, it does **not** grant data clearance.

### Measured (largest registered datasource — ORBHRM: 118 tables, 2,095 annotated columns, 496 column vectors)

* `EXPLAIN ANALYZE`: every query carries the grant predicate. The vector queries plan as a
  bitmap scan on the `(datasource_id, tenant_id, schema_name)` index plus a sort — the planner
  prefers it over HNSW because a single datasource's slice (62 / 496 rows) is far smaller than an
  HNSW probe; 0.5–8 ms. Identifier matching over 2,095 columns: ~25 ms. Relationships: <1 ms.
* Retrieval + graph + context, LLM excluded: **p50 ≈ 210–226 ms, p95 ≈ 255–290 ms** over 15 runs
  (5 questions × 3), of which the question embedding is ≈57 ms. Measured with both an admin scope
  and a 59-of-118-table grant.

* Table selection and annotation-aware retrieval (2026-10-29, HR Test DB Dump, 30-case ERA HR
  validation set, one run each): expected tables shown to the model in full 50 → 70 of 80; final
  answer recall 66 → 68 of 80 (a small gain, within run-to-run noise); mean time per question
  17.3 → 19.7 s, p90 41.9 → 27.9 s. Details: `docs/schema_exploration/SCHEMA_EXPLORATION.md` §1.2.

### Known limitations

* **A column is visible only if `column_annotations` has a row for it** — complete after an M2
  reconcile (stub rows for every live column), partial before. `data_type` / `nullable` can be
  unknown for never-introspected rows; the answer says so rather than guessing.
* **No sample values.** InsightX stores none in any annotation table; the contract's
  `sample_values` is always empty and the model is forbidden from inventing any.
* **Column vectors come from the M3 column identity index** (`m3_column_embeddings`, refreshed by
  every index run; since 2026-10-28). The Knowledge-Graph vectors (`kg_column_embeddings`) are
  only the fallback when that index is disabled or empty for the datasource. Lexical matching
  (names, synonyms, business descriptions) still runs either way — it is what finds `BR_CD`.
* **No confidence number on relationships.** `table_relationships` carries none; `source` is
  derived from `discovery_method` (`value_overlap_verified` → inferred, else declared) and
  cardinality from `relationship_type` (`unknown` when absent).
* Relationships to tables with **no metadata at all** are not shown (the answer could name but
  never describe them).
* The LLM-classified `schema_exploration` route for *untagged* questions uses this same pipeline
  (`route_intent`), so a broad "what tables do we have?" returns the most relevant tables, not all.
* `pii_flag` is `NOT NULL DEFAULT false`, so there is no "unclassified PII" state to log; the
  unclassified state that does exist is `sensitivity_tag IS NULL`, counted per request in the
  log.
