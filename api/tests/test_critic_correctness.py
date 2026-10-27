"""
tests/test_critic_correctness.py
────────────────────────────────
Part 2 (2026-10-18): critic correctness.

Measured: the critic flagged the real missing holiday/movement clause in 4
runs, the revisions fixed 0, and it then answered "revision CONFIRMED fixed"
twice for SQL that still lacked the clause; reviews took 18-233 s; an empty
reply silently counted as "pass"; stale critic notes rode along on later
execution retries. Pure — LLM and database seams stubbed.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.modules.nl_query.agent.nodes import semantic_critic as sc
from app.modules.nl_query.agent.nodes import sql_generator as gen_node
from app.modules.nl_query.hierarchical_retrieval import RetrievalOptions

SQL = 'SELECT e.ID, COUNT(*) FROM S."PUNCH" p JOIN S."EMP" e ON e.ID = p.ID GROUP BY e.ID'
RULES = [{"id": "1", "title": "Working day", "required_tables": ["HOLIDAY", "MOVEMENT"]}]


# ── 2a — an unreadable reply never confirms a fix ────────────────────────────

class _LLM:
    def __init__(self, content, finish=None, delay=0.0):
        self.content, self.finish, self.delay = content, finish, delay

    async def ainvoke(self, messages):
        if self.delay:
            await asyncio.sleep(self.delay)
        return SimpleNamespace(content=self.content,
                               response_metadata={"finish_reason": self.finish} if self.finish else {})


def _state(**extra):
    base = {"question": "late days per employee", "tenant_id": "t", "datasource_id": "d",
            "schema_name": "S", "schema_context": "", "selected_tables": ["PUNCH", "EMP"],
            "db_config": {"engine": "oracle"}, "critic_retry_count": 1, "critic_verify_count": 0,
            "critic_prior_issues": ["MISSING FILTERS – holidays are not excluded (rule: 'not in HOLIDAY')"],
            "critic_prior_sql": "SELECT 1 FROM dual", "generated_sql": SQL}
    base.update(extra)
    return base


def _run_node(monkeypatch, llm, **state_extra):
    async def fake_get_chat(**kwargs):
        fake_get_chat.kwargs = kwargs
        return llm

    monkeypatch.setattr(sc, "get_chat", fake_get_chat)
    monkeypatch.setattr(settings, "semantic_critic_enabled", True)
    monkeypatch.setattr(settings, "critic_reverify_enabled", True)
    out = asyncio.run(sc.semantic_critic_node(_state(**state_extra), {"configurable": {"db": None}}))
    return out, fake_get_chat


@pytest.mark.parametrize("reply", ["", "   ", "no json here", '{"verdict":', '{"issues": []}'])
def test_empty_or_malformed_reply_on_the_recheck_is_never_verified_fix(monkeypatch, reply):
    out, _ = _run_node(monkeypatch, _LLM(reply, finish="length"))
    assert out["critic_verdict"] == "skipped_error"


def test_unreadable_reply_logs_length_and_finish_reason(monkeypatch, caplog):
    import logging
    with caplog.at_level(logging.WARNING, logger=sc.logger.name):
        _run_node(monkeypatch, _LLM("", finish="length"))
    assert any("length 0" in r.getMessage() and "'length'" in r.getMessage() for r in caplog.records)


# ── 2b — a deadline per critic call; cancellation still propagates ───────────

def test_timeout_is_review_unavailable_and_fails_open(monkeypatch):
    monkeypatch.setattr(settings, "semantic_critic_timeout_seconds", 0.01)
    out, fake = _run_node(monkeypatch, _LLM('{"verdict":"pass","issues":[]}', delay=1.0))
    assert out["critic_verdict"] == "skipped_error"
    assert fake.kwargs["timeout_seconds"] == 0.01  # public factory maps to client timeout


def test_default_timeout_setting():
    from app.core.config import Settings
    assert Settings.model_fields["semantic_critic_timeout_seconds"].default == 180


def test_user_cancellation_propagates_through_the_critic(monkeypatch):
    class _Cancelling:
        async def ainvoke(self, messages):
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        _run_node(monkeypatch, _Cancelling())


def test_openrouter_builder_maps_timeout_only_when_given(monkeypatch):
    from app.core import llm_factory
    captured = []

    class _Chat:
        def __init__(self, **kwargs):
            captured.append(kwargs)

    monkeypatch.setattr(llm_factory, "ChatOpenAI", _Chat)
    import app.modules.datasources.credential_encryptor as enc
    monkeypatch.setattr(enc, "decrypt", lambda _v: {"api_key": "k"})
    cfg = SimpleNamespace(openrouter_encrypted_api_key="x", openrouter_endpoint="",
                          openrouter_sql_model="m", openrouter_pinned_provider=None)
    common = dict(cfg=cfg, purpose="sql", temperature=0, num_predict=None, stop=None,
                  format=None, extra_kwargs={})
    llm_factory._build_openrouter_chat(**common)
    llm_factory._build_openrouter_chat(**common, timeout=42)
    assert "timeout" not in captured[0] and captured[1]["timeout"] == 42


# ── 2c — a confirmation must satisfy the rule's declared dependency ──────────

def test_missing_filter_naming_an_absent_required_table_blocks_confirmation():
    issues = ["MISSING FILTER – holidays not excluded (rule: 'NOT EXISTS ... HOLIDAY h')"]
    msgs = sc.unresolved_rule_dependencies(issues, SQL, RULES, "oracle")
    assert len(msgs) == 1 and "does not reference HOLIDAY" in msgs[0] and "'Working day'" in msgs[0]


def test_required_table_present_in_a_cte_body_is_resolved():
    revised = ("WITH h AS (SELECT d FROM S.HOLIDAY) "
               "SELECT e.ID FROM S.EMP e WHERE NOT EXISTS (SELECT 1 FROM h)")
    issues = ["MISSING FILTERS – holidays not excluded (rule: 'HOLIDAY')"]
    assert sc.unresolved_rule_dependencies(issues, revised, RULES, "oracle") == []


@pytest.mark.parametrize("issue", [
    "GRAIN – grouping by HOLIDAY date splits rows",
    "UNREQUESTED JOINS – the join to MOVEMENT is not needed",
])
def test_other_categories_never_block(issue):
    assert sc.unresolved_rule_dependencies([issue], SQL, RULES, "oracle") == []


def test_table_named_in_the_finding_but_not_rule_required_is_ignored():
    issues = ["MISSING FILTER – the LEAVE table is not consulted"]
    assert sc.unresolved_rule_dependencies(issues, SQL, RULES, "oracle") == []


def test_no_applied_rules_means_no_effect():
    issues = ["MISSING FILTER – HOLIDAY not excluded"]
    assert sc.unresolved_rule_dependencies(issues, SQL, [], "oracle") == []


def test_recheck_pass_with_unresolved_dependency_is_fail_final_and_not_persisted(monkeypatch):
    persisted = AsyncMock()
    monkeypatch.setattr(sc, "_persist_confirmed_findings", persisted)
    monkeypatch.setattr(settings, "critic_persist_mistakes_enabled", True)
    monkeypatch.setattr(settings, "critic_fail_final_action", "warn")
    # The deterministic Cartesian / filter checks must not interfere.
    monkeypatch.setattr(sc, "check_cartesian_join", lambda *a, **k: "")
    out, _ = _run_node(monkeypatch, _LLM('{"verdict":"pass","issues":[]}'),
                       query_rules_applied=RULES,
                       critic_prior_issues=["MISSING FILTER – holidays: rule says NOT EXISTS HOLIDAY"])
    assert out["critic_verdict"] == "fail_final"
    assert "HOLIDAY" in out["critic_issues"][0]
    persisted.assert_not_awaited()


def test_recheck_pass_with_dependency_present_is_verified_fix(monkeypatch):
    monkeypatch.setattr(sc, "check_cartesian_join", lambda *a, **k: "")
    revised = SQL.replace('GROUP BY', 'WHERE NOT EXISTS (SELECT 1 FROM S.HOLIDAY h) GROUP BY')
    out, _ = _run_node(monkeypatch, _LLM('{"verdict":"pass","issues":[]}'),
                       generated_sql=revised, query_rules_applied=RULES,
                       critic_prior_issues=["MISSING FILTER – rule says NOT EXISTS HOLIDAY"])
    assert out["critic_verdict"] == "verified_fix"


# ── 2d — critic notes are used once ──────────────────────────────────────────

class _Completion:
    temperature = 0

    def __init__(self):
        self.prompts = []

    async def astream(self, messages):
        self.prompts.append(messages[-1].content)
        yield SimpleNamespace(content="SELECT ID FROM S.T")

    async def ainvoke(self, messages):
        self.prompts.append(messages[-1].content)
        return SimpleNamespace(content="SELECT ID FROM S.T")


def _generate(monkeypatch, state):
    model = _Completion()
    monkeypatch.setattr(gen_node, "get_chat", AsyncMock(return_value=model))
    monkeypatch.setattr(gen_node, "resolve_model_name", AsyncMock(return_value="z-ai/glm"))
    monkeypatch.setattr(gen_node, "fetch_few_shot_examples", AsyncMock(return_value=""))
    monkeypatch.setattr(gen_node, "fetch_known_mistakes", AsyncMock(return_value=""))
    monkeypatch.setattr(gen_node.code_grounding, "grounding_for_question", AsyncMock(return_value=""))

    async def render(**_kwargs):
        return "CREATE TABLE S.T (\n    ID NUMBER\n);\n", []

    monkeypatch.setattr(gen_node.context_builder, "build_schema_context", render)
    out = asyncio.run(gen_node.sql_generator_node(state, {"configurable": {"db": None}}))
    return out, model.prompts[-1]


def _gen_state(**extra):
    base = {"datasource_id": "11111111-1111-1111-1111-111111111111", "schema_name": "S",
            "tenant_id": "t", "question": "q", "selected_tables": ["T"],
            "db_config": {"engine": "oracle"}, "clearance": {},
            "retrieval_options": RetrievalOptions().state(), "column_evidence": {"columns": []}}
    base.update(extra)
    return base


def test_critic_notes_are_consumed_once(monkeypatch):
    notes = "-- AN AUTOMATED REVIEWER CHECKED YOUR PREVIOUS SQL\n--   * MISSING FILTER x\n"
    out, prompt = _generate(monkeypatch, _gen_state(critic_feedback=notes, critic_retry_count=1))
    assert "AN AUTOMATED REVIEWER" in prompt and out["critic_feedback"] == ""
    # Merge the generator's output into state, as LangGraph does, then an
    # execution failure: the next prompt has the execution block, no notes.
    state = _gen_state(critic_retry_count=1, **{k: v for k, v in out.items() if k == "critic_feedback"},
                       exec_retry_count=1, execution_error="ORA-01722: invalid number",
                       execution_error_kind="db_error")
    out2, prompt2 = _generate(monkeypatch, state)
    assert "ORA-01722" in prompt2 and "AN AUTOMATED REVIEWER" not in prompt2
    assert "critic_feedback" not in out2           # nothing to clear when none was used


# ── 2e — the critic never loses a table it must judge ────────────────────────

_CTX = (
    "-- Available tables in schema S (ONLY use these):\n--   S.WIDE, S.SMALL, S.OTHER\n\n"
    '-- Table: S."WIDE"\n-- Description: rule: company 200 only\n-- Grain: one row per employee\n'
    'CREATE TABLE S."WIDE" (\n'
    '    "PK1" VARCHAR2(3) PRIMARY KEY,\n'
    + "".join(f'    "C{i}" NUMBER  -- filler column {i} ' + "z" * 40 + ",\n" for i in range(60))
    + '    "USED" NUMBER,\n    "RULECOL" DATE  -- named by a rule\n);\n\n'
    '-- Table: S."SMALL"\n-- Description: small table\nCREATE TABLE S."SMALL" (\n    "A" NUMBER\n);\n\n'
    '-- Table: S."OTHER"\n-- Description: ' + "o" * 1500 + '\nCREATE TABLE S."OTHER" (\n    "B" NUMBER\n);\n'
)


def test_mandatory_tables_are_trimmed_not_dropped_and_the_cap_still_applies_to_the_rest():
    diag = {}
    text, dropped = sc.critic_schema_context(
        _CTX, 'SELECT w."USED" FROM S."WIDE" w JOIN S."SMALL" s ON 1=1', ["WIDE", "SMALL", "OTHER"],
        "oracle", 1200, applied_rules=[], rules_text="-- [r]\nuse RULECOL", diagnostics=diag)
    assert diag["trimmed"] == ["WIDE"] and dropped == ["OTHER"]
    wide = text[text.index('-- Table: S."WIDE"'):text.index('-- Table: S."SMALL"')]
    assert "-- Description: rule: company 200 only" in wide
    assert "-- Grain:" not in wide                         # not in the keep list
    assert '"PK1"' in wide and '"USED"' in wide and '"RULECOL"' in wide
    assert '"C5"' not in wide
    assert '-- Table: S."SMALL"' in text                   # fits whole


def test_rule_required_table_is_mandatory_even_when_unreferenced():
    text, dropped = sc.critic_schema_context(
        _CTX, 'SELECT s."A" FROM S."SMALL" s', ["WIDE", "SMALL", "OTHER"], "oracle", 600,
        applied_rules=[{"title": "r", "required_tables": ["WIDE"]}])
    assert '-- Table: S."WIDE"' in text and "WIDE" not in dropped


def test_mandatory_overrun_is_included_and_reported():
    diag = {}
    text, _ = sc.critic_schema_context(_CTX, 'SELECT w."USED" FROM S."WIDE" w', ["WIDE"], "oracle", 50,
                                       diagnostics=diag)
    assert '-- Table: S."WIDE"' in text and diag["overrun"] > 0
