"""
api/app/modules/nl_query/llm_client.py
───────────────────────────────────────
Thin async HTTP client for the local Ollama API.

Embeddings, SQL generation, and narrative generation all moved to
LangChain (OllamaEmbeddings / ChatOllama — see context_builder.py and the
agent/nodes/*.py graph nodes), so this module now only carries the one
piece LangChain has no equivalent for: listing installed models for the
health-check endpoint.
"""

import logging
from typing import Optional

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

# GET /api/tags → { models: [{ name, ... }] }
_TAGS_URL = f"{settings.ollama_base_url}/api/tags"


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

async def list_available_models() -> Optional[list[str]]:
    """
    Returns a list of models currently available in this Ollama instance.
    Returns None when Ollama cannot be reached, which lets the health endpoint
    distinguish a connectivity failure from a successful response with zero models.
    """
    async with httpx.AsyncClient(timeout=10) as client:
        try:
            resp = await client.get(_TAGS_URL)
            resp.raise_for_status()
            data = resp.json()
            return [m["name"] for m in data.get("models", [])]
        except (httpx.ConnectError, httpx.TimeoutException, httpx.RequestError) as exc:
            logger.warning("Ollama health check failed: %s", exc)
            return None
        except (httpx.HTTPStatusError, KeyError, TypeError, ValueError) as exc:
            logger.warning("Ollama health check returned an invalid response: %s", exc)
            return None
