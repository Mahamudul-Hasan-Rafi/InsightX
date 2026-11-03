"""Generated SQL naming a restricted column ends the turn with a plain-words refusal.

Product decision (2026-11-02): no regeneration, and the message names the data,
e.g. "This question needs data you aren't cleared to see (blood group). Ask your
administrator for access." Offline: governance and the metadata DB are faked.
"""
from __future__ import annotations

import pytest

from app.core.clearance import Clearance
from app.modules.nl_query import column_governance as cg
from app.modules.nl_query.agent.edges import route_syntax

DS = "00000000-0000-0000-0000-000000000001"
BLOOD_SQL = 'SELECT e."PYEMPCDE", e."PYBLDGRP" FROM "PYEMPMAS" e'
ROWS = [
    {"table_name": "PYEMPMAS", "column_name": "PYBLDGRP", "pii_flag": False, "sensitivity_tag": "restricted"},
    {"table_name": "PYEMPMAS", "column_name": "PYEMPNAM", "pii_flag": False, "sensitivity_tag": "confidential"},
]


class FakeDB:
    """Answers the synonym lookup; records whether it was asked."""

    def __init__(self, synonyms):
        self.synonyms, self.queries = synonyms, 0

    def begin_nested(self):
        class _Ctx:
            async def __aenter__(self_inner):
                return self_inner

            async def __aexit__(self_inner, *exc):
                return False
        return _Ctx()

    async def execute(self, stmt, params=None):
        self.queries += 1
        rows = [{"t": "pyempmas", "c": "pybldgrp", "synonyms": self.synonyms}]

        class R:
            def mappings(self):
                return self

            def all(self):
                return rows
        return R()


@pytest.fixture
def governed(monkeypatch):
    """load_governance answers from ROWS, for whatever clearance is passed."""
    async def fake_load(**kw):
        return cg.build_governance(ROWS, kw.get("clearance"))
    monkeypatch.setattr(cg, "load_governance", fake_load)


async def check(sql, db, clearance=None):
    return await cg.check_restricted_reference(
        sql, engine="oracle", datasource_id=DS, schema_name="ORBHRM",
        tenant_id="t1", db=db, clearance=clearance or Clearance.none(),
    )


@pytest.mark.asyncio
async def test_refusal_names_the_data_by_its_first_synonym(governed):
    msg = await check(BLOOD_SQL, FakeDB(["blood group, blood type"]))
    assert msg == ("This question needs data you aren't cleared to see (blood group). "
                   "Ask your administrator for access.")


@pytest.mark.asyncio
async def test_without_a_synonym_the_column_name_is_used(governed):
    msg = await check(BLOOD_SQL, FakeDB(None))
    assert "(PYBLDGRP)" in msg


@pytest.mark.asyncio
async def test_restricted_role_lets_the_query_through(governed):
    assert await check(BLOOD_SQL, FakeDB(None), Clearance(restricted=True)) is None


@pytest.mark.asyncio
async def test_confidential_column_is_not_refused(governed):
    # Confidential columns are masked at execution, never refused.
    sql = 'SELECT e."PYEMPNAM" FROM "PYEMPMAS" e'
    db = FakeDB(None)
    assert await check(sql, db) is None and db.queries == 0


@pytest.mark.asyncio
async def test_unparseable_sql_is_refused(governed):
    assert "could not be verified" in await check("SELECT ((( FROM", FakeDB(None))


def test_restricted_role_alone_reads_values_and_confidential_stays_masked():
    # One cluster per column: the restricted role unlocks restricted columns;
    # confidential columns stay masked without the confidential role.
    g = cg.build_governance(ROWS, Clearance(restricted=True))
    assert not g.is_restricted_column("PYBLDGRP", "PYEMPMAS")
    assert "pybldgrp" not in g.masked.get("pyempmas", frozenset())
    assert "pyempnam" in g.masked.get("pyempmas", frozenset())


@pytest.mark.asyncio
async def test_syntax_validator_stops_before_regeneration(monkeypatch):
    from app.modules.nl_query.agent.nodes import syntax_validator as sv
    from app.modules.nl_query import context_builder

    async def refuse(*a, **kw):
        return "This question needs data you aren't cleared to see (blood group). Ask your administrator for access."

    async def must_not_run(**kw):
        raise AssertionError("column-existence check ran; it would trigger regeneration")

    monkeypatch.setattr(cg, "check_restricted_reference", refuse)
    monkeypatch.setattr(context_builder, "get_known_columns", must_not_run)
    state = {"generated_sql": BLOOD_SQL, "db_config": {"engine": "oracle"}, "retry_count": 0,
             "datasource_id": DS, "schema_name": "ORBHRM", "tenant_id": "t1", "question": "B+ employees"}
    out = await sv.syntax_validator_node(state, {"configurable": {"db": object()}})
    assert "(blood group)" in out["error_message"]
    assert out["error_kind"] == "permission" and "retry_count" not in out
    assert route_syntax({**state, **out}) == "failed"
