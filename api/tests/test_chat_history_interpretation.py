"""
tests/test_chat_history_interpretation.py
─────────────────────────────────────────
chat/service._load_recent_history passes a rewritten turn's resolved request
(chat_messages.interpretation, alembic 0029) to the intent classifier's history
as additional_kwargs["effective_question"] — and adds nothing for a turn the
resolver did not change. Fake session; no database.
"""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

from app.modules.chat import service


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return SimpleNamespace(all=lambda: list(self._rows))

    def all(self):
        return []


class _FakeDB:
    """First execute: the message rows (newest first); later: no feedback."""

    def __init__(self, rows_newest_first):
        self._rows = rows_newest_first
        self._calls = 0

    async def execute(self, _statement):
        self._calls += 1
        return _Result(self._rows if self._calls == 1 else [])


def _row(role, content, *, interpretation=None, **kw):
    base = dict(role=role, content=content, query_id=None, sql=None, route=None, intent=None,
                relation=None, error_message=None, rows=None, narrative_summary=None,
                interpretation=interpretation)
    base.update(kw)
    return SimpleNamespace(**base)


def _load(rows_chronological):
    db = _FakeDB(list(reversed(rows_chronological)))
    return asyncio.run(service._load_recent_history(uuid.uuid4(), db, turns=3))


def test_a_rewritten_turn_carries_its_resolved_request():
    resolved = "Rank Ashiqur Rahman Ashik's late days count compared to all other employees."
    history = _load([
        _row("user", "Can you rank his late days count compared to all other employees?"),
        _row("assistant", "Ranking returned.", sql="SELECT 1", route="sql_query", rows="[[1]]",
             interpretation={"rewritten": True, "effective_question": resolved}),
    ])
    assert history[1].additional_kwargs["effective_question"] == resolved


def test_an_unrewritten_or_unrecorded_turn_adds_nothing():
    history = _load([
        _row("user", "How many employees joined in 2024?"),
        _row("assistant", "57.", sql="SELECT 1", route="sql_query", rows="[[57]]",
             interpretation={"rewritten": False, "effective_question": "How many employees joined in 2024?"}),
        _row("user", "And in 2023?"),
        _row("assistant", "61.", sql="SELECT 1", route="sql_query", rows="[[61]]", interpretation=None),
    ])
    assert all("effective_question" not in m.additional_kwargs for m in history if m.type == "ai")
