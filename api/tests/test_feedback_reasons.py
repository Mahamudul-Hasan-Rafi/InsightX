"""
Thumbs-down reasons (Phase 1 — capture only, migration 0030).

Covers the request contract (FeedbackRequest), the service write
(nl_query/service.py::record_feedback) with a fake session — ownership,
overwrite/clear semantics and the pre-migration savepoint fallback — and the
three places the reason vocabulary is defined (ORM constants, API Literal,
frontend dialog), which must agree.
"""

from __future__ import annotations

import logging
import re
import typing
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import ProgrammingError

from app.db.models.nl_query import (
    FEEDBACK_COMMENT_MAX_CHARS,
    FEEDBACK_REASONS,
    FEEDBACK_REASONS_NOT_SQL,
    NLQueryHistory,
)
from app.modules.nl_query import service
from app.modules.nl_query.schemas import FeedbackReason, FeedbackRequest

_REPO = Path(__file__).resolve().parents[2]


# ── Request contract ─────────────────────────────────────────────────────────

def test_bare_rating_still_accepted():
    """An older client sending only is_correct keeps working."""
    req = FeedbackRequest(is_correct=False)
    assert req.reasons == [] and req.comment is None


def test_reasons_deduplicated_and_blank_comment_dropped():
    req = FeedbackRequest(is_correct=False,
                          reasons=["wrong_period", "wrong_numbers", "wrong_period"],
                          comment="   ")
    assert req.reasons == ["wrong_period", "wrong_numbers"]
    # Whitespace is not a diagnostic.
    assert req.comment is None


def test_comment_is_trimmed():
    req = FeedbackRequest(is_correct=False, comment="  only active staff \n")
    assert req.comment == "only active staff"


@pytest.mark.parametrize("payload", [
    {"is_correct": True, "reasons": ["wrong_numbers"]},
    {"is_correct": True, "comment": "numbers were off"},
])
def test_reasons_refused_on_thumbs_up(payload):
    with pytest.raises(ValidationError):
        FeedbackRequest(**payload)


def test_thumbs_up_with_blank_comment_is_fine():
    """A blank comment is no comment, so it cannot contradict a thumbs-up."""
    assert FeedbackRequest(is_correct=True, comment="  ").comment is None


def test_unknown_reason_refused():
    with pytest.raises(ValidationError):
        FeedbackRequest(is_correct=False, reasons=["looks_odd"])


def test_comment_length_capped():
    FeedbackRequest(is_correct=False, comment="x" * FEEDBACK_COMMENT_MAX_CHARS)
    with pytest.raises(ValidationError):
        FeedbackRequest(is_correct=False, comment="x" * (FEEDBACK_COMMENT_MAX_CHARS + 1))


# ── One vocabulary, three definitions ────────────────────────────────────────

def test_api_literal_matches_orm_vocabulary():
    assert tuple(typing.get_args(FeedbackReason)) == FEEDBACK_REASONS
    assert FEEDBACK_REASONS_NOT_SQL <= set(FEEDBACK_REASONS)


def test_frontend_dialog_matches_orm_vocabulary():
    src = (_REPO / "web/app/component/insight/FeedbackReasonModal.tsx").read_text(encoding="utf-8")
    union = re.search(r"export type FeedbackReason\s*=([^;]+);", src).group(1)
    options = re.findall(r'\{\s*code:\s*"([a-z_]+)"', src)
    assert tuple(re.findall(r'"([a-z_]+)"', union)) == FEEDBACK_REASONS
    assert tuple(options) == FEEDBACK_REASONS
    assert f"FEEDBACK_COMMENT_MAX = {FEEDBACK_COMMENT_MAX_CHARS};" in src


# ── Pre-migration safety: the 0030 columns are not ORM-mapped ────────────────

_FEEDBACK_COLUMNS = ("feedback_reasons", "feedback_comment", "feedback_at")


def test_orm_insert_and_load_never_name_feedback_columns():
    """Every new history row (chat, REST /query, external API) and every load
    (previous-result reuse, /execute) must keep working on a database not yet
    upgraded to 0030. The ORM writes an explicit NULL for every nullable MAPPED
    column on INSERT — `deferred=True` only protects loads — so the columns
    must not be mapped at all. (A live DB without 0030 failed exactly this way.)"""
    mapped = set(NLQueryHistory.__table__.c.keys())
    assert not mapped & set(_FEEDBACK_COLUMNS)
    assert "is_correct" in mapped
    sql = str(select(NLQueryHistory).compile(dialect=postgresql.dialect()))
    assert not any(c in sql for c in _FEEDBACK_COLUMNS)


def test_autogenerate_never_drops_the_unmapped_columns():
    """Unmapped-but-real columns would otherwise appear as 'removed' to
    `alembic revision --autogenerate`."""
    src = (_REPO / "api/alembic/env.py").read_text(encoding="utf-8")
    for col in _FEEDBACK_COLUMNS:
        assert f'("nl_query_history", "{col}")' in src
    assert "_CORE_ONLY_COLUMNS" in src.split("def include_object", 1)[1]


def test_migration_0030_follows_0029():
    import importlib.util
    path = _REPO / "api/alembic/versions/0030_query_feedback_reasons.py"
    spec = importlib.util.spec_from_file_location("m0030", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "0030_query_feedback_reasons"
    assert mod.down_revision == "0029_chat_interpretation"
    assert len(mod.revision) <= 32      # alembic_version.version_num is VARCHAR(32)


# ── Service write ────────────────────────────────────────────────────────────

class _FakeSession:
    """Just enough AsyncSession for record_feedback."""

    def __init__(self, row=None, *, fail_update: bool = False):
        self.row = row
        self.fail_update = fail_update
        self.statements: list = []
        self.flushes = 0
        self.savepoints = 0

    async def get(self, model, key):
        assert model is NLQueryHistory
        return self.row if self.row is not None and self.row.id == key else None

    async def flush(self):
        self.flushes += 1

    @asynccontextmanager
    async def _nested(self):
        self.savepoints += 1
        yield

    def begin_nested(self):
        return self._nested()

    async def execute(self, stmt):
        if self.fail_update:
            raise ProgrammingError("UPDATE", {}, Exception('column "feedback_reasons" does not exist'))
        self.statements.append(stmt)


def _row(**kw):
    base = dict(id=uuid.uuid4(), tenant_id="t1", user_id="u1", is_correct=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _values(stmt) -> dict:
    """Bound values of the feedback UPDATE (feedback_at is server-side now())."""
    compiled = stmt.compile(dialect=postgresql.dialect())
    assert "feedback_at=now()" in str(compiled).replace(" ", "")
    return {k: v for k, v in compiled.params.items() if k.startswith("feedback_")}


@pytest.mark.asyncio
async def test_thumbs_down_records_reasons_and_comment():
    row = _row()
    db = _FakeSession(row)
    await service.record_feedback(str(row.id), False, "t1", db, user_id="u1",
                                  reasons=["wrong_records", "wrong_period"],
                                  comment="  only active staff ")
    assert row.is_correct is False
    assert db.flushes == 1 and db.savepoints == 1
    assert _values(db.statements[0]) == {
        "feedback_reasons": ["wrong_records", "wrong_period"],
        "feedback_comment": "only active staff",
    }


@pytest.mark.asyncio
async def test_bare_thumbs_down_stores_nulls_not_empty_values():
    row = _row()
    db = _FakeSession(row)
    await service.record_feedback(str(row.id), False, "t1", db, user_id="u1")
    assert _values(db.statements[0]) == {"feedback_reasons": None, "feedback_comment": None}


@pytest.mark.asyncio
async def test_thumbs_up_clears_earlier_reasons():
    """Changing a rating to correct must not leave stale 'why it was wrong'."""
    row = _row(is_correct=False)
    db = _FakeSession(row)
    await service.record_feedback(str(row.id), True, "t1", db, user_id="u1",
                                  reasons=["wrong_numbers"], comment="ignored")
    assert row.is_correct is True
    assert _values(db.statements[0]) == {"feedback_reasons": None, "feedback_comment": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("tenant,user", [("t2", "u1"), ("t1", "u2")])
async def test_only_the_owner_can_rate(tenant, user):
    """Tenant AND user, like a conversation — a peer in the same tenant gets
    the same 'not found' as a nonexistent id."""
    row = _row()
    db = _FakeSession(row)
    with pytest.raises(ValueError, match="not found"):
        await service.record_feedback(str(row.id), False, tenant, db, user_id=user,
                                      reasons=["wrong_numbers"])
    assert row.is_correct is None and not db.statements and db.flushes == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("query_id", ["undefined", "", "not-a-uuid"])
async def test_malformed_id_is_not_found_not_500(query_id):
    with pytest.raises(ValueError, match="not found"):
        await service.record_feedback(query_id, False, "t1", _FakeSession(), user_id="u1")


@pytest.mark.asyncio
async def test_pre_migration_database_keeps_the_rating(caplog):
    """Without the 0030 columns the detail is dropped with a warning; the
    rating itself (flushed before the savepoint) is kept and nothing raises."""
    row = _row()
    db = _FakeSession(row, fail_update=True)
    with caplog.at_level(logging.WARNING, logger=service.logger.name):
        await service.record_feedback(str(row.id), False, "t1", db, user_id="u1",
                                      reasons=["wrong_numbers"])
    assert row.is_correct is False and db.flushes == 1
    assert "migration 0030" in caplog.text


# ── Router wiring ────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_route_passes_owner_and_detail_to_service():
    """The handler must hand the caller's user id (ownership) and the detail
    through; a miss surfaces as 404, not 500."""
    from fastapi import HTTPException

    from app.modules.nl_query import router as nl_router

    row = _row(user_id="u1")
    db = _FakeSession(row)
    payload = FeedbackRequest(is_correct=False, reasons=["misunderstood"], comment="asked for 2024")
    await nl_router.record_feedback("ds", str(row.id), payload, db,
                                    current_user={"tenant_id": "t1", "id": "u1"})
    assert row.is_correct is False
    assert _values(db.statements[0])["feedback_reasons"] == ["misunderstood"]

    with pytest.raises(HTTPException) as exc:
        await nl_router.record_feedback("ds", str(row.id), payload, _FakeSession(row),
                                        current_user={"tenant_id": "t1", "id": "someone-else"})
    assert exc.value.status_code == 404
