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
import oracledb
import sqlglot
from sqlglot import exp

from app.core.config import settings
from app.core.datasource_pool import pool_manager
# Shared wording for "object not found" and timeouts. Lives OUTSIDE the
# executors/ package on purpose — see that module's docstring (import cycle).
from app.modules.nl_query.execution_errors import object_not_found_guidance, timeout_message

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


# Word-boundary match, NOT a bare `"LIMIT" in sql.upper()` substring test.
# The substring version silently disabled the row cap for any query naming an
# identifier that merely CONTAINS "limit" — `credit_limit`, `daily_limit`,
# `transaction_limit`, `withdrawal_limit` are all ordinary banking column
# names. `SELECT customer_id, credit_limit FROM accounts` then ran with no
# LIMIT at all and materialised the entire table into the worker process, the
# socket payload and `chat_messages.rows`.
#
# The `\b` before LIMIT is what does the work: it will not match the tail of
# `CREDIT_LIMIT` (the underscore is a word character, so there is no boundary
# there) but does match a real `LIMIT 100` clause. Mirrors _ORA_LIMIT_RE and
# the MSSQL side's `\bTOP\s+\d+\b`, both of which already got this right.
_PG_LIMIT_RE = re.compile(r'\bLIMIT\b', re.IGNORECASE)


def _postgres_maybe_add_limit(sql: str, max_rows: int) -> str:
    if not _PG_LIMIT_RE.search(sql):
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
# ORA-00942 is ambiguous: it can mean either a missing object/quoted-case
# mismatch or an object hidden by insufficient SELECT privileges. Do not infer
# which one from this code alone.
#
# Since 2026-10-14 the two are reported DIFFERENTLY (see _oracle_execution_error):
# ORA-01031 keeps its PermissionError; ORA-00942 becomes a plain "object does not
# exist under that name" message the SQL generator can act on, with the GRANT
# hint logged for operators. The set is kept as the documented list of codes
# that MAY indicate an access problem (ORA-01456 stays out of it on purpose —
# see the read-only transaction note in _execute_oracle).
_ORA_PERMISSION_CODES: frozenset[str] = frozenset({"ORA-00942", "ORA-01031"})


def _is_oracle_timeout(exc: BaseException) -> bool:
    """
    python-oracledb thin mode enforces `connection.call_timeout` by raising
    DPY-4024 ("call timeout of N ms exceeded"). PostgreSQL and MSSQL have
    always reported their timeouts as "Query timed out after {n}s."; Oracle's
    driver text reached the generator raw, so neither the retry prompt nor
    nl_query_history could recognise it as a timeout.
    """
    return "DPY-4024" in str(exc)


# The SELECT-grant hint that used to be shown to the SQL generator for every
# ORA-00942. It is operator advice (only a DBA can act on it), so it now goes to
# the log only — see _oracle_execution_error().
_ORA_00942_OPERATOR_HINT = (
    "ORA-00942 under schema %s. Usually a quoted-identifier case mismatch or a "
    "wrongly qualified object (for example SCHEMA.DUAL). If the referenced tables "
    "are spelled correctly, the API user may lack access: "
    "GRANT SELECT ON %s.<table> TO <api_user>."
)


def _oracle_execution_error(exc: Exception, schema_name: str, oracle_sql: str) -> Exception:
    """
    Map an exception raised by `cursor.execute()` to the exception the caller
    should see. Pure (logging aside), so every branch is unit-testable.

      DPY-4024   -> RuntimeError("Query timed out after {n}s.") — the same
                    sentence PostgreSQL/MSSQL produce, so classify_execution_
                    error() and the timeout-specific retry block recognise it.
      ORA-01031  -> the PermissionError text below, byte-for-byte unchanged: a
                    real privilege error is still reported exactly as before
                    (the router maps PermissionError to HTTP 403).
      ORA-00942  -> RuntimeError naming the object problem plainly. This text
                    becomes `execution_error`, i.e. what the SQL generator reads
                    on its retry, so it must describe something the MODEL can
                    fix. Measured: the model wrote `orbhrm.DUAL` (copying the
                    DDL's schema.table style), Oracle answered ORA-00942, and the
                    old message told it to "ask the DBA to GRANT SELECT" — the
                    retry then talked about invented columns instead of writing
                    `FROM DUAL`. The GRANT hint is still logged for operators.
      otherwise  -> the generic RuntimeError, unchanged.
    """
    text = str(exc)
    if _is_oracle_timeout(exc):
        return RuntimeError(timeout_message(settings.nl_query_statement_timeout_seconds))
    if "ORA-01031" in text:
        return PermissionError(
            f"Oracle could not resolve or authorize the referenced object "
            f"(ORA-00942/ORA-01031) under schema '{schema_name}'. "
            f"Check the Oracle owner/table spelling and quoted-identifier case first. "
            f"If those are correct, ask the object owner or DBA to grant only the "
            f"required table access, for example: "
            f"GRANT SELECT ON {schema_name}.<table> TO <api_user>."
        )
    if "ORA-00942" in text:
        logger.warning(_ORA_00942_OPERATOR_HINT, schema_name, schema_name)
        # The driver's first line names the code (and, on newer Oracle
        # releases, the object). Later lines are a docs URL — not useful.
        first_line = text.strip().splitlines()[0] if text.strip() else "ORA-00942"
        return RuntimeError(f"{first_line} — {object_not_found_guidance('oracle')}")
    return RuntimeError(
        f"Oracle SQL execution error: {exc}\n"
        f"SQL that failed:\n{oracle_sql}"
    )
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
    oracle_sql = _transpile_to_oracle(sql, schema_name=schema_name)
    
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
            # CLOB/NCLOB come back inline as plain strings instead of LOB
            # locators — see _oracle_output_type_handler below. Set on the
            # cursor (not the pooled connection) so it can never leak into
            # any other code path that borrows this connection.
            cursor.outputtypehandler = _oracle_output_type_handler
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

                # ── Database-enforced read-only ───────────────────────────────
                # The PostgreSQL executor has always run inside
                # `conn.transaction(readonly=True)`; Oracle had NO equivalent,
                # so the only thing standing between LLM-generated text and a
                # destructive statement was sqlglot in sql_validator.py.
                #
                # Oracle is the engine where that gap matters most, for a
                # reason that is easy to miss: DDL IMPLICITLY COMMITS. The
                # incidental "nothing ever calls commit()" mitigation that
                # covers stray DML is therefore worth exactly nothing against
                # a DROP or TRUNCATE — Oracle commits those itself.
                #
                # Must be re-issued per BORROW, not once per pool: the
                # transaction ends at the next commit/rollback and oracledb
                # rolls back when the connection returns to the pool. Same
                # per-borrow shape as call_timeout above and Postgres's
                # SET statement_timeout.
                #
                # A write attempt now fails with ORA-01456 — see the handler
                # below, which gives it a readable message instead of a raw
                # driver string.
                try:
                    await cursor.execute("SET TRANSACTION READ ONLY")
                except Exception as e:
                    # Never silently downgrade to a writable session: if the
                    # guard cannot be established, say so loudly. Execution
                    # continues (sql_validator still applies) but an operator
                    # needs to know the DB-level net is missing.
                    logger.warning(
                        "Could not set READ ONLY transaction on Oracle: %s — "
                        "falling back to parser-only write protection.", e,
                    )

                # ── Execute the query ─────────────────────────────────────────────
                # Direct await — no asyncio.wait_for wrapper.
                # call_timeout set above handles the per-call deadline at the
                # oracledb driver level.
                try:
                    await cursor.execute(oracle_sql)
                except Exception as exc:
                    # ── Error mapping ──────────────────────────────────────────────
                    # ORA-01031 is still raised as a Python PermissionError (the
                    # router maps it to HTTP 403), with its text unchanged.
                    #
                    # ORA-00942 ("table or view does not exist") is NO LONGER a
                    # PermissionError. Oracle returns it both for a missing or
                    # wrongly-qualified object and for an object hidden by a
                    # missing SELECT grant, but the text reaches the SQL generator
                    # as its retry feedback — and only the first cause is something
                    # the model can fix. It now says so plainly; the GRANT hint is
                    # logged for operators instead. (REST /execute therefore
                    # returns 422 for it, as PostgreSQL's "Table not found" does.)
                    #
                    # DPY-4024 (call timeout) becomes the standard timeout sentence.
                    # See _oracle_execution_error() for all of it.
                    # ─────────────────────────────────────────────────────────────
                    # (This branch's earlier inline version raised ORA-00942 as a
                    # PermissionError worded "does not exist OR lacks SELECT".
                    # _oracle_execution_error supersedes it: 00942 now reaches
                    # the generator as an object-name problem it can fix, and
                    # ORA-01031 keeps that "check the spelling first" wording.)
                    raise _oracle_execution_error(exc, schema_name, oracle_sql) from exc
                
                # ── Fetch ──────────────────────────────────────────────────────
                # cursor.description is a list of 7-tuples: (name, type, ...).
                # Lower-case the names since Oracle returns them in UPPERCASE.
                columns = [col[0].lower() for col in (cursor.description or [])]
                rows_raw = await cursor.fetchmany(max_rows)
                # LOB locators are only readable while THIS connection is
                # still borrowed — once the `async with` above exits the
                # connection returns to the pool and every locator is dead.
                # So they are resolved here, inside the block, before the
                # engine-agnostic _serialise_row pass.
                rows = [
                    _serialise_row(await _materialise_oracle_lobs(list(row)))
                    for row in rows_raw
                ]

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
        # A call timeout can also fire while FETCHING (fetchmany above), outside
        # the execute() handler — normalise it the same way.
        if _is_oracle_timeout(e):
            raise RuntimeError(timeout_message(settings.nl_query_statement_timeout_seconds)) from e
        raise RuntimeError(f"Oracle connection/execution error: {e}") from e

# ─────────────────────────────────────────────────────────────────────────────
# Oracle SQL helpers
# ─────────────────────────────────────────────────────────────────────────────

# Oracle PSEUDO-COLUMNS that sqlglot's Oracle reader parses as ordinary
# columns, so `identify=True` quotes them and Oracle then rejects the query.
#
# Deliberately only these two. Both are RESERVED words in Oracle, so no table
# can have a real column of either name and the rewrite is unambiguous.
#
# LEVEL, CONNECT_BY_ISLEAF and CONNECT_BY_ISCYCLE are pseudo-columns too and
# are NOT here on purpose: LEVEL is not reserved, so `SELECT LEVEL FROM grade`
# is a legitimate reference to a real column called LEVEL, and unquoting it
# would break that query to fix a hierarchical-query case this product has
# never issued. Add them only alongside a CONNECT BY check.
_ORACLE_PSEUDO_COLUMNS = frozenset({"ROWNUM", "ROWID"})


def _unquote_oracle_pseudo_columns(tree, schema_name: str | None = None) -> None:
    """
    Stop `identify=True` from quoting Oracle pseudo-columns. Mutates in place.

    `schema_name` is the datasource's configured schema (owner). It is used
    only for DUAL — see the DUAL block at the end.

    THE BUG. _transpile_to_oracle renders with identify=True, which wraps every
    exp.Identifier in double quotes. sqlglot's Oracle reader parses ROWNUM as
    an ordinary column, so `WHERE ROWNUM <= 5` came out as `WHERE "ROWNUM" <= 5`
    — and a QUOTED "ROWNUM" is a case-sensitive lookup for a column literally
    named that, which no table has:

        ORA-00904: "ROWNUM": invalid identifier

    This is the SAME defect this function's docstring already records for
    SYSDATE, which was fixed by switching the reader to the Oracle dialect.
    That fix worked because sqlglot models SYSDATE as its own AST node; it does
    not model ROWNUM that way, so the reader change never covered it.

    WHY IT MATTERS. `WHERE ROWNUM <= N` is the idiomatic Oracle row limiter and
    the one an Oracle-targeted model reaches for on any "top N" question —
    especially on 11g, where the FETCH FIRST alternative is unavailable (see
    the ORA-00909 note in _execute_oracle). Every such query died before
    reaching the database, with an error that reads like a hallucinated column
    rather than a rewriting bug in our own transpiler.

    Swapping the Column node for an exp.Var is what makes this work: a Var is
    rendered verbatim and identify=True does not apply to it, so no generator
    flag has to be relaxed and every genuine identifier stays quoted.

    A pseudo-column the model QUOTED itself, or qualified with a table
    (`t."ROWID"`), is left exactly as written — that spelling can only mean a
    real column, and guessing otherwise would silently rewrite a valid query.
    """
    for col in list(tree.find_all(exp.Column)):
        if (
            col.name.upper() in _ORACLE_PSEUDO_COLUMNS
            and not col.table                       # unqualified only
            and isinstance(col.this, exp.Identifier)
            and not col.this.quoted                 # the model didn't quote it
        ):
            col.replace(exp.var(col.name.upper()))

    # LEVEL is only a pseudo-column INSIDE a hierarchical query. It is not a
    # reserved word, so outside CONNECT BY an unqualified LEVEL may be a real
    # column and must stay quoted (see _ORACLE_PSEUDO_COLUMNS above). A tree
    # that contains a CONNECT BY clause is the one place the reading is
    # unambiguous: `CONNECT BY LEVEL <= n` is the standard calendar/number
    # generator and a quoted "LEVEL" there is ORA-00904.
    if tree.find(exp.Connect) is not None:
        for col in list(tree.find_all(exp.Column)):
            if (
                col.name.upper() == "LEVEL"
                and not col.table
                and isinstance(col.this, exp.Identifier)
                and not col.this.quoted
            ):
                col.replace(exp.var("LEVEL"))

    # DUAL: identify=True quotes the table name as written, so the lowercase
    # `FROM dual` the golden SQL (and models) commonly emit becomes "dual" — a
    # case-sensitive lookup for a table that does not exist (the real one is
    # uppercase SYS.DUAL, visible via a PUBLIC synonym). Oracle answers
    # ORA-00942, which a generic Oracle access classifier can misdiagnose as a
    # missing SELECT grant. Uppercase-DUAL happened to work only
    # because its quoted form matches the real name. Rendering it as a Var
    # (verbatim, unquoted) makes every casing resolve to DUAL.
    #
    # Two shapes are rewritten:
    #   * unqualified and unquoted (`FROM dual`)                  -> FROM DUAL
    #   * qualified by the CONFIGURED schema, quoted or not, any casing
    #     (`orbhrm.DUAL`, `"ORBHRM"."DUAL"`)                      -> FROM DUAL
    # The second one is measured: the DDL shows every table as
    # `schema."TABLE"`, so a model copies that style onto DUAL, the owner
    # canonicalisation in _transpile_to_oracle turns it into "ORBHRM"."DUAL",
    # and no such object exists (DUAL belongs to SYS, reached via a public
    # synonym) -> ORA-00942. That cost a whole golden question.
    # Left alone: an unqualified QUOTED "dual" (a quoted name can only mean a
    # real object of that exact spelling) and any OTHER owner — SYS.DUAL is a
    # legitimate explicit reference, and guessing about foreign owners would
    # silently rewrite a query that may be valid.
    configured = (schema_name or "").strip()
    for tbl in list(tree.find_all(exp.Table)):
        if tbl.name.upper() != "DUAL":
            continue
        owner = tbl.args.get("db")
        if not owner:
            if isinstance(tbl.this, exp.Identifier) and not tbl.this.quoted:
                tbl.set("this", exp.var("DUAL"))
        elif (
            configured
            and owner.name.casefold() == configured.casefold()
            and not tbl.args.get("catalog")
        ):
            tbl.set("db", None)
            tbl.set("this", exp.var("DUAL"))


def _uppercase_unquoted_schema_qualifiers(tree) -> None:
    """
    Upper-case every UNQUOTED schema qualifier (the `orbhrm` of
    `orbhrm."PYEMPMAS"`) before identify=True quotes it. Mutates in place.

    THE BUG. identify=True quotes identifiers in the case they were WRITTEN.
    Oracle folds an unquoted name to upper case, but a quoted one is a
    case-sensitive lookup — so `orbhrm."PYEMPMAS"` became `"orbhrm"."PYEMPMAS"`,
    a schema that does not exist. The resulting ORA-00942 was then reported as
    a missing SELECT grant. MEASURED on the "HR Test DB Dump" registration
    (default_schema stored as lower-case `orbhrm`, so the DDL the model copies
    says `orbhrm."TABLE"`): every query failed, while the same credentials ran
    `SELECT COUNT(*) FROM ORBHRM.PYEMPMAS` without error.

    DELIBERATELY SCHEMA-ONLY. Table and column names keep today's
    quote-as-written behaviour, which exists for schemas whose TABLES really
    are lower case (EKYC's `"account"`, created quoted). Oracle users/schemas
    are upper case unless created quoted, which neither registered schema is,
    and a schema the model wrote QUOTED is left exactly as written.

    WHY IT IS SAFE FOR EVERY OWNER, not only the configured schema. Oracle
    itself folds an UNQUOTED name to upper case, so upper-casing one before
    quoting changes nothing about which object it names — `sys.dual` and
    `hr.x` mean SYS.DUAL and HR.X either way. It only prevents identify=True
    from turning that unquoted name into a case-sensitive quoted one.

    Complements the configured-schema canonicalisation in _transpile_to_oracle,
    which handles the configured owner even when it is QUOTED in the wrong
    case and needs schema_name; this pass needs no configuration, so it also
    covers callers that do not pass one. It runs AFTER
    _unquote_oracle_pseudo_columns, whose DUAL rewrite matches the configured
    owner case-insensitively anyway.
    """
    for tbl in tree.find_all(exp.Table):
        db = tbl.args.get("db")
        if isinstance(db, exp.Identifier) and not db.quoted and db.this:
            tbl.set("db", exp.to_identifier(db.this.upper(), quoted=False))


def _transpile_to_oracle(sql: str, *, schema_name: str | None = None) -> str:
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

        # Parse rather than transpile() in one shot, because the pseudo-column
        # pass below has to run on the AST BETWEEN read and write.
        tree = sqlglot.parse_one(sql, read="oracle")
        if tree is not None:
            # schema_name lets the pass recognise `<configured schema>.DUAL`
            # — it must run BEFORE the owner canonicalisation below, which
            # would otherwise turn it into the non-existent "SCHEMA"."DUAL".
            _unquote_oracle_pseudo_columns(tree, schema_name=schema_name)
            # Metadata scopes may be lowercase (for example orbhrm) while
            # Oracle created the owner with an unquoted CREATE USER statement,
            # which stores it as uppercase ORBHRM. identify=True quotes names
            # exactly as written, so "orbhrm"."PYEMPMAS" targets a different,
            # case-sensitive owner. Canonicalize only the configured owner;
            # preserve unrelated, explicitly qualified schemas.
            configured_schema = (schema_name or "").strip()
            if configured_schema:
                for table in tree.find_all(exp.Table):
                    owner = table.args.get("db")
                    if owner and owner.name.casefold() == configured_schema.casefold():
                        table.set("db", exp.to_identifier(configured_schema.upper()))
            # Every other UNQUOTED owner, and every owner when no schema was
            # configured: upper-case exactly as Oracle would fold it (see the
            # helper's docstring). A quoted owner is left as written.
            _uppercase_unquoted_schema_qualifiers(tree)
            transpiled = tree.sql(
                dialect="oracle",
                pretty=False,
                identify=True,   # force double-quoting of all identifiers
            ).strip()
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
    """
    Runs on a worker thread via asyncio.to_thread — conn/cursor are pyodbc's sync API.

    The rollback in the finally does TWO jobs, and both matter:

    1. WRITE PROTECTION. T-SQL has no `SET TRANSACTION READ ONLY`, and
       `ApplicationIntent=ReadOnly` is NOT a security control — it only
       triggers read-only routing in an Always On availability group, and
       writes still succeed on a standalone instance. Rolling back is the
       only in-process guard available. SQL Server DDL *is* transactional
       (unlike Oracle's), so this covers DROP/TRUNCATE as well as DML.
       It does not stop non-transactional side effects such as xp_cmdshell
       or linked-server calls — for those, the read-only DB user is the
       answer, not this.
    2. CONNECTION HYGIENE. pyodbc defaults autocommit=False, so every
       execute opened an implicit transaction that was never committed or
       rolled back — and _MssqlThreadPool.release puts the connection
       straight back on the idle queue. Every query was leaving an open
       transaction holding locks, indefinitely. asyncpg and oracledb both
       roll back on release; this hand-rolled pool does not, so it has to
       happen here.
    """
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
        try:
            conn.rollback()
        except Exception:
            # A rollback failure means the connection is in a bad state;
            # log it rather than masking the query's own exception.
            logger.warning("MSSQL rollback after query failed", exc_info=True)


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
    # On Python 3.11+ `asyncio.TimeoutError IS TimeoutError` (the same class),
    # and this image pins 3.11 — so the `except TimeoutError` that used to sit
    # here caught the QUERY timeout raised by asyncio.wait_for above and
    # reported it as "Could not get a MSSQL connection from the pool", sending
    # an operator to investigate pool sizing for what was simply a slow query.
    # The `except asyncio.TimeoutError` below it was unreachable dead code for
    # the same reason. One handler now covers both, worded for the real cause.
    except (asyncio.TimeoutError, TimeoutError):
        raise RuntimeError(
            f"Query timed out after {settings.nl_query_statement_timeout_seconds}s. "
            "The statement was still running on the server when the client gave up."
        )
    except Exception as e:
        raise RuntimeError(f"MSSQL SQL execution error: {e}\nSQL that failed:\n{mssql_sql}") from e

    exec_ms = int(time.time() * 1000) - start_ms
    logger.info("MSSQL query done in %dms — %d rows.", exec_ms, result["row_count"])
    return {**result, "exec_ms": exec_ms}

# ─────────────────────────────────────────────────────────────────────────────
# Delta Lakehouse  (Spark Connect)
# ─────────────────────────────────────────────────────────────────────────────
#
# Session handling, time limits and server-side cancellation live in
# drivers/spark_delta_driver.py (this module never opens a session itself).
#
# WRITE PROTECTION: Spark has no read-only transaction, so unlike PostgreSQL
# and Oracle the only guards are the SQL validators upstream and the
# permissions of the Spark Connect server's own user. Do not point this engine
# at tables that server can damage.

def _normalize_sql_for_spark(sql: str) -> str:
    """
    Rewrite foreign syntax (e.g. FETCH FIRST n ROWS ONLY) into Spark SQL.

    A RECOVERY step only, after Spark has rejected the original. Run up front
    it corrupted valid SQL: the generic reader turned DATE_TRUNC('DAY', ts)
    into TRUNC(ts, 'DAY'), which Spark evaluates to NULL — one group instead of
    one per day, with no error.
    """
    try:
        return sqlglot.transpile(sql, read=None, write="spark")[0].strip()
    except Exception as e:
        logger.warning("Spark SQL normalisation failed (%s) — keeping the original.", e)
        return sql


async def _optimize_for_spark(config: dict, sql: str) -> tuple[str, dict[str, str]]:
    """
    KG optimizer hook. Any failure returns the SQL unchanged: an optimization
    must never cost the user an answer.
    """
    from app.modules.nl_query.spark_kg_optimizer import load_row_counts, optimize_sql_for_spark
    try:
        counts = await load_row_counts(config, sql)
        optimized, conf = optimize_sql_for_spark(sql, counts)
    except Exception:
        logger.warning("Spark KG optimizer failed — running the original SQL.", exc_info=True)
        return sql, {}
    meta = conf.pop("_kg_optimizer_meta", None)
    logger.info("Spark KG optimizer: conf=%s meta=%s", conf, meta)
    return optimized, {k: str(v) for k, v in conf.items()}


async def _execute_spark_delta(config: dict, sql: str, max_rows: int) -> dict:
    from app.modules.datasources.drivers.spark_delta_driver import conf_lock, run_query

    sql = sql.rstrip().rstrip(";").rstrip()
    timeout = settings.nl_query_statement_timeout_seconds
    start_ms = int(time.time() * 1000)

    async def _run(statement: str, conf: dict[str, str]) -> tuple[list[str], list[list]]:
        logger.info("Spark SQL to execute:\n%s", statement)
        return await run_query(config, statement, max_rows, timeout=timeout, conf=conf)

    async def _run_with_recovery(statement: str, conf: dict[str, str]) -> tuple[list[str], list[list]]:
        try:
            return await _run(statement, conf)
        except Exception as e:
            # Only a genuine syntax rejection is worth a dialect rewrite.
            if "PARSE_SYNTAX_ERROR" not in str(e) and "ParseException" not in str(e):
                raise
            rewritten = _normalize_sql_for_spark(statement)
            if rewritten == statement:
                raise
            logger.warning("Spark rejected the SQL syntax — retrying with rewritten SQL.")
            return await _run(rewritten, conf)

    try:
        if settings.spark_kg_optimizer_enabled:
            async with conf_lock(config["datasource_id"]):
                optimized, conf = await _optimize_for_spark(config, sql)
                columns, raw = await _run_with_recovery(optimized, conf)
        else:
            columns, raw = await _run_with_recovery(sql, {})
    except (asyncio.TimeoutError, TimeoutError):
        raise RuntimeError(timeout_message(timeout))
    except Exception as e:
        raise RuntimeError(f"Spark SQL execution error: {e}\nSQL that failed:\n{sql}") from e

    # Spark returns `timestamp - timestamp` as a timedelta; seconds are usable
    # in charts and comparisons, "3 days, 1:02:03" is not.
    rows = [_serialise_row([v.total_seconds() if isinstance(v, timedelta) else v for v in r])
            for r in raw]
    exec_ms = int(time.time() * 1000) - start_ms
    logger.info("Spark query done in %dms — %d rows.", exec_ms, len(rows))
    return {"columns": columns, "rows": rows, "row_count": len(rows), "exec_ms": exec_ms}


# ─────────────────────────────────────────────────────────────────────────────
# Row serialisation  (shared by all engines)
# ─────────────────────────────────────────────────────────────────────────────
#
# Every value a query returns flows on to masking, the visualization builder,
# the narrative prompt, the Socket.IO payload, chat_messages (rows as TEXT,
# visualization as JSONB), PDF/Excel exports and the previous-result cache.
# All of those need plain JSON values. A value that is not JSON-serialisable
# does not fail here — it fails much later, at the chat_messages flush, which
# rolls back the whole turn (the user's own question included). That is how
# an Oracle BLOB (`oracledb.AsyncLOB`) surfaced as "Object of type AsyncLOB is
# not JSON serializable" after the answer had already been generated.
#
# So this is the one boundary where every driver type is made safe, and its
# last rule is a whitelist: anything that is not a JSON primitive becomes its
# string form. An unexpected type then degrades to text, never to a crash.

# Shown in place of binary content (photos, signatures, PDFs, uploaded files).
# A chat answer, chart or PDF report cannot display raw bytes meaningfully,
# and shipping megabytes of image data through the pipeline would bloat every
# payload and the narrative prompt for nothing.
BINARY_PLACEHOLDER = "[binary data]"

# Long free text (CLOB remarks, JSON documents, logs) is cut to this many
# characters. One cell of a chat result or a PDF table never needs more, and
# an unbounded value would flow into the narrative prompt and every payload.
MAX_TEXT_CHARS = 4000
_TRUNCATION_MARK = "…"

# Oracle LOB types that hold TEXT (fetched inline as strings, see below).
_ORACLE_TEXT_LOBS = {
    oracledb.DB_TYPE_CLOB: oracledb.DB_TYPE_LONG,
    oracledb.DB_TYPE_NCLOB: oracledb.DB_TYPE_LONG_NVARCHAR,
}


def _oracle_output_type_handler(cursor, metadata):
    """
    python-oracledb output type handler for NL-to-SQL result cursors.

    By default the driver returns CLOB/NCLOB/BLOB/BFILE columns as LOB
    LOCATORS (`oracledb.AsyncLOB`) — a handle to data still on the server that
    needs one more async round trip per value to read, and only while the
    connection is still borrowed.

    - CLOB / NCLOB (text): fetched INLINE as a plain string (LONG /
      LONG NVARCHAR), in the same round trip as the rest of the row. Remarks
      and descriptions then behave like any VARCHAR2 column. The trade-off is
      that the full value is transferred; _serialise_row caps what flows on,
      and the row count is already capped by max_rows.
    - BLOB / BFILE (binary): left as locators on purpose and NEVER read —
      _materialise_oracle_lobs replaces them with BINARY_PLACEHOLDER, so a
      2,000-row query over an employee table never downloads 2,000 photos.

    Returning None keeps the driver's default for every other type.
    """
    fetch_as = _ORACLE_TEXT_LOBS.get(metadata.type_code)
    if fetch_as is not None:
        return cursor.var(fetch_as, arraysize=cursor.arraysize)
    return None


async def _materialise_oracle_lobs(values: list) -> list:
    """
    Resolve any LOB locator left in an Oracle row. Must run while the
    connection that produced the row is still borrowed.

    Binary LOBs become BINARY_PLACEHOLDER without reading a single byte. A
    text LOB only reaches here if the type handler above did not apply (it
    always should); it is read up to the text cap, never in full.
    """
    out: list = []
    for v in values:
        if isinstance(v, (oracledb.AsyncLOB, oracledb.LOB)):
            out.append(await _read_text_lob(v) if v.type in _ORACLE_TEXT_LOBS else BINARY_PLACEHOLDER)
        else:
            out.append(v)
    return out


async def _read_text_lob(lob) -> str:
    try:
        # One extra character, so _cap_text can tell "exactly at the cap"
        # from "longer than the cap" and add the truncation mark.
        text = lob.read(1, MAX_TEXT_CHARS + 1)
        if asyncio.iscoroutine(text):
            text = await text
        return text if isinstance(text, str) else str(text)
    except Exception as exc:
        logger.warning("Could not read an Oracle text LOB (%s) — shown as unavailable.", type(exc).__name__)
        return "[text unavailable]"


def _cap_text(text: str) -> str:
    if len(text) <= MAX_TEXT_CHARS:
        return text
    return text[:MAX_TEXT_CHARS] + _TRUNCATION_MARK


def _bytes_to_text(raw: bytes) -> str:
    """
    Raw bytes (Oracle RAW / LONG RAW, PostgreSQL bytea, MSSQL varbinary) are
    shown as text ONLY when they are genuinely text: valid UTF-8 and made of
    printable characters. The previous rule — "decodes as UTF-8" — let a small
    binary that happened to be valid UTF-8 through as gibberish.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return BINARY_PLACEHOLDER
    if all(ch.isprintable() or ch in "\r\n\t" for ch in text):
        return _cap_text(text)
    return BINARY_PLACEHOLDER


def _serialise_row(values: list) -> list:
    """Convert driver-specific types to JSON-serialisable Python primitives."""
    result = []
    for v in values:
        if v is None:
            result.append(None)
        elif isinstance(v, bool):
            result.append(v)
        elif isinstance(v, Decimal):
            # NaN / Infinity are not valid JSON — PostgreSQL's JSONB rejects
            # them — so they travel as text.
            result.append(float(v) if v.is_finite() else str(v))
        elif isinstance(v, float):
            result.append(v if v == v and v not in (float("inf"), float("-inf")) else str(v))
        elif isinstance(v, int):
            result.append(v)
        elif isinstance(v, str):
            result.append(_cap_text(v))
        elif isinstance(v, (datetime, date)):
            result.append(v.isoformat())
        elif isinstance(v, _uuid_module.UUID):
            result.append(str(v))
        elif isinstance(v, (bytes, bytearray, memoryview)):
            result.append(_bytes_to_text(bytes(v)))
        elif isinstance(v, (oracledb.AsyncLOB, oracledb.LOB)):
            # Defence in depth: _materialise_oracle_lobs normally resolves
            # these first. A locator can no longer be read here (this code is
            # synchronous and may run after the connection was released), so
            # never pass the object itself on.
            result.append(BINARY_PLACEHOLDER)
        elif isinstance(v, (list, tuple)):
            result.append(_serialise_row(list(v)))
        elif isinstance(v, dict):
            result.append({str(k): _serialise_row([val])[0] for k, val in v.items()})
        else:
            # Whitelist, not blacklist: time, timedelta, intervals, driver
            # objects we have never seen — anything else becomes its string
            # form rather than crashing the turn at persistence time.
            result.append(_cap_text(str(v)))
    return result
