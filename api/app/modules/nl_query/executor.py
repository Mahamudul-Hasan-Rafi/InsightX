"""
api/app/modules/nl_query/executor.py
─────────────────────────────────────
Executes validated SELECT SQL against a target datasource.

Supported engines:   postgresql  (asyncpg)
                     oracle      (oracledb async, thin mode)

CHANGELOG v2 — final Oracle fix:
  Bug: ORA-00909: invalid number of arguments

  Root cause 1: asyncio.wait_for(cursor.execute(...))
    asyncio.wait_for creates an asyncio Task from the oracledb coroutine.
    oracledb's async driver is not designed to be wrapped in a Task this way —
    it can result in malformed protocol messages being sent to Oracle, which
    Oracle's parser misinterprets and raises ORA-00909.
    Fix: use connection.call_timeout instead.  This is oracledb's built-in
    per-call deadline mechanism and is the documented way to apply timeouts.

  Root cause 2: multi-argument CONCAT not converted by sqlglot
    PostgreSQL's CONCAT(a, b, c) accepts any number of arguments.
    Oracle's CONCAT function accepts exactly 2.  sqlglot does not always
    convert 3-arg CONCAT to the || operator in Oracle dialect.
    Fix: _fix_oracle_concat() applies a post-transpilation regex substitution
    that converts CONCAT(a, b, c, ...) → a || b || c || ... before sending
    the SQL to Oracle.
"""

import asyncio
import logging
import re
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
import uuid as _uuid_module
import asyncpg
import sqlglot

from app.core.config import settings
from app.core.datasource_pool import pool_manager

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Public entry point
# ─────────────────────────────────────────────────────────────────────────────

async def execute_sql(
    config:   dict,
    sql:      str,
    max_rows: int = None,
) -> dict:
    if max_rows is None:
        max_rows = settings.nl_query_max_result_rows

    engine = config.get("engine", "")

    # Every execute_* function below borrows its connection from
    # app/core/datasource_pool.py's pool manager, which pools by
    # datasource_id. This key is injected by
    # app/modules/datasources/service.py's _datasource_runtime_config() —
    # every real caller (the chat pipeline, the REST NL-query endpoints)
    # builds its config dict through that function, so this should never be
    # missing in practice. Fail with a clear message rather than a confusing
    # KeyError deep inside a pool lookup if it ever is (e.g. a hand-built
    # config in a test).
    if not config.get("datasource_id"):
        raise ValueError(
            "config['datasource_id'] is required to execute pooled SQL — "
            "build config via app.modules.datasources.service."
            "_datasource_runtime_config()/get_datasource_runtime_config()."
        )

    if engine == "postgresql":
        return await _execute_postgres(config, sql, max_rows)
    elif engine == "oracle":
        return await _execute_oracle(config, sql, max_rows)
    elif engine == "mssql":
        return await _execute_mssql(config, sql, max_rows)
    elif engine == "delta_lakehouse":
        return await _execute_spark_delta(config, sql, max_rows)
    elif engine == "mysql":
        raise NotImplementedError(
            "MySQL executor is not yet implemented. "
            "Add _execute_mysql() using aiomysql."
        )
    else:
        raise ValueError(f"Unknown engine: {engine!r}")


async def _execute_postgres(config: dict, sql: str, max_rows: int) -> dict:
    """
    Execute SQL on a PostgreSQL datasource using asyncpg.

    Borrows a connection from the shared per-datasource pool
    (app/core/datasource_pool.py) instead of opening + closing a brand-new
    TCP+auth connection for every single query — see that module's
    docstring for the full rationale. Everything below this point (the
    statement-timeout SET, the read-only transaction, the exception
    classification) is UNCHANGED from the pre-pooling implementation; only
    connection acquisition/release changed.
    """
    datasource_id = config["datasource_id"]
    start_ms = int(time.time() * 1000)

    try:
        async with pool_manager.connection(datasource_id, config) as conn:
            # statement_timeout is a per-SESSION setting, not a persistent
            # server-side property of the physical connection across
            # different logical borrows — re-issuing it on every acquire is
            # cheap (a single round trip) and guarantees correctness even if
            # this physical connection was last used by a different caller.
            timeout_ms = settings.nl_query_statement_timeout_seconds * 1000
            await conn.execute(f"SET statement_timeout = '{int(timeout_ms)}'")

            async with conn.transaction(readonly=True):
                sql_limited = _postgres_maybe_add_limit(sql, max_rows)
                try:
                    records = await conn.fetch(sql_limited)
                except asyncpg.exceptions.QueryCanceledError:
                    raise RuntimeError(
                        f"Query timed out after {settings.nl_query_statement_timeout_seconds}s."
                    )
                except asyncpg.exceptions.UndefinedTableError as e:
                    raise RuntimeError(f"Table not found: {e}")
                except asyncpg.exceptions.UndefinedColumnError as e:
                    raise RuntimeError(f"Column not found: {e}")
                except Exception as e:
                    raise RuntimeError(f"PostgreSQL error: {e}")

            exec_ms = int(time.time() * 1000) - start_ms

            if not records:
                return {"columns": [], "rows": [], "row_count": 0, "exec_ms": exec_ms}

            columns = list(records[0].keys())
            rows    = [_serialise_row(list(rec.values())) for rec in records]

            logger.info("PG query done in %dms — %d rows.", exec_ms, len(rows))
            return {"columns": columns, "rows": rows, "row_count": len(rows), "exec_ms": exec_ms}

    except (asyncpg.InvalidCatalogNameError, asyncpg.InvalidPasswordError,
            OSError, ConnectionRefusedError) as e:
        raise RuntimeError(f"Cannot connect to PostgreSQL: {e}")
    except TimeoutError as e:
        # Raised by the pool manager itself when every pooled connection is
        # checked out and none frees up within datasource_pool_acquire_
        # timeout_seconds — i.e. this datasource is currently overloaded.
        raise RuntimeError(f"Could not get a PostgreSQL connection from the pool: {e}")


def _postgres_maybe_add_limit(sql: str, max_rows: int) -> str:
    if "LIMIT" not in sql.upper():
        return sql.rstrip(";") + f"\nLIMIT {max_rows}"
    return sql

# ─────────────────────────────────────────────────────────────────────────────
# Oracle  (oracledb async, thin mode)
# ─────────────────────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────────────────────
# Oracle permission / privilege error detection
# ─────────────────────────────────────────────────────────────────────────────

# Oracle error codes that indicate a permissions problem rather than a SQL error.
#
# ORA-00942: "table or view does not exist"
#   Oracle returns this BOTH when the object genuinely doesn't exist AND when
#   the connecting user has no SELECT privilege on an object that DOES exist.
#   This is intentional security behaviour: Oracle refuses to reveal whether
#   an object exists to an unauthorised user.  The result is that a privilege
#   failure looks identical to a missing-table failure.
#
# ORA-01031: "insufficient privileges"
#   Explicit privilege error — returned for DDL operations and for certain
#   SELECT scenarios where Oracle is less ambiguous about the cause.
#
# A connecting user with schema-discovery-only permissions (SELECT on ALL_OBJECTS,
# ALL_TAB_COLUMNS, etc.) will receive ORA-00942 when they attempt a plain
# SELECT against a table they cannot read, even if that table exists and was
# enumerated during M2 annotation.
_ORA_PERMISSION_CODES: frozenset[str] = frozenset({"ORA-00942", "ORA-01031"})

def _is_oracle_permission_error(exc: Exception) -> bool:
    """
    Return True if the Oracle exception indicates a missing SELECT privilege.

    This catches both ORA-00942 (ambiguous) and ORA-01031 (explicit) so that
    callers can raise a clean PermissionError with DBA guidance rather than
    surfacing a confusing "table or view does not exist" message to the analyst.
    """
    return any(code in str(exc) for code in _ORA_PERMISSION_CODES)
_ORA_LIMIT_RE = re.compile(
    r'\b(FETCH\s+FIRST|FETCH\s+NEXT|ROWNUM\s*[<>=]|SAMPLE\s*\()\b',
    re.IGNORECASE,
)
# Matches CONCAT( ... ) calls regardless of argument count.
# We use a simple balanced-parenthesis scanner rather than a regex for the
# argument splitting — see _fix_oracle_concat() below.
_CONCAT_RE = re.compile(r'\bCONCAT\s*\(', re.IGNORECASE)
_ORACLE_IDENTIFIER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,29}$")


def _validate_oracle_identifier(value: str) -> str:
    """Validate and normalize a schema name before it is interpolated into Oracle SQL."""
    if value is None:
        return ""

    if not isinstance(value, str):
        raise ValueError("schema_name must be a string.")

    normalized = value.strip()
    if not normalized:
        return ""

    if not _ORACLE_IDENTIFIER_RE.fullmatch(normalized):
        raise ValueError(
            "schema_name must be a valid Oracle identifier: "
            "letters, digits, _, $, or # only; it must start with a letter."
        )

    return normalized.upper()


async def _execute_oracle(config: dict, sql: str, max_rows: int) -> dict:
    """
    Execute SQL on an Oracle datasource using python-oracledb.

    As with _execute_postgres above, the only change from the pre-pooling
    version is HOW the connection is obtained (borrowed from
    app/core/datasource_pool.py's per-datasource pool instead of a fresh
    connect_async() every call). The SQL transpilation, CONCAT rewriting,
    CURRENT_SCHEMA session variable, and permission-error classification
    are all unchanged.
    """
    datasource_id = config["datasource_id"]
    schema_name = _validate_oracle_identifier(config.get("schema_name", ""))
    
    # ── Step 1: transpile PostgreSQL SQL → Oracle dialect ─────────────────
    oracle_sql = _transpile_to_oracle(sql)
    
    # ── Step 2: fix multi-arg CONCAT (ORA-00909 prevention) ──────────────
    # Must run AFTER transpilation in case sqlglot introduced its own CONCAT.
    oracle_sql = _fix_oracle_concat(oracle_sql)
    
    # ── Step 3: remove trailing semicolons ────────────────────────────────
    # We do NOT add FETCH FIRST N ROWS ONLY here.
    #
    # WHY: FETCH FIRST is an Oracle 12c row-limiting clause.  In Oracle 11g
    # (and some 12c configurations) the parser does not recognise it as a
    # clause keyword.  Instead it sees FIRST as a SQL function being called
    # with arguments (2000, ROWS, ONLY) — three arguments — and raises:
    #     ORA-00909: invalid number of arguments
    # because no Oracle built-in named FIRST accepts that signature.
    #
    # Row limiting is handled safely on the Python side by fetchmany(max_rows)
    # below.  If the LLM correctly generated FETCH FIRST (Oracle) or LIMIT N
    # (PostgreSQL, converted by sqlglot above), those are preserved as-is.
    # We just never blindly append one to every query.
    oracle_sql = oracle_sql.rstrip().rstrip(";").rstrip()

    # Log the exact SQL at WARNING level so it always appears in uvicorn
    # output regardless of the module's configured log level.
    # This makes it trivial to diagnose any future Oracle SQL errors.
    logger.warning("Oracle SQL to execute:\n%s", oracle_sql)

    start_ms = int(time.time() * 1000)

    try:
        async with pool_manager.connection(datasource_id, config) as connection:
            # call_timeout is a plain attribute on the connection wrapper
            # (client-enforced, no server round trip) — re-set on every
            # borrow exactly like the pre-pooling code did on every connect.
            connection.call_timeout = settings.nl_query_statement_timeout_seconds * 1000

            cursor = connection.cursor()
            try:
                # ── Set current schema ─────────────────────────────────────────
                if schema_name:
                    try:
                        await cursor.execute(
                            f"ALTER SESSION SET CURRENT_SCHEMA = {schema_name}"
                        )
                    except Exception as e:
                        logger.warning(
                            "Could not set CURRENT_SCHEMA = %s: %s — continuing anyway.",
                            schema_name, e,
                        )
                # ── Execute the query ─────────────────────────────────────────────
                # Direct await — no asyncio.wait_for wrapper.
                # call_timeout set above handles the per-call deadline at the
                # oracledb driver level.
                try:
                    await cursor.execute(oracle_sql)
                except Exception as exc:
                    # ── Permission check ───────────────────────────────────────────
                    # Check BEFORE the generic RuntimeError so the caller receives
                    # a Python PermissionError (not RuntimeError), which the router
                    # maps to HTTP 403 instead of HTTP 422.
                    #
                    # WHY ORA-00942 is checked here:
                    #   Oracle returns ORA-00942 ("table or view does not exist")
                    #   for BOTH missing tables AND insufficient SELECT privilege.
                    #   A user with schema-discovery-only access (can read
                    #   ALL_OBJECTS / ALL_TAB_COLUMNS but cannot SELECT table data)
                    #   will receive ORA-00942 even for tables that are fully
                    #   annotated in M2.
                    #
                    # DBA FIX — ask the database admin to run one of:
                    #
                    #   Option A — grant access to all tables in the schema:
                    #     GRANT SELECT ANY TABLE TO <api_user>;
                    #
                    #   Option B — grant access table by table:
                    #     GRANT SELECT ON EKYC.account TO <api_user>;
                    #     GRANT SELECT ON EKYC.customer TO <api_user>;
                    #     (repeat for each table you want InsightX to query)
                    #
                    #   Option C — read-only role:
                    #     CREATE ROLE insightx_reader;
                    #     GRANT SELECT ANY TABLE TO insightx_reader;
                    #     GRANT insightx_reader TO <api_user>;
                    # ─────────────────────────────────────────────────────────────
                    if _is_oracle_permission_error(exc):
                        raise PermissionError(
                            f"The database user lacks SELECT privilege on schema '{schema_name}'. "
                            f"Schema discovery (metadata) works, but reading table data requires "
                            f"additional Oracle grants.  "
                            f"Ask your DBA to run: GRANT SELECT ANY TABLE TO <api_user>; "
                            f"or grant per-table: GRANT SELECT ON {schema_name}.<table> TO <api_user>."
                        ) from exc

                    raise RuntimeError(
                        f"Oracle SQL execution error: {exc}\n"
                        f"SQL that failed:\n{oracle_sql}"
                    ) from exc
                
                # ── Fetch ──────────────────────────────────────────────────────
                # cursor.description is a list of 7-tuples: (name, type, ...).
                # Lower-case the names since Oracle returns them in UPPERCASE.
                columns = [col[0].lower() for col in (cursor.description or [])]
                rows_raw = await cursor.fetchmany(max_rows)
                rows     = [_serialise_row(list(row)) for row in rows_raw]

                exec_ms = int(time.time() * 1000) - start_ms
                logger.info("Oracle query done in %dms — %d rows.", exec_ms, len(rows))
                return {
                    "columns":   columns,
                    "rows":      rows,
                    "row_count": len(rows),
                    "exec_ms":   exec_ms,
                }

            finally:
                try:
                    cursor.close()
                except Exception:
                    pass

    except (RuntimeError, PermissionError):
        raise
    except TimeoutError as e:
        raise RuntimeError(f"Could not get an Oracle connection from the pool: {e}")
    except Exception as e:
        raise RuntimeError(f"Oracle connection/execution error: {e}") from e

# ─────────────────────────────────────────────────────────────────────────────
# Oracle SQL helpers
# ─────────────────────────────────────────────────────────────────────────────

def _transpile_to_oracle(sql: str) -> str:
    """
    Re-parse and re-render SQL as Oracle dialect using sqlglot.

    The model already generates genuine Oracle SQL directly (see the Oracle
    branch of build_sql_prompt() — SYSDATE, FETCH FIRST N ROWS ONLY,
    double-quoted identifiers, etc. are all part of its own instructions),
    so this is an Oracle→Oracle round-trip, not a cross-dialect translation.
    Its real job is the identify=True normalisation pass below. It's still
    forgiving of an occasional slip — e.g. a stray LIMIT N the model emits
    despite being told not to — since sqlglot's Oracle reader accepts LIMIT
    and rewrites it to FETCH FIRST N ROWS ONLY on output.

    BUG THIS FIXES (read="postgres" was used here previously):
      Parsing Oracle SQL with the POSTGRES reader doesn't recognise SYSDATE
      as Oracle's argument-less pseudo-column — postgres has no such concept,
      so its parser treats the bare word as a generic column reference.
      identify=True then dutifully quotes it like any other identifier,
      producing TRUNC("SYSDATE", 'DD') — which Oracle rejects with
      ORA-00904 ("SYSDATE": invalid identifier), because a QUOTED "SYSDATE"
      is a case-sensitive lookup for a column literally named that, which
      doesn't exist. Reading with the ORACLE dialect instead recognises
      SYSDATE as the special pseudo-column it is, so it's left unquoted.

    Falls back to the original SQL if transpilation raises an exception.
    """
    try:
        # identify=True tells sqlglot to wrap every identifier (table name,
        # column name, alias) in the appropriate quote character for the target
        # dialect.  For Oracle, that is the double-quote character (").
        #
        # WHY THIS IS NECESSARY:
        #   Oracle stores unquoted identifiers in UPPERCASE.  If the table was
        #   created as CREATE TABLE "account" (with double quotes, lowercase),
        #   Oracle stores the name as lowercase "account" and every query must
        #   reference it as "account".  Without identify=True, sqlglot may emit
        #   FROM account (unquoted), which Oracle converts to FROM ACCOUNT and
        #   fails to find the lowercase table → ORA-00942.
        #
        # SAFETY:
        #   identify=True only applies to exp.Identifier AST nodes, not to
        #   string literals (exp.Literal), the star in COUNT(*) (exp.Star), or
        #   numeric values.  So SELECT COUNT(*) FROM account produces:
        #       SELECT COUNT(*) FROM "account"
        #   — the star and the aggregate function are unaffected.

        results = sqlglot.transpile(
            sql,
            read="oracle",
            write="oracle",
            pretty=False,
            identify=True,   # force double-quoting of all identifiers
        )
        if results:
            transpiled = results[0].strip()
            logger.debug("Transpile postgres→oracle: %s → %s", sql[:80], transpiled[:80])
            return transpiled
    except Exception as e:
        logger.warning(
            "sqlglot transpilation to Oracle failed (%s) — using original SQL.", e
        )
    return sql


def _fix_oracle_concat(sql: str) -> str:
    """
    Convert multi-argument CONCAT calls to Oracle's || concatenation operator.

    Oracle's CONCAT(a, b) accepts exactly 2 arguments.
    PostgreSQL's CONCAT(a, b, c, ...) accepts any number.
    sqlglot does not always convert 3-arg CONCAT to || in Oracle dialect,
    causing ORA-00909: invalid number of arguments.

    This function handles any CONCAT with 3+ arguments and rewrites it to
    arg1 || arg2 || arg3 || ...

    CONCAT calls with exactly 2 args are left untouched — Oracle handles them.

    Algorithm:
      For each CONCAT( occurrence, extract the arguments by counting balanced
      parentheses (so nested function calls like CONCAT(TRIM(a), b, c) work
      correctly), then rewrite only if there are 3+ top-level arguments.
    """
    if not _CONCAT_RE.search(sql):
        return sql   # fast path: no CONCAT at all

    result = []
    i      = 0
    n      = len(sql)

    while i < n:
        # Look for CONCAT( starting at position i
        m = _CONCAT_RE.search(sql, i)
        if not m:
            result.append(sql[i:])
            break
        # Copy everything before CONCAT(
        result.append(sql[i:m.start()])
        
        # Find the matching closing parenthesis, tracking nesting depth.
        open_paren = m.end()   # position just after the opening (
        depth      = 1
        j          = open_paren
        args_raw   = []        # raw text of each top-level argument
        arg_start  = open_paren

        while j < n and depth > 0:
            ch = sql[j]
            if ch == '(':
                depth += 1
            elif ch == ')':
                depth -= 1
                if depth == 0:
                    # Closing paren of the CONCAT call.
                    args_raw.append(sql[arg_start:j].strip())
                    break
            elif ch == ',' and depth == 1:
                # Top-level comma: argument boundary.
                args_raw.append(sql[arg_start:j].strip())
                arg_start = j + 1
            # Handle single-quoted strings — skip over them so commas/parens
            # inside string literals are not treated as argument separators.
            elif ch == "'":
                j += 1
                while j < n and sql[j] != "'":
                    if sql[j] == "'" and j + 1 < n and sql[j + 1] == "'":
                        j += 2  # escaped single quote
                        continue
                    j += 1
            j += 1

        if len(args_raw) >= 3:
            # 3+ args: rewrite as arg1 || arg2 || arg3 ...
            rewritten = " || ".join(args_raw)
            result.append(rewritten)
            logger.debug(
                "Rewrote CONCAT(%s) → %s",
                ", ".join(args_raw),
                rewritten,
            )
        else:
            # 0, 1, or 2 args: leave as CONCAT(args) — Oracle handles it.
            result.append(f"CONCAT({', '.join(args_raw)})")

        i = j + 1   # continue after the closing )

    return "".join(result)


def _oracle_add_row_limit(sql: str, max_rows: int) -> str:
    """
    Append FETCH FIRST N ROWS ONLY if the SQL has no row-limit clause.

    DB-side cap: Oracle stops reading after N rows rather than sending
    millions of rows to the application layer.
    """
    if _ORA_LIMIT_RE.search(sql):
        return sql   # already has a row limit
    clean = sql.rstrip().rstrip(";").rstrip()
    return f"{clean}\nFETCH FIRST {max_rows} ROWS ONLY"


# ─────────────────────────────────────────────────────────────────────────
# MSSQL — NEW. Previously execute_sql() raised NotImplementedError for the
# "mssql" engine unconditionally (see the TODO that used to sit in
# execute_sql() above: "Add _execute_mssql() following the Oracle pattern").
# That meant a fully-registered, successfully-tested, schema-browsable MSSQL
# datasource (M1 supports MS SQL Server as one of its 3 core engines) could
# still never actually answer a single chat question — every query would
# fail. This fills that gap using the same pyodbc dependency already used
# for MSSQL connection testing and schema browsing, run through the new
# pool manager's _MssqlThreadPool (see app/core/datasource_pool.py).
#
# pyodbc is fully synchronous, so the actual blocking DB-API calls
# (cursor.execute / fetchmany) are pushed onto a worker thread via
# asyncio.to_thread — the event loop itself is never blocked, matching the
# pattern schema_inspector.py's MSSQLDriver already uses for browsing.
#
# SQL DIALECT NOTE: this function executes whatever SQL text it's given —
# it does not transpile PostgreSQL-flavoured SQL to T-SQL the way
# _execute_oracle() transpiles to Oracle's dialect via sqlglot. Whether the
# upstream LLM (app/modules/nl_query/agent/nodes/sql_generator.py) produces
# valid T-SQL for MSSQL datasources is a separate, prompt-engineering
# concern outside the scope of "add pooled execution" — flagged here rather
# than silently assumed to work.
# ─────────────────────────────────────────────────────────────────────────
def _mssql_maybe_add_top(sql: str, max_rows: int) -> str:
    """
    T-SQL has no trailing LIMIT clause — row-limiting is `SELECT TOP N ...`
    at the front of the statement. Only applied if the query doesn't already
    limit itself some other way (TOP, or an OFFSET/FETCH paging clause).
    """
    upper = sql.upper()
    if re.search(r'\bTOP\s+\d+\b', upper) or "OFFSET" in upper and "FETCH" in upper:
        return sql
    stripped = sql.lstrip()
    if stripped[:6].upper() != "SELECT":
        return sql  # not a plain SELECT (e.g. a CTE) — leave row-limiting to the caller
    return re.sub(r'(?i)^\s*SELECT\b', f"SELECT TOP {max_rows}", sql, count=1)


def _sync_run_mssql_query(conn: Any, sql: str, max_rows: int) -> dict:
    """Runs on a worker thread via asyncio.to_thread — conn/cursor are pyodbc's sync API."""
    cursor = conn.cursor()
    try:
        cursor.execute(sql)
        columns = [col[0] for col in (cursor.description or [])]
        rows_raw = cursor.fetchmany(max_rows) if columns else []
        rows = [_serialise_row(list(row)) for row in rows_raw]
        return {"columns": columns, "rows": rows, "row_count": len(rows)}
    finally:
        try:
            cursor.close()
        except Exception:
            pass


async def _execute_mssql(config: dict, sql: str, max_rows: int) -> dict:
    datasource_id = config["datasource_id"]
    mssql_sql = _mssql_maybe_add_top(sql, max_rows).rstrip().rstrip(";").rstrip()
    logger.warning("MSSQL SQL to execute:\n%s", mssql_sql)

    start_ms = int(time.time() * 1000)
    try:
        async with pool_manager.connection(datasource_id, config) as conn:
            result = await asyncio.wait_for(
                asyncio.to_thread(_sync_run_mssql_query, conn, mssql_sql, max_rows),
                timeout=settings.nl_query_statement_timeout_seconds,
            )
    except TimeoutError as e:
        raise RuntimeError(f"Could not get a MSSQL connection from the pool: {e}")
    except asyncio.TimeoutError:
        raise RuntimeError(
            f"Query timed out after {settings.nl_query_statement_timeout_seconds}s."
        )
    except Exception as e:
        raise RuntimeError(f"MSSQL SQL execution error: {e}\nSQL that failed:\n{mssql_sql}") from e

    exec_ms = int(time.time() * 1000) - start_ms
    logger.info("MSSQL query done in %dms — %d rows.", exec_ms, result["row_count"])
    return {**result, "exec_ms": exec_ms}

# ─────────────────────────────────────────────────────────────────────────────
# Delta Lakehouse (Spark Connect) executor
# ─────────────────────────────────────────────────────────────────────────────
# The SparkSession is cached per-datasource by
# app/modules/datasources/drivers/spark_delta_driver.py — that module is the
# single owner of the session lifetime, so we ask it for a session here and
# never open one ourselves. All pyspark calls are pushed onto a worker
# thread via asyncio.to_thread — the Spark Connect client is synchronous.
#
# SQL DIALECT NOTE: as of the fix below, generated SQL IS transpiled before
# execution — see _normalize_sql_for_spark(). Previously it ran whatever
# the LLM produced as-is, on the theory that Spark SQL is ANSI-close
# enough to accept most PostgreSQL-style output unmodified. That held
# until a live benchmark run hit Oracle's FETCH FIRST N ROWS ONLY clause
# clause (used throughout this project's own Oracle-verified training-data
# SQL bank) — Spark's SQL parser rejects it outright as a syntax error, both
# via a plain execute AND via EXPLAIN FORMATTED, confirmed by running the
# identical query both ways. Since Oracle SQL patterns dominate the
# training data the SQL-generation prompt draws few-shot examples from,
# any Delta-targeted query is one bad few-shot pull away from the model
# emitting FETCH FIRST and hard-failing at execution — not a rare edge
# case, a systematic risk. _normalize_sql_for_spark() below fixes this
# (and normalizes any other Oracle/Postgres-only construct sqlglot knows
# how to translate) the same way _transpile_to_oracle() already handles
# the equivalent problem for the Oracle path.
def _sync_run_spark_query(session: Any, sql: str, max_rows: int) -> dict:
    """Runs on a worker thread — pyspark DataFrame API is fully synchronous."""
    df = session.sql(sql).limit(max_rows)
    columns = list(df.columns)
    # collect() materialises the (already limited) result set as Row objects.
    rows_raw = df.collect()
    rows = [_serialise_row(list(row)) for row in rows_raw]
    return {"columns": columns, "rows": rows, "row_count": len(rows)}


def _normalize_sql_for_spark(sql: str) -> str:
    """
    Transpile generated SQL into Spark's dialect as a RECOVERY PATH ONLY —
    called from _execute_spark_delta() after the original SQL has already
    failed to parse on Spark, never unconditionally up front.

    Uses sqlglot's GENERIC reader (read=None, i.e. auto-detect/ANSI-ish
    parsing) rather than forcing read="oracle" — the sql_generator prompt
    for delta_lakehouse targets are not consistently Oracle-flavored (they
    lean closer to Postgres, per the rest of this file's dialect notes),
    so a generic parse handles both without injecting Oracle-specific
    output like NULLS LAST that read="oracle" would add unprompted.

    THE CONCRETE BUG THIS FIXES: FETCH FIRST N ROWS ONLY (valid Oracle
    syntax; used throughout this project's own Oracle-verified training
    data SQL bank, so it's a live risk any time the SQL generator's
    few-shot retrieval pulls an Oracle-flavored example for a
    delta_lakehouse question) is REJECTED outright by Spark's SQL parser —
    confirmed by running the identical query both through EXPLAIN FORMATTED
    and through the live executor; both failed with the same
    PARSE_SYNTAX_ERROR. sqlglot's spark writer correctly normalizes it to
    LIMIT N, which Spark accepts.

    WHY THIS MUST BE A RETRY, NOT AN UPFRONT PASS: an earlier version of
    this fix ran unconditionally on every query, which corrupted otherwise-
    correct Spark SQL. sqlglot's generic reader doesn't know DATE_TRUNC is
    valid native Spark syntax and reparsed it as a portable date-trunc
    concept, then its Spark writer emitted TRUNC(ts, 'DAY') instead —
    which in Spark means "truncate to the start of the week", not "start
    of the calendar day". That silently collapsed a 30-day GROUP BY into a
    single NULL bucket with no error at all — confirmed live: 360 rows in
    November 2020 all landed in one group instead of ~23 daily groups.
    Gating this behind "the original SQL already failed to parse" (see
    caller) means DATE_TRUNC and every other already-valid Spark
    expression is never touched.

    Falls back to the original SQL on any transpile failure, exactly like
    _transpile_to_oracle() above — a parse error here must never turn a
    query that would otherwise have executed fine into a hard failure.
    """
    try:
        results = sqlglot.transpile(sql, read=None, write="spark", pretty=False)
        if results:
            transpiled = results[0].strip()
            if transpiled != sql.strip():
                logger.debug("Normalized SQL for Spark: %s -> %s", sql[:80], transpiled[:80])
            return transpiled
    except Exception as e:
        logger.warning(
            "sqlglot normalization for Spark failed (%s) — using original SQL.", e
        )
    return sql


async def _execute_spark_delta(config: dict, sql: str, max_rows: int) -> dict:
    # Route through the driver's own bounded, daemon-threaded executor so a
    # runaway pyspark retry loop cannot leak an OS thread across the app's
    # lifetime — asyncio.to_thread() + the default executor would leave the
    # hung thread pinned to uvicorn's shutdown, which is what caused the
    # "The executor did not finishing joining its threads within 300 seconds"
    # warning during earlier smoke tests.
    from app.modules.datasources.drivers.spark_delta_driver import (
        _get_or_create_session,
        _run_bounded,
    )

    original_sql = sql.rstrip().rstrip(";").rstrip()
    logger.warning("Spark Delta SQL to execute:\n%s", original_sql)

    start_ms = int(time.time() * 1000)
    session = await _get_or_create_session(config)

    async def _run(sql_to_run: str) -> dict:
        return await _run_bounded(
            _sync_run_spark_query, session, sql_to_run, max_rows,
            timeout=settings.nl_query_statement_timeout_seconds,
        )

    try:
        result = await _run(original_sql)
        clean_sql = original_sql
    except asyncio.TimeoutError:
        raise RuntimeError(
            f"Spark Delta query timed out after "
            f"{settings.nl_query_statement_timeout_seconds}s."
        )
    except Exception as e:
        # Only fall back to dialect normalization for genuine parse/syntax
        # failures (e.g. Oracle's FETCH FIRST N ROWS ONLY). See
        # _normalize_sql_for_spark's docstring — running it unconditionally
        # instead of as a retry-on-failure path previously corrupted
        # already-valid Spark SQL (DATE_TRUNC silently became TRUNC).
        msg = str(e)
        if "PARSE_SYNTAX_ERROR" not in msg and "ParseException" not in msg:
            raise RuntimeError(
                f"Spark Delta SQL execution error: {e}\n"
                f"SQL that failed:\n{original_sql}"
            ) from e

        transpiled_sql = _normalize_sql_for_spark(original_sql)
        if transpiled_sql.strip() == original_sql.strip():
            raise RuntimeError(
                f"Spark Delta SQL execution error: {e}\n"
                f"SQL that failed:\n{original_sql}"
            ) from e

        logger.warning(
            "Original SQL failed to parse on Spark — retrying with "
            "dialect-normalized SQL:\n%s", transpiled_sql,
        )
        try:
            result = await _run(transpiled_sql)
            clean_sql = transpiled_sql
        except asyncio.TimeoutError:
            raise RuntimeError(
                f"Spark Delta query timed out after "
                f"{settings.nl_query_statement_timeout_seconds}s."
            )
        except Exception as e2:
            raise RuntimeError(
                f"Spark Delta SQL execution error: {e2}\n"
                f"SQL that failed (dialect-normalized):\n{transpiled_sql}"
            ) from e2

    exec_ms = int(time.time() * 1000) - start_ms
    logger.info("Spark query done in %dms — %d rows.", exec_ms, result["row_count"])
    return {**result, "exec_ms": exec_ms}


# Row serialisation  (shared by all engines)
def _serialise_row(values: list) -> list:
    """Convert driver-specific types to JSON-serialisable Python primitives."""
    result = []
    for v in values:
        if v is None:
            result.append(None)
        elif isinstance(v, Decimal):
            result.append(float(v))
        elif isinstance(v, timedelta):
            # Spark returns INTERVAL DAY TO SECOND columns (e.g. a direct
            # `timestamp - timestamp` subtraction) as datetime.timedelta,
            # which json.dumps cannot serialize. total_seconds() is both
            # serializable and directly usable for duration comparisons.
            result.append(v.total_seconds())
        elif isinstance(v, (datetime, date)):
            result.append(v.isoformat())
        elif isinstance(v, _uuid_module.UUID):
            result.append(str(v))
        elif isinstance(v, (bytes, bytearray, memoryview)):
            try:
                result.append(bytes(v).decode("utf-8"))
            except (UnicodeDecodeError, TypeError):
                result.append("<binary>")
        elif isinstance(v, (list, tuple)):
            result.append(_serialise_row(list(v)))
        elif isinstance(v, dict):
            result.append({k: _serialise_row([val])[0] for k, val in v.items()})
        else:
            result.append(v)
    return result
