# mcp/keycloak_verifier.py
#
# PURPOSE:
#   Bearer-token verifier for the MCP server, backed by the SAME Keycloak
#   realm the web app's BFF flow already uses (see api/app/core/security.py).
#   No new identity provider — external MCP callers (Claude Desktop, Claude
#   Code, partner systems) authenticate via a confidential OAuth client
#   registered in that realm, and this verifier confirms their token via
#   OAuth 2.0 Token Introspection (RFC 7662), which Keycloak supports natively.
#
# WHY INTROSPECTION (not local JWT signature verification, like security.py
# does for the web app):
#   The web app already has a JWKS-based verifier (api/app/core/security.py
#   ::_verify_token) for BFF-issued tokens. Reusing that here would require
#   this standalone process to duplicate JWKS fetch/cache logic for no real
#   benefit — introspection is a single HTTP call to Keycloak and is the
#   pattern the MCP SDK's own reference OAuth resource-server example uses.
#
# tenant_id CLAIM:
#   Requires a protocol mapper on the "insightx-mcp" Keycloak client (see
#   the plan's manual prerequisite) that includes tenant_id in the
#   introspection response — the same custom claim security.py's JWT-based
#   resolve_user() already reads off the access token.

from __future__ import annotations

import logging

import httpx
from mcp.server.auth.provider import AccessToken, TokenVerifier

logger = logging.getLogger(__name__)


class KeycloakIntrospectionVerifier(TokenVerifier):
    """
    Verifies a bearer token by calling Keycloak's introspection endpoint.

    Mirrors the MCP SDK's own IntrospectionTokenVerifier reference example,
    pointed at this project's existing Keycloak realm instead of a generic
    OAuth server.
    """

    def __init__(self, introspection_endpoint: str, resource_server_url: str) -> None:
        self.introspection_endpoint = introspection_endpoint
        self.resource_server_url = resource_server_url

    async def verify_token(self, token: str) -> AccessToken | None:
        # Guard against SSRF via a misconfigured/malicious introspection URL.
        if not self.introspection_endpoint.startswith(
            ("https://", "http://localhost", "http://127.0.0.1")
        ):
            logger.warning(
                "Rejecting introspection endpoint with unsafe scheme: %s",
                self.introspection_endpoint,
            )
            return None

        timeout = httpx.Timeout(10.0, connect=5.0)
        limits = httpx.Limits(max_connections=10, max_keepalive_connections=5)

        async with httpx.AsyncClient(timeout=timeout, limits=limits, verify=True) as client:
            try:
                response = await client.post(
                    self.introspection_endpoint,
                    data={"token": token},
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
            except Exception as exc:
                logger.warning("Token introspection request failed: %s", exc)
                return None

            if response.status_code != 200:
                logger.debug("Token introspection returned status %s", response.status_code)
                return None

            data = response.json()
            if not data.get("active", False):
                return None

            return AccessToken(
                token=token,
                client_id=data.get("client_id", "unknown"),
                scopes=data.get("scope", "").split() if data.get("scope") else [],
                expires_at=data.get("exp"),
                resource=data.get("aud"),
                subject=data.get("sub"),
                # tenant_id (and anything else the "insightx-mcp" client's
                # protocol mapper exposes) lives here — ask_database() reads
                # claims["tenant_id"], never a client-supplied argument.
                claims=data,
            )
