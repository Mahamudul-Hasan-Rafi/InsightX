# mcp/server.py
#
# PURPOSE:
#   Standalone MCP server exposing InsightX's governed NL-to-SQL pipeline as
#   a single tool, ask_database, for external MCP clients (Claude Desktop,
#   Claude Code, partner systems). Runs as its own process — deliberately NOT
#   mounted into api/app/main.py's FastAPI+Socket.IO app — matching how
#   Anthropic's reference servers and other companies' MCP offerings ship
#   (independent process, different trust boundary than core web traffic),
#   and matching this repo's own CLAUDE.md, which already reserves this
#   mcp/ directory as a planned top-level component.
#
# WHY ONE TOOL, NOT list_tables/describe_table/query AS SEPARATE PRIMITIVES:
#   ask_database calls straight into api/app/modules/nl_query/service.py's
#   run_query() — the SAME deterministic LangGraph pipeline the web chat
#   uses (intent classification, M2-annotation-driven schema context, safety
#   validation, syntax validation with self-correcting retry, execution,
#   narrative). Exposing granular tools instead would let an external LLM
#   client's own tool-calling loop skip validation steps the graph currently
#   makes mandatory — see the design discussion this was built from.
#
# AUTHORIZATION — DELIBERATELY NOT REIMPLEMENTED HERE:
#   tenant_id is resolved from the VERIFIED access token's claims, never from
#   a tool argument. That alone is enough: run_query() -> context_loader_node
#   (api/app/modules/nl_query/agent/nodes/context_loader.py) already calls
#   get_datasource_runtime_config(datasource_id, tenant_id, db), which raises
#   if that datasource doesn't belong to that tenant. This tool intentionally
#   stays a thin adapter rather than growing a second, parallel authorization
#   check that could drift from the pipeline's own.
#
# RUNNING:
#   This process needs the full api/app dependency set anyway (LangChain,
#   SQLAlchemy, etc. — the exact same packages run_query() needs), so it
#   reuses api/.venv rather than maintaining a second one:
#     cd mcp && ../api/.venv/Scripts/python.exe server.py    (Windows)
#     cd mcp && ../api/.venv/bin/python server.py            (macOS/Linux)
#
# PREREQUISITE (manual, cannot be automated from here):
#   Register a confidential OAuth client (e.g. "insightx-mcp") in the
#   existing Keycloak realm, with a protocol mapper that includes tenant_id
#   in introspection responses, and a client scope matching
#   settings.mcp_required_scope.

from __future__ import annotations

import os
import sys
from pathlib import Path

# Bootstrap: make api/app importable without requiring PYTHONPATH to be set
# manually every time — mirrors sys.path.insert(0, '.') used throughout this
# project's own ad-hoc verification scripts, just anchored to this file's
# location instead of the caller's current directory.
_API_ROOT = Path(__file__).resolve().parent.parent / "api"
if str(_API_ROOT) not in sys.path:
    sys.path.insert(0, str(_API_ROOT))

# app.core.config.Settings loads ".env" via a path relative to the process's
# CURRENT WORKING DIRECTORY (pydantic-settings' env_file=".env" isn't anchored
# to config.py's location) — so this must chdir into api/ BEFORE the first
# `from app... import` below, regardless of which directory this script was
# actually launched from, or Settings() fails with "credential_encryption_key
# Field required" (api/.env silently not found).
os.chdir(_API_ROOT)

import logging

from pydantic import BaseModel, Field

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP

from app.core.config import settings
from app.db.session import AsyncSessionLocal
from app.modules.nl_query.service import run_query

from keycloak_verifier import KeycloakIntrospectionVerifier

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Auth — reuses the existing Keycloak realm via OAuth2 token introspection
# ─────────────────────────────────────────────────────────────────────────────

_keycloak_issuer = f"{settings.keycloak_url.rstrip('/')}/realms/{settings.keycloak_realm}"

token_verifier = KeycloakIntrospectionVerifier(
    introspection_endpoint=f"{_keycloak_issuer}/protocol/openid-connect/token/introspect",
    resource_server_url=settings.mcp_resource_server_url,
)

mcp = FastMCP(
    "insightx-nl2sql",
    instructions=(
        "Answer natural-language questions against a tenant's connected "
        "enterprise databases (PostgreSQL, Oracle, MSSQL) using InsightX's "
        "annotation-aware NL-to-SQL pipeline."
    ),
    token_verifier=token_verifier,
    auth=AuthSettings(
        issuer_url=_keycloak_issuer,
        required_scopes=[settings.mcp_required_scope],
        resource_server_url=settings.mcp_resource_server_url,
    ),
    host="0.0.0.0",
    port=settings.mcp_port,
)


# ─────────────────────────────────────────────────────────────────────────────
# The one tool
# ─────────────────────────────────────────────────────────────────────────────

class AskDatabaseResult(BaseModel):
    query_id:    str
    question:    str
    intent:      str
    sql:         str
    columns:     list[str]
    rows:        list[list]
    row_count:   int
    exec_ms:     int
    narrative:   str
    tables_used: list[str]
    model_used:  str


@mcp.tool()
async def ask_database(
    datasource_id: str = Field(..., description="InsightX datasource UUID to query"),
    schema_name:   str = Field(..., description="Schema/namespace within that datasource"),
    question:      str = Field(..., description="Natural-language question to answer"),
) -> AskDatabaseResult:
    """
    Answer a natural-language question against a connected enterprise database.

    Runs InsightX's full governed pipeline (intent classification,
    annotation-driven schema context, safety validation, syntax validation
    with self-correcting retry, execution, narrative) — identical to the web
    chat's pipeline, just a different transport.
    """
    access_token = get_access_token()
    if access_token is None:
        # FastMCP's auth middleware should already reject unauthenticated
        # calls before this point — this is a defensive fallback, not the
        # primary enforcement mechanism.
        raise PermissionError("No authenticated access token for this call.")

    tenant_id = access_token.claims.get("tenant_id")
    user_id   = access_token.subject
    if not tenant_id:
        raise PermissionError(
            "Access token has no tenant_id claim — check the insightx-mcp "
            "Keycloak client's protocol mapper configuration."
        )

    async with AsyncSessionLocal() as db:
        try:
            result = await run_query(
                datasource_id=datasource_id,
                schema_name=schema_name,
                question=question,
                tenant_id=tenant_id,
                user_id=user_id,
                db=db,
                # Labels the Langfuse trace as an MCP call (tracing only).
                trace_entry="mcp",
            )
            # run_query() only flush()es — mirrors app/db/session.py's
            # get_db() dependency, which commits on success/rolls back on
            # failure. This tool bypasses get_db() (no FastAPI request here),
            # so that lifecycle has to be replicated explicitly.
            await db.commit()
        except Exception:
            await db.rollback()
            raise

    return AskDatabaseResult(**result)


if __name__ == "__main__":
    logger.info(
        "Starting InsightX MCP server on port %d (Keycloak issuer: %s)",
        settings.mcp_port, _keycloak_issuer,
    )
    mcp.run(transport="streamable-http")
