"""
tests/test_lob_safe_results.py
───────────────────────────────
"Give me all details on him" against ORBHRM.PYEMPMAS (116 columns, two of
them employee photos) failed twice, in two different ways:

  1. SELECT * fetched a BLOB. python-oracledb returned it as an AsyncLOB
     locator, _serialise_row passed the object through untouched, and the
     turn crashed at the chat_messages flush ("Object of type AsyncLOB is not
     JSON serializable") — rolling back the user's own question with it.
  2. On retry the model listed every column, looped ("PYMARTST", "PYMARTST",
     …) and was cut off mid-identifier. sqlglot raised TokenError, which is
     not a ParseError, so it escaped validate_sql and aborted the pipeline
     with the raw tokenizer text instead of retrying.

These tests pin each layer of the fix.
"""
from __future__ import annotations

import asyncio
import datetime
import decimal
import json
import re
import uuid
from types import SimpleNamespace

import oracledb
import pytest

from app.modules.chat import service as chat_service
from app.modules.nl_query import context_builder
from app.modules.nl_query import executor as ex
from app.modules.nl_query.sql_validator import TRUNCATED_SQL_ERROR, validate_sql


# ── Fakes ────────────────────────────────────────────────────────────────────
class FakeLOB(oracledb.AsyncLOB):
    """An AsyncLOB the executor's isinstance() checks accept, with no server behind it."""

    def __init__(self, dbtype, data=""):
        self._dbtype, self._data, self.reads = dbtype, data, []

    def __del__(self):   # the real one frees a server-side locator
        pass

    @property
    def type(self):
        return self._dbtype

    async def read(self, offset=1, amount=None):
        self.reads.append((offset, amount))
        return self._data[offset - 1: offset - 1 + amount] if amount else self._data


class _Cursor:
    arraysize = 100

    def var(self, dbtype, arraysize):
        return ("var", dbtype, arraysize)


def _meta(type_code):
    return SimpleNamespace(type_code=type_code)


# ── A. Oracle LOBs are resolved inside the executor ──────────────────────────
@pytest.mark.parametrize("lob_type, fetched_as", [
    (oracledb.DB_TYPE_CLOB, oracledb.DB_TYPE_LONG),
    (oracledb.DB_TYPE_NCLOB, oracledb.DB_TYPE_LONG_NVARCHAR),
])
def test_text_lobs_are_fetched_inline_as_strings(lob_type, fetched_as):
    assert ex._oracle_output_type_handler(_Cursor(), _meta(lob_type)) == ("var", fetched_as, 100)


@pytest.mark.parametrize("other", [oracledb.DB_TYPE_BLOB, oracledb.DB_TYPE_BFILE, oracledb.DB_TYPE_NUMBER,
                                   oracledb.DB_TYPE_VARCHAR, oracledb.DB_TYPE_DATE])
def test_binary_lobs_and_ordinary_types_keep_the_driver_default(other):
    assert ex._oracle_output_type_handler(_Cursor(), _meta(other)) is None


def test_a_blob_becomes_a_placeholder_without_being_read():
    photo = FakeLOB(oracledb.DB_TYPE_BLOB, "\xff\xd8 jpeg bytes")
    row = asyncio.run(ex._materialise_oracle_lobs(["000432", photo, None]))
    assert row == ["000432", ex.BINARY_PLACEHOLDER, None]
    assert photo.reads == []          # a photo is never downloaded


def test_a_text_lob_is_read_up_to_the_cap_only():
    remark = FakeLOB(oracledb.DB_TYPE_CLOB, "x" * (ex.MAX_TEXT_CHARS * 3))
    (value,) = ex._serialise_row(asyncio.run(ex._materialise_oracle_lobs([remark])))
    assert remark.reads == [(1, ex.MAX_TEXT_CHARS + 1)]
    assert len(value) == ex.MAX_TEXT_CHARS + 1 and value.endswith("…")


def test_a_leftover_locator_never_reaches_json():
    """Defence in depth: even an unresolved locator serialises."""
    row = ex._serialise_row([FakeLOB(oracledb.DB_TYPE_BLOB)])
    assert row == [ex.BINARY_PLACEHOLDER]
    json.dumps(row)


# ── A. _serialise_row: every value is JSON ───────────────────────────────────
@pytest.mark.parametrize("raw, expected", [
    (b"plain text\nwith a newline", "plain text\nwith a newline"),
    (b"\xff\xd8\xff\xe0 JFIF", ex.BINARY_PLACEHOLDER),       # JPEG header — not UTF-8
    (b"\x00\x01\x02", ex.BINARY_PLACEHOLDER),                # valid UTF-8, but control bytes
    (memoryview(b"abc"), "abc"),
])
def test_bytes_are_text_only_when_they_really_are_text(raw, expected):
    assert ex._serialise_row([raw]) == [expected]


def test_values_postgres_jsonb_would_reject_travel_as_text():
    row = ex._serialise_row([decimal.Decimal("NaN"), float("inf"), float("nan"), decimal.Decimal("1.5")])
    assert row[:3] == ["NaN", "inf", "nan"] and row[3] == 1.5


def test_unknown_types_fall_back_to_text_instead_of_crashing():
    class DriverThing:
        def __str__(self):
            return "driver-thing"

    row = ex._serialise_row([datetime.time(9, 30), datetime.timedelta(days=1), DriverThing(), True, 7])
    assert row == ["09:30:00", "1 day, 0:00:00", "driver-thing", True, 7]
    json.dumps(row)


def test_nested_values_are_made_safe_too():
    row = ex._serialise_row([{"photo": b"\xff\xd8", 1: decimal.Decimal("2")}, (b"ok",)])
    assert row == [{"photo": ex.BINARY_PLACEHOLDER, "1": 2.0}, ["ok"]]


def test_long_text_is_capped():
    (value,) = ex._serialise_row(["y" * 10_000])
    assert len(value) == ex.MAX_TEXT_CHARS + 1 and value.endswith("…")


# ── B. Cut-off SQL is a retryable syntax error ───────────────────────────────
TRUNCATED = 'SELECT e."PYEMPCDE", e."PYMARTST", e."PYMARTST", e."PYMARTST", e."PYMA'
TRUNCATED_LITERAL = "SELECT * FROM emp WHERE name = 'RAHEM"


@pytest.mark.parametrize("sql", [TRUNCATED, TRUNCATED_LITERAL])
@pytest.mark.parametrize("engine", ["oracle", "postgresql"])
def test_truncated_sql_is_a_syntax_error_not_an_exception(sql, engine):
    result = validate_sql(sql, engine=engine)
    assert result.is_valid is False
    assert result.error == TRUNCATED_SQL_ERROR
    assert "PYMARTST" not in result.error      # the runaway SQL is not echoed back


def test_ordinary_parse_errors_are_still_reported_normally():
    result = validate_sql("SELECT FROM WHERE", engine="oracle")
    assert result.is_valid is False and result.error.startswith("SQL syntax error")
    assert result.error != TRUNCATED_SQL_ERROR


# ── C1. "All details" asks for a readable profile, not every column ──────────
def test_sql_prompt_has_the_record_details_rule():
    prompt = context_builder.build_sql_prompt(
        question="give me all details on him", schema_name="ORBHRM",
        schema_context='CREATE TABLE ORBHRM."PYEMPMAS" ("PYEMPCDE" VARCHAR2);', join_paths=[],
        sql_model="openai/gpt-oss-120b", engine="oracle",
    )
    assert "RECORD DETAILS" in prompt
    assert "15-20 most informative columns" in prompt
    assert "never list every column of a wide table" in prompt


# ── C2. Binary columns are never shown to the SQL model ──────────────────────
@pytest.mark.parametrize("data_type, hidden", [
    ("BLOB", True), ("LONG RAW", True), ("BFILE", True), ("bytea", True), ("image", True),
    ("varbinary(max)", True), ("VARBINARY (MAX)", True),
    ("RAW(16)", False),          # GUID keys — hiding one would break joins
    ("varbinary(16)", False), ("CLOB", False), ("VARCHAR2(100)", False), ("", False),
])
def test_binary_type_pattern(data_type, hidden):
    # Mirrors the SQL: lower(coalesce(data_type, '')) ~ :binary_type_re
    assert bool(re.search(context_builder.BINARY_COLUMN_TYPE_PATTERN, data_type.lower())) is hidden


class _CapturingDB:
    """Records every statement + params; returns no rows."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def execute(self, statement, params=None):
        self.calls.append((str(statement), dict(params or {})))
        return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: []))


def _column_queries(db: _CapturingDB):
    return [(sql, p) for sql, p in db.calls if "FROM column_annotations" in sql]


def test_ddl_and_known_columns_hide_binary_columns_identically():
    """A matched pair, like the governance filter: DDL and hallucination check must agree."""
    ds = str(uuid.uuid4())
    db_ddl, db_known = _CapturingDB(), _CapturingDB()
    asyncio.run(context_builder.build_schema_context(ds, "ORBHRM", "t", ["PYEMPMAS"], db_ddl, engine="oracle"))
    asyncio.run(context_builder.get_known_columns(ds, "ORBHRM", "t", ["PYEMPMAS"], db_known))

    for db in (db_ddl, db_known):
        (sql, params), = _column_queries(db)
        assert "~ :binary_type_re" in sql
        assert params["binary_type_re"] == context_builder.BINARY_COLUMN_TYPE_PATTERN


# ── D. A failed turn keeps the user's question ───────────────────────────────
class _SessionFake:
    def __init__(self, *, conversation=None, fail_on_flush=False):
        self.added, self.committed, self.rolled_back = [], False, False
        self.conversation, self.fail_on_flush = conversation, fail_on_flush

    def add(self, obj):
        self.added.append(obj)

    async def get(self, _model, _id):
        return self.conversation

    async def flush(self):
        if self.fail_on_flush:
            raise RuntimeError("metadata DB down")
        for obj in self.added:           # what the INSERT's column default does
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True


def test_failed_turn_records_the_question_and_an_error_reply():
    conv = SimpleNamespace(title="New conversation")
    db = _SessionFake(conversation=conv)
    cid = uuid.uuid4()
    msg_id = asyncio.run(chat_service._persist_failed_turn(
        db, conv_uuid=cid, question="Give me all details on him", error="E" * 5000))

    user, reply = db.added
    assert (user.role, user.content, user.conversation_id) == ("user", "Give me all details on him", cid)
    assert (reply.role, reply.content) == ("assistant", "")
    assert len(reply.error_message) == chat_service._MAX_PERSISTED_ERROR_CHARS
    assert db.committed and msg_id == str(reply.id)
    assert conv.title == "Give me all details on him"


def test_recording_a_failed_turn_never_raises():
    db = _SessionFake(fail_on_flush=True)
    assert asyncio.run(chat_service._persist_failed_turn(
        db, conv_uuid=uuid.uuid4(), question="q", error="boom")) is None
    assert db.rolled_back and not db.committed


def test_no_conversation_nothing_to_record():
    db = _SessionFake()
    assert asyncio.run(chat_service._persist_failed_turn(db, conv_uuid=None, question="q", error="e")) is None
    assert db.added == []


def test_visualization_is_made_json_safe_before_the_jsonb_write():
    viz = {"vizType": "data_table", "data": {"rows": [[object(), datetime.date(2026, 1, 1)]]}}
    safe = chat_service._json_safe(viz)
    json.dumps(safe)
    assert safe["data"]["rows"][0][1] == "2026-01-01"
    assert chat_service._json_safe(None) is None
