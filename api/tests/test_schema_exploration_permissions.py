"""
tests/test_schema_exploration_permissions.py
─────────────────────────────────────────────
"What tables do we have?" must reveal exactly what the caller may query — never
the names or descriptions of tables they hold no table:{name}:read grant for,
and never stale (soft-deleted) tables.

The fake session applies the same predicates the SQL encodes, so these tests
fail if the query stops filtering OR if the predicate is dropped from the SQL.
"""
from __future__ import annotations

import asyncio

from app.modules.nl_query.agent.nodes.chat_node import _handle_schema_exploration

CATALOG = [
    {"table_name": "applicant", "description": "Customer applicants", "is_stale": False},
    {"table_name": "district", "description": "District lookup", "is_stale": False},
    {"table_name": "salary_secrets", "description": "Executive compensation", "is_stale": False},
    {"table_name": "old_table", "description": "Removed long ago", "is_stale": True},
]


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None


class FakeDB:
    def __init__(self, catalog):
        self.catalog = catalog
        self.statements = []

    async def execute(self, stmt, params):
        sql = str(stmt)
        self.statements.append((sql, params))
        rows = self.catalog
        if "is_stale = false" in sql:
            rows = [r for r in rows if not r["is_stale"]]
        if "ANY(:allowed)" in sql:
            rows = [r for r in rows if r["table_name"] in params["allowed"]]
        return _Result(rows)


STATE = {"datasource_id": "00000000-0000-0000-0000-000000000001", "schema_name": "EKYC", "tenant_id": "t"}


def _answer(allowed, catalog=CATALOG):
    db = FakeDB(catalog)
    return asyncio.run(_handle_schema_exploration({**STATE, "allowed_tables": allowed}, db)), db


def test_restricted_user_sees_only_permitted_tables():
    text, db = _answer(["applicant", "district"])
    assert "applicant" in text and "district" in text
    assert "salary_secrets" not in text and "Executive compensation" not in text
    assert "ANY(:allowed)" in db.statements[0][0]


def test_admin_sees_all_non_stale_tables():
    text, _ = _answer(None)
    assert "salary_secrets" in text and "applicant" in text


def test_stale_tables_are_never_listed():
    text, db = _answer(None)
    assert "old_table" not in text and "Removed long ago" not in text
    assert "is_stale = false" in db.statements[0][0]


def test_user_without_grants_gets_a_permission_message_not_a_listing():
    text, _ = _answer([])
    assert "don't have permission" in text
    assert "applicant" not in text


def test_empty_schema_still_reports_missing_annotations():
    text, _ = _answer([], catalog=[])
    assert "No annotated tables found" in text
