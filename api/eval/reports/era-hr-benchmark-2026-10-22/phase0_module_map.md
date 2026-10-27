# Phase 0 — Module map (read from source, 2026-10-22)

Branch `dev/context-management` @ `6f8f5b0`. Target: **ERA HR DB**, Oracle
`10.11.200.37:1521/ORCLPDB1`, schema `ORBHRM`, datasource id
`162fe678-d864-4e4e-bf65-ce8fdf885782`, tenant `InsightX`.

## Graph (16 nodes, `app/modules/nl_query/agent/graph.py`)

`deterministic_gate` → `intent_classifier` → `export_detector` →
(`previous_result` | `question_resolver` | `chat_node` | `context_loader`) →
`table_selector` → `sql_generator` → `safety_validator` → `syntax_validator` →
`semantic_critic` → `sql_executor` → `visualization` → `result_analyzer` →
(`export_tool`) → END. Every node wrapped by `_traced()`.

## Stage table

| Stage | File | Responsibility | In → Out |
| --- | --- | --- | --- |
| Intent | `intent/classifier.py` (+`contract.py`, `deterministic.py`, `history.py`, `context_policy.py`) | 5-stage classify: lightweight → normalize → escalate → verifier → fallback | question + history → `IntentContract` (route/relation/ops) |
| Gate | `intent/conversational_gate.py`, `agent/nodes/deterministic_gate.py` | greetings, out-of-domain, value-request guard | question → route short-circuit |
| Context load | `agent/nodes/context_loader.py`, `context_builder.ensure_index_fresh` | membership reconcile; blocks only if index unusable | ds/schema → freshness |
| Annotation load | `context_builder.py` (`build_schema_context`, `_deep_column_annotation`, `_build_table_document`) | renders DDL + curated semantics | `table_annotations`/`column_annotations` → `schema_context` |
| Embeddings | `app/core/llm_factory.get_embeddings` → Ollama `snowflake-arctic-embed2` (1024-d) | table document / identity vectors, column vectors | text → vector |
| Retrieval | `hierarchical_retrieval.retrieve_hierarchical`, `column_retrieval.py`, `trusted_graph.py`, `schema_graph.py` | 3-channel fusion (document dense, identity dense, lexical `ts_rank_cd`) by RRF + graph-first bridges + column evidence | question → ranked tables |
| Rerank | `table_reranker.py` | LLM promote-only pass over wider candidate pool (`sql` purpose) | candidates → final window |
| Value grounding | `code_grounding.py`, `value_checks.py` | code-domain literals, glossary `resolves_to` | question → grounded codes |
| Query rules | `query_rules/` + `table_selector._with_query_rules` | deterministic curated rules (`m3_query_rules`), `always`/`tables` scope, `required_tables` append | selected tables → `query_rules_context` |
| Dialect | `dialect.py` (`load_dialect`, Alembic 0025) | per-datasource syntax notes + business rules | ds/schema → `dialect_syntax`, `dialect_rules` |
| Semantic grounding | `retrieval_semantics.resolve_semantic_requirements` | binds a retrieval plan to authorized code facts | plan → `grounded_semantic_contract` |
| Prompt build | `context_builder.build_sql_prompt`, `agent/prompt_layout.py` | assembles sections; `legacy` uses the original templates | arguments → prompt string |
| Generation | `agent/nodes/sql_generator.py` | OpenRouter `openai/gpt-oss-120b` | prompt → SQL |
| Validation | `safety_validator.py`, `syntax_validator.py`, `sql_validator.py`, `result_shape.py` | DML regex + sqlglot AST + read-only txn + read-only DB user; hallucinated/unauthorized/restricted columns; cartesian join | SQL → pass/retry |
| Critic | `agent/nodes/semantic_critic.py` | 2 deterministic pre-checks + LLM review (8 categories), 1 revision | SQL+question → verdict |
| Execute | `agent/nodes/sql_executor.py`, `executors/oracle.py`, `execution_errors.py` | pooled Oracle, `SET TRANSACTION READ ONLY`, statement timeout, error classification | SQL → rows |
| Analyse | `agent/nodes/result_analyzer.py`, `visualization_builder.py` | narrative + viz spec + data-quality caveats | rows → answer |
| Eval | `eval/runner.py`, `eval/scope.py`, `eval/matcher.py`, `eval/datasets/orbhrm_golden.py` | suite registry, strict index preflight, grading | cases → scorecard |

## Confirmed environment

- SQL + narrative model: OpenRouter `openai/gpt-oss-120b`; embeddings Ollama
  `snowflake-arctic-embed2:latest` @ `10.11.200.99:11434`; intent model
  `google/gemini-2.5-flash` (`intent_prefer_local=False`).
- Metadata DB `10.11.200.99:5432/insightx_meta`; `alembic current` =
  `0025_datasource_dialect`; on-disk head = `0026_merge_dialect_query_rules`.
- ERA HR DB metadata: 62 annotated tables (62 with description), 1,055 column
  annotations (1,055 annotated), 64 relationships (10 with `join_condition`),
  62 table embeddings, 14 enabled query rules, dialect v10 (377 syntax +
  10,848 business-rule chars).
- Live row counts: 62/62 non-empty, **3,321,869 rows**. Largest: `PYACSLOG`
  955,788; `PYDLYATN` 630,938; `PYATNYER` 352,868; `PYCSTALL` 334,256;
  `PYSUMATN_LOG` 332,473. `PYEMPMAS` 511; `PYLEVDTL` 16,817;
  `ABSENT_APPROVAL_APPLICATION` 21,780.

## Normalized annotation fields (Alembic 0021) — population on ERA HR DB

| Field | Table-level | Column-level | Reaches prompt? |
| --- | --- | --- | --- |
| `business_description` | 60/62 (96.8%) | 982/1055 (93.1%) | yes — as the column/table description text (unlabelled) |
| `synonyms` | 60/62 | 397/1055 (37.6%) | yes — `Synonyms:` |
| `grain` | 60/62 | — | yes — `Grain:` |
| `semantic_role` | 60/62 | 495/1055 (46.9%) | yes — `Role:` |
| `business_domains` | 60/62 | — | yes — `Domains:` |
| `extended_annotation` | 49/62 (79.0%) | 252/1055 (23.9%) | yes — `Extended:` / `Extended table semantics` |
| `unit` | — | 50/1055 (4.7%) | yes — `Unit:` |
| `temporal_role` | — | 116/1055 (11.0%) | yes — `Temporal role:` |
| `value_semantics` | — | 105/1055 (10.0%) | yes — `Value semantics:` |
| `data_quality_flag` | 5/62 | 6/1055 | yes — inline warning |
| `coverage_note` | 4/62 | 11/1055 | yes — inline warning |
| `display_label_column` | 0/62 | — | n/a (unpopulated) |

Gating: these render only when `context_mode != "legacy"`
(`context_builder._schema_context_mode`). `retrieval_selective_context_enabled=True`
→ `generation_context_mode()` returns `selective` (first attempt) / `full`
(any retry), so they are included. Verified empirically in the live prompt.

Distinct-value distributions: `semantic_role` 40 distinct (top: audit 110,
code 110, date 51, identifier 47, dimension 47, measure 44); `temporal_role` 8
distinct (audit_timestamp 56, effective_from 20, effective_to 17, event_date 13);
`unit` 13 distinct (BDT 13, days 9, percent 9); `data_quality_flag` 3 distinct
(masked_constant 3, stale 2, deprecated 1).

## Reference-SQL validation (read-only, 300s cap)

All **72/72** non-excluded golden references execute successfully on ERA HR DB.
p50 48 ms, p95 9.3 s, max 16.3 s (H69). None exceeded 30 s. Three return zero
rows by data (H14, H62, H64 — tagged `empty-by-data`). No `REF_ERROR` cases.

Domain spread (tables touched): employee 49, attendance 34, leave 29,
absent 24, other 6.
