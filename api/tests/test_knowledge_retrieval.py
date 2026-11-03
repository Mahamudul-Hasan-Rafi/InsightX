"""Retrieval regressions with bounded metadata fixtures, not live accuracy tests."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from app.modules.nl_query.knowledge_base import few_shot as few
from app.modules.nl_query.knowledge_base import known_mistakes as known

@pytest.fixture
def anyio_backend():
    return "asyncio"


DS = "4a969ece-60be-44fd-a011-3d388d3dabc5"
NOW = datetime(2026, 10, 21, tzinfo=timezone.utc)


class Result:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def all(self):
        return self.rows


class DB:
    def __init__(self, *batches):
        self.batches = iter(batches)
        self.calls = []

    async def execute(self, statement, params):
        self.calls.append((str(statement), params))
        return Result(next(self.batches, []))

    def begin_nested(self):
        from contextlib import asynccontextmanager
        @asynccontextmanager
        async def savepoint():
            yield
        return savepoint()


def example(question="How many late arrivals?", sql="SELECT COUNT(*) FROM PYATNYER", **kw):
    return dict(question=question, executed_sql=sql, created_at=NOW, **kw)


def mistake(question="How many late arrivals?", sql="SELECT bad FROM PYATNYER", error="ORA-00904: invalid identifier"):
    return dict(question=question, executed_sql=sql, generated_sql=None,
                error_message=error, is_correct=False)


@pytest.mark.parametrize("sql,engine,expected", [
    ('SELECT EXTRACT(YEAR FROM "PYATNDTE") FROM ORBHRM."PYATNYER"', "oracle", {"PYATNYER"}),
    ('WITH x AS (SELECT * FROM PYATNYER) SELECT * FROM x', "oracle", {"PYATNYER"}),
    ('WITH x AS (SELECT * FROM A) SELECT * FROM x JOIN B ON 1=1', "oracle", {"A", "B"}),
    ('SELECT * FROM A, B WHERE A.id=B.id', "oracle", {"A", "B"}),
    ("SELECT 'FROM SECRET' FROM A /* JOIN HIDDEN */", "oracle", {"A"}),
    ('SELECT * FROM A WHERE EXISTS (SELECT 1 FROM SECRET)', "oracle", {"A", "SECRET"}),
    ('SELECT TOP (1) * FROM [dbo].[People]', "mssql", {"PEOPLE"}),
    ('SELECT * FROM public.people LIMIT 1', "postgresql", {"PEOPLE"}),
    ('WITH x AS (SELECT * FROM A) SELECT * FROM (WITH x AS (SELECT * FROM B) SELECT * FROM x) q JOIN x ON 1=1', "oracle", {"A", "B"}),
])
def test_physical_sources(sql, engine, expected):
    assert few._tables_in(sql, engine) == expected


@pytest.mark.parametrize("sql", ["SELECT * FROM", "DELETE FROM A", "SELECT * FROM A; SELECT * FROM B",
                               "SELECT * INTO SECRET FROM A",
                               "WITH x AS (DELETE FROM A RETURNING *) SELECT * FROM x"])
def test_uncertain_scope_is_rejected(sql):
    with pytest.raises(ValueError):
        few._tables_in(sql)


@pytest.fixture
def fresh_policy(monkeypatch):
    monkeypatch.setattr(few, "_active_rules_updated_at", AsyncMock(return_value=NOW-timedelta(days=1)))


async def fetch_examples(db, question="How many late arrivals?", tables=None):
    return await few.fetch_few_shot_examples(DS, "ORBHRM", "tenant", question, db,
                                             ["PYATNYER"] if tables is None else tables)


@pytest.mark.anyio
async def test_extract_precedent_survives_manifest(fresh_policy):
    db = DB([], [example(sql='SELECT EXTRACT(YEAR FROM "PYATNDTE") FROM PYATNYER')])
    block = await fetch_examples(db)
    assert "EXTRACT" in block
    for statement, params in db.calls:
        assert params["ds_id"] == DS and params["tid"] == "tenant" and params["schema"] == "ORBHRM"
        assert "LIMIT :pool" in statement


@pytest.mark.anyio
async def test_empty_manifest_does_not_query():
    db = DB()
    assert await fetch_examples(db, tables=[]) == ""
    assert not db.calls


@pytest.mark.anyio
async def test_older_precedent_is_labeled_without_inventing_current_approval(fresh_policy):
    old = example()
    old["created_at"] = NOW-timedelta(days=2)
    db = DB([], [old])
    block = await fetch_examples(db)
    assert "COUNT(*)" in block and "review time is unknown" in block
    assert "positive user feedback" in block and "Current rules override" in block
    assert old["executed_sql"] == "SELECT COUNT(*) FROM PYATNYER"


@pytest.mark.anyio
async def test_newer_record_is_not_mislabeled_as_predating_rules(fresh_policy):
    block = await fetch_examples(DB([], [example()]))
    assert "SQL record predates" not in block
    assert "not proof of current business-rule approval" in block


@pytest.mark.anyio
async def test_invalid_or_outside_curated_does_not_hide_valid_history(fresh_policy):
    db = DB([example(sql="SELECT * FROM SECRET")], [example()])
    assert "COUNT(*)" in await fetch_examples(db)


@pytest.mark.anyio
async def test_generic_employee_year_does_not_establish_relevance(fresh_policy):
    db = DB([], [example("List employee names in 2023")])
    assert await fetch_examples(db, "How many employees were late in 2023?") == ""


@pytest.mark.anyio
async def test_freshness_failure_omits_examples_and_skips_fetch(monkeypatch):
    monkeypatch.setattr(few, "_active_rules_updated_at", AsyncMock(side_effect=RuntimeError("metadata unavailable")))
    db = DB()
    assert await fetch_examples(db) == ""
    assert not db.calls


@pytest.mark.anyio
async def test_embedding_fallback_preserves_scope_dedup_and_limit(fresh_policy, monkeypatch):
    monkeypatch.setattr(few, "get_embeddings", AsyncMock(side_effect=RuntimeError("embed outage")))
    rows = [example(f"Late arrival pattern {i}") for i in range(8)]
    db = DB([rows[0]], rows + [example("Late arrival secret", "SELECT * FROM SECRET")])
    block = await fetch_examples(db)
    assert block.count("-- Question:") == 1  # numeric variants share one analytical pattern
    assert block.count("pattern 0") == 1 and "SECRET" not in block


@pytest.mark.anyio
async def test_actual_embeddings_rank_eligible_candidates(fresh_policy, monkeypatch):
    embed = AsyncMock()
    embed.aembed_documents.return_value = [[1, 0], [0, 1], [1, 0]]
    monkeypatch.setattr(few, "get_embeddings", AsyncMock(return_value=embed))
    db = DB([], [example("Late arrivals by month"), example("Late arrivals by division")])
    block = await fetch_examples(db)
    assert "division" in block
    assert "month" not in block  # lower-scoring precedent is below the relevance floor
    assert embed.aembed_documents.await_args.args[0] == ["How many late arrivals?", "Late arrivals by month", "Late arrivals by division"]


async def fetch_mistakes(db, question="How many late arrivals?", tables=None):
    return await known.fetch_known_mistakes(DS, "ORBHRM", "tenant",
        ["PYATNYER"] if tables is None else tables, db, question)


@pytest.mark.anyio
async def test_filter_before_limit_recovers_older_actionable_failure():
    irrelevant = [mistake("List employee names in 2023") for _ in range(3)]
    db = DB(irrelevant + [mistake()])
    block = await fetch_mistakes(db)
    assert "ORA-00904" in block and block.count("-- Question:") == 1
    assert db.calls[0][1]["limit"] == 60


@pytest.mark.anyio
async def test_same_employee_year_alone_is_not_similar():
    db = DB([mistake("List employee names in 2023")])
    assert await fetch_mistakes(db, "Which employee has most leave applications in 2023?") == ""


@pytest.mark.anyio
async def test_negative_subquery_cannot_leak_other_tables():
    db = DB([mistake(sql="SELECT * FROM PYATNYER WHERE EXISTS(SELECT 1 FROM SECRET)")])
    assert await fetch_mistakes(db) == ""


@pytest.mark.anyio
async def test_negative_pool_filters_apologies_duplicates_then_caps():
    rows = [mistake(error="I wasn't able to generate SQL"), mistake(), mistake()]
    rows += [mistake(f"Late arrivals for division {i}", sql=f"SELECT bad{i} FROM PYATNYER") for i in range(6)]
    block = await fetch_mistakes(DB(rows))
    assert block.count("-- Question:") == 3
    assert "wasn't able" not in block


@pytest.mark.anyio
async def test_thumbs_down_does_not_invent_correction():
    row = mistake(error="")
    block = await fetch_mistakes(DB([row]))
    assert block == ""  # no actionable reason; retained in history for review


@pytest.mark.anyio
async def test_empty_error_is_not_mislabeled_negative_feedback():
    row = mistake(error=" ")
    row["is_correct"] = None
    assert await fetch_mistakes(DB([row])) == ""


def test_naive_and_aware_freshness_and_missing_timestamp():
    assert few._after_rules(NOW.replace(tzinfo=None), NOW)
    assert not few._after_rules(None, NOW)
    assert few._after_rules(None, None)


@pytest.mark.anyio
async def test_approved_applications_does_not_cross_business_events(fresh_policy):
    db = DB([], [example("Most approved leave applications", "SELECT * FROM PYLEVDTL"),
                 example("Employees in the Officer category", "SELECT * FROM PYCODMAS")])
    block = await fetch_examples(db, "Approved absence applications by employee category",
                                 tables=["PYLEVDTL", "PYCODMAS"])
    assert "PYLEVDTL" not in block
    assert "PYCODMAS" in block


@pytest.mark.anyio
async def test_negative_application_status_alone_is_not_a_topic():
    db = DB([mistake("Approved leave applications")])
    assert await fetch_mistakes(db, "Approved absence applications") == ""


@pytest.mark.anyio
async def test_exact_generic_headcount_precedent_is_preserved(fresh_policy):
    db = DB([], [example("How many employees?", "SELECT COUNT(*) FROM employees")])
    block = await fetch_examples(db, " HOW many employees? ", tables=["employees"])
    # Shown schema-qualified since 2026-10-30, like the DDL (clean_example_sql).
    assert "COUNT(*)" in block and "FROM ORBHRM.employees" in block


@pytest.mark.anyio
async def test_exact_generic_headcount_diagnostic_is_preserved():
    db = DB([mistake("How many employees?", "SELECT bad FROM employees")])
    block = await fetch_mistakes(db, " HOW many employees? ", tables=["employees"])
    assert "ORA-00904" in block


# ── Relevance gate (2026-10-30) ──────────────────────────────────────────────
# An example is dropped only when its question is dissimilar (< 0.40) AND it
# shares no non-hub table with the question's own tables. See few_shot.py.

def _embed(monkeypatch, sims):
    """Embeddings whose cosine with the question equals each value in `sims`."""
    import math
    vectors = [[1.0, 0.0]] + [[s, math.sqrt(max(0.0, 1 - s * s))] for s in sims]
    embed = AsyncMock()
    embed.aembed_documents.return_value = vectors
    monkeypatch.setattr(few, "get_embeddings", AsyncMock(return_value=embed))
    return embed


@pytest.mark.anyio
async def test_generic_status_word_alone_is_not_a_topic(fresh_policy):
    """The reported case: an education question was shown a bonus example."""
    db = DB([], [example("List all bonus payments made to employee 000032, with amount and posting status.",
                         "SELECT PYBNSAMT FROM PYBNSDTL")])
    block = await fetch_examples(db, "Tell me about Mahamudul Hasan's educational status?",
                                 tables=["PYEMPMAS", "PYPRFMAS", "PYBNSDTL"])
    assert block == ""


@pytest.mark.anyio
async def test_lone_dissimilar_example_without_shared_table_is_dropped(fresh_policy, monkeypatch):
    """A lone eligible example used to be returned with no similarity check."""
    _embed(monkeypatch, [0.30])
    db = DB([], [example("Late arrival bonus payments", "SELECT * FROM PYBNSDTL")])
    block = await few.fetch_few_shot_examples(DS, "ORBHRM", "tenant", "How many late arrivals?", db,
                                              ["PYATNYER", "PYBNSDTL"], anchor_tables=["PYATNYER"])
    assert block == ""


@pytest.mark.anyio
async def test_similar_example_is_kept_without_shared_table(fresh_policy, monkeypatch):
    _embed(monkeypatch, [0.55])
    db = DB([], [example("Late arrival bonus payments", "SELECT * FROM PYBNSDTL")])
    block = await few.fetch_few_shot_examples(DS, "ORBHRM", "tenant", "How many late arrivals?", db,
                                              ["PYATNYER", "PYBNSDTL"], anchor_tables=["PYATNYER"])
    assert "PYBNSDTL" in block


@pytest.mark.anyio
async def test_shared_question_table_keeps_a_dissimilar_example(fresh_policy, monkeypatch):
    """Table evidence alone is enough: no embedding call is even needed."""
    embed = _embed(monkeypatch, [0.10])
    block = await fetch_examples(DB([], [example("Late arrivals per division")]))
    assert "PYATNYER" in block
    embed.aembed_documents.assert_not_awaited()


@pytest.mark.anyio
async def test_hub_table_is_not_table_evidence(fresh_policy, monkeypatch):
    """A table read by half the pool (an employee master) proves nothing."""
    pool = [example(f"Late employees pattern {i}", "SELECT * FROM PYEMPMAS JOIN PYATNYER ON 1=1") for i in range(5)]
    pool.append(example("Late employees bonus", "SELECT * FROM PYEMPMAS JOIN PYBNSDTL ON 1=1"))
    # Scores: the five attendance examples are similar, the bonus one is not.
    _embed(monkeypatch, [0.8, 0.8, 0.8, 0.8, 0.8, 0.2])
    block = await few.fetch_few_shot_examples(
        DS, "ORBHRM", "tenant", "How many late employees?", DB([], pool),
        ["PYEMPMAS", "PYATNYER", "PYBNSDTL"], anchor_tables=["PYEMPMAS", "PYATNYER"])
    assert "PYBNSDTL" not in block and "PYATNYER" in block


@pytest.mark.anyio
async def test_embedding_outage_disables_the_floor(fresh_policy, monkeypatch):
    """Fail open to the old behaviour rather than dropping on a missing score."""
    monkeypatch.setattr(few, "get_embeddings", AsyncMock(side_effect=RuntimeError("embed outage")))
    db = DB([], [example("Late arrival bonus payments", "SELECT * FROM PYBNSDTL")])
    block = await few.fetch_few_shot_examples(DS, "ORBHRM", "tenant", "How many late arrivals?", db,
                                              ["PYATNYER", "PYBNSDTL"], anchor_tables=["PYATNYER"])
    assert "PYBNSDTL" in block


@pytest.mark.anyio
async def test_without_any_table_information_the_gate_is_off(fresh_policy, monkeypatch):
    embed = _embed(monkeypatch, [0.05])
    db = DB([], [example("Late arrival bonus payments", "SELECT * FROM PYBNSDTL")])
    block = await few.fetch_few_shot_examples(DS, "ORBHRM", "tenant", "How many late arrivals?", db, None)
    assert "PYBNSDTL" in block
    embed.aembed_documents.assert_not_awaited()


@pytest.mark.parametrize("sql,expected", [
    ("SELECT a FROM PYBNSDTL", "FROM ORBHRM.PYBNSDTL"),
    ("SELECT a FROM ORBHRM.PYBNSDTL", "FROM ORBHRM.PYBNSDTL"),
    ("WITH x AS (SELECT a FROM T) SELECT a FROM x", "FROM ORBHRM.T"),
    ("SELECT SYSDATE FROM DUAL", "FROM DUAL"),
])
def test_examples_are_shown_schema_qualified(sql, expected):
    from app.modules.nl_query.knowledge_base.example_selection import clean_example_sql
    shown = clean_example_sql(sql, "oracle", schema_name="ORBHRM")
    assert expected in shown
    assert "ORBHRM.x" not in shown and "ORBHRM.DUAL" not in shown
    # Without a schema the text is unchanged apart from formatting.
    assert "ORBHRM" not in clean_example_sql("SELECT a FROM PYBNSDTL", "oracle")
