"""
Delta Lakehouse port: optimizer correctness, dialect recovery, session handling.
No cluster is contacted; Spark sessions are small fakes.
"""

import asyncio

import pytest
import sqlglot

from app.modules.datasources import schemas
from app.modules.datasources.drivers import spark_delta_driver as driver
from app.modules.nl_query import executor, spark_kg_optimizer as opt
from app.modules.nl_query.executors import get_executor
from app.modules.nl_query.sql_validator import validate_sql

ROWS = {"big": 5_000_000, "mid": 200_000, "small": 100, "tiny": 5}


def optimize(sql):
    out, conf = opt.optimize_sql_for_spark(sql, ROWS)
    return out, conf.get("_kg_optimizer_meta", {}), conf


# ── Join reordering ─────────────────────────────────────────────────────────

def test_inner_joins_are_reordered_smallest_first():
    # Never happened in the original module: it read the AST key "from".
    out, meta, _ = optimize("SELECT b.x FROM big b JOIN mid m ON b.m=m.id JOIN small s ON b.s=s.id")
    assert meta["joins_reordered"] is True
    assert out.index("small AS s") < out.index("mid AS m")


def test_reorder_respects_on_dependencies():
    # small depends on mid, so it cannot move in front of it.
    out, meta, _ = optimize("SELECT b.x FROM big b JOIN mid m ON b.m=m.id JOIN small s ON m.s=s.id")
    assert meta["joins_reordered"] is False
    assert out.index("mid AS m") < out.index("small AS s")


@pytest.mark.parametrize("sql", [
    "SELECT b.x FROM big b LEFT JOIN mid m ON b.m=m.id JOIN small s ON b.s=s.id",
    "SELECT b.x FROM big b RIGHT JOIN mid m ON b.m=m.id JOIN small s ON b.s=s.id",
    "SELECT b.x FROM big b FULL OUTER JOIN mid m ON b.m=m.id JOIN small s ON b.s=s.id",
    "SELECT b.x FROM big b LEFT SEMI JOIN mid m ON b.m=m.id JOIN small s ON b.s=s.id",
    "SELECT b.x FROM big b JOIN mid m USING (k) JOIN small s USING (j)",
    "SELECT b.x FROM big b, mid m, small s WHERE b.m=m.id AND b.s=s.id",
    "SELECT * FROM big b JOIN mid m ON b.m=m.id JOIN small s ON b.s=s.id",
    "SELECT b.x FROM big b NATURAL JOIN mid m JOIN small s ON b.s=s.id",
])
def test_order_is_kept_when_moving_could_change_the_result(sql):
    _, meta, _ = optimize(sql)
    assert meta["joins_reordered"] is False


# ── Broadcast hints and partitions ──────────────────────────────────────────

def test_broadcast_hint_names_small_table():
    out, _, conf = optimize("SELECT b.x FROM big b JOIN small s ON b.s=s.id")
    assert "BROADCAST(s)" in out
    assert conf["spark.sql.shuffle.partitions"] == 34


def test_no_hint_for_an_alias_inside_a_cte():
    out, _, _ = optimize("WITH c AS (SELECT s.id FROM small s) SELECT b.x FROM big b JOIN c ON b.s=c.id")
    assert "BROADCAST" not in out


def test_unparseable_sql_is_returned_unchanged():
    assert opt.optimize_sql_for_spark("SELECT FROM WHERE (", ROWS) == ("SELECT FROM WHERE (", {})


# ── Execution ───────────────────────────────────────────────────────────────

CONFIG = {"engine": "delta_lakehouse", "datasource_id": "ds-1", "host": "h", "port": 1}


def test_registered_everywhere_an_engine_is_looked_up():
    assert type(get_executor("delta_lakehouse")).__name__ == "SparkDeltaExecutor"
    assert validate_sql("SELECT `a b` FROM t", engine="delta_lakehouse").is_valid
    assert not validate_sql("DROP TABLE t", engine="delta_lakehouse").is_valid


async def _run_with(monkeypatch, fake):
    monkeypatch.setattr(driver, "run_query", fake)
    return await executor.execute_sql(CONFIG, "SELECT DATE_TRUNC('DAY', t) d FROM x FETCH FIRST 5 ROWS ONLY;")


def test_foreign_syntax_is_rewritten_only_after_spark_rejects_it(monkeypatch):
    seen = []

    async def fake(config, sql, max_rows, *, timeout, conf=None):
        seen.append(sql)
        if "FETCH" in sql:
            raise Exception("[PARSE_SYNTAX_ERROR] near FETCH")
        return ["d"], [[1]]

    result = asyncio.run(_run_with(monkeypatch, fake))
    assert result["rows"] == [[1]]
    assert "FETCH FIRST" in seen[0] and "LIMIT 5" in seen[1]


def test_other_errors_are_not_retried(monkeypatch):
    calls = []

    async def fake(*a, **k):
        calls.append(1)
        raise Exception("[TABLE_OR_VIEW_NOT_FOUND] x")

    with pytest.raises(RuntimeError, match="TABLE_OR_VIEW_NOT_FOUND"):
        asyncio.run(_run_with(monkeypatch, fake))
    assert len(calls) == 1


class FakeSession:
    def __init__(self, error=None):
        self.error, self.interrupted, self.stopped = error, [], False
        self.conf = self
        self.confs = {}

    def set(self, k, v): self.confs[k] = v
    def addTag(self, tag): self.tag = tag
    def interruptTag(self, tag): self.interrupted.append(tag)
    def stop(self): self.stopped = True

    def sql(self, _):
        if self.error == "slow":
            import time
            time.sleep(0.4)
        elif self.error:
            raise Exception(self.error)
        return self

    def limit(self, _): return self
    columns = ["c"]
    def collect(self): return [(1,)]


def _use_sessions(monkeypatch, *sessions):
    queue = list(sessions)

    async def get(config):
        if "ds-1" not in driver._SESSIONS:
            driver._SESSIONS["ds-1"] = queue.pop(0)
        return driver._SESSIONS["ds-1"]

    monkeypatch.setattr(driver, "_SESSIONS", {})
    monkeypatch.setattr(driver, "_get_or_create_session", get)


def test_timeout_stops_the_query_on_the_cluster(monkeypatch):
    s = FakeSession("slow")
    _use_sessions(monkeypatch, s)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(driver.run_query(CONFIG, "SELECT 1", 1, timeout=0.05))
    assert s.interrupted == [s.tag]


def test_a_restarted_server_is_reconnected_once(monkeypatch):
    dead, alive = FakeSession("[INVALID_HANDLE.SESSION_NOT_FOUND]"), FakeSession()
    _use_sessions(monkeypatch, dead, alive)
    columns, rows = asyncio.run(driver.run_query(
        CONFIG, "SELECT 1", 1, timeout=5, conf={"spark.sql.shuffle.partitions": "8"}))
    assert (columns, rows) == (["c"], [[1]])
    assert dead.stopped and alive.confs == {"spark.sql.shuffle.partitions": "8"}


# ── Identifier quoting: "x" is a string in Spark ────────────────────────────

def test_profiling_and_containment_sql_quote_with_backticks():
    from app.modules.annotations.data_profile import build_sample_sql
    from app.modules.knowledge_graph.containment_verifier import _quote_ident, _table_ref
    assert _quote_ident("col", "delta_lakehouse") == "`col`"
    assert _table_ref({"schema_name": "s"}, "t", "delta_lakehouse") == "`s`.`t`"
    sql = build_sample_sql(engine="delta_lakehouse", schema="s", table="t", columns=["a"], sample_rows=10, percent=None)
    assert '"' not in sql and sqlglot.parse_one(sql, read="spark")


def test_iap_mode_requires_the_cluster_identity():
    schemas.SparkConnectCredentials(method="spark_connect")
    with pytest.raises(ValueError, match="gcp_project"):
        schemas.SparkConnectCredentials(method="spark_connect", connection_mode="gcp_iap")


def test_reorder_refuses_unqualified_join_columns():
    """Without a table name the join's dependency is invisible, so `c` (which needs `b`) could move first."""
    from app.modules.nl_query.spark_kg_optimizer import optimize_sql_for_spark

    sql = "SELECT a.x FROM a JOIN b ON a.id = b.id JOIN c ON bid = c.id"
    out, conf = optimize_sql_for_spark(sql, {"a": 900_000, "b": 800_000, "c": 10})
    assert conf["_kg_optimizer_meta"]["joins_reordered"] is False
    assert out.index("JOIN b") < out.index("JOIN c")
