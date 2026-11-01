"""
app/modules/nl_query/schema_exploration/
─────────────────────────────────────────
`@schema-exploration` chat mode — answers questions ABOUT the schema ("where
is branch information stored, and how does it relate to accounts?") from
InsightX's OWN metadata: M2 table/column annotations, `table_relationships`,
and the M3 embedding index. The target database is never contacted.

Pipeline (service.py orchestrates; each step is its own module):

    access.py          — the caller's scope, from the EXISTING M10 helpers
    retrieval.py       — hybrid table + column retrieval, access-filtered in SQL
    graph.py           — bounded, access-aware BFS over table_relationships
    context_builder.py — allowlisted, token-budgeted metadata context
    prompts.py         — the prompt templates
    reasoner.py        — the M9 LLM call, JSON parse/repair, one expansion round
    validator.py       — grounding + access re-check + stored-PII overwrite
    schemas.py         — the response contract (Pydantic)
    config.py          — sizing knobs (settings.schema_exploration_*)

STRUCTURAL ISOLATION — the whole point of keeping this a separate package.
Nothing in here may import, directly or transitively, any module that can
open a connection to a registered datasource: app.core.datasource_pool, the
nl_query executors, datasources.schema_inspector / drivers / service, the
knowledge-graph containment verifier, or the deviation detector. The metadata
DB (SQLAlchemy AsyncSession handed in by the graph) is the only data source.
tests/test_schema_exploration_isolation.py walks the import graph and fails
if that ever changes, and additionally runs the service end-to-end with the
pool and executor monkeypatched to raise.
"""
