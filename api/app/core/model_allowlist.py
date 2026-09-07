"""
app/core/model_allowlist.py

M9 — Model Configuration.

Hardcoded allow-lists that constrain the frontend picker AND the backend's
save validator to models known to be safe for InsightX to use.

WHY OLLAMA EMBEDDINGS ARE ALLOW-LISTED (BUT OPENROUTER'S AREN'T)
-----------------------------------------------------------------
The `m3_table_embeddings.embedding` column is `vector(1024)` (see
`003_create_nl_query.sql`), and the knowledge-graph's kg_column_embeddings
column_embeddings index is likewise fixed at 1024. Swapping to a
differently-sized embedding model invalidates every existing row: pgvector
rejects every INSERT with a dimension mismatch, and existing rows become
semantically meaningless because a stored vector's meaning is model-specific.

For Ollama, `/api/tags` exposes no dimension metadata at all, so there is
no way to check a model's output size without either trusting a curated
list or actually embedding something and measuring the result. Rather than
expose all installed Ollama models in the embedding picker and hope the
user picks a 1024-dim one, we ship a curated list of well-known Ollama
embedding models that produce 1024-dim vectors (`OLLAMA_EMBED_MODELS_1024D`
below). The frontend intersects the Ollama `/api/tags` response with this
list to build the embedding picker's options; the backend `PUT /api/v1/
model-config/` handler re-validates `ollama_embed_model` against it before
writing to the DB.

If a new 1024-dim embedding model becomes available on Ollama, add it
here — a single-file, no-migration change.

OpenRouter is different: it exposes a dedicated catalog endpoint
(`GET /api/v1/embeddings/models`, separate from the chat catalog
`GET /api/v1/models`) that reports each model's actual `dimensions`. So an
OpenRouter embed pick is validated dynamically against that live catalog in
`model_config/service.py::upsert_config` instead of a static list here —
there is deliberately no `OPENROUTER_EMBED_MODELS_1024D` frozenset, since
OpenRouter's own metadata is the more accurate and more maintainable source
of truth.

TOOL-CALLING NOTES
------------------
`EXPORT_TOOL_CAPABLE_HINTS` isn't strictly enforced anywhere — the export
tool loop (`export_tool_node.py`) already falls back to a deterministic
regex-routed call if `.bind_tools()` fails at runtime. But the frontend
uses this hint to grey out cloud models known not to support tool-calling
when the user picks a model for the `sql` task, avoiding a common
foot-gun where the user picks a chat-only model and then wonders why
export requests silently degrade.
"""
from __future__ import annotations
from typing import Iterable


# ─────────────────────────────────────────────────────────────────────────
# Ollama embedding models known to produce 1024-dim vectors.
# Sources: each model card on ollama.com/library.
# Values are the exact `name:tag` strings Ollama's `/api/tags` returns.
# ─────────────────────────────────────────────────────────────────────────
OLLAMA_EMBED_MODELS_1024D: frozenset[str] = frozenset({
    # Snowflake Arctic Embed v2 — this codebase's current default.
    "snowflake-arctic-embed2:latest",
    "snowflake-arctic-embed2",
    "snowflake-arctic-embed2:568m",
    # BGE Large — Beijing Academy of AI, widely used for retrieval.
    "bge-large:latest",
    "bge-large",
    "bge-large:335m",
    # mxbai-embed-large — Mixedbread AI, high MTEB score.
    "mxbai-embed-large:latest",
    "mxbai-embed-large",
    "mxbai-embed-large:335m",
})


def is_valid_embed_model(name: str) -> bool:
    """Case-sensitive membership check — Ollama tag names are canonically lower-case."""
    return name in OLLAMA_EMBED_MODELS_1024D


def intersect_available_embed_models(available_ollama_models: Iterable[str]) -> list[str]:
    """
    Given the list of models Ollama's `/api/tags` returned, keep only the
    ones this codebase knows are 1024-dim. Used by both the frontend
    picker (via GET /api/v1/model-config/available/local) and by
    validation code that surfaces a helpful error when a tenant tries to
    save an embed model that isn't installed at all.
    """
    seen: set[str] = set()
    ordered: list[str] = []
    for name in available_ollama_models:
        if name in OLLAMA_EMBED_MODELS_1024D and name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


# ─────────────────────────────────────────────────────────────────────────
# Cloud models (OpenRouter) known to support tool-calling.
# Purely advisory — used by the frontend to hint "this model won't work
# for the export-report ReAct loop." Not enforced anywhere at runtime;
# the code path degrades gracefully.
#
# Matched against the OpenRouter model `id` field returned by
# `GET https://openrouter.ai/api/v1/models` — see `openrouter_client.py`.
# ─────────────────────────────────────────────────────────────────────────
EXPORT_TOOL_CAPABLE_HINTS: frozenset[str] = frozenset({
    # OpenAI-family — all tool-capable via OpenRouter's OpenAI-compatible passthrough.
    "openai/gpt-4o",
    "openai/gpt-4o-mini",
    "openai/gpt-4-turbo",
    "openai/gpt-4.1",
    "openai/gpt-5",
    # Anthropic — all recent Claude models support tools.
    "anthropic/claude-3.5-sonnet",
    "anthropic/claude-3.5-haiku",
    "anthropic/claude-3-opus",
    "anthropic/claude-opus-4",
    "anthropic/claude-sonnet-4",
    # Google
    "google/gemini-2.0-flash-001",
    "google/gemini-pro-1.5",
})
