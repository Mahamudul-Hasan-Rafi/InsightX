"""
Curator review of thumbs-down feedback (app/modules/feedback_review, 0031).

Pure / fake-session tests: request contract, what each resolution writes, the
guards that keep a stored diagnosis reachable by the prompt reader, reopen's
exact undo, the prompt label for reviewed diagnoses, and that the vocabulary
agrees across the model, the API and the frontend.
"""

from __future__ import annotations

import re
import typing
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.db.models.nl_query import (
    FEEDBACK_REVIEW_STATUSES,
    NLQueryHistory,
    REVIEWED_FEEDBACK_CATEGORY,
)
from app.modules.feedback_review import service
from app.modules.feedback_review.schemas import ResolveRequest, ReviewAction

_REPO = Path(__file__).resolve().parents[2]
DS = str(uuid.uuid4())


# ── Request contract ─────────────────────────────────────────────────────────

def test_known_mistake_needs_a_diagnostic():
    with pytest.raises(ValidationError):
        ResolveRequest(action="known_mistake", diagnostic="   ")
    req = ResolveRequest(action="known_mistake", diagnostic=" Missing the ST status decode ",
                         corrected_sql="  ")
    assert req.diagnostic == "Missing the ST status decode" and req.corrected_sql is None


def test_query_rule_needs_the_created_rule_id():
    with pytest.raises(ValidationError):
        ResolveRequest(action="query_rule")
    assert ResolveRequest(action="query_rule", query_rule_id="r1").query_rule_id == "r1"


@pytest.mark.parametrize("payload", [
    {"action": "dismissed", "diagnostic": "x"},
    {"action": "query_rule", "query_rule_id": "r1", "corrected_sql": "SELECT 1 FROM DUAL"},
])
def test_diagnosis_fields_only_belong_to_a_known_mistake(payload):
    with pytest.raises(ValidationError):
        ResolveRequest(**payload)


def test_review_vocabulary_agrees_everywhere():
    assert tuple(typing.get_args(ReviewAction)) == FEEDBACK_REVIEW_STATUSES
    src = (_REPO / "web/lib/types/interface/features/feedbackReview.interface.ts").read_text(encoding="utf-8")
    union = re.search(r"export type FeedbackReviewAction\s*=([^;]+);", src).group(1)
    assert tuple(re.findall(r'"([a-z_]+)"', union)) == FEEDBACK_REVIEW_STATUSES


def test_review_columns_stay_unmapped():
    """Mapped, they would be named in every ORM INSERT (see NL_QUERY_FEEDBACK)."""
    mapped = set(NLQueryHistory.__table__.c.keys())
    assert not {c for c in mapped if c.startswith("feedback_")}
    env = (_REPO / "api/alembic/env.py").read_text(encoding="utf-8")
    for col in ("feedback_review_status", "feedback_reviewed_by", "feedback_reviewed_at",
                "feedback_review_note", "feedback_review_refs"):
        assert f'("nl_query_history", "{col}")' in env


def test_migration_0031_follows_0030():
    import importlib.util
    spec = importlib.util.spec_from_file_location("m0031", _REPO / "api/alembic/versions/0031_feedback_review.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.down_revision == "0030_query_feedback_reasons" and len(mod.revision) <= 32


# ── Service writes (fake session) ────────────────────────────────────────────

class _Result:
    def __init__(self, value=None):
        self.value = value

    def scalar_one(self):
        return self.value

    def scalar_one_or_none(self):
        return self.value


class FakeDB:
    """Records statements; INSERT ... RETURNING id hands back a fresh uuid,
    the occurrences UPDATE hands back `occurrences_left`."""

    def __init__(self, occurrences_left=0, rule_exists=True):
        self.statements: list[tuple[str, dict]] = []
        self.occurrences_left = occurrences_left
        self.rule_exists = rule_exists
        self.flushes = 0

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        self.statements.append((sql, params or {}))
        if "RETURNING occurrences" in sql:
            return _Result(self.occurrences_left)
        if "RETURNING id" in sql:
            return _Result(uuid.uuid4())
        if "m3_query_rules" in sql:
            return _Result(uuid.uuid4() if self.rule_exists else None)
        return _Result()

    async def flush(self):
        self.flushes += 1

    def sql(self, needle):
        return [(s, p) for s, p in self.statements if needle in s]

    def update_values(self):
        """Compiled values of the nl_query_history review UPDATE."""
        return [p for s, p in self.statements if s.startswith("UPDATE nl_query_history")]


def _row(**kw):
    base = dict(id=uuid.uuid4(), created_at=None, user_id="u1",
                question="Tell me about Mahamudul Hasan's educational status?",
                executed_sql='SELECT e.PYEMPNAM FROM ORBHRM."PYEMPMAS" e JOIN ORBHRM."PYPRFMAS" p ON p.EMPLCODE = e.PYEMPCDE',
                generated_sql=None, row_count=3, error_message=None, feedback_reasons=None,
                feedback_comment="also include his status", feedback_at=None, is_correct=False,
                feedback_review_status=None, feedback_reviewed_by=None, feedback_reviewed_at=None,
                feedback_review_note=None, feedback_review_refs=None)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture
def stub(monkeypatch):
    """_load returns the given row (and the post-write reload), _engine 'oracle'."""
    state = {"row": _row()}

    async def load(ds, qid, tenant_id, schema_name, db):
        return state["row"]

    async def engine(ds, tenant_id, db):
        return "oracle"

    checked = []

    async def check(sql, *a, **k):
        checked.append(sql)
        # _check_example_sql returns the strictest governance; nothing governed here.
        return SimpleNamespace(should_mask=lambda column, table=None: False)

    monkeypatch.setattr(service, "_load", load)
    monkeypatch.setattr(service, "_engine", engine)
    monkeypatch.setattr(service, "_check_example_sql", check)
    state["checked"] = checked
    return state


def _qid(stub):
    return str(stub["row"].id)


@pytest.mark.asyncio
async def test_known_mistake_writes_a_reviewed_finding_with_parsed_tables(stub):
    db = FakeDB()
    req = ResolveRequest(action="known_mistake", diagnostic="Profile answers must decode the employee status (ST).")
    await service.resolve(DS, "t1", "ORBHRM", _qid(stub), "curator", req, db)
    [(sql, params)] = db.sql("INSERT INTO m3_known_mistakes")
    assert params["category"] == REVIEWED_FEEDBACK_CATEGORY
    assert params["tables"] == ["PYEMPMAS", "PYPRFMAS"]          # what the reader matches on
    assert params["issue"].startswith("Profile answers")
    assert "occurrences = m3_known_mistakes.occurrences + 1" in sql
    assert not db.sql("INSERT INTO nl_query_examples")           # no corrected SQL given
    assert db.sql("UPDATE nl_query_history")


@pytest.mark.asyncio
async def test_corrected_sql_is_checked_then_stored_as_an_example(stub):
    db = FakeDB()
    fixed = "SELECT e.PYEMPNAM FROM PYEMPMAS e"
    req = ResolveRequest(action="known_mistake", diagnostic="Missing the status decode.", corrected_sql=fixed)
    await service.resolve(DS, "t1", "ORBHRM", _qid(stub), "curator", req, db)
    assert stub["checked"] == [fixed]
    [(_, params)] = db.sql("INSERT INTO nl_query_examples")
    assert params["sql"] == fixed and params["question"] == stub["row"].question


@pytest.mark.asyncio
async def test_invalid_corrected_sql_writes_nothing(stub, monkeypatch):
    async def reject(*a, **k):
        raise service.ReviewInvalid("restricted column")
    monkeypatch.setattr(service, "_check_example_sql", reject)
    db = FakeDB()
    req = ResolveRequest(action="known_mistake", diagnostic="Wrong join.", corrected_sql="SELECT ssn FROM T")
    with pytest.raises(service.ReviewInvalid):
        await service.resolve(DS, "t1", "ORBHRM", _qid(stub), "curator", req, db)
    assert not db.statements


@pytest.mark.asyncio
async def test_apology_wording_is_refused_because_the_reader_would_hide_it(stub):
    db = FakeDB()
    req = ResolveRequest(action="known_mistake", diagnostic="The model was unable to include the status.")
    with pytest.raises(service.ReviewInvalid):
        await service.resolve(DS, "t1", "ORBHRM", _qid(stub), "curator", req, db)
    assert not db.sql("INSERT")


@pytest.mark.asyncio
async def test_unparseable_answer_sql_cannot_become_a_known_mistake(stub):
    stub["row"] = _row(executed_sql="SELEC broken")
    req = ResolveRequest(action="known_mistake", diagnostic="Wrong table.")
    with pytest.raises(service.ReviewInvalid):
        await service.resolve(DS, "t1", "ORBHRM", _qid(stub), "curator", req, FakeDB())


@pytest.mark.asyncio
@pytest.mark.parametrize("row_kw", [{"feedback_review_status": "dismissed"}, {"is_correct": True}])
async def test_only_pending_thumbs_downs_can_be_resolved(stub, row_kw):
    stub["row"] = _row(**row_kw)
    with pytest.raises(service.ReviewConflict):
        await service.resolve(DS, "t1", "ORBHRM", _qid(stub), "c", ResolveRequest(action="dismissed"), FakeDB())


@pytest.mark.asyncio
async def test_query_rule_links_an_existing_rule_only(stub):
    rid = str(uuid.uuid4())
    db = FakeDB()
    await service.resolve(DS, "t1", "ORBHRM", _qid(stub), "c",
                          ResolveRequest(action="query_rule", query_rule_id=rid), db)
    assert not db.sql("INSERT")
    with pytest.raises(LookupError):
        await service.resolve(DS, "t1", "ORBHRM", _qid(stub), "c",
                              ResolveRequest(action="query_rule", query_rule_id=rid), FakeDB(rule_exists=False))


@pytest.mark.asyncio
async def test_dismiss_creates_nothing(stub):
    db = FakeDB()
    await service.resolve(DS, "t1", "ORBHRM", _qid(stub), "c",
                          ResolveRequest(action="dismissed", note="chart issue"), db)
    assert not db.sql("INSERT") and db.sql("UPDATE nl_query_history")


@pytest.mark.asyncio
@pytest.mark.parametrize("left,deleted", [(0, True), (2, False)])
async def test_reopen_undoes_exactly_what_was_created(stub, left, deleted):
    """A shared finding (another review bumped it) is decremented, not deleted;
    the example goes; a linked rule is left to its own editor."""
    km, ex, rule = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    stub["row"] = _row(feedback_review_status="known_mistake",
                       feedback_review_refs={"known_mistake_id": km, "example_id": ex, "query_rule_id": rule})
    db = FakeDB(occurrences_left=left)
    _, undone = await service.reopen(DS, "t1", "ORBHRM", _qid(stub), db)
    assert bool(db.sql("DELETE FROM m3_known_mistakes")) is deleted
    assert db.sql("DELETE FROM nl_query_examples")
    assert not db.sql("m3_query_rules")
    assert undone["known_mistake_id"] == km
    assert service.changes_prompts(None, undone)


@pytest.mark.asyncio
async def test_reopen_of_an_unreviewed_item_is_a_conflict(stub):
    with pytest.raises(service.ReviewConflict):
        await service.reopen(DS, "t1", "ORBHRM", _qid(stub), FakeDB())


def test_only_prompt_changing_decisions_invalidate_the_cache():
    assert service.changes_prompts("known_mistake")
    assert not service.changes_prompts("dismissed") and not service.changes_prompts("query_rule")
    assert not service.changes_prompts(None, {"query_rule_id": "r"})


# ── Corrected-SQL guard ──────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("sql,message", [
    ("DELETE FROM PYEMPMAS", "read-only"),
    ("SELECT * FROM PYEMPMAS; SELECT 1 FROM DUAL", "read-only"),
    ("SELECT * FROM SECRET_TABLE", "not documented"),
])
async def test_corrected_sql_guard(monkeypatch, sql, message):
    from app.modules.nl_query import hierarchical_retrieval

    async def tables(*a, **k):
        return {"PYEMPMAS", "PYPRFMAS"}
    monkeypatch.setattr(hierarchical_retrieval, "current_tables", tables)
    with pytest.raises(service.ReviewInvalid, match=message):
        await service._check_example_sql(sql, uuid.UUID(DS), "t1", "ORBHRM", "oracle", FakeDB())


@pytest.mark.asyncio
async def test_corrected_sql_naming_a_restricted_column_is_refused(monkeypatch):
    from app.modules.nl_query import column_governance, hierarchical_retrieval

    async def tables(*a, **k):
        return {"PYEMPMAS"}

    async def governance(**k):
        return SimpleNamespace(restricted={"PYEMPMAS": {"PYNIDNUM"}},
                               is_restricted_column=lambda col, table=None: col.upper() == "PYNIDNUM")
    monkeypatch.setattr(hierarchical_retrieval, "current_tables", tables)
    monkeypatch.setattr(column_governance, "load_governance", governance)
    with pytest.raises(service.ReviewInvalid, match="restricted"):
        await service._check_example_sql("SELECT PYNIDNUM FROM PYEMPMAS", uuid.UUID(DS), "t1", "ORBHRM",
                                         "oracle", FakeDB())


# ── Prompt label ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_reviewed_diagnosis_is_labelled_and_critic_wording_is_unchanged(monkeypatch):
    from app.modules.nl_query.knowledge_base import known_mistakes as km

    findings = [
        {"question": "Tell me about Hasan's education", "bad_sql": "SELECT 1 FROM PYPRFMAS",
         "issue": "Profile answers must decode status.", "issue_category": REVIEWED_FEEDBACK_CATEGORY,
         "occurrences": 1},
        {"question": "Late arrivals in May", "bad_sql": "SELECT 1 FROM PYATNYER",
         "issue": "MISSING FILTER – year", "issue_category": "MISSING FILTER", "occurrences": 2},
    ]

    async def confirmed(*a, **k):
        return findings
    monkeypatch.setattr(km, "_fetch_confirmed_findings", confirmed)
    block = await km.fetch_known_mistakes(DS, "ORBHRM", "t1", ["PYPRFMAS"], FakeDB(), question="")
    assert "-- Reviewed diagnosis (a user rejected this answer and a curator recorded why): Profile answers" in block
    assert "-- Recorded finding (2 occurrence(s); not an approved correction): MISSING FILTER – year" in block


# ── End to end through the real reader filters ───────────────────────────────

class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def all(self):
        return self.rows


class _ReaderDB:
    """Serves one m3_known_mistakes read, inside a no-op savepoint."""

    def __init__(self, rows):
        self.rows = rows

    def begin_nested(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def savepoint():
            yield
        return savepoint()

    async def execute(self, statement, params=None):
        sql, params = str(statement), params or {}
        if "m3_known_mistakes" not in sql:
            return _Rows([])
        rows = self.rows
        # Emulate the reviewed-feedback switch's predicate, so these tests
        # exercise the SQL the reader really sends.
        if "issue_category IS DISTINCT FROM :reviewed_feedback_category" in sql:
            rows = [r for r in rows if r["issue_category"] != params["reviewed_feedback_category"]]
        return _Rows(rows)


@pytest.fixture
def reviewed_feedback_on(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "reviewed_feedback_in_prompts_enabled", True)


@pytest.mark.asyncio
async def test_a_reviewed_diagnosis_reaches_the_next_prompt_for_the_same_question(reviewed_feedback_on):
    """The education case: once a curator records why the answer was wrong,
    asking again (same topic, same tables) shows the diagnosis; an unrelated
    question on other tables does not."""
    from app.modules.nl_query.knowledge_base import known_mistakes as km

    stored = [{
        "question": "Tell me about Mahamudul Hasan's educational status?",
        "bad_sql": 'SELECT e.PYEMPNAM FROM ORBHRM."PYEMPMAS" e JOIN ORBHRM."PYPRFMAS" p ON p.EMPLCODE = e.PYEMPCDE',
        "issue": "Employee profile answers must also return the current status decoded through ST.",
        "issue_category": REVIEWED_FEEDBACK_CATEGORY, "occurrences": 1, "tables": ["PYEMPMAS", "PYPRFMAS"],
    }]
    block = await km.fetch_known_mistakes(DS, "ORBHRM", "t1", ["PYEMPMAS", "PYPRFMAS", "PYCODMAS"],
                                          _ReaderDB(stored), question="What is Mahamudul Hasan's educational background?")
    assert "Reviewed diagnosis" in block and "decoded through ST" in block
    other = await km.fetch_known_mistakes(DS, "ORBHRM", "t1", ["PYATNYER"], _ReaderDB(stored),
                                          question="How many late arrivals in May?")
    assert other == ""


# ── The reviewed-feedback switch (settings.reviewed_feedback_in_prompts_enabled) ──

STORED_REVIEW = [{
    "question": "Tell me about Mahamudul Hasan's educational status?",
    "bad_sql": 'SELECT e.PYEMPNAM FROM ORBHRM."PYEMPMAS" e JOIN ORBHRM."PYPRFMAS" p ON p.EMPLCODE = e.PYEMPCDE',
    "issue": "Employee profile answers must also return the current status decoded through ST.",
    "issue_category": REVIEWED_FEEDBACK_CATEGORY, "occurrences": 1, "tables": ["PYEMPMAS", "PYPRFMAS"],
}]
CRITIC_FINDING = [{
    "question": "What is Hasan's educational background?",
    "bad_sql": 'SELECT e.PYEMPNAM FROM ORBHRM."PYEMPMAS" e JOIN ORBHRM."PYPRFMAS" p ON p.EMPLCODE = e.PYEMPCDE',
    "issue": "MISSING FILTER – the education category PCEDN", "issue_category": "MISSING FILTER",
    "occurrences": 1, "tables": ["PYEMPMAS", "PYPRFMAS"],
}]


def test_the_switch_is_off_by_default():
    from app.core.config import Settings
    assert Settings.model_fields["reviewed_feedback_in_prompts_enabled"].default is False


@pytest.mark.asyncio
async def test_switch_off_keeps_a_reviewed_diagnosis_out_of_the_prompt():
    from app.modules.nl_query.knowledge_base import known_mistakes as km
    block = await km.fetch_known_mistakes(DS, "ORBHRM", "t1", ["PYEMPMAS", "PYPRFMAS"],
                                          _ReaderDB(STORED_REVIEW + CRITIC_FINDING),
                                          question="What is Mahamudul Hasan's educational background?")
    assert "Reviewed diagnosis" not in block
    # Other recorded findings are untouched by the switch.
    assert "MISSING FILTER – the education category" in block


@pytest.mark.asyncio
async def test_switch_on_shows_it(reviewed_feedback_on):
    from app.modules.nl_query.knowledge_base import known_mistakes as km
    block = await km.fetch_known_mistakes(DS, "ORBHRM", "t1", ["PYEMPMAS", "PYPRFMAS"],
                                          _ReaderDB(STORED_REVIEW),
                                          question="What is Mahamudul Hasan's educational background?")
    assert "Reviewed diagnosis" in block


def test_example_predicate_follows_the_switch(monkeypatch):
    from app.core.config import settings
    from app.modules.nl_query.knowledge_base.reviewed_feedback import example_exclusion
    off = example_exclusion("ds")
    # Reads the refs through to_jsonb so the SQL stays valid before 0031, keyed
    # on the caller's own datasource parameter, and guards NOT IN against NULL.
    assert "to_jsonb(fb) -> 'feedback_review_refs' ->> 'example_id'" in off
    assert "CAST(:ds AS uuid)" in off and "IS NOT NULL" in off
    assert off.lstrip().startswith("AND nl_query_examples.id::text NOT IN")
    monkeypatch.setattr(settings, "reviewed_feedback_in_prompts_enabled", True)
    assert example_exclusion("ds") == ""


@pytest.mark.asyncio
async def test_few_shot_examples_query_carries_the_predicate(monkeypatch):
    """The SQL few_shot sends for curated examples contains the exclusion while
    the switch is off, and the plain query when it is on."""
    from app.core.config import settings
    from app.modules.nl_query.knowledge_base import few_shot

    async def no_cutoff(db, params):
        return None
    monkeypatch.setattr(few_shot, "_active_rules_updated_at", no_cutoff)

    class SpyDB:
        def __init__(self):
            self.sql = []

        async def execute(self, statement, params=None):
            self.sql.append(str(statement))
            return _Rows([])

    for enabled, expected in ((False, True), (True, False)):
        monkeypatch.setattr(settings, "reviewed_feedback_in_prompts_enabled", enabled)
        db = SpyDB()
        await few_shot.fetch_few_shot_examples(DS, "ORBHRM", "t1", "education status", db, ["PYEMPMAS"])
        [examples_sql] = [s for s in db.sql if "FROM nl_query_examples" in s]
        assert ("feedback_review_refs" in examples_sql) is expected
        # The bind parameter the predicate names is one this query passes.
        assert ":ds_id" in examples_sql


def test_column_pruner_example_floor_carries_the_predicate():
    import inspect
    from app.modules.nl_query import column_pruner
    source = inspect.getsource(column_pruner)
    assert 'schema_name = :schema""" + example_exclusion("ds")' in source


@pytest.mark.asyncio
async def test_list_reports_whether_reviews_reach_prompts(monkeypatch):
    from app.core.config import settings

    class ListDB:
        async def execute(self, stmt, params=None):
            class R:
                def all(self):
                    return []

                def scalar_one(self):
                    return 0
            return R()

    out = await service.list_feedback(DS, "t1", "ORBHRM", "pending", 10, ListDB())
    assert out["in_prompts"] is False
    monkeypatch.setattr(settings, "reviewed_feedback_in_prompts_enabled", True)
    out = await service.list_feedback(DS, "t1", "ORBHRM", "pending", 10, ListDB())
    assert out["in_prompts"] is True


# ── Question-specific values in corrected SQL ───────────────────────────────

from app.modules.feedback_review.specific_values import specific_value_findings  # noqa: E402

THE_EDUCATION_CORRECTION = """
SELECT e.PYEMPCDE, e.PYEMPNAM, st.PYCODDES AS employment_status, p.REMARKS2
FROM ORBHRM.PYEMPMAS e
JOIN ORBHRM.PYPRFMAS p ON p.COMPCODE = e.PYCOMCDE AND p.EMPLCODE = e.PYEMPCDE AND p.PROFCATG = 'PCEDN'
LEFT JOIN ORBHRM.PYCODMAS st
  ON st.PYCOMCDE = '999' AND st.PYHDRCDE = 'ST' AND st.PYHDRCDE || st.PYSOFCDE = e.PYSTATUS
WHERE e.PYCOMCDE = '200'
  AND UPPER(e.PYEMPNAM) LIKE '%MAHAMUDUL%' AND UPPER(e.PYEMPNAM) LIKE '%HASAN%'
"""


def test_the_measured_name_filter_is_flagged_and_codes_are_not():
    findings = specific_value_findings(THE_EDUCATION_CORRECTION, "oracle")
    assert sorted(findings) == ["e.PYEMPNAM LIKE '%HASAN%' (text search)",
                                "e.PYEMPNAM LIKE '%MAHAMUDUL%' (text search)"]


@pytest.mark.parametrize("predicate,flagged", [
    ("e.PYEMPNAM = 'MAHAMUDUL HASAN'", True),          # a full name
    ("e.PYEMPCDE = '000323'", True),                    # an employee number
    ("e.PYEMPCDE IN ('000323', '000324')", True),
    ("e.PYCOMCDE = '200'", False),                      # short codes are the pattern
    ("e.PYLEVTYP = 'LV003'", False),
    ("e.PYLEVTYP LIKE 'LV%'", False),                   # a code prefix
    ("e.PYSALARY > 50000", False),                      # a threshold
    ("EXTRACT(YEAR FROM e.PYJOINDT) = 2023", False),    # a year
    ("e.PYJOINDT >= DATE '2023-01-01'", False),         # a date
])
def test_specific_value_heuristics(predicate, flagged):
    sql = f"SELECT COUNT(*) FROM PYEMPMAS e WHERE {predicate}"
    assert bool(specific_value_findings(sql, "oracle")) is flagged


def test_any_literal_on_a_governed_column_is_flagged_through_its_alias():
    def governed(column, table=None):
        return (table, column.upper()) == ("PYEMPMAS", "PYPASSNO")
    findings = specific_value_findings("SELECT 1 FROM PYEMPMAS e WHERE e.PYPASSNO = 'X1'", "oracle", governed)
    assert findings == ["e.PYPASSNO = 'X1' (governed column)"]
    # Unqualified: any table the query reads may own it.
    assert specific_value_findings("SELECT 1 FROM PYEMPMAS WHERE PYPASSNO = 'X1'", "oracle", governed)


@pytest.mark.asyncio
async def test_specific_values_refuse_the_first_save_and_write_nothing(stub):
    db = FakeDB()
    req = ResolveRequest(action="known_mistake", diagnostic="Missing the status decode.",
                         corrected_sql=THE_EDUCATION_CORRECTION)
    with pytest.raises(service.ReviewNeedsConfirmation) as caught:
        await service.resolve(DS, "t1", "ORBHRM", _qid(stub), "curator", req, db)
    assert len(caught.value.findings) == 2
    assert not db.sql("INSERT") and not db.update_values()


@pytest.mark.asyncio
async def test_kept_on_purpose_they_are_saved(stub):
    db = FakeDB()
    req = ResolveRequest(action="known_mistake", diagnostic="Missing the status decode.",
                         corrected_sql=THE_EDUCATION_CORRECTION, allow_specific_values=True)
    await service.resolve(DS, "t1", "ORBHRM", _qid(stub), "curator", req, db)
    assert db.sql("INSERT INTO nl_query_examples")


def test_router_returns_the_findings_as_a_structured_409():
    from app.modules.feedback_review.router import _http_error
    exc = _http_error(service.ReviewNeedsConfirmation(["e.PYEMPNAM LIKE '%X%' (text search)"]))
    assert exc.status_code == 409
    assert exc.detail["code"] == "specific_values"
    assert exc.detail["findings"] == ["e.PYEMPNAM LIKE '%X%' (text search)"]
