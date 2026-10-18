"""
tests/test_schema_snapshot_drift.py
───────────────────────────────────
Schema-drift detection used to call discover_schema() and then
inspect_table_columns() once PER TABLE. On a 239-table Oracle schema that ran
past the browser's 20s request ceiling, so the UI showed "signal is aborted
without reason" while the backend carried on. _scan() now reads the whole
schema — tables and columns — in ONE query via
EngineDriver.schema_columns().

Pure unit tests: no live database, no network.
"""
from __future__ import annotations

import asyncio
import inspect
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.modules.annotations import deviation_detector as dd
from app.modules.datasources import schema_inspector as si

DS = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 10, 1, tzinfo=timezone.utc)


# ── The grouping helper ──────────────────────────────────────────────────────
def test_grouping_keeps_column_order_and_tables():
    rows = [("A", "ID", "NUMBER"), ("A", "NAME", "VARCHAR2(10)"), ("B", "ID", "NUMBER")]
    assert si._group_schema_columns(rows) == {
        "A": [{"name": "ID", "type": "NUMBER"}, {"name": "NAME", "type": "VARCHAR2(10)"}],
        "B": [{"name": "ID", "type": "NUMBER"}],
    }


def test_a_table_with_no_visible_columns_is_kept_as_empty():
    """LEFT JOIN yields one NULL-column row; dropping it would make a live table look dropped."""
    assert si._group_schema_columns([("T", None, None)]) == {"T": []}


# ── Contract: the type string is byte-identical to columns() ─────────────────
def _type_case(source: str) -> str:
    """The `CASE ... END AS type` block, whitespace-normalised and alias-agnostic."""
    m = re.search(r"CASE\s+WHEN.*?END AS type", source, re.S)
    assert m, "no `CASE ... END AS type` block found"
    return re.sub(r"\s+", " ", m.group(0))


@pytest.mark.parametrize(
    "bulk, single",
    [
        (si.PostgresDriver.schema_columns, si.PostgresDriver.columns),
        (si.OracleDriver.schema_columns, si.OracleDriver.columns),
        (si.MSSQLDriver._sync_schema_columns, si.MSSQLDriver._sync_columns),
    ],
)
def test_bulk_type_formatting_matches_the_per_table_query(bulk, single):
    """
    column_annotations.data_type was written from columns(). If the bulk query
    formats a type differently, every column in the schema is reported as
    `type_changed`.
    """
    assert _type_case(inspect.getsource(bulk)) == _type_case(inspect.getsource(single))


@pytest.mark.parametrize("driver", [si.PostgresDriver, si.OracleDriver, si.MSSQLDriver])
def test_every_driver_implements_schema_columns(driver):
    assert not inspect.isabstract(driver)


def test_bulk_queries_carry_no_per_column_subqueries():
    """The whole point: drift needs name+type only, not the PK/FK subqueries."""
    for fn in (si.PostgresDriver.schema_columns, si.OracleDriver.schema_columns,
               si.MSSQLDriver._sync_schema_columns):
        src = inspect.getsource(fn).lower()
        assert "all_constraints" not in src and "constraint" not in src.replace("-- ", "")


def test_snapshot_ceiling_stays_under_the_browser_request_ceiling():
    """
    web/lib/utils/auth-fetch.utils.ts aborts at 20s. The server must time out
    first and say why, instead of the browser aborting with no reason.
    """
    assert si._SCHEMA_SNAPSHOT_TIMEOUT < 20


def test_slow_database_surfaces_a_readable_error(monkeypatch):
    class Slow(si.EngineDriver):
        async def inspect(self, schema_name=None): ...
        async def browse(self, *a): ...
        async def search(self, *a): ...
        async def columns(self, *a): ...
        async def key_columns(self, *a): ...
        async def discover_relationships(self, *a): ...
        async def schema_columns(self, schema_name):
            await asyncio.sleep(5)

    monkeypatch.setattr(si, "_get_driver", lambda _c: Slow({"datasource_id": "d"}))
    monkeypatch.setattr(si, "_SCHEMA_SNAPSHOT_TIMEOUT", 0.05)
    with pytest.raises(TimeoutError, match="took longer"):
        asyncio.run(si.discover_schema_columns({}, "ORBHRM"))


# ── _scan end to end over the bulk snapshot ──────────────────────────────────
def _tbl(name, stale=False):
    return SimpleNamespace(table_name=name, is_stale=stale)


def _col(table, name, dtype, stale=False, verified=True):
    return SimpleNamespace(
        table_name=table, column_name=name, data_type=dtype, is_stale=stale,
        last_verified_at=NOW if verified else None,
    )


class _DB:
    """First execute() -> table annotations, second -> column annotations."""

    def __init__(self, tables, cols):
        self._results = [tables, cols]

    async def execute(self, _stmt):
        rows = self._results.pop(0)
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))


def _scan(monkeypatch, live, tables, cols):
    async def config(*_a, **_k):
        return {"engine": "oracle", "datasource_id": "d"}

    async def snapshot(_config, _schema):
        return live

    monkeypatch.setattr(dd, "get_datasource_runtime_config", config)
    monkeypatch.setattr(dd, "discover_schema_columns", snapshot)
    return asyncio.run(dd._scan(DS, "ORBHRM", "t", _DB(tables, cols)))


def test_added_dropped_and_changed_objects_are_all_reported(monkeypatch):
    stored_tables = [_tbl("EMP"), _tbl("OLD_T")]
    stored_cols = [
        _col("EMP", "ID", "NUMBER"),
        _col("EMP", "NAME", "VARCHAR2(10)"),     # type changes below
        _col("EMP", "GONE", "DATE"),             # dropped below
        _col("OLD_T", "X", "NUMBER"),
    ]
    live = {
        "EMP": [
            {"name": "ID", "type": "NUMBER"},
            {"name": "NAME", "type": "VARCHAR2(50)"},
            {"name": "ADDED", "type": "DATE"},
        ],
        "NEW_T": [{"name": "A", "type": "NUMBER"}],
    }
    scan = _scan(monkeypatch, live, stored_tables, stored_cols)

    assert scan["new_table_names"] == ["NEW_T"]
    assert scan["dropped_table_names"] == ["OLD_T"]
    assert [(c["table_name"], c["column_name"]) for c in scan["new_columns"]] == [
        ("EMP", "ADDED"), ("NEW_T", "A"),
    ]
    assert [(c["table_name"], c["column_name"]) for c in scan["dropped_columns"]] == [("EMP", "GONE")]
    assert [(c["column_name"], c["old_type"], c["new_type"]) for c in scan["type_changed"]] == [
        ("NAME", "VARCHAR2(10)", "VARCHAR2(50)"),
    ]


def test_unchanged_schema_reports_nothing(monkeypatch):
    scan = _scan(
        monkeypatch,
        {"EMP": [{"name": "ID", "type": "NUMBER"}]},
        [_tbl("EMP")],
        [_col("EMP", "ID", "NUMBER")],
    )
    assert not (scan["new_table_names"] or scan["dropped_table_names"] or scan["new_columns"]
                or scan["dropped_columns"] or scan["type_changed"])


def test_table_with_invisible_columns_is_not_mass_dropped(monkeypatch):
    """Visible object, zero visible columns: stored columns must NOT read as dropped."""
    scan = _scan(
        monkeypatch,
        {"EMP": []},
        [_tbl("EMP")],
        [_col("EMP", "ID", "NUMBER"), _col("EMP", "NAME", "VARCHAR2(10)")],
    )
    assert scan["dropped_columns"] == []
    assert scan["dropped_table_names"] == []


def test_empty_snapshot_fails_loudly_instead_of_dropping_everything(monkeypatch):
    with pytest.raises(ValueError, match="not found"):
        _scan(monkeypatch, {}, [_tbl("EMP")], [_col("EMP", "ID", "NUMBER")])


def test_scan_no_longer_loops_a_query_per_table():
    # Comments legitimately describe the old approach; check code only.
    src = "\n".join(
        line for line in inspect.getsource(dd._scan).splitlines()
        if not line.lstrip().startswith("#")
    )
    assert "inspect_table_columns" not in src and "discover_schema(" not in src
    assert "discover_schema_columns(" in src
