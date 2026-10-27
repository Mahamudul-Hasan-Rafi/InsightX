"""
tests/test_datasource_profile.py
─────────────────────────────────
The datasource profile's CONTRACT — the parts that must hold without a model.

Quality is judged by reading the thing (EKYC went from "Static reference data
for Bangladesh's top-level administrative; Represents the actual bank
product/account being opened through the." to "A banking system that manages
customer onboarding, account opening, loan applications, and related compliance
and audit records."). These cover what a read-through cannot: that it degrades
instead of failing turns, that it does not pay for a model call it does not
need, and that the refusal the user reads is built from it correctly.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from app.modules.nl_query import datasource_profile as P


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _DB:
    """Enough AsyncSession to drive this module, with a statement log."""

    def __init__(self, *, has_table=True, annotations=(), profile_row=None):
        self.has_table = has_table
        self.annotations = list(annotations)
        self.profile_row = profile_row
        self.statements: list[str] = []

    @asynccontextmanager
    async def begin_nested(self):
        yield

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        self.statements.append(sql)
        if "to_regclass" in sql:
            return _Result([("datasource_profiles" if self.has_table else None,)])
        if "FROM table_annotations" in sql:
            return _Result(self.annotations)
        if "FROM datasource_profiles" in sql:
            return _Result([self.profile_row] if self.profile_row else [])
        return _Result([])


@pytest.fixture(autouse=True)
def _clean_module_state():
    P.forget()
    P._TABLE_PRESENT = None
    yield
    P.forget()
    P._TABLE_PRESENT = None


# ── The inventory is stable, or the fingerprint is worthless ─────────────────

def test_the_inventory_query_is_ordered():
    """
    Without ORDER BY, Postgres may return rows in any order, the inventory text
    differs run to run, and the fingerprint reports a change that did not happen
    — reprofiling (and paying for a model call) on every index. The same trap
    index_schema's relationships query documents.
    """
    import inspect

    src = inspect.getsource(P.build_inventory)
    assert "ORDER BY table_name" in src


def test_the_fingerprint_is_a_pure_function_of_the_inventory():
    assert P.fingerprint("a\nb") == P.fingerprint("a\nb")
    assert P.fingerprint("a\nb") != P.fingerprint("b\na")


def test_the_inventory_reads_jsonb_tags_in_both_shapes():
    """Decoded through SQLAlchemy, a raw string through plain asyncpg."""
    for domains in ('["payroll", "tax"]', ["payroll", "tax"]):
        db = _DB(annotations=[("PYEMPMAS", domains, "Employee master. One row per employee.")])
        inventory = asyncio.run(P.build_inventory(
            datasource_id="d", tenant_id="t", schema_name="s", db=db))
        assert "payroll,tax" in inventory
        assert "Employee master" in inventory
        assert "One row per employee" not in inventory, "only the first clause"


# ── parse_profile: tolerant about packaging, strict about content ────────────

def test_a_fenced_reply_is_still_read():
    raw = '```json\n{"summary": "A payroll system.", "subjects": "payroll, tax",' \
          ' "questions": [{"topic": "pay", "question": "What was last month\'s payroll?"}]}\n```'
    profile = P.parse_profile(raw, "fp")
    assert profile is not None
    assert profile.summary == "A payroll system."
    assert profile.questions == [{"topic": "pay", "question": "What was last month's payroll?"}]
    assert profile.fingerprint == "fp"


@pytest.mark.parametrize("raw", ["", "I could not do that", "{not json}", "[]"])
def test_an_unusable_reply_is_no_profile(raw):
    """
    None, not a half-filled object: every caller treats an empty profile as
    "fall back to the old blurb", and a partial one would be shown to a user as
    the authoritative description of their database.
    """
    assert P.parse_profile(raw, "fp") is None


def test_a_reply_with_no_summary_is_rejected_even_if_the_rest_parses():
    assert P.parse_profile('{"subjects": "payroll", "questions": []}', "fp") is None


def test_malformed_questions_are_dropped_not_fatal():
    profile = P.parse_profile(
        '{"summary": "A payroll system.", "questions": '
        '[{"topic": "pay"}, "nonsense", {"topic": "tax", "question": "How much tax?"}]}', "fp")
    assert profile is not None
    assert profile.questions == [{"topic": "tax", "question": "How much tax?"}]


# ── Degradation: a missing table must not fail a turn ────────────────────────

def test_a_missing_table_is_probed_not_discovered_by_failing():
    """
    THE bug this shape exists to avoid, found by running it: issuing the SELECT
    against a database without the table raises UndefinedTable AND PostgreSQL
    aborts the whole transaction — every later statement on that session fails
    with "current transaction is aborted". Catching the Python exception does
    not undo that, and on the chat path this module shares the request session,
    so a missing table would have failed the user's entire turn.

    to_regclass() returns NULL instead of raising, so the probe is safe inside a
    live transaction.
    """
    db = _DB(has_table=False)
    assert asyncio.run(P.load_profile(
        datasource_id="d", tenant_id="t", schema_name="s", db=db)) is None
    assert any("to_regclass" in s for s in db.statements)
    assert not any("FROM datasource_profiles" in s for s in db.statements), (
        "the real query must never be issued when the table is absent"
    )


def test_an_existing_table_is_probed_once_per_process():
    db = _DB(has_table=True)
    for _ in range(3):
        asyncio.run(P.load_profile(datasource_id="d", tenant_id="t", schema_name="s", db=db))
    assert sum("to_regclass" in s for s in db.statements) == 1


def test_a_missing_table_is_detected_after_migration_without_a_restart():
    db = _DB(has_table=False)
    assert asyncio.run(P.load_profile(datasource_id="d", tenant_id="t", schema_name="s", db=db)) is None
    db.has_table = True
    db.profile_row = ("An employee database.", "employees", [], "fp")
    assert asyncio.run(P.load_profile(datasource_id="d", tenant_id="t", schema_name="s", db=db)).summary == "An employee database."


def test_a_persisted_profile_refresh_from_another_worker_overrides_memory():
    db = _DB(profile_row=("Old summary.", "tax", [], "old"))
    asyncio.run(P.load_profile(datasource_id="d", tenant_id="t", schema_name="s", db=db))
    db.profile_row = ("New summary.", "employees, tax", [], "new")
    profile = asyncio.run(P.load_profile(datasource_id="d", tenant_id="t", schema_name="s", db=db))
    assert profile.summary == "New summary." and profile.fingerprint == "new"


def test_inventory_and_fingerprint_cover_tables_after_the_old_sixty_table_cap():
    rows = [(f"T{i:03}", None, "Tax records.") for i in range(117)] + [("ZZEMP", None, "Employee master.")]
    db = _DB(annotations=rows)
    first = asyncio.run(P.build_inventory(datasource_id="d", tenant_id="t", schema_name="s", db=db))
    assert len(first.splitlines()) == 118 and "ZZEMP: Employee master" in first
    db.annotations[-1] = ("ZZEMP", None, "Employee and department records.")
    updated = asyncio.run(P.build_inventory(datasource_id="d", tenant_id="t", schema_name="s", db=db))
    assert P.fingerprint(first) != P.fingerprint(updated)


def test_in_memory_profiles_are_tenant_scoped():
    db = _DB(has_table=False)
    asyncio.run(P.save_profile(datasource_id="d", tenant_id="t", schema_name="s",
                              profile=P.DatasourceProfile(summary="Private summary."), db=db))
    assert asyncio.run(P.load_profile(datasource_id="d", tenant_id="other", schema_name="s", db=db)) is None


def test_optional_profile_queries_use_savepoints_to_preserve_the_caller_transaction():
    class Failing(_DB):
        rolled_back = False

        @asynccontextmanager
        async def begin_nested(self):
            try:
                yield
            except Exception:
                self.rolled_back = True
                raise

        async def execute(self, stmt, params=None):
            if "FROM datasource_profiles" in str(stmt):
                raise RuntimeError("profile query failed")
            return await super().execute(stmt, params)

    db = Failing()
    assert asyncio.run(P.load_profile(datasource_id="d", tenant_id="t", schema_name="s", db=db)) is None
    assert db.rolled_back


def test_a_profile_survives_in_memory_when_it_cannot_be_stored():
    """
    The feature works before migration 0024 is applied; it just stops surviving
    a restart. save_profile reports False so a caller can tell, but the profile
    is still readable.
    """
    db = _DB(has_table=False)
    profile = P.DatasourceProfile(summary="A payroll system.", subjects="payroll", fingerprint="fp")
    stored = asyncio.run(P.save_profile(
        datasource_id="d", tenant_id="t", schema_name="s", profile=profile, db=db))
    assert stored is False
    assert asyncio.run(P.load_profile(
        datasource_id="d", tenant_id="t", schema_name="s", db=db)) is profile


# ── ensure_profile: no model call it does not need ───────────────────────────

def _get_chat_returning(payload, calls):
    async def _get_chat(**_):
        class _LLM:
            async def ainvoke(self, _messages):
                calls.append(1)
                return type("R", (), {"content": payload})()
        return _LLM()
    return _get_chat


def test_an_unchanged_inventory_costs_no_model_call():
    """
    The profile is a pure function of the inventory, so an unchanged fingerprint
    means an unchanged profile — the same test index_schema applies to
    embedded_text. Without this, every index would pay for a reprofile.
    """
    db = _DB(annotations=[("T1", None, "A table.")])
    inventory = asyncio.run(P.build_inventory(
        datasource_id="d", tenant_id="t", schema_name="s", db=db))
    db.profile_row = ("Already known.", "", [], P.fingerprint(inventory))

    calls: list[int] = []
    profile = asyncio.run(P.ensure_profile(
        datasource_id="d", tenant_id="t", schema_name="s", db=db,
        get_chat=_get_chat_returning('{"summary": "new"}', calls)))
    assert calls == [], "an unchanged fingerprint must not reach the model"
    assert profile.summary == "Already known."


def test_a_changed_inventory_regenerates():
    db = _DB(annotations=[("T1", None, "A table.")])
    db.profile_row = ("Stale.", "", [], "other")

    calls: list[int] = []
    profile = asyncio.run(P.ensure_profile(
        datasource_id="d", tenant_id="t", schema_name="s", db=db,
        get_chat=_get_chat_returning('{"summary": "A fresh summary."}', calls)))
    assert calls == [1]
    assert profile.summary == "A fresh summary."


def test_the_chat_path_never_generates():
    """
    allow_generate=False is what keeps a user's question off the profile model
    call. Generation belongs to indexing, where a model call is already expected.
    """
    db = _DB(annotations=[("T1", None, "A table.")])
    calls: list[int] = []
    assert asyncio.run(P.ensure_profile(
        datasource_id="d", tenant_id="t", schema_name="s", db=db, allow_generate=False,
        get_chat=_get_chat_returning('{"summary": "x"}', calls))) is None
    assert calls == []


def test_a_failed_generation_keeps_the_stale_profile():
    """A stale description beats none; the alternative is a worse refusal."""
    db = _DB(annotations=[("T1", None, "A table.")])
    db.profile_row = ("Stale.", "", [], "other")

    async def _broken(**_):
        raise RuntimeError("model is down")

    profile = asyncio.run(P.ensure_profile(
        datasource_id="d", tenant_id="t", schema_name="s", db=db, get_chat=_broken))
    assert profile.summary == "Stale."


def test_an_empty_schema_generates_nothing():
    calls: list[int] = []
    assert asyncio.run(P.ensure_profile(
        datasource_id="d", tenant_id="t", schema_name="s", db=_DB(annotations=[]),
        get_chat=_get_chat_returning('{"summary": "x"}', calls))) is None
    assert calls == []


# ── The refusal the user reads ───────────────────────────────────────────────

# Shaped like a real profile, not a minimal one: the generator is asked for
# exactly 4 questions (_MAX_QUESTIONS) and a full business sentence, and the
# length test below is only meaningful against what production actually renders.
def _message(blurb="employee, payroll, attendance, leave, benefits, tax",
             summary=("It manages employee records, attendance, leave, payroll, "
                      "benefits, tax, and related HR processes."),
             questions=(("attendance", "What were the total absent days for each employee last month?"),
                        ("payroll", "How much bonus was paid to each employee in the latest run?"),
                        ("leave balance", "What is the current leave balance for each employee?"),
                        ("tax", "What is the total tax deducted for each employee this year?"))):
    from app.modules.nl_query.agent.nodes.deterministic_gate import _out_of_domain_message

    profile = P.DatasourceProfile(
        summary=summary, subjects=blurb,
        questions=[{"topic": t, "question": q} for t, q in questions])
    return _out_of_domain_message(blurb, profile)


def test_the_refusal_leads_with_what_the_source_holds():
    out = _message()
    assert out.startswith("Sorry — I can't answer that from this data source.")
    assert ("**What this source holds** — It manages employee records, attendance, "
            "leave, payroll, benefits, tax, and related HR processes.") in out


def test_the_refusal_offers_this_datasources_own_questions():
    """
    Business-centric means the datasource's OWN questions. Generic shapes
    ("counts and totals", "comparisons over time") describe SQL rather than the
    user's business, and hardcoded ones are how "How many face verifications
    were done this month?" ended up on an HR datasource.
    """
    out = _message()
    assert "**Try asking**" in out
    assert "• **attendance** — What were the total absent days for each employee last month?" in out
    assert "• **tax** — What is the total tax deducted for each employee this year?" in out


def test_the_refusal_falls_back_to_subjects_when_there_are_no_examples():
    out = _message(questions=())
    assert "**Try asking**" not in out
    assert "**Subjects covered** — employee, payroll, attendance, leave, benefits, tax" in out


def test_the_refusal_works_with_no_profile_at_all():
    """An unprofiled datasource still names its subjects rather than refusing blankly."""
    from app.modules.nl_query.agent.nodes.deterministic_gate import _out_of_domain_message

    out = _out_of_domain_message("payroll, tax", None)
    assert "payroll, tax" in out
    assert out.endswith("What would you like to know?")


def test_nothing_to_say_means_the_fixed_template():
    from app.modules.nl_query.agent.nodes.deterministic_gate import _out_of_domain_message

    assert _out_of_domain_message("", None) == ""


def test_the_refusal_is_too_long_for_the_model_output_check_and_that_is_fine():
    """
    THE reason it travels as `conversational_message` rather than
    `clarification_question`. is_usable_question() caps at 300 chars and demands
    a "?" — rules for containing MODEL output. Applied to a formatted message we
    composed ourselves, they silently swap it for the generic template.
    """
    from app.modules.nl_query.intent.clarification import is_usable_question

    out = _message()
    assert len(out) > 300
    assert not is_usable_question(out), "this is exactly why the field is separate"


def test_chat_node_renders_our_message_verbatim_and_prefers_it():
    import inspect

    from app.modules.nl_query.agent.nodes import chat_node

    src = inspect.getsource(chat_node.chat_node)
    assert 'state.get("clarification_message") or clarification_text(' in src, (
        "our composed message must win over the model-question path, and must "
        "not be passed through is_usable_question"
    )


def test_the_gate_sends_the_message_on_the_trusted_conversational_field():
    """A regression guard: putting it back on clarification_question loses it."""
    import inspect

    from app.modules.nl_query.agent.nodes import deterministic_gate as node

    src = inspect.getsource(node.deterministic_gate_node)
    assert '"conversational_message": _out_of_domain_message(' in src


# ── The domain check reads the profile, not the raw annotations ──────────────

def test_the_domain_blurb_prefers_the_profile_subjects():
    import inspect

    from app.modules.nl_query.intent import conversational_gate as gate

    src = inspect.getsource(gate.domain_blurb)
    assert "ensure_profile" in src
    assert "allow_generate=False" in src, (
        "the chat path must never wait on a profile model call"
    )
