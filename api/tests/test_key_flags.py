"""
tests/test_key_flags.py
────────────────────────
column_annotations.is_primary_key / is_foreign_key render the PRIMARY KEY and
FOREIGN KEY markers in the DDL the SQL model reads — per context_builder,
"the single most useful hint for getting a JOIN right".

Measured before this change: 0 of 2,975 columns across all four registered
datasources had either flag, because the only writer was a manual annotation
save that happened to carry them. refresh_key_flags() reads the live
constraints instead, and reconcile calls it on every run.
"""
from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

import pytest

from app.modules.annotations import deviation_detector as dd
from app.modules.datasources import schema_inspector as si


# ── Every driver can answer the bulk question ────────────────────────────────
@pytest.mark.parametrize("driver", [si.PostgresDriver, si.OracleDriver, si.MSSQLDriver])
def test_all_drivers_implement_key_columns(driver):
    assert not inspect.isabstract(driver), f"{driver.__name__} is missing an abstract method"
    assert callable(getattr(driver, "key_columns", None))


def test_the_queries_ask_for_both_constraint_kinds():
    """A key flag describes the CONSTRAINED column, for primary and foreign keys alike."""
    oracle = inspect.getsource(si.OracleDriver.key_columns)
    assert "'P'" in oracle and "'R'" in oracle and "all_cons_columns" in oracle

    postgres = inspect.getsource(si.PostgresDriver.key_columns)
    assert "'p'" in postgres and "'f'" in postgres and "conkey" in postgres

    mssql = inspect.getsource(si.MSSQLDriver._sync_key_columns)
    assert "PRIMARY KEY" in mssql and "FOREIGN KEY" in mssql
    # KEY_COLUMN_USAGE, not CONSTRAINT_COLUMN_USAGE: the latter names the
    # REFERENCED column of a foreign key, i.e. the parent's column.
    assert "KEY_COLUMN_USAGE" in mssql


# ── refresh_key_flags ────────────────────────────────────────────────────────
class _Row:
    def __init__(self, table, column, pk=False, fk=False):
        self.table_name, self.column_name = table, column
        self.is_primary_key, self.is_foreign_key = pk, fk


class _DB:
    def __init__(self, rows):
        self.rows, self.flushed = rows, False

    async def execute(self, _statement):
        rows = self.rows
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))

    async def flush(self):
        self.flushed = True


def _patch(monkeypatch, live_keys=None, error=None):
    async def config(*_a, **_k):
        return {"engine": "oracle", "datasource_id": "d"}

    async def keys(_config, _schema):
        if error:
            raise error
        return live_keys or {}

    monkeypatch.setattr(dd, "get_datasource_runtime_config", config)
    monkeypatch.setattr(dd, "discover_key_columns", keys)


def _run(db):
    return asyncio.run(dd.refresh_key_flags("11111111-1111-1111-1111-111111111111", "ORBHRM", "t", db))


def test_flags_are_copied_from_the_live_schema(monkeypatch):
    db = _DB([_Row("PYEMPMAS", "PYEMPCDE"), _Row("PYEMPMAS", "PYEMPNAM"), _Row("PYEMPIMG", "PYEMPCDE")])
    _patch(monkeypatch, {("PYEMPMAS", "PYEMPCDE"): (True, False), ("PYEMPIMG", "PYEMPCDE"): (False, True)})

    assert _run(db) == 2 and db.flushed
    pk_row, plain_row, fk_row = db.rows
    assert (pk_row.is_primary_key, pk_row.is_foreign_key) == (True, False)
    assert (plain_row.is_primary_key, plain_row.is_foreign_key) == (False, False)
    assert (fk_row.is_primary_key, fk_row.is_foreign_key) == (False, True)


def test_matching_ignores_case(monkeypatch):
    """Oracle folds to upper, PostgreSQL to lower, EKYC quotes mixed case."""
    db = _DB([_Row("account", "channelResponse")])
    _patch(monkeypatch, {("ACCOUNT", "CHANNELRESPONSE"): (True, True)})

    assert _run(db) == 1
    assert (db.rows[0].is_primary_key, db.rows[0].is_foreign_key) == (True, True)


def test_a_dropped_constraint_clears_the_flag(monkeypatch):
    """A key flag states what the live schema says, not what someone once saved."""
    db = _DB([_Row("t", "c", pk=True, fk=True)])
    _patch(monkeypatch, {})
    assert _run(db) == 1
    assert (db.rows[0].is_primary_key, db.rows[0].is_foreign_key) == (False, False)


def test_a_column_that_is_both_keeps_both(monkeypatch):
    """A child table's PK is often also an FK to its parent."""
    db = _DB([_Row("PYGRWDTL", "PYEMPCDE")])
    _patch(monkeypatch, {("PYGRWDTL", "PYEMPCDE"): (True, True)})
    assert _run(db) == 1
    assert (db.rows[0].is_primary_key, db.rows[0].is_foreign_key) == (True, True)


def test_nothing_to_change_writes_nothing(monkeypatch):
    db = _DB([_Row("t", "c", pk=True)])
    _patch(monkeypatch, {("T", "C"): (True, False)})
    assert _run(db) == 0 and not db.flushed


@pytest.mark.parametrize("error", [RuntimeError("target database unreachable"),
                                   PermissionError("no privilege on ALL_CONSTRAINTS")])
def test_an_unreachable_schema_never_fails_the_reconcile(monkeypatch, error):
    db = _DB([_Row("t", "c")])
    _patch(monkeypatch, error=error)
    assert _run(db) == 0 and not db.flushed


def test_reconcile_refreshes_the_flags_and_reports_it():
    src = inspect.getsource(dd.reconcile_deviations)
    assert "refresh_key_flags" in src
    assert "key_flags_updated" in src
