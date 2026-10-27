"""
tests/test_inmemory_result.py
──────────────────────────────
In-memory SQL over the previous result (nl_query/inmemory_result.py).

These run the REAL DuckDB engine — the point is that numbers are computed, not
read — with fake models standing in for the SQL and narrative LLMs. No database,
no network.
"""
from __future__ import annotations

import asyncio

import pytest

from app.core.config import settings
from app.modules.nl_query import inmemory_result as im

# The shape that breaks naive row-level answers: division totals need a SUM.
PRIOR = {
    "question": "employees per division and team",
    "columns": ["DIVISION_NAME", "TEAM", "EMPLOYEE_COUNT"],
    "rows": [["ACCOUNTS", "PAYABLES", 12], ["ACCOUNTS", "RECEIVABLES", 11],
             ["IT", "DOTNET", 20], ["IT", "QA", 1]],
    "row_count": 4,
    "sql": ("SELECT d.NAME AS DIVISION_NAME, t.NAME AS TEAM, COUNT(*) AS EMPLOYEE_COUNT "
            "FROM ORBHRM.EMP e JOIN ORBHRM.TEAM t ON t.ID = e.TEAM_ID "
            "JOIN ORBHRM.DIV d ON d.ID = t.DIV_ID GROUP BY d.NAME, t.NAME"),
    "engine": "oracle",
    "masked_columns": [],
}


class FakeLLM:
    def __init__(self, reply: str):
        self.reply, self.seen = reply, []

    async def ainvoke(self, messages):
        self.seen.append(messages)

        class R:
            pass
        r = R()
        r.content = self.reply
        return r


def _getter(sql_reply: str, phrase_reply: str = ""):
    sql_llm, phrase_llm = FakeLLM(sql_reply), FakeLLM(phrase_reply)

    async def get_chat(**kw):
        return sql_llm if kw.get("purpose") == "sql" else phrase_llm
    return get_chat, sql_llm, phrase_llm


def _run(prior, question, sql_reply, phrase_reply=""):
    get_chat, sql_llm, phrase_llm = _getter(sql_reply, phrase_reply)
    out = asyncio.run(im.answer_from_previous(prior=prior, question=question, tenant_id="t",
                                              db=None, get_chat=get_chat))
    return out, sql_llm, phrase_llm


# ── The motivating case: computed, not read ──────────────────────────────────
def test_division_total_is_summed_across_teams():
    sql = ('SELECT "DIVISION_NAME", SUM("EMPLOYEE_COUNT") AS total FROM prev '
           'GROUP BY "DIVISION_NAME" HAVING SUM("EMPLOYEE_COUNT") = '
           '(SELECT MAX(s) FROM (SELECT SUM("EMPLOYEE_COUNT") s FROM prev GROUP BY "DIVISION_NAME"))')
    out, *_ = _run(PRIOR, "which division has the most employees?", sql,
                   "ACCOUNTS has the most employees, with 23.")
    assert out.rows == [["ACCOUNTS", 23]]          # not IT (the biggest TEAM, 20)
    assert out.answer == "ACCOUNTS has the most employees, with 23."


def test_share_uses_real_division():
    sql = ('SELECT "DIVISION_NAME", ROUND(SUM("EMPLOYEE_COUNT") * 100.0 / '
           '(SELECT SUM("EMPLOYEE_COUNT") FROM prev), 2) AS pct FROM prev GROUP BY 1 ORDER BY 1')
    out, *_ = _run(PRIOR, "what share of employees is in each division?", sql, "")
    assert out.rows == [["ACCOUNTS", 52.27], ["IT", 47.73]]


# ── The phrasing cannot invent numbers ───────────────────────────────────────
def test_an_invented_number_is_rejected_for_the_template():
    sql = 'SELECT SUM("EMPLOYEE_COUNT") AS total FROM prev'
    out, *_ = _run(PRIOR, "how many employees in total?", sql,
                   "There are 44 employees, about 10% more than last year.")
    assert out.rows == [[44]]
    assert out.answer == "total: 44."                # "10%" was not computed


def test_numbers_from_the_question_are_allowed():
    assert im.numbers_are_grounded("The top 3 are listed.", [["A", 9]], "show the top 3")


# ── Refusals: each falls back to the real database ───────────────────────────
@pytest.mark.parametrize("change, reason", [
    ({"rows": []}, "empty"),
    ({"row_count": 500}, "truncated"),                                   # fewer stored than produced
    ({"sql": PRIOR["sql"] + " FETCH FIRST 3 ROWS ONLY"}, "limited_query"),
    ({"sql": "SELECT A FROM T WHERE ROWNUM <= 3"}, "limited_query"),
])
def test_incomplete_sources_are_refused(change, reason):
    out, sql_llm, _ = _run({**PRIOR, **change}, "which division has the most?", "SELECT 1")
    assert out.refusal == reason and not out.answer
    assert sql_llm.seen == []                         # refused before any model call


def test_results_over_the_cap_are_refused(monkeypatch):
    monkeypatch.setattr(settings, "previous_result_inmemory_max_rows", 3)
    out, *_ = _run(PRIOR, "which division has the most?", "SELECT 1")
    assert out.refusal == "too_large"


def test_a_result_at_the_executor_cap_counts_as_truncated(monkeypatch):
    monkeypatch.setattr(settings, "nl_query_max_result_rows", 4)
    out, *_ = _run(PRIOR, "which division has the most?", "SELECT 1")
    assert out.refusal == "truncated"


def test_the_model_can_decline():
    out, *_ = _run(PRIOR, "how did this change since 2022?", "NEEDS_NEW_QUERY")
    assert out.refusal == "model_needs_new_query"


def test_a_long_computed_list_goes_to_the_real_pipeline(monkeypatch):
    monkeypatch.setattr(settings, "previous_result_inmemory_max_answer_rows", 2)
    out, *_ = _run(PRIOR, "list every team", 'SELECT "TEAM" FROM prev')
    assert out.refusal == "result_too_long_to_state"


# ── Masked columns never reach the engine or the prompt ──────────────────────
def test_masked_columns_are_dropped_before_anything_sees_them():
    prior = {**PRIOR, "masked_columns": ["TEAM"]}
    out, sql_llm, _ = _run(prior, "list teams", 'SELECT "TEAM" FROM prev')
    assert out.refusal.startswith("execution_failed")          # the column does not exist
    prompt = sql_llm.seen[0][1].content
    assert "TEAM" not in prompt.replace("EMPLOYEE_COUNT", "")


# ── Validation of the generated SQL ──────────────────────────────────────────
@pytest.mark.parametrize("sql", [
    "SELECT * FROM prev",
    'WITH t AS (SELECT * FROM prev) SELECT COUNT(*) FROM t',
    'SELECT "DIVISION_NAME" FROM prev UNION SELECT "TEAM" FROM prev',
])
def test_valid_selects_pass(sql):
    assert im.validate_prev_sql(sql) is None


@pytest.mark.parametrize("sql, fragment", [
    ("SELECT * FROM PYEMPMAS", "only 'prev'"),
    ("DELETE FROM prev", "not a SELECT"),
    ("SELECT 1; SELECT 2", "exactly one"),
    ("SELECT * FROM read_csv('C:/Windows/win.ini')", "forbidden function"),
    ("COPY prev TO 'out.csv'", "not a SELECT"),
    ("ATTACH 'x.db'", "not a SELECT"),
])
def test_unsafe_sql_is_rejected(sql, fragment):
    reason = im.validate_prev_sql(sql)
    assert reason and fragment in reason


def test_rejected_sql_is_a_refusal_not_an_execution():
    out, *_ = _run(PRIOR, "x", "SELECT * FROM PYEMPMAS")
    assert out.refusal.startswith("invalid_sql")


def test_engine_lockdown_holds_even_if_validation_were_bypassed():
    con = im._load(["A"], ["BIGINT"], [[1]])
    try:
        for bad in ("SELECT * FROM read_csv('C:/Windows/win.ini')", "SET enable_external_access=true"):
            with pytest.raises(Exception):
                con.execute(bad)
    finally:
        con.close()


def test_a_runaway_query_is_interrupted():
    con = im._load(["A"], ["BIGINT"], [[1]])
    try:
        with pytest.raises(Exception):
            im._execute(con, "SELECT count(*) FROM range(10000000000)", timeout=0.3)
    finally:
        con.close()


# ── Pure helpers ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("values, expected", [
    ([1, 2, 3], "BIGINT"), (["1", "22", None], "BIGINT"), ([1.5, "2"], "DOUBLE"),
    (["2023-05-01", "2023-06-01"], "DATE"), (["2023-05-01 10:00:00"], "TIMESTAMP"),
    (["A", 1], "VARCHAR"), ([None, ""], "VARCHAR"), ([True, False], "BOOLEAN"),
])
def test_infer_type(values, expected):
    assert im.infer_type(values) == expected


def test_text_numbers_are_compared_as_numbers():
    # JSON-stored '9' and '10' must not sort as text.
    prior = {**PRIOR, "columns": ["K", "N"], "rows": [["a", "9"], ["b", "10"]], "row_count": 2,
             "sql": "SELECT K, N FROM T"}
    out, *_ = _run(prior, "which is bigger?", 'SELECT "K" FROM prev ORDER BY "N" DESC LIMIT 1', "")
    assert out.rows == [["b"]]


def test_safe_identifiers():
    assert im.safe_identifiers(["DIVISION", "SUM(amount)", "total sales", "1st", "DIVISION"]) == \
        ["DIVISION", "SUM_amount", "total_sales", "c_1st", "DIVISION_2"]


def test_aggregate_columns_are_identified():
    assert im.aggregate_columns(PRIOR["sql"], "oracle") == {"EMPLOYEE_COUNT": "count"}
    assert im.aggregate_columns("SELECT A, AVG(X) AS AVG_X FROM T GROUP BY A", "oracle") == {"AVG_X": "avg"}


def test_prompt_marks_aggregates_and_lists_spellings():
    p = im.build_sql_prompt(question="q", previous_question="pq", columns=PRIOR["columns"],
                            types=["VARCHAR", "VARCHAR", "BIGINT"],
                            aggregates={"EMPLOYEE_COUNT": "count"}, rows=PRIOR["rows"])
    assert 'aggregate="count"' in p and "ACCOUNTS | IT" in p


# ── Wiring: previous_result_node and the classifier guards ───────────────────
from app.modules.nl_query.agent.nodes import previous_result_node as prn          # noqa: E402
from app.modules.nl_query.intent import classifier as clf                          # noqa: E402
from app.modules.nl_query.intent.contract import IntentContract                    # noqa: E402
from app.modules.nl_query.intent.history import PreviousResultMeta                 # noqa: E402
from app.modules.nl_query.previous_result import ReuseOutcome                      # noqa: E402

STATE = {"question": "which division has the most?", "result_operation": "answer",
         "conversation_id": "c", "tenant_id": "t", "datasource_id": "d", "schema_name": "S",
         "allowed_tables": None, "clearance": {}, "relation": "follow_up"}


def _node(monkeypatch, *, enabled, outcome=None):
    monkeypatch.setattr(settings, "previous_result_inmemory_enabled", enabled)

    async def reuse(**_kw):
        return ReuseOutcome(dict(PRIOR))
    monkeypatch.setattr(prn, "load_reusable_result", reuse)
    monkeypatch.setattr(prn, "get_stream_writer", lambda: (lambda _chunk: None))
    calls = []

    async def fake_answer(**kw):
        calls.append(kw)
        return outcome
    monkeypatch.setattr(prn, "answer_from_previous", fake_answer)
    out = asyncio.run(prn.previous_result_node(dict(STATE), {"configurable": {"db": None}}))
    return out, calls


def test_node_uses_the_in_memory_answer_when_enabled(monkeypatch):
    out, calls = _node(monkeypatch, enabled=True,
                       outcome=im.InMemoryOutcome(answer="ACCOUNTS has the most (23)."))
    assert calls and out["narrative"] == "ACCOUNTS has the most (23)."


def test_a_refusal_runs_the_real_query(monkeypatch):
    out, _ = _node(monkeypatch, enabled=True, outcome=im.InMemoryOutcome(refusal="limited_query"))
    assert out["route"] == "sql_query"
    assert "in-memory: limited_query" in out["intent_reason"]


def test_flag_off_keeps_the_old_path(monkeypatch):
    # The model-reads-the-table path; its LLM is unavailable here, which that
    # path already turns into a re-query — the point is that in-memory is untouched.
    async def no_llm(**_kw):
        raise RuntimeError("no model in tests")
    monkeypatch.setattr(prn, "get_chat", no_llm)
    out, calls = _node(monkeypatch, enabled=False, outcome=None)
    assert calls == []


def _reroute_notes(monkeypatch, enabled, question, rows):
    monkeypatch.setattr(settings, "previous_result_inmemory_enabled", enabled)
    c = IntentContract(route="previous_result_action", relation="follow_up", result_operation="answer")
    out, notes = clf.normalize(c, has_history=True,
                               previous_result=PreviousResultMeta(True, rows, ("DIVISION_NAME", "EMPLOYEE_COUNT")),
                               question=question,
                               previous_question="List each division name with the number of employees.")
    return out.route, notes


def test_arithmetic_stays_on_the_previous_result_when_enabled(monkeypatch):
    route, _ = _reroute_notes(monkeypatch, True, "and what percentage is each division from that result?", 78)
    assert route == "previous_result_action"
    route, notes = _reroute_notes(monkeypatch, False, "and what percentage is each division?", 78)
    assert route == "sql_query" and "answer_needs_arithmetic_rerouted_to_sql" in notes


def test_size_budget_follows_the_in_memory_cap(monkeypatch):
    route, _ = _reroute_notes(monkeypatch, True, "which division has the most from that result?", 500)
    assert route == "previous_result_action"              # under the 1000-row cap
    route, _ = _reroute_notes(monkeypatch, False, "which division has the most?", 500)
    assert route == "sql_query"                            # over the 100-row reading budget
    route, _ = _reroute_notes(monkeypatch, True, "which division has the most?", 1500)
    assert route == "sql_query"                            # over the in-memory cap


def test_a_phrasing_that_drops_the_names_is_rejected():
    # Measured on HR Test DB Dump: a tie, both names returned, phrasing said "Both divisions…".
    sql = 'SELECT "DIVISION_NAME", SUM("EMPLOYEE_COUNT") AS total FROM prev GROUP BY 1 ORDER BY 1'
    out, *_ = _run(PRIOR, "employees per division?", sql, "Both divisions have employees, 23 and 21.")
    assert "ACCOUNTS" in out.answer and "IT" in out.answer   # template used


def test_labels_check_ignores_large_results():
    assert im.labels_are_present("Many divisions.", [["A"]] * 6)


def test_duckdb_is_enabled_by_default():
    from app.core.config import Settings
    assert Settings.model_fields["previous_result_inmemory_enabled"].default is True


@pytest.mark.parametrize("question,columns,previous_question,reason", [
    ("what percentage of employees joined in 2024?", ("EMPLOYEE_COUNT",),
     "Employees who joined in 2023 per division", "period_change"),
    ("total employee count?", ("HOLIDAY_COUNT",), "Holidays per month", "column_mismatch"),
])
def test_arithmetic_does_not_bypass_missing_data_guards(monkeypatch, question, columns, previous_question, reason):
    monkeypatch.setattr(settings, "previous_result_inmemory_enabled", True)
    out, notes = clf.normalize(
        IntentContract(route="previous_result_action", relation="follow_up", result_operation="answer"),
        has_history=True, previous_result=PreviousResultMeta(True, 12, columns),
        question=question, previous_question=previous_question)
    assert out.route == "sql_query"
    assert f"answer_{reason}_rerouted_to_sql" in notes


@pytest.mark.parametrize("question,sql,expected", [
    ("how many employees in that result in total?", 'SELECT SUM("EMPLOYEE_COUNT") AS total FROM prev', "total: 44."),
    ("how many employees does ACCOUNTS have in that result?",
     'SELECT SUM("EMPLOYEE_COUNT") AS total FROM prev WHERE "DIVISION_NAME" = \'ACCOUNTS\'', "total: 23."),
])
def test_graph_previous_result_route_executes_real_duckdb(monkeypatch, question, sql, expected):
    from app.modules.nl_query.agent.edges import route_intent, route_previous_result

    monkeypatch.setattr(settings, "previous_result_inmemory_enabled", True)
    get_chat, *_ = _getter(sql)

    async def reuse(**kwargs):
        return ReuseOutcome(dict(PRIOR))

    async def compute(**kwargs):
        return await im.answer_from_previous(**kwargs, get_chat=get_chat)

    chunks = []
    monkeypatch.setattr(prn, "load_reusable_result", reuse)
    monkeypatch.setattr(prn, "answer_from_previous", compute)
    monkeypatch.setattr(prn, "get_stream_writer", lambda: chunks.append)
    state = {**STATE, "question": question, "route": "previous_result_action"}
    assert route_intent(state) == "previous_result"
    output = asyncio.run(prn.previous_result_node(state, {"configurable": {"db": None}}))
    assert output["narrative"] == expected
    assert chunks == [{"chunk": expected}]
    assert route_previous_result({**state, **output}) == "done"
    # The saved source remains the result used for subsequent questions.
    assert "rows" not in output and "generated_sql" not in output


def test_duckdb_outcome_is_recorded_without_raw_rows(monkeypatch):
    recorded = []
    monkeypatch.setattr(im, "emit", lambda event, **data: recorded.append((event, data)))
    sql = 'SELECT SUM("EMPLOYEE_COUNT") AS total FROM prev'
    outcome, *_ = _run(PRIOR, "total employees?", sql)
    event = next(data for name, data in recorded if name == "previous_result_outcome")
    assert outcome.rows == [[44]]
    assert event["engine"] == "duckdb" and event["answered"] is True
    assert event["sql"] == sql and event["computed_row_count"] == 1
    assert all("rows" not in data for _, data in recorded)


def test_sql_model_resolution_timeout_refuses_without_running_duckdb(monkeypatch):
    monkeypatch.setattr(settings, "previous_result_inmemory_model_timeout_seconds", 0.01)

    async def unavailable(**kwargs):
        await asyncio.sleep(1)

    outcome = asyncio.run(im.answer_from_previous(prior=PRIOR, question="total employees?", tenant_id="t",
                                                  db=None, get_chat=unavailable))
    assert outcome.refusal == "sql_model_unavailable" and not outcome.answer


def test_phrasing_timeout_keeps_the_duckdb_computed_answer(monkeypatch):
    monkeypatch.setattr(settings, "previous_result_inmemory_model_timeout_seconds", 0.01)

    async def factory(**kwargs):
        if kwargs["purpose"] == "narrative":
            await asyncio.sleep(1)
        return FakeLLM('SELECT SUM("EMPLOYEE_COUNT") AS total FROM prev')

    outcome = asyncio.run(im.answer_from_previous(prior=PRIOR, question="total employees?", tenant_id="t",
                                                  db=None, get_chat=factory))
    assert outcome.rows == [[44]] and outcome.answer == "total: 44."
