"""
app/modules/query_rules
───────────────────────
DATASOURCE QUERY RULES — short conventions the data team writes per
(datasource, tenant, schema), injected deterministically into the SQL prompt
and the semantic critic.

Why: SQL models build almost-right SQL for multi-clause business definitions
and drop one or two clauses — a different one each time. Cross-table
conventions ("a current employee is …", "averages per group include members
with zero events") used to live only inside one table's annotation, so they
vanished whenever that table was not selected and were cut from the critic's
capped schema context.

Two properties make rules reliable, and both are load-bearing:
  * NOT retrieved by similarity — a rule applies ALWAYS, or when ANY of its
    trigger tables is among the selected tables. No embeddings involved.
  * ADDS TEXT ONLY — never adds tables to the context, never rewrites SQL.
    The model reads the rule as guidance; a stronger model is never
    overridden by a deterministic rewrite.

Layout:
  rendering.py  pure functions — validation, selection, the prompt block
  service.py    CRUD, list summary, preview, generation-time loading
  schemas.py    Pydantic request/response models
  router.py     /api/v1/query-rules/{datasource_id}?schema_name=…

A datasource with no rules gets a byte-identical SQL and critic prompt.
"""
