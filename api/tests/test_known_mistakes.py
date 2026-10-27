"""
tests/test_known_mistakes.py
────────────────────────────
Known mistakes must be REAL logic mistakes, and RELEVANT ones (2026-10-14).

Measured on ORBHRM before this change:
  * timeouts and cancellations of correct attendance queries were injected
    into every later prompt as "Known Mistakes — do NOT repeat";
  * the 3 most recent failures that merely mentioned ANY selected table were
    chosen, so the employee master (in almost every query) made almost every
    failure "relevant".

Pure: rank/filter rules are plain functions; fetch_known_mistakes runs against
a fake session that records the SQL and parameters it receives.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from app.db.models.nl_query import CANCELLED_BY_USER_MESSAGE, KNOWN_MISTAKE_EXCLUDED_KINDS
from app.modules.nl_query.knowledge_base import known_mistakes as km


def _row(sql, *, error="Execution error: ORA-00904", kind=None, is_correct=None, question="q"):
    return {"question": question, "executed_sql": sql, "generated_sql": sql,
            "error_message": error, "error_kind": kind, "is_correct": is_correct}


# ── is_learnable_mistake ─────────────────────────────────────────────────────
def test_excluded_kinds_are_not_mistakes():
    for kind in KNOWN_MISTAKE_EXCLUDED_KINDS:
        assert not km.is_learnable_mistake(_row("SELECT 1 FROM T", kind=kind)), kind


def test_legacy_cancellation_without_a_kind_is_excluded():
    assert not km.is_learnable_mistake(_row("SELECT 1 FROM T", error=CANCELLED_BY_USER_MESSAGE))


def test_a_human_thumbs_down_is_always_kept():
    # Even when the row also carries an excluded kind — a person said it was wrong.
    assert km.is_learnable_mistake(_row("SELECT 1 FROM T", error=None, is_correct=False))
    assert km.is_learnable_mistake(_row("SELECT 1 FROM T", kind="timeout", is_correct=False))


def test_real_errors_and_legacy_rows_are_kept():
    assert km.is_learnable_mistake(_row("SELECT 1 FROM T", kind="db_error"))
    assert km.is_learnable_mistake(_row("SELECT 1 FROM T", kind="object_not_found"))
    assert km.is_learnable_mistake(_row("SELECT 1 FROM T", kind="other"))
    assert km.is_learnable_mistake(_row("SELECT 1 FROM T", kind=None))   # pre-0023 row


def test_an_empty_error_message_is_not_a_failure():
    assert not km.is_learnable_mistake(_row("SELECT 1 FROM T", error=""))


# ── rank_known_mistakes ──────────────────────────────────────────────────────
def test_more_overlapping_tables_beat_recency():
    hub_only_newest = _row("SELECT * FROM HUB WHERE 1=1", question="newest, hub only")
    hub_only_newer = _row("SELECT * FROM HUB h JOIN X x ON 1=1", question="newer, hub only")
    shares_three_oldest = _row("SELECT * FROM HUB h JOIN PUNCH p ON 1=1 JOIN RULES r ON 1=1",
                               question="oldest, three shared")
    ranked = km.rank_known_mistakes(
        [hub_only_newest, hub_only_newer, shares_three_oldest],   # newest first
        ["HUB", "PUNCH", "RULES"], limit=2)
    assert [r["question"] for r in ranked] == ["oldest, three shared", "newest, hub only"]


def test_ties_are_broken_by_recency():
    a, b = _row("SELECT * FROM T", question="newest"), _row("SELECT * FROM T", question="older")
    assert [r["question"] for r in km.rank_known_mistakes([a, b], ["T"])] == ["newest", "older"]


def test_matching_is_whole_word_and_case_insensitive():
    only_substring = _row("SELECT * FROM PYLEVAPR1", question="different table")
    quoted_lower = _row('SELECT * FROM "orbhrm"."pylevapr" l', question="same table")
    ranked = km.rank_known_mistakes([only_substring, quoted_lower], ["PYLEVAPR"])
    assert [r["question"] for r in ranked] == ["same table"]


def test_excluded_rows_never_survive_ranking():
    rows = [_row("SELECT * FROM T", kind="timeout"), _row("SELECT * FROM T", kind="cancelled"),
            _row("SELECT * FROM T", error=CANCELLED_BY_USER_MESSAGE), _row("SELECT * FROM T", question="real")]
    assert [r["question"] for r in km.rank_known_mistakes(rows, ["T"])] == ["real"]


def test_at_most_three_by_default():
    rows = [_row("SELECT * FROM T", question=str(i)) for i in range(10)]
    assert len(km.rank_known_mistakes(rows, ["T"])) == 3


# ── fetch_known_mistakes against a fake session ──────────────────────────────
class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _FakeSession:
    def __init__(self, history_rows, fail=False):
        self.history_rows = history_rows
        self.fail = fail
        self.calls = []

    @asynccontextmanager
    async def begin_nested(self):
        yield

    async def execute(self, statement, params=None):
        sql = str(statement)
        self.calls.append((sql, params or {}))
        if "FROM nl_query_history" in sql:
            if self.fail:
                raise RuntimeError("column error_kind does not exist")
            return _Result(self.history_rows)
        return _Result([])    # m3_known_mistakes: no confirmed findings


def _fetch(session, tables, question="holiday totals by branch"):
    return asyncio.run(km.fetch_known_mistakes(
        datasource_id="11111111-1111-1111-1111-111111111111", schema_name="S",
        tenant_id="t", selected_tables=tables, db=session, question=question))


def test_fetch_pushes_the_shared_exclusions_into_sql():
    session = _FakeSession([])
    _fetch(session, ["T", "U"])
    sql, params = session.calls[0]
    assert params["excluded_kinds"] == sorted(KNOWN_MISTAKE_EXCLUDED_KINDS)
    assert params["cancelled_message"] == CANCELLED_BY_USER_MESSAGE
    assert params["limit"] == km._CANDIDATE_POOL
    assert "is_correct = FALSE" in sql and "error_kind <> ALL(:excluded_kinds)" in sql
    # Only rows that carry a diagnostic are read at all (see _has_diagnostic).
    assert "NULLIF(TRIM(error_message), '') IS NOT NULL" in sql


def test_without_a_question_history_is_not_read():
    """No question -> no way to establish topical relevance -> no history read.
    Confirmed reviewer findings (table-scoped) are still looked up."""
    session = _FakeSession([_row("SELECT * FROM T", question="holiday logic")])
    assert _fetch(session, ["T"], question="") == ""
    assert not any("FROM nl_query_history" in sql for sql, _ in session.calls)


def test_fetch_renders_only_the_relevant_learnable_rows():
    rows = [_row("SELECT * FROM T", kind="timeout", question="holiday slow one"),
            _row("SELECT * FROM T", question="holiday totals by branch one-table"),
            _row("SELECT * FROM T JOIN U ON 1=1", question="holiday totals by branch two-table"),
            # A thumbs-down WITH a recorded diagnostic is shown ...
            _row("SELECT * FROM U", is_correct=True, question="holiday reviewed")
            | {"is_correct": False, "error_message": "Counted weekends as holidays"},
            # ... a bare thumbs-down (no diagnostic) is not: it does not say
            # which clause was wrong. It stays in history for review.
            _row("SELECT * FROM T", error=None, is_correct=False, question="holiday thumbs down"),
            # Off-topic: shares the tables but not the subject.
            _row("SELECT * FROM T JOIN U ON 1=1", question="employee names by status")]
    block = _fetch(_FakeSession(rows), ["T", "U"])
    assert "two-table" in block and "one-table" in block
    assert "slow one" not in block and "holiday thumbs down" not in block
    assert "employee names" not in block
    assert block.index("two-table") < block.index("one-table")   # 2 shared tables beat 1
    assert "Counted weekends as holidays" in block
    assert block.count("-- Question:") == 3                         # capped at _MAX_MISTAKES


def test_fetch_is_fail_soft():
    """A failing read (e.g. migration 0023 not applied) must not abort generation."""
    assert _fetch(_FakeSession([], fail=True), ["T"]) == ""
