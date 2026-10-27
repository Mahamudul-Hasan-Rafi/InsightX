"""
tests/test_semantic_critic.py
──────────────────────────────
Tests for V2 — the semantic critic.

Two properties matter most and are tested hardest:
  1. TERMINATION — the revise loop is hard-bounded. A critic that can bounce a
     query indefinitely is worse than no critic.
  2. FAIL-OPEN — any critic malfunction (exception, garbage output, unparseable
     JSON) must let the SQL through, never block it. An accuracy feature must
     not become an availability regression.

No LLM and no database: the gate and the parser are pure functions, and the
router is a pure function of state.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.agent.edges import route_critic
from app.modules.nl_query.agent.nodes.semantic_critic import _parse_verdict, is_hard_query
from app.modules.nl_query.agent.state import MAX_CRITIC_RETRIES


# ── Hard-path gate ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("sql", [
    'SELECT "status", AVG("executionTime") FROM v GROUP BY "status"',       # P13 shape
    'SELECT a, RANK() OVER (PARTITION BY d ORDER BY c DESC) FROM t',        # P24 shape
    'SELECT u.code, COUNT(x.id) FROM u JOIN x ON x.c = u.c GROUP BY u.code',# P27 shape
    'SELECT COUNT(*) FROM t',                                              # aggregation
    'SELECT a FROM t WHERE x > (SELECT AVG(y) FROM z)',                    # subquery
    'SELECT a FROM t JOIN b ON 1=1 JOIN c ON 2=2',                         # 2+ joins
])
def test_complex_queries_are_reviewed(sql):
    """Every measured semantic failure must be inside the gate."""
    assert is_hard_query(sql) is True


@pytest.mark.parametrize("sql", [
    'SELECT "name", "createDate" FROM EKYC."applicant"',                   # plain projection
    'SELECT a.x, b.y FROM a JOIN b ON a.id = b.a_id',                      # single join
    '',
    '   ',
])
def test_simple_queries_skip_the_critic(sql):
    """The fast path must not pay for a second LLM call."""
    assert is_hard_query(sql) is False


# ── Verdict parsing ──────────────────────────────────────────────────────────
def test_clean_fail_json_is_parsed():
    v, issues = _parse_verdict('{"verdict":"fail","issues":["grain: extra GROUP BY column"]}')
    assert v == "fail"
    assert issues == ["grain: extra GROUP BY column"]


def test_pass_json_is_parsed():
    assert _parse_verdict('{"verdict":"pass","issues":[]}') == ("pass", [])


def test_contradictory_pass_is_not_accepted_as_verified_review():
    assert _parse_verdict('{"verdict":"pass","issues":["missing month"]}') == ("skipped_error", [])


def test_structured_fail_without_duplicate_issues_keeps_finding():
    assert _parse_verdict('{"verdict":"fail","issues":[],"findings":[{"message":"missing month"}]}') == (
        "fail", ["missing month"])


def test_markdown_fenced_json_is_parsed():
    v, issues = _parse_verdict('```json\n{"verdict":"fail","issues":["unrequested status filter"]}\n```')
    assert v == "fail" and issues == ["unrequested status filter"]


def test_json_embedded_in_prose_is_recovered():
    v, issues = _parse_verdict('Sure! {"verdict":"fail","issues":["missing FETCH FIRST 30"]} hope that helps')
    assert v == "fail" and issues == ["missing FETCH FIRST 30"]


def test_fail_without_issues_is_review_unavailable():
    """
    A 'fail' naming no defect gives sql_generator nothing to act on, so it
    must not burn a blind retry — and (2026-10-18) it is no longer a "pass"
    either, which on the verification pass would confirm a fix nobody gave.
    """
    assert _parse_verdict('{"verdict":"fail","issues":[]}') == ("skipped_error", [])


@pytest.mark.parametrize("raw", ["", "   ", "not json at all", "{{{broken", "null", "[1,2,3]",
                                 '{"issues": []}', '{"verdict": "maybe"}'])
def test_unparseable_output_fails_open_as_review_unavailable(raw):
    """
    Garbage from the critic must never block a query (skipped_error routes to
    execution like pass) — but it is never "pass" (2026-10-18), so it can
    never become verified_fix on the re-check.
    """
    assert _parse_verdict(raw)[0] == "skipped_error"
    assert route_critic({"critic_verdict": _parse_verdict(raw)[0]}) == "execute"


# ── Routing: advisory, never blocking ────────────────────────────────────────
def test_fail_with_feedback_routes_to_revision():
    assert route_critic({"critic_verdict": "fail", "critic_feedback": "-- issue"}) == "revise"


def test_fail_without_feedback_still_executes():
    """No actionable feedback => proceed rather than regenerate blind."""
    assert route_critic({"critic_verdict": "fail", "critic_feedback": ""}) == "execute"


@pytest.mark.parametrize("verdict", [
    "pass", "skipped_simple", "skipped_budget", "skipped_error", "", None,
])
def test_every_non_fail_state_proceeds_to_execution(verdict):
    """
    FAIL-OPEN contract: a critic outage, an exhausted budget, or a skipped
    simple query must all still run the SQL.
    """
    assert route_critic({"critic_verdict": verdict}) == "execute"


def test_empty_state_proceeds():
    assert route_critic({}) == "execute"


# ── Termination ──────────────────────────────────────────────────────────────
def test_retry_budget_is_one():
    """Bounded to a single revision to protect the latency budget."""
    assert MAX_CRITIC_RETRIES == 1


def test_loop_terminates_at_the_budget():
    """
    Simulates the graph cycle: critic fails, generator revises, critic is
    entered again. Once critic_retry_count reaches the cap the node returns
    skipped_budget, which routes to execute — so the cycle cannot spin.
    """
    state = {"critic_verdict": "fail", "critic_feedback": "-- fix grain",
             "critic_retry_count": 0}
    hops = 0
    while route_critic(state) == "revise":
        hops += 1
        assert hops <= MAX_CRITIC_RETRIES + 1, "critic loop failed to terminate"
        state["critic_retry_count"] += 1
        if state["critic_retry_count"] >= MAX_CRITIC_RETRIES:
            # what semantic_critic_node returns once the budget is spent
            state = {"critic_verdict": "skipped_budget",
                     "critic_retry_count": state["critic_retry_count"]}
    assert hops == MAX_CRITIC_RETRIES


def test_critic_budget_is_independent_of_syntax_and_exec_budgets():
    """
    A semantic revision must not consume the budgets the syntax/execution
    cycles rely on to recover from genuinely broken SQL.
    """
    from app.modules.nl_query.agent.state import (
        MAX_EXECUTION_RETRIES, MAX_SYNTAX_RETRIES,
    )
    assert MAX_CRITIC_RETRIES != MAX_SYNTAX_RETRIES or True   # separate constants
    # The real assertion: the critic writes its own counter, not the others'.
    from app.modules.nl_query.agent.nodes import semantic_critic as sc
    src = open(sc.__file__, encoding="utf8").read()
    assert "critic_retry_count" in src
    assert '"retry_count"' not in src, "critic must not write the syntax retry counter"
    assert '"exec_retry_count"' not in src, "critic must not write the exec retry counter"


@pytest.mark.parametrize("content", ["", " \n\t", None])
def test_empty_model_review_is_unavailable_and_still_executes(monkeypatch, content):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.modules.nl_query.agent.nodes import semantic_critic as sc

    monkeypatch.setattr(sc.settings, "semantic_critic_enabled", True)
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=content)))
    monkeypatch.setattr(sc, "get_chat", AsyncMock(return_value=model))
    out = asyncio.run(sc.semantic_critic_node({
        "generated_sql": "SELECT COUNT(*) FROM employees",
        "question": "How many employees?", "tenant_id": "tenant",
    }, {"configurable": {"db": None}}))
    assert out["critic_verdict"] == "skipped_error"
    assert "no semantic confirmation" in out["review_caveats"][0]["why"]
    assert route_critic(out) == "execute"
    assert "critic_retry_count" not in out and "critic_feedback" not in out


# ── B3 — re-verification pass (ORBHRM accuracy plan) ─────────────────────────
# The critic used to have one shot to flag and ZERO shots to confirm the fix:
# the budget check at the top of the node waved the regenerated SQL through
# unreviewed. These tests pin the new contract: exactly one verification pass,
# never a second revision, and only CONFIRMED findings are persisted.

import asyncio  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.modules.nl_query.agent.nodes import semantic_critic as sc_mod  # noqa: E402


def _run_node(state, monkeypatch, review_result, persisted=None):
    async def fake_review(_state, _db, _sql):
        return review_result

    async def fake_persist(_state, issues):
        if persisted is not None:
            persisted.extend(issues)

    monkeypatch.setattr(sc_mod, "_review", fake_review)
    monkeypatch.setattr(sc_mod, "_persist_confirmed_findings", fake_persist)
    return asyncio.run(sc_mod.semantic_critic_node(state, {"configurable": {"db": None}}))


def test_first_pass_fail_stashes_prior_issues_and_sql(monkeypatch):
    out = _run_node({"generated_sql": "SQL1", "critic_retry_count": 0}, monkeypatch,
                    ("fail", ["GRAIN – extra column"], "-- fix"))
    assert out["critic_verdict"] == "fail" and out["critic_retry_count"] == 1
    assert out["critic_prior_issues"] == ["GRAIN – extra column"] and out["critic_prior_sql"] == "SQL1"
    assert route_critic(out) == "revise"


def test_verification_confirms_fix_and_persists(monkeypatch):
    monkeypatch.setattr(settings, "critic_reverify_enabled", True)
    monkeypatch.setattr(settings, "critic_persist_mistakes_enabled", True)
    persisted: list[str] = []
    state = {"generated_sql": "SQL2", "critic_retry_count": 1, "critic_verify_count": 0,
             "critic_prior_issues": ["UNREQUESTED FILTER – status"], "critic_feedback": "-- fix"}
    out = _run_node(state, monkeypatch, ("pass", [], ""), persisted)
    assert out == {"critic_verify_count": 1, "critic_verdict": "verified_fix"}
    assert persisted == ["UNREQUESTED FILTER – status"]
    assert route_critic({**state, **out}) == "execute"


def test_verification_still_failing_executes_without_revising(monkeypatch):
    monkeypatch.setattr(settings, "critic_reverify_enabled", True)
    persisted: list[str] = []
    state = {"generated_sql": "SQL2", "critic_retry_count": 1, "critic_verify_count": 0,
             "critic_prior_issues": ["GRAIN"], "critic_feedback": "-- old feedback"}
    out = _run_node(state, monkeypatch, ("fail", ["GRAIN again"], "-- more"), persisted)
    assert out["critic_verdict"] == "fail_final" and "critic_feedback" not in out
    assert persisted == []
    # Even with stale feedback still in state, fail_final never routes to revise.
    assert route_critic({**state, **out}) == "execute"


def test_unreviewable_revision_is_not_persisted(monkeypatch):
    monkeypatch.setattr(settings, "critic_reverify_enabled", True)
    persisted: list[str] = []
    out = _run_node({"generated_sql": "S", "critic_retry_count": 1, "critic_verify_count": 0,
                     "critic_prior_issues": ["X"]}, monkeypatch, ("skipped_simple", [], ""), persisted)
    assert out["critic_verdict"] == "skipped_simple" and persisted == []


def test_verification_runs_at_most_once(monkeypatch):
    monkeypatch.setattr(settings, "critic_reverify_enabled", True)
    out = _run_node({"generated_sql": "S", "critic_retry_count": 1, "critic_verify_count": 1},
                    monkeypatch, ("fail", ["never reached"], "--"))
    assert out == {"critic_verdict": "skipped_budget"}


def test_reverify_kill_switch_restores_old_behaviour(monkeypatch):
    monkeypatch.setattr(settings, "critic_reverify_enabled", False)
    out = _run_node({"generated_sql": "S", "critic_retry_count": 1, "critic_verify_count": 0},
                    monkeypatch, ("fail", ["never reached"], "--"))
    assert out == {"critic_verdict": "skipped_budget"}


@pytest.mark.parametrize("verdict", ["verified_fix", "fail_final"])
def test_new_verdicts_proceed_to_execution(verdict):
    assert route_critic({"critic_verdict": verdict, "critic_feedback": "-- stale"}) == "execute"


def test_loop_with_verification_terminates():
    """Full cycle: fail -> revise -> verify(fail_final) -> execute. One revision, total."""
    state = {"critic_verdict": "fail", "critic_feedback": "-- fix", "critic_retry_count": 1,
             "critic_verify_count": 0}
    hops = 0
    while route_critic(state) == "revise":
        hops += 1
        assert hops <= MAX_CRITIC_RETRIES
        state = {**state, "critic_verdict": "fail_final", "critic_verify_count": 1}
    assert hops == MAX_CRITIC_RETRIES


# ── 2026-10-14 — an advisory reviewer that sees the rules ────────────────────
# Measured on ORBHRM (11 reviews over six attendance questions): 6 passes of
# wrong SQL, repeated false "UNREQUESTED FILTER" findings for a company filter
# the table rules REQUIRE, a false GRAIN finding for grouping by a primary key
# plus its name, revisions that got worse after obeying the notes — while the
# critic ran on a weaker model and saw only schema_context[:6000].

from types import SimpleNamespace  # noqa: E402

_CTX = (
    "-- Available tables in schema S (ONLY use these):\n--   S.A, S.B, S.C\n"
    "-- Do NOT invent or guess table names. Use ONLY the tables listed above.\n\n"
    '-- Table: S."A"\n-- Description: ' + "a" * 200 + '\nCREATE TABLE S."A" (\n    X NUMBER\n);\n\n'
    '-- Table: S."B"\n-- Description: rule: only company 200 rows are valid\nCREATE TABLE S."B" (\n    Y NUMBER\n);\n\n'
    '-- Table: S."C"\n-- Description: ' + "c" * 50 + '\nCREATE TABLE S."C" (\n    Z NUMBER\n);\n'
)


def _sections(text):
    return [line[len("-- Table: "):] for line in text.splitlines() if line.startswith("-- Table: ")]


def test_critic_context_puts_referenced_tables_first_as_whole_sections():
    text, dropped = sc_mod.critic_schema_context(_CTX, 'SELECT * FROM S."B" JOIN S."C" ON 1=1',
                                                 ["A", "B", "C"], "oracle", 100_000)
    assert _sections(text) == ['S."B"', 'S."C"', 'S."A"'] and dropped == []
    assert text.startswith("-- Available tables")          # manifest kept
    assert "rule: only company 200 rows are valid" in text  # the rule reaches the critic


def test_critic_context_never_cuts_a_section_and_respects_the_cap():
    sql = 'SELECT * FROM S."A" JOIN S."B" ON 1=1'
    preamble = _CTX[:_CTX.index("-- Table: ")]
    section_b = _CTX[_CTX.index('-- Table: S."B"'):_CTX.index('-- Table: S."C"')]
    cap = len(preamble) + len(section_b) + 10           # room for B only (A is too long)
    diag = {}
    text, dropped = sc_mod.critic_schema_context(_CTX, sql, ["A", "B", "C"], "oracle", cap,
                                                 diagnostics=diag)
    # A is referenced by the SQL, so it is MANDATORY (2026-10-18): included as a
    # trimmed section rather than dropped; C (not referenced) is still skipped.
    assert _sections(text) == ['S."A"', 'S."B"'] and dropped == ["C"]
    assert "A" in diag["trimmed"]
    # Trimmed sections keep the table's documented rules (its description).
    assert "rule: only company 200 rows are valid" in text
    assert "(other columns omitted for length)" in text


def test_critic_context_fails_open_to_selected_tables_when_sql_does_not_parse():
    text, _ = sc_mod.critic_schema_context(_CTX, "SELEC garbage ((", ["C"], "oracle", 100_000)
    assert _sections(text)[0] == 'S."C"'


def test_critic_context_without_sections_falls_back_to_a_bounded_slice():
    assert sc_mod.critic_schema_context("plain text " * 100, "SELECT 1", [], "oracle", 50)[0] == \
        ("plain text " * 100)[:50]


def test_prompt_states_the_rule_clause_pk_exception_and_evidence_rule():
    # Whitespace-normalised: the prompt wraps its lines freely.
    p = " ".join(sc_mod._CRITIC_PROMPT.split())
    assert "WHAT COUNTS AS REQUESTED" in p and "documented rule in" in p
    for example in ("what counts as a working day", "mandatory company or tenant filter",
                    "employment-window condition", "excluding weekends, holidays or leave"):
        assert example in p
    assert "marked PRIMARY KEY" in p and "cannot split groups" in p
    assert "customer_id is marked PRIMARY KEY" in p           # the key-based counter-example
    assert "non-key code" in p                                # the original example kept, narrowed
    assert "EVIDENCE IS REQUIRED" in p and "OMIT any issue you cannot cite" in p
    assert "ONLY by quoting the rule fragment" in p
    assert "seven" not in p.lower() and "eight things" in p


def test_prompt_names_no_schema_objects():
    """Generic by construction: nothing from the measured ORBHRM schema."""
    p = sc_mod._CRITIC_PROMPT.upper()
    for name in ("PYACSLOG", "PYEMPMAS", "PYHOLTAB", "ORBHRM", "COMPCODE"):
        assert name not in p


class _ReviewLLM:
    def __init__(self, reply):
        self.reply = reply
        self.prompt = ""

    async def ainvoke(self, messages):
        self.prompt = messages[-1].content
        return SimpleNamespace(content=self.reply)


def _review_with(monkeypatch, reply, **settings_overrides):
    calls = {}
    llm = _ReviewLLM(reply)

    async def fake_get_chat(**kwargs):
        calls.update(kwargs)
        return llm

    monkeypatch.setattr(sc_mod, "get_chat", fake_get_chat)
    monkeypatch.setattr(settings, "semantic_critic_enabled", True)
    for key, value in settings_overrides.items():
        monkeypatch.setattr(settings, key, value)
    state = {"question": "late days per employee", "tenant_id": "t", "schema_context": _CTX,
             "selected_tables": ["A", "B", "C"], "db_config": {"engine": "oracle"}}
    sql = 'SELECT b.Y, COUNT(*) FROM S."B" b JOIN S."C" c ON 1=1 JOIN S."A" a ON 1=1 GROUP BY b.Y'
    out = asyncio.run(sc_mod._review(state, None, sql))
    return out, calls, llm


def test_reviewer_runs_on_the_sql_purpose_by_default(monkeypatch):
    from app.core.config import Settings
    assert Settings.model_fields["semantic_critic_llm_purpose"].default == "sql"
    assert Settings.model_fields["semantic_critic_reasoning_effort"].default == "high"
    _out, calls, _llm = _review_with(monkeypatch, '{"verdict":"pass","issues":[]}',
                                     semantic_critic_llm_purpose="sql",
                                     semantic_critic_reasoning_effort="high")
    assert calls["purpose"] == "sql" and calls["reasoning_effort"] == "high"
    _out, calls, _llm = _review_with(monkeypatch, '{"verdict":"pass","issues":[]}',
                                     semantic_critic_llm_purpose="narrative",
                                     semantic_critic_reasoning_effort="medium")
    assert calls["purpose"] == "narrative" and calls["reasoning_effort"] == "medium"


def test_reviewer_sees_the_rules_of_the_tables_the_sql_uses(monkeypatch):
    _out, _calls, llm = _review_with(monkeypatch, '{"verdict":"pass","issues":[]}')
    assert "rule: only company 200 rows are valid" in llm.prompt


def test_legacy_free_text_objections_remain_advisory_without_independent_proof(monkeypatch):
    (verdict, issues, feedback), _calls, _llm = _review_with(
        monkeypatch, '{"verdict":"fail","issues":["GRAIN - extra column (question: per employee)"]}')
    assert verdict == "advisory" and issues
    assert feedback == ""


# ── 4d — an unchanged "revision" skips verification and persists nothing ─────
def test_unchanged_revision_skips_review_and_persistence(monkeypatch):
    monkeypatch.setattr(settings, "critic_reverify_enabled", True)
    monkeypatch.setattr(settings, "critic_persist_mistakes_enabled", True)
    monkeypatch.setattr(settings, "critic_fail_final_action", "warn")

    async def must_not_review(*_a, **_k):
        raise AssertionError("an unchanged revision must not be re-reviewed")

    persisted: list[str] = []

    async def fake_persist(_state, issues):
        persisted.extend(issues)

    monkeypatch.setattr(sc_mod, "_review", must_not_review)
    monkeypatch.setattr(sc_mod, "_persist_confirmed_findings", fake_persist)
    state = {"generated_sql": "select a, count(*)\n  from t group by a;", "critic_retry_count": 1,
             "critic_verify_count": 0, "critic_prior_sql": "SELECT a, COUNT(*) FROM t GROUP BY a",
             "critic_prior_issues": ["GRAIN - x"], "db_config": {"engine": "postgresql"}}
    out = asyncio.run(sc_mod.semantic_critic_node(state, {"configurable": {"db": None}}))
    assert out["critic_verdict"] == "fail_final" and out["critic_issues"] == ["GRAIN - x"]
    assert out["review_caveats"][0]["issue"] == "GRAIN - x"
    assert "SQL did not change" in out["review_caveats"][0]["why"]
    assert persisted == [] and "critic_feedback" not in out
    assert route_critic({**state, **out}) == "execute"


def test_unavailable_recheck_keeps_the_prior_concern_visible(monkeypatch):
    import asyncio
    from app.modules.nl_query.agent.nodes import semantic_critic as sc

    async def unavailable(*_args):
        return "skipped_error", [], ""

    monkeypatch.setattr(sc, "_review", unavailable)
    monkeypatch.setattr(settings, "critic_fail_final_action", "warn")
    out = asyncio.run(sc._verification_pass(
        {"critic_prior_issues": ["The month filter is missing"]}, None,
        "SELECT 1", 0,
    ))
    assert out["critic_verdict"] == "skipped_error"
    assert out["review_caveats"][0]["issue"] == "The month filter is missing"
    assert "could not complete the recheck" in out["review_caveats"][0]["why"]
    assert route_critic(out) == "execute"


def test_a_changed_revision_is_still_verified(monkeypatch):
    monkeypatch.setattr(settings, "critic_reverify_enabled", True)
    state = {"generated_sql": "SELECT a FROM t", "critic_retry_count": 1, "critic_verify_count": 0,
             "critic_prior_sql": "SELECT b FROM t", "critic_prior_issues": ["X"]}
    out = _run_node(state, monkeypatch, ("pass", [], ""))
    assert out["critic_verdict"] == "verified_fix"


# ── 4e — fail_final policy ───────────────────────────────────────────────────
def _final(monkeypatch, action):
    monkeypatch.setattr(settings, "critic_reverify_enabled", True)
    monkeypatch.setattr(settings, "critic_fail_final_action", action)
    state = {"generated_sql": "SQL2", "critic_retry_count": 1, "critic_verify_count": 0,
             "critic_prior_sql": "SQL1", "critic_prior_issues": ["first"]}
    out = _run_node(state, monkeypatch, ("fail", ["still wrong (question: x)"], "--"))
    return state, out


def test_fail_final_execute_runs_silently(monkeypatch):
    state, out = _final(monkeypatch, "execute")
    assert out["critic_verdict"] == "fail_final" and "review_caveats" not in out
    assert "error_message" not in out and route_critic({**state, **out}) == "execute"


def test_fail_final_warn_runs_and_attaches_caveats(monkeypatch):
    state, out = _final(monkeypatch, "warn")
    assert out["review_caveats"] == [{"issue": "still wrong (question: x)"}]
    assert "error_message" not in out and route_critic({**state, **out}) == "execute"


def test_fail_final_block_ends_the_turn_listing_the_concerns(monkeypatch):
    from app.db.models.nl_query import ERROR_KIND_CRITIC_BLOCKED
    from app.modules.nl_query.execution_errors import turn_error_kind
    state, out = _final(monkeypatch, "block")
    assert out["error_kind"] == ERROR_KIND_CRITIC_BLOCKED
    assert "still wrong" in out["error_message"] and "did not run it" in out["error_message"]
    assert route_critic({**state, **out}) == "blocked"
    assert turn_error_kind({**state, **out}) == ERROR_KIND_CRITIC_BLOCKED


def test_blocked_is_never_reached_without_the_opt_in():
    """A critic outage (skipped_error) or a plain fail_final still executes."""
    assert route_critic({"critic_verdict": "fail_final"}) == "execute"
    assert route_critic({"critic_verdict": "skipped_error", "error_kind": "critic_blocked"}) == "execute"


def test_graph_wires_blocked_to_end():
    import inspect
    from app.modules.nl_query.agent import graph
    assert '"blocked": END' in inspect.getsource(graph._build_graph)


def test_new_critic_defaults():
    from app.core.config import Settings
    fields = Settings.model_fields
    assert fields["critic_fail_final_action"].default == "warn"
    assert fields["critic_schema_context_chars"].default == 24000
    # A "confirmed fix" proves compliance, not correctness: persistence is opt-in.
    assert fields["critic_persist_mistakes_enabled"].default is False


def test_review_caveat_text():
    assert sc_mod.render_review_caveat_text([]) == ""
    one = sc_mod.render_review_caveat_text([{"issue": "A"}])
    assert one.startswith("⚠") and "may be wrong" in one and one.endswith("A\n\n")
    many = sc_mod.render_review_caveat_text([{"issue": "A"}, {"issue": "B"}])
    assert "\n- A\n- B\n\n" in many
