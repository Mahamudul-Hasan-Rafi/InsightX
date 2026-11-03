"""Keycloak role sync creates and removes the two per-datasource column roles.

Offline: every Admin REST helper is replaced, so no Keycloak is contacted.
"""
from __future__ import annotations

import pytest

from app.core import keycloak_roles as kr
from app.core.config import settings


@pytest.fixture
def fake_keycloak(monkeypatch):
    """Stub the Admin REST helpers; record created / deleted role names."""
    state = {"existing": set(), "created": [], "deleted": []}

    async def token(client):
        return "t"

    async def client_uuid(client, token):
        return "c"

    async def existing(client, token, cid):
        return set(state["existing"])

    async def create(client, token, cid, name, description):
        state["created"].append(name)

    async def delete(client, token, cid, name):
        state["deleted"].append(name)

    monkeypatch.setattr(kr, "_get_admin_token", token)
    monkeypatch.setattr(kr, "_get_client_uuid", client_uuid)
    monkeypatch.setattr(kr, "_get_existing_role_names", existing)
    monkeypatch.setattr(kr, "_create_role", create)
    monkeypatch.setattr(kr, "_delete_role", delete)
    monkeypatch.setattr(settings, "keycloak_url", "http://kc")
    monkeypatch.setattr(settings, "keycloak_admin_username", "admin")
    monkeypatch.setattr(settings, "keycloak_admin_password", "pw")
    return state


@pytest.mark.asyncio
async def test_sync_creates_two_column_roles_per_datasource(fake_keycloak, monkeypatch):
    async def sources(exclude, only_id):
        # Two tables in one datasource: still exactly two column roles.
        return {"PYEMPMAS": ["ERA HR DB"], "PYSALDTL": ["ERA HR DB"]}, ["ERA HR DB"], []

    monkeypatch.setattr(kr, "_fetch_role_sources", sources)
    fake_keycloak["existing"] = {"ERA HR DB:column:restricted:read"}   # already there

    result = await kr.sync_keycloak_roles(apply=True)

    column_roles = sorted(n for n in fake_keycloak["created"] if ":column:" in n)
    assert column_roles == ["ERA HR DB:column:confidential:read"]   # only the missing one
    assert "ERA HR DB:table:PYEMPMAS:read" in fake_keycloak["created"]
    assert result.wanted == 5   # 2 tables + 1 datasource + 2 column roles


@pytest.mark.asyncio
async def test_deleting_a_datasource_removes_its_column_roles_only(fake_keycloak, monkeypatch):
    class _Result:
        def first(self):
            return None   # no other datasource keeps the name

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, stmt):
            return _Result()

    monkeypatch.setattr(kr, "AsyncSessionLocal", _Session)
    fake_keycloak["existing"] = {
        "ERA HR DB:column:confidential:read", "ERA HR DB:column:restricted:read",
        "ERA HR DB:table:PYEMPMAS:read", "feat:ERA HR DB:read",
        "EKYC DB:column:confidential:read",
    }

    await kr.delete_datasource_roles("ERA HR DB", apply=True)

    assert sorted(fake_keycloak["deleted"]) == [
        "ERA HR DB:column:confidential:read", "ERA HR DB:column:restricted:read",
        "ERA HR DB:table:PYEMPMAS:read", "feat:ERA HR DB:read",
    ]
