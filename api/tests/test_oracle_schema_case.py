"""
tests/test_oracle_schema_case.py
─────────────────────────────────
Regression: an UNQUOTED lower-case schema qualifier must reach Oracle upper-cased.

Measured on the "HR Test DB Dump" registration (default_schema stored as
`orbhrm`): the executor's identify=True pass turned `orbhrm."PYEMPMAS"` into
`"orbhrm"."PYEMPMAS"`, a case-sensitive lookup of a schema that does not exist,
so every query failed with ORA-00942 — reported as a missing grant.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.executor import _transpile_to_oracle


@pytest.mark.parametrize("sql, expected", [
    ('SELECT COUNT(*) FROM orbhrm."PYEMPMAS"', 'SELECT COUNT(*) FROM "ORBHRM"."PYEMPMAS"'),
    ('SELECT COUNT(*) FROM orbhrm.PYEMPMAS e', 'SELECT COUNT(*) FROM "ORBHRM"."PYEMPMAS" "e"'),
    # Lower-case TABLES created quoted (EKYC) keep their case — unchanged behaviour.
    ('SELECT "customerId" FROM EKYC."account"', 'SELECT "customerId" FROM "EKYC"."account"'),
    # A schema the model wrote QUOTED is left exactly as written.
    ('SELECT 1 FROM "orbhrm"."X"', 'SELECT 1 FROM "orbhrm"."X"'),
])
def test_unquoted_schema_is_upper_cased(sql, expected):
    assert _transpile_to_oracle(sql) == expected


def test_join_tables_are_all_fixed():
    out = _transpile_to_oracle('SELECT 1 FROM orbhrm."A" a JOIN orbhrm."B" b ON a."X" = b."X"')
    assert '"orbhrm"' not in out and out.count('"ORBHRM"') == 2
