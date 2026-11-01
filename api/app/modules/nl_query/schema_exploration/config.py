"""
schema_exploration/config.py
─────────────────────────────
Sizing knobs for the `@schema-exploration` pipeline, read from
`app.core.config.settings` (env: SCHEMA_EXPLORATION_*). Collected into one
frozen object so every step receives the same values for one request and a
test can hand in a small configuration without touching global settings.

None of these is a feature flag — the mode is always available and needs no
role — and none changes WHAT the caller may see, only how much of it is
examined per request.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.core.config import settings


@dataclass(frozen=True)
class SchemaExplorationConfig:
    # Retrieval
    table_top_k:      int   # fused tables kept after Reciprocal Rank Fusion
    column_top_k:     int   # column candidates (vector + identifier match) voting for tables
    channel_depth:    int   # rows fetched per retrieval channel before fusion

    # Relationship graph
    seed_tables:      int   # top-N fused tables used as BFS seeds
    graph_max_depth:  int   # BFS hop limit from each seed
    graph_max_nodes:  int   # hard cap on tables reached by expansion

    # LLM context
    context_token_budget:   int   # approx tokens (chars / 4) of metadata shown to the model
    max_columns_per_table:  int   # per-table column cap inside the context

    # Reasoning call
    llm_timeout_seconds: float
    llm_max_tokens:      int
    # M9 purpose of the reasoning call ("narrative" | "sql"). Defaulted so a
    # test can build a config without naming it.
    llm_purpose:         str = "narrative"
    # Deadline of the one low-effort attempt made when the first one runs out of
    # time or tokens (reasoner.py). Zero here, so a test-built config makes no
    # model call it did not ask for; production reads the setting.
    llm_recovery_seconds: float = 0.0

    # Table selection by the SQL pipeline's LLM re-ranker before rendering
    # (see settings.schema_exploration_rerank_enabled). Off by default HERE so
    # a test-built config never makes a model call it did not ask for;
    # production reads the setting (default on).
    rerank_enabled:    bool = False
    rerank_candidates: int  = 36
    rerank_purpose:    str  = "sql"
    rerank_timeout_seconds: float = 45.0

    @classmethod
    def from_settings(cls) -> "SchemaExplorationConfig":
        return cls(
            table_top_k=settings.schema_exploration_table_top_k,
            column_top_k=settings.schema_exploration_column_top_k,
            channel_depth=settings.schema_exploration_channel_depth,
            seed_tables=settings.schema_exploration_seed_tables,
            graph_max_depth=settings.schema_exploration_graph_max_depth,
            graph_max_nodes=settings.schema_exploration_graph_max_nodes,
            context_token_budget=settings.schema_exploration_context_token_budget,
            max_columns_per_table=settings.schema_exploration_max_columns_per_table,
            llm_timeout_seconds=settings.schema_exploration_llm_timeout_seconds,
            llm_max_tokens=settings.schema_exploration_llm_max_tokens,
            llm_purpose=settings.schema_exploration_llm_purpose,
            llm_recovery_seconds=settings.schema_exploration_llm_recovery_seconds,
            rerank_enabled=settings.schema_exploration_rerank_enabled,
            rerank_candidates=settings.schema_exploration_rerank_candidates,
            rerank_purpose=settings.schema_exploration_rerank_purpose,
            rerank_timeout_seconds=settings.schema_exploration_rerank_timeout_seconds,
        )
