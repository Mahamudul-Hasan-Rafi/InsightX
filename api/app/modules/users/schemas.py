"""
app/modules/users/schemas.py

M10 — the read-only user directory backing the Users page's Directory tab.

Deliberately NARROW. Keycloak's admin API returns a large user representation
including credential metadata, required-actions, federated-identity links and
arbitrary attributes; none of that belongs in a listing whose only job is
"who has an account here". Anything not in this model is dropped at the
service boundary rather than passed through, so a future Keycloak version
adding a field cannot silently start leaking it to the browser.
"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class DirectoryUser(BaseModel):
    id:         str = Field(..., description="Keycloak user id (the JWT `sub`)")
    username:   str
    email:      Optional[str] = None
    first_name: Optional[str] = None
    last_name:  Optional[str] = None
    enabled:    bool = True
    # Milliseconds since epoch in Keycloak's own representation; normalised to
    # an ISO-8601 string by the service so the frontend parses it the same way
    # it parses every other timestamp in this API.
    created_at: Optional[str] = None


class DirectoryListResponse(BaseModel):
    items: list[DirectoryUser]
    total: int
    # False when Keycloak isn't configured (dev mode runs on a hardcoded user
    # and has no realm to query). The frontend renders an honest explanatory
    # empty state off this rather than showing "no users", which would read as
    # a real and alarming answer.
    directory_available: bool = True
    unavailable_reason:  Optional[str] = None
