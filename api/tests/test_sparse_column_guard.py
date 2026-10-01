"""
tests/test_sparse_column_guard.py
──────────────────────────────────
"How many employees who joined in 2021 had more than 100 present days in
2023?" answered 0. The truth is 18. The SQL filtered PYATNYER.PYJOINDT — a
joining date denormalized onto attendance rows and populated on 8.6% of them —
instead of joining the employee master.

The column's DDL description already opened with the warning and the model
filtered on it anyway, three runs out of three, which is why this check is
deterministic rather than another prompt rule.
"""
from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

import pytest

from app.modules.nl_query import column_quality as cq
from app.modules.nl_query.agent.nodes import syntax_validator as sv
from app.modules.nl_query.agent.state import MAX_SPARSE_RETRIES

FLAG = ('SPARSELY POPULATED: only 8.6% of rows have a value — use '
        'ORBHRM."PYEMPMAS"."PYJOINDT" instead, joined on PYEMPCDE.')
FLAGGED = {("PYATNYER", "PYJOINDT"): FLAG}


def _find(sql, flagged=None):
    return cq.find_sparse_filters(sql, flagged if flagged is not None else FLAGGED, engine="oracle")


# ── What counts as using a sparse column ─────────────────────────────────────
def test_the_measured_query_is_caught():
    sql = ('SELECT COUNT(*) FROM ORBHRM."PYATNYER" WHERE EXTRACT(YEAR FROM "PYJOINDT") = 2021 '
           'AND "PYPRESEN" = 1 GROUP BY "PYEMPCDE"')
    assert [c for c, _ in _find(sql)] == ["PYJOINDT"]


def test_an_aliased_reference_is_caught():
    sql = 'SELECT 1 FROM ORBHRM."PYATNYER" a WHERE EXTRACT(YEAR FROM a."PYJOINDT") = 2021'
    assert _find(sql)


def test_grouping_on_it_is_caught_too():
    """A NULL does not just remove rows — it becomes its own group."""
    assert _find('SELECT COUNT(*) FROM ORBHRM."PYATNYER" GROUP BY "PYJOINDT"')


def test_having_is_caught():
    assert _find('SELECT x FROM ORBHRM."PYATNYER" GROUP BY x HAVING MAX("PYJOINDT") > 1')


def test_selecting_it_is_fine():
    """A sparse value in the output is visible as NULL — honest, not silent."""
    assert not _find('SELECT a."PYJOINDT" FROM ORBHRM."PYATNYER" a')


def test_the_good_table_is_not_condemned():
    """The whole point: PYEMPMAS.PYJOINDT is fully populated and must pass."""
    sql = ('SELECT COUNT(*) FROM ORBHRM."PYATNYER" a JOIN ORBHRM."PYEMPMAS" e '
           'ON e."PYEMPCDE" = a."PYEMPCDE" WHERE EXTRACT(YEAR FROM e."PYJOINDT") = 2021')
    assert not _find(sql)


def test_no_flags_means_no_work():
    assert _find('SELECT * FROM t WHERE "PYJOINDT" = 1', {}) == []


def test_unparseable_sql_is_left_to_the_validator():
    assert _find("not sql (((") == []


# ── The message names the alternative ────────────────────────────────────────
def test_the_retry_message_carries_the_alternative():
    message = cq.retry_message([("PYJOINDT", FLAG)])
    assert "PYJOINDT" in message and 'ORBHRM."PYEMPMAS"."PYJOINDT"' in message
    assert "almost always NULL" in message


def test_the_flag_text_is_extracted_without_the_description():
    annotation = f"{FLAG} Employee's date of joining, denormalized onto attendance rows."
    assert cq._first_sentence(annotation).endswith("joined on PYEMPCDE.")


# ── Wiring ───────────────────────────────────────────────────────────────────
def test_the_budget_is_one_and_separate():
    assert MAX_SPARSE_RETRIES == 1
    src = inspect.getsource(sv.syntax_validator_node)
    assert "sparse_retry_count" in src and "MAX_SPARSE_RETRIES" in src
    # Shares the syntax retry budget only so the generator injects the message
    # (it reads syntax_error when retry_count > 0).
    assert '"retry_count":        retries + 1' in src


def test_an_unavoidable_column_still_runs_after_one_retry():
    """A question with no alternative must remain answerable."""
    src = inspect.getsource(sv.syntax_validator_node)
    assert "letting it run" in src


def test_a_missing_session_skips_the_check():
    assert asyncio.run(sv._sparse_filters({}, "SELECT 1", "oracle", None)) == []


def test_loading_flags_never_raises():
    class _DB:
        async def execute(self, *_a, **_k):
            raise RuntimeError("metadata DB down")

    flags = asyncio.run(cq.load_sparse_columns(
        datasource_id="11111111-1111-1111-1111-111111111111", schema_name="S",
        tenant_id="t", table_names=["PYATNYER"], db=_DB()))
    assert flags == {}
