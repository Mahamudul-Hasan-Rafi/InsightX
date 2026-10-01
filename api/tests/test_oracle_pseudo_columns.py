"""
tests/test_oracle_pseudo_columns.py
────────────────────────────────────
`_transpile_to_oracle` renders with `identify=True`, which wraps every
identifier in double quotes. sqlglot's Oracle reader parses ROWNUM as an
ordinary column, so the idiomatic Oracle row limiter came out as:

    WHERE "ROWNUM" <= 5

and a QUOTED "ROWNUM" is a case-sensitive lookup for a column literally named
that, which no table has:

    ORA-00904: "ROWNUM": invalid identifier

Measured against the live ORBHRM datasource before the fix: both
`SELECT PYEMPNAM FROM ORBHRM.PYEMPMAS WHERE ROWNUM <= 3` and
`SELECT COUNT(*) FROM ORBHRM.PYEMPMAS WHERE ROWNUM <= 10` failed outright.
After it, they return 3 rows and 10 respectively.

This is the SAME defect already recorded in _transpile_to_oracle's docstring
for SYSDATE — fixed then by reading with the Oracle dialect. That worked
because sqlglot models SYSDATE as its own AST node; it does not model ROWNUM
that way, so the reader change never covered it. Hence a second, explicit pass.

WHY IT MATTERS BEYOND TIDINESS: `WHERE ROWNUM <= N` is what an Oracle-targeted
model reaches for on any "top N" question, and the only portable option on 11g
where FETCH FIRST is unavailable (see the ORA-00909 note in _execute_oracle).
Every such query died before reaching the database, with an error that reads
like a hallucinated column rather than a bug in our own rewriting.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.executor import (
    _ORACLE_PSEUDO_COLUMNS,
    _transpile_to_oracle,
)


# ── the bug ──────────────────────────────────────────────────────────────────

def test_rownum_is_not_quoted():
    out = _transpile_to_oracle(
        "SELECT PYEMPNAM FROM ORBHRM.PYEMPMAS WHERE ROWNUM <= 5"
    )
    assert '"ROWNUM"' not in out, "quoting ROWNUM is ORA-00904"
    assert "ROWNUM <= 5" in out


def test_the_classic_top_n_idiom_survives():
    """The shape a model emits for "top 3" on Oracle: an ordered inline view
    wrapped in a ROWNUM filter."""
    out = _transpile_to_oracle(
        "SELECT * FROM (SELECT PYEMPNAM FROM ORBHRM.PYEMPMAS "
        "ORDER BY PYEMPNAM) WHERE ROWNUM <= 3"
    )
    assert '"ROWNUM"' not in out
    assert "ROWNUM <= 3" in out


def test_rowid_is_covered_too():
    out = _transpile_to_oracle("SELECT ROWID, PYEMPNAM FROM ORBHRM.PYEMPMAS")
    assert '"ROWID"' not in out
    assert "ROWID" in out


# ── and nothing else changed ────────────────────────────────────────────────

def test_real_identifiers_are_still_quoted():
    """identify=True exists because Oracle folds unquoted names to uppercase
    and a lowercase-created table would otherwise be unreachable (ORA-00942).
    The pseudo-column pass must not relax that."""
    out = _transpile_to_oracle("SELECT PYEMPNAM FROM ORBHRM.PYEMPMAS WHERE ROWNUM <= 5")
    assert '"PYEMPNAM"' in out
    assert '"ORBHRM"."PYEMPMAS"' in out


def test_sysdate_is_still_handled():
    """The earlier fix of this same defect class must not regress."""
    out = _transpile_to_oracle("SELECT TRUNC(SYSDATE) FROM DUAL")
    assert '"SYSDATE"' not in out
    assert "SYSDATE" in out


def test_a_pseudo_column_the_model_quoted_is_left_alone():
    """If the model wrote "ROWNUM" quoted, that spelling can only mean a real
    column of that name. Rewriting it would silently change the query's
    meaning to fix something the caller did not ask us to fix."""
    out = _transpile_to_oracle('SELECT "ROWNUM" FROM t')
    assert '"ROWNUM"' in out


def test_a_table_qualified_pseudo_column_is_left_alone():
    out = _transpile_to_oracle('SELECT t."ROWID" FROM t')
    assert '"ROWID"' in out


# ── the set itself ───────────────────────────────────────────────────────────

def test_only_reserved_pseudo_columns_are_rewritten():
    """
    ROWNUM and ROWID are RESERVED in Oracle, so no table can have a real column
    of either name and the rewrite is unambiguous.

    LEVEL is deliberately absent: it is a pseudo-column in CONNECT BY queries
    but is NOT reserved, so `SELECT LEVEL FROM grade` is a legitimate reference
    to a real column. Unquoting it would break that query to fix a hierarchical
    case this product has never issued. Adding it needs a CONNECT BY check.
    """
    assert _ORACLE_PSEUDO_COLUMNS == {"ROWNUM", "ROWID"}


@pytest.mark.parametrize("name", ["LEVEL", "SCORE", "GRADE", "STATUS"])
def test_an_ordinary_column_is_never_unquoted(name):
    out = _transpile_to_oracle(f"SELECT {name} FROM ORBHRM.PYEMPMAS")
    assert f'"{name}"' in out, f"{name} must stay a quoted identifier"


def test_transpilation_failure_still_falls_back_to_the_original():
    """The function's contract is that unparseable SQL passes through rather
    than failing the query — the database is a better judge of it than we are."""
    junk = "SELECT FROM WHERE ((("
    assert _transpile_to_oracle(junk) == junk
