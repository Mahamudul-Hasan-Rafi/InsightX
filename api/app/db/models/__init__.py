# api/app/db/models/__init__.py
#
# Importing every model module here registers all ORM tables on
# `Base.metadata`. This matters in two places:
#   1. Alembic autogenerate (api/alembic/env.py) — it diffs Base.metadata
#      against the live DB, so EVERY model must be imported or Alembic would
#      think the un-imported tables should be dropped.
#   2. Base.metadata.create_all() in the SQLite test fallback (main.py).
#
# Keep this list complete: add a line whenever a new model module is created.
# Modules are imported for their side effect (defining the ORM classes), which
# is why the names are marked unused.

from . import (  # noqa: F401
    annotation,       # column/table annotations, table_relationships
    artifact,         # chat_artifacts
    async_job,        # async_jobs (202-style job status for long-running ops)
    auth_session,     # auth_sessions (server-side BFF login sessions)
    chat,             # chat_conversations, chat_messages
    code_domain,      # m3_code_lookup_sources, m3_code_domains, m3_code_row_annotations, m3_known_mistakes
    datasource,       # datasources
    datasource_dialect,  # datasource_dialects (curated per-datasource SQL rules)
    glossary,         # glossary_terms
    insight,          # insights
    insight_audit,    # insight_audit_log
    insight_share,    # insight_shares
    insight_version,  # insight_versions
    knowledge_graph,  # kg_column_embeddings, kg_relationship_candidates
    model_config,     # tenant_model_config
    nl_query,         # nl_query_history, nl_query_examples, m3_table_embeddings
    query_rule,       # m3_query_rules (datasource query rules, migration 0024)
    token_usage,      # token_usage_log
)
