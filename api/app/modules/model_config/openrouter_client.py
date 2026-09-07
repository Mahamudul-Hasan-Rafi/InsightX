"""
app/modules/model_config/openrouter_client.py

M9 — Thin httpx wrapper over the two OpenRouter admin/catalog endpoints
we need. NOT used at inference time — the actual chat calls go through
`langchain_openai.ChatOpenAI` in `app/core/llm_factory.py`. This module
just:

  1. Validates a candidate API key                    (`GET /api/v1/key`)
  2. Lists the models available to that key           (`GET /api/v1/models`)

Pattern deliberately mirrors `app/modules/nl_query/llm_client.py`'s
`list_available_models()` — same short timeout, same "return None on any
network/HTTP failure so callers can degrade gracefully" contract.

OpenRouter API surface reference:
  - https://openrouter.ai/docs/api-reference/list-models
  - https://openrouter.ai/docs/api-reference/get-key-info
"""
from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


# OpenRouter's own API is very fast (~200ms). Keep the timeout tight so a
# stalled cloud call doesn't hang the "Save settings" click.
_TIMEOUT_SECONDS = 15.0


def _resolve_base_url(endpoint: Optional[str]) -> str:
    """Fall back to the platform-wide default when a tenant hasn't set a custom endpoint."""
    return (endpoint or settings.openrouter_default_endpoint).rstrip("/")


def _headers(api_key: str) -> dict[str, str]:
    """Standard OpenRouter auth + attribution headers."""
    return {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer":  settings.frontend_url or "http://localhost:3000",
        "X-Title":       "InsightX",
    }


# ─────────────────────────────────────────────────────────────────────────
# Public helpers
# ─────────────────────────────────────────────────────────────────────────


async def probe_key(api_key: str, endpoint: Optional[str] = None) -> dict[str, Any]:
    """
    Validate a candidate API key against `GET /api/v1/key`.

    Returns a plain dict {ok, label?, is_free_tier?, usage?, limit?,
    message?} — service.test_openrouter_key() maps this into the API
    response schema. Never raises — network errors become
    {ok: False, message: "..."}.
    """
    url = f"{_resolve_base_url(endpoint)}/key"
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            resp = await client.get(url, headers=_headers(api_key))
    except httpx.HTTPError as exc:
        logger.warning("OpenRouter key probe failed to connect: %s", exc)
        return {"ok": False, "message": f"Could not reach OpenRouter: {exc.__class__.__name__}"}

    if resp.status_code == 401:
        return {"ok": False, "message": "OpenRouter rejected the API key (401 Unauthorized)."}
    if resp.status_code >= 500:
        return {"ok": False, "message": f"OpenRouter server error (HTTP {resp.status_code})."}
    if resp.status_code >= 400:
        # 400 / 403 / 404 — surface the OpenRouter-provided error text if any.
        try:
            body = resp.json()
        except Exception:
            body = {}
        detail = str(body.get("error") or body.get("message") or resp.text or resp.status_code)
        return {"ok": False, "message": f"OpenRouter error: {detail}"}

    try:
        body = resp.json().get("data") or {}
    except Exception:
        return {"ok": False, "message": "OpenRouter returned an unparsable response."}

    return {
        "ok":            True,
        "label":         body.get("label"),
        "is_free_tier":  body.get("is_free_tier"),
        "usage":         body.get("usage"),
        "limit":         body.get("limit"),
    }


async def list_catalog(api_key: str, endpoint: Optional[str] = None) -> Optional[list[dict[str, Any]]]:
    """
    Fetch the OpenRouter model catalog for this key.

    Returns None on any transport-level failure (caller renders "couldn't
    reach OpenRouter" instead of an empty picker). Returns [] on a 200
    with no models. Otherwise returns the raw `data` array — the router
    reshapes it into `AvailableCloudModel` objects.
    """
    url = f"{_resolve_base_url(endpoint)}/models"
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            resp = await client.get(url, headers=_headers(api_key))
            resp.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("OpenRouter catalog fetch failed: %s", exc)
        return None

    try:
        body = resp.json()
    except Exception:
        logger.warning("OpenRouter /models returned unparsable JSON")
        return None

    data = body.get("data")
    return data if isinstance(data, list) else []


async def list_embed_catalog(api_key: str, endpoint: Optional[str] = None) -> Optional[list[dict[str, Any]]]:
    """
    Fetch OpenRouter's EMBEDDING model catalog for this key.

    Separate endpoint from `list_catalog()` — `GET /api/v1/models` (chat
    catalog) does not include embedding models at all; OpenRouter lists
    them at `GET /api/v1/embeddings/models` instead, with each entry
    reporting its actual output `dimensions`. That field is the source of
    truth this codebase uses to enforce the 1024-dim requirement for a
    tenant's OpenRouter embedding pick — see model_config/service.py's
    `upsert_config` and `list_cloud_embed_models`.

    Same contract as `list_catalog`: None on transport failure, [] on a
    200 with no models, otherwise the raw `data` array.
    """
    url = f"{_resolve_base_url(endpoint)}/embeddings/models"
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            resp = await client.get(url, headers=_headers(api_key))
            resp.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("OpenRouter embedding catalog fetch failed: %s", exc)
        return None

    try:
        body = resp.json()
    except Exception:
        logger.warning("OpenRouter /embeddings/models returned unparsable JSON")
        return None

    data = body.get("data")
    return data if isinstance(data, list) else []
