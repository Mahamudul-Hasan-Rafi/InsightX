# PURPOSE
# -------
# Implements User Story 107151:
#
#   Permission-Scoped Object Browser
#
# Responsibilities:
#
#   1. Discover all schemas/namespaces visible to the authenticated user
#   2. Enumerate accessible tables and views
#   3. Return object metadata (type, column count, row count)
#   4. Support pagination for large schemas
#   5. Support object search within a schema
#
# DESIGN
# ------
#
# Every supported database engine exposes metadata differently:
#
#   PostgreSQL -> information_schema + pg_catalog
#   Oracle     -> ALL_OBJECTS + ALL_TAB_COLUMNS + ALL_TABLES
#   MSSQL      -> INFORMATION_SCHEMA + sys.partitions
#
# To avoid engine-specific logic leaking into service layers,
# each engine implements the EngineDriver interface.
#
# SECURITY
# --------
#
# Discovery is always permission-scoped.
#
# We never elevate privileges.
#
# Returned objects are only those visible to the authenticated
# database user used during datasource registration.
#
# PERFORMANCE
# -----------
#
# Schema discovery may involve thousands of tables.
#
# Pagination and search endpoints are implemented separately
# to avoid loading large schemas into memory unnecessarily.

import asyncio
import logging
import struct
import sys
from abc import ABC, abstractmethod
from typing import Any

import asyncpg

from app.core.datasource_pool import pool_manager
from app.modules.datasources.drivers.mssql_driver import _get_odbc_driver
from app.modules.datasources.drivers.oracle_driver import _build_connect_string
from app.modules.datasources.drivers.postgres_driver import _build_ssl_context

logger = logging.getLogger(__name__)

_SCHEMA_TIMEOUT = 30

# Per-table ceiling for the Oracle live row-count query below — separate from,
# and much smaller than, _SCHEMA_TIMEOUT (which bounds the WHOLE browse/search
# call). Without this, one huge or unindexed table could burn the entire
# outer timeout counting itself, starving every other table on the same page
# of its count. On a per-table timeout, that one table just keeps its stale
# ALL_TABLES.NUM_ROWS estimate instead of failing the whole request.
_ORACLE_LIVE_COUNT_TIMEOUT = 8

# ---------------------------------------------------------------------------
# Engine Driver Contract
# ---------------------------------------------------------------------------
#
# Every database engine must implement:
#
#   inspect()
#       Full schema discovery
#
#   browse()
#       Paginated schema browsing
#
#   search()
#       Object search within schema
#
# This allows higher layers to remain engine-agnostic.
#
# Example:
#
#   driver.inspect()
#
# works regardless of whether the datasource is:
#
#   PostgreSQL
#   Oracle
#   MSSQL
#
# without any conditional branching.
class EngineDriver(ABC):
    def __init__(self, config: dict):
        self.config = config
        # Injected by app/modules/datasources/service.py's
        # _datasource_runtime_config() — used to key the shared connection
        # pool (app/core/datasource_pool.py) per datasource. May be None for
        # ad-hoc/unregistered configs (e.g. the pre-save connection test
        # path never reaches this class), in which case _connect_pooled()
        # below raises a clear error rather than pooling against a blank key.
        self.datasource_id = config.get("datasource_id")
        self._pool_cm = None   # set by _connect_pooled(), consumed by _release()

    @abstractmethod
    async def inspect(self, schema_name: str | None = None) -> dict:
        """
        Return visible schemas with table/view groups.

        `schema_name=None` (the default): every schema the DB user can see —
        needed by the Schema Discovery tab, which lets a user PICK a schema
        and so must enumerate all of them.

        `schema_name=<name>`: scoped to just that one schema, mirroring the
        WHERE-filter `browse()`/`search()` already use. Callers that only ever
        consume ONE namespace from the result (deviation detection, connection
        preview) should pass this — on Oracle in particular, the unscoped form
        enumerates ALL_OBJECTS across every schema on the instance with a
        correlated column-count subquery per row, which measurably times out
        against a real multi-schema instance (confirmed: >30s against a
        118-table single schema when several dozen other schemas exist on the
        same instance). Still returns the same `{namespaces: [...], summary:
        {...}}` shape either way — just with one namespace instead of many.
        """

    @abstractmethod
    async def browse(self, schema_name: str, offset: int, limit: int) -> dict:
        """Return one page of tables/views for a schema."""

    @abstractmethod
    async def search(self, schema_name: str, search_query: str) -> dict:
        """Return tables/views matching a name search within a schema."""
        
    @abstractmethod
    async def columns(self, schema_name: str, table_name: str) -> list[dict]:
        """
        Return column metadata for a single table.
        Each dict in the returned list contains:
          name           str   — column name
          type           str   — formatted type string, e.g. "NUMBER(18)", "VARCHAR(12)", "DATE"
          nullable       bool  — True if NULL values are allowed
          is_primary_key bool  — True if this column is part of the primary key
          is_foreign_key bool  — True if this column references another table
          fk_table       str|None — target table name (only when is_foreign_key=True)
          fk_column      str|None — target column name (only when is_foreign_key=True)
        """
    @abstractmethod
    async def key_columns(self, schema_name: str) -> dict[tuple[str, str], tuple[bool, bool]]:
        """
        Key roles for EVERY column in a schema, in ONE query:
            {(TABLE_NAME, COLUMN_NAME): (is_primary_key, is_foreign_key)}

        `columns()` already returns these per table, but populating a whole
        schema that way costs one round trip per table (118 on ORBHRM). This
        is the bulk form used to keep column_annotations' key flags current —
        those flags render the PRIMARY KEY / FOREIGN KEY markers in the DDL the
        SQL model reads, and were empty for every column of every datasource
        (0 of 2,975) because nothing but a manual annotation save ever wrote
        them.

        Keys are UPPER-CASED on both sides. Oracle folds unquoted identifiers
        to upper case while PostgreSQL folds to lower and EKYC's Oracle schema
        uses quoted mixed-case names, so the caller matches case-insensitively
        rather than hoping two sources agree.
        """

    @abstractmethod
    async def schema_columns(self, schema_name: str) -> dict[str, list[dict]]:
        """
        Every table/view in ONE schema together with its columns, in ONE query:
            {table_name: [{"name": str, "type": str}, ...]}   (ordinal order)

        This is the bulk form schema-drift detection needs. Calling `inspect()`
        and then `columns()` once per table costs one round trip PER TABLE, and
        each `columns()` call carries four correlated constraint subqueries
        (PK / FK / fk_table / fk_column) that drift detection never reads —
        measured to blow through the browser's 20s request ceiling on a
        239-table Oracle schema. Drift only compares name and type, so this
        deliberately omits the key-role subqueries entirely.

        CONTRACT — the `type` string MUST be byte-identical to what `columns()`
        produces for the same column. `column_annotations.data_type` was
        written from `columns()`; any formatting difference here would report
        every column in the schema as `type_changed`.

        Objects with no visible columns are still returned (with `[]`), so the
        caller can tell "table exists, columns not visible" apart from "table
        does not exist" — conflating the two would mass-report dropped columns.
        Object set matches `inspect()` for the same schema.
        """

    async def column_comments(self, schema_name: str) -> dict[str, dict[str, str]]:
        """
        DDL column comments for one schema, in ONE query:
            {table_name: {column_name: comment}}

        Only non-blank comments are returned; a table with no commented column
        is simply absent. Names come back exactly as the data dictionary stores
        them (Oracle folds unquoted identifiers to upper case), so callers match
        them against live column names, not against user-typed casing.

        Used by the annotation "Import from column comments" flow, which copies
        a database's own documentation into column annotations. Deliberately
        NOT abstract: every real driver implements it, and a test double that
        only fakes the drift methods should not have to.
        """
        raise NotImplementedError(f"{type(self).__name__} cannot read column comments")

    @abstractmethod
    async def discover_relationships(self, schema_name: str) -> list[dict]:
        """
        Discover all FK relationships defined in the schema.
        Each dict: {from_table, from_column, to_table, to_column}
        relationship_type is always 'many-to-one' (FK semantics).
        """

    # ── Pooling helpers shared by PostgresDriver and OracleDriver ──────────
    # (MSSQLDriver runs its DB-API calls on a worker thread via
    # asyncio.to_thread and is intentionally left on its own per-call
    # connect/close for now — see the note above MSSQLDriver below.)
    #
    # Every inspect/browse/search/columns/discover_relationships method
    # below is UNCHANGED in structure from the pre-pooling version — each
    # still does `conn = await self._connect()` then `finally: await
    # self._release()` (previously `_close_async(conn)`). Only what those
    # two calls DO changed: instead of opening/closing a fresh connection
    # every time, they borrow from and return to the shared per-datasource
    # pool (app/core/datasource_pool.py).
    async def _connect_pooled(self) -> Any:
        if not self.datasource_id:
            raise ValueError(
                "Schema inspection requires config['datasource_id'] for "
                "connection pooling — build config via "
                "app.modules.datasources.service._datasource_runtime_config()."
            )
        self._pool_cm = pool_manager.connection(self.datasource_id, self.config)
        return await self._pool_cm.__aenter__()

    async def _release(self) -> None:
        """
        Releases the connection _connect_pooled() borrowed, back to the pool.

        Manually forwards the CURRENTLY-HANDLED exception (if any — this is
        exactly what sys.exc_info() reports when called from inside a
        `finally:` block following a `try:` that raised) to the pool
        manager's __aexit__. That's what lets
        DatasourcePoolManager.connection() correctly tell "this borrow ended
        in an error" and discard a broken connection instead of silently
        returning it to circulation — the same thing a plain `async with
        pool_manager.connection(...) as conn:` block would do automatically,
        reproduced manually here so the existing try/finally method bodies
        below don't each need to be reindented into `async with` blocks.
        """
        if self._pool_cm is None:
            return
        exc_type, exc_val, exc_tb = sys.exc_info()
        cm, self._pool_cm = self._pool_cm, None
        await cm.__aexit__(exc_type, exc_val, exc_tb)

# ---------------------------------------------------------------------------
# PostgreSQL Metadata Driver
# ---------------------------------------------------------------------------
#
# PostgreSQL hierarchy:
#
#   Server
#     └── Database
#           ├── Schema
#           │     ├── Tables
#           │     └── Views
#
# A datasource connection targets exactly ONE database.
#
# Discovery is therefore limited to schemas inside the
# selected PostgreSQL database.
#
# Metadata Sources:
#
#   information_schema.tables
#   information_schema.columns
#   pg_stat_user_tables
#
# System schemas are excluded:
#
#   information_schema
#   pg_catalog
#   pg_toast
#   pg_*
class PostgresDriver(EngineDriver):
    async def _connect(self) -> asyncpg.Connection:
        return await self._connect_pooled()
    
    # Retrieve all visible user schemas, tables, and views.
    # Column counts are computed using information_schema.columns.
    # Only permission-visible objects are returned.
    # PostgreSQL automatically hides objects the current user cannot access.
    async def inspect(self, schema_name: str | None = None) -> dict:
        conn = await self._connect()
        try:
            # Same system-schema exclusion either way; scoping to one schema
            # (when given) is an ADDITIONAL filter, not a replacement — see
            # the ABC docstring for why an unscoped call must stay supported.
            if schema_name is not None:
                rows = await conn.fetch("""
                    SELECT
                        t.table_schema,
                        t.table_name,
                        t.table_type,
                        COUNT(c.column_name)::int AS column_count
                    FROM information_schema.tables t
                    LEFT JOIN information_schema.columns c
                           ON c.table_schema = t.table_schema
                          AND c.table_name   = t.table_name
                    WHERE t.table_schema = $1
                    GROUP BY t.table_schema, t.table_name, t.table_type
                    ORDER BY t.table_schema, t.table_name
                """, schema_name)
            else:
                rows = await conn.fetch("""
                    SELECT
                        t.table_schema,
                        t.table_name,
                        t.table_type,
                        COUNT(c.column_name)::int AS column_count
                    FROM information_schema.tables t
                    LEFT JOIN information_schema.columns c
                           ON c.table_schema = t.table_schema
                          AND c.table_name   = t.table_name
                    WHERE t.table_schema NOT IN ('information_schema', 'pg_catalog', 'pg_toast')
                      AND t.table_schema NOT LIKE 'pg_%'
                    GROUP BY t.table_schema, t.table_name, t.table_type
                    ORDER BY t.table_schema, t.table_name
                """)
            return _build_result(
                rows,
                schema_col="table_schema",
                name_col="table_name",
                type_col="table_type",
                count_col="column_count",
            )
        finally:
            await self._release()

    async def browse(self, schema_name: str, offset: int, limit: int) -> dict:
        conn = await self._connect()
        try:
            count_row = await conn.fetchrow("""
                SELECT
                    SUM(CASE WHEN table_type = 'BASE TABLE' THEN 1 ELSE 0 END)::int AS total_tables,
                    SUM(CASE WHEN table_type = 'VIEW'       THEN 1 ELSE 0 END)::int AS total_views
                FROM information_schema.tables
                WHERE table_schema = $1
            """, schema_name)

            rows = await conn.fetch("""
                SELECT
                    t.table_name,
                    t.table_type,
                    COUNT(c.column_name)::int AS column_count,
                    COALESCE(s.n_live_tup, 0)::int AS row_count
                FROM information_schema.tables t
                LEFT JOIN information_schema.columns c
                       ON c.table_schema = t.table_schema
                      AND c.table_name   = t.table_name
                LEFT JOIN pg_stat_user_tables s
                       ON s.schemaname = t.table_schema
                      AND s.relname = t.table_name
                WHERE t.table_schema = $1
                GROUP BY t.table_name, t.table_type, s.n_live_tup
                ORDER BY
                    CASE WHEN t.table_type = 'BASE TABLE' THEN 0 ELSE 1 END,
                    t.table_name
                LIMIT $2 OFFSET $3
            """, schema_name, limit, offset)

            objects = [_postgres_object(row) for row in rows]
            return _build_browse_result(
                objects,
                int(count_row["total_tables"] or 0),
                int(count_row["total_views"] or 0),
                offset,
                limit,
            )
        finally:
            await self._release()

    async def search(self, schema_name: str, search_query: str) -> dict:
        conn = await self._connect()
        try:
            rows = await conn.fetch("""
                SELECT
                    t.table_name,
                    t.table_type,
                    COUNT(c.column_name)::int AS column_count,
                    COALESCE(s.n_live_tup, 0)::int AS row_count
                FROM information_schema.tables t
                LEFT JOIN information_schema.columns c
                       ON c.table_schema = t.table_schema
                      AND c.table_name   = t.table_name
                LEFT JOIN pg_stat_user_tables s
                       ON s.schemaname = t.table_schema
                      AND s.relname = t.table_name
                WHERE t.table_schema = $1
                  AND LOWER(t.table_name) LIKE LOWER($2)
                GROUP BY t.table_name, t.table_type, s.n_live_tup
                ORDER BY
                    CASE WHEN t.table_type = 'BASE TABLE' THEN 0 ELSE 1 END,
                    t.table_name
            """, schema_name, f"%{search_query}%")

            objects = [_postgres_object(row) for row in rows]
            return {"objects": objects, "total": len(objects)}
        finally:
            await self._release()
    
    async def columns(self, schema_name: str, table_name: str) -> list[dict]:
        conn = await self._connect()
        try:
            rows = await conn.fetch("""
                SELECT
                    c.column_name AS name,
                    CASE
                        WHEN c.data_type = 'character varying'
                            THEN 'VARCHAR(' || COALESCE(c.character_maximum_length::text, '') || ')'
                        WHEN c.data_type = 'character'
                            THEN 'CHAR(' || COALESCE(c.character_maximum_length::text, '') || ')'
                        WHEN c.data_type IN ('numeric', 'decimal')
                            THEN UPPER(c.data_type)
                              || '(' || COALESCE(c.numeric_precision::text, '')
                              || CASE WHEN c.numeric_scale IS NOT NULL
                                     THEN ',' || c.numeric_scale::text ELSE '' END
                              || ')'
                        WHEN c.data_type = 'integer'     THEN 'INTEGER'
                        WHEN c.data_type = 'bigint'      THEN 'BIGINT'
                        WHEN c.data_type = 'smallint'    THEN 'SMALLINT'
                        WHEN c.data_type = 'real'        THEN 'REAL'
                        WHEN c.data_type = 'double precision' THEN 'DOUBLE PRECISION'
                        WHEN c.data_type = 'boolean'     THEN 'BOOLEAN'
                        WHEN c.data_type = 'text'        THEN 'TEXT'
                        WHEN c.data_type = 'date'        THEN 'DATE'
                        WHEN c.data_type = 'timestamp without time zone' THEN 'TIMESTAMP'
                        WHEN c.data_type = 'timestamp with time zone'    THEN 'TIMESTAMPTZ'
                        WHEN c.data_type = 'uuid'        THEN 'UUID'
                        WHEN c.data_type = 'jsonb'       THEN 'JSONB'
                        WHEN c.data_type = 'json'        THEN 'JSON'
                        ELSE UPPER(c.data_type)
                    END AS type,
                    (c.is_nullable = 'YES') AS nullable,
                    EXISTS (
                        SELECT 1
                        FROM information_schema.table_constraints tc
                        JOIN information_schema.key_column_usage kcu
                          ON kcu.constraint_name = tc.constraint_name
                         AND kcu.table_schema    = tc.table_schema
                         AND kcu.table_name      = tc.table_name
                        WHERE tc.constraint_type = 'PRIMARY KEY'
                          AND tc.table_schema    = $1
                          AND tc.table_name      = $2
                          AND kcu.column_name    = c.column_name
                    ) AS is_primary_key,
                    EXISTS (
                        SELECT 1
                        FROM information_schema.key_column_usage kcu
                        JOIN information_schema.table_constraints tc
                          ON tc.constraint_name = kcu.constraint_name
                         AND tc.table_schema    = kcu.table_schema
                        WHERE tc.constraint_type = 'FOREIGN KEY'
                          AND kcu.table_schema   = $1
                          AND kcu.table_name     = $2
                          AND kcu.column_name    = c.column_name
                    ) AS is_foreign_key,
                    (
                        SELECT ccu.table_name
                        FROM information_schema.key_column_usage kcu
                        JOIN information_schema.table_constraints tc
                          ON tc.constraint_name = kcu.constraint_name
                         AND tc.table_schema    = kcu.table_schema
                        JOIN information_schema.constraint_column_usage ccu
                          ON ccu.constraint_name = tc.constraint_name
                         AND ccu.table_schema    = tc.table_schema
                        WHERE tc.constraint_type = 'FOREIGN KEY'
                          AND kcu.table_schema   = $1
                          AND kcu.table_name     = $2
                          AND kcu.column_name    = c.column_name
                        LIMIT 1
                    ) AS fk_table,
                    (
                        SELECT ccu.column_name
                        FROM information_schema.key_column_usage kcu
                        JOIN information_schema.table_constraints tc
                          ON tc.constraint_name = kcu.constraint_name
                         AND tc.table_schema    = kcu.table_schema
                        JOIN information_schema.constraint_column_usage ccu
                          ON ccu.constraint_name = tc.constraint_name
                         AND ccu.table_schema    = tc.table_schema
                        WHERE tc.constraint_type = 'FOREIGN KEY'
                          AND kcu.table_schema   = $1
                          AND kcu.table_name     = $2
                          AND kcu.column_name    = c.column_name
                        LIMIT 1
                    ) AS fk_column
                FROM information_schema.columns c
                WHERE c.table_schema = $1
                  AND c.table_name   = $2
                ORDER BY c.ordinal_position
            """, schema_name, table_name)

            return [
                {
                    "name":           row["name"],
                    "type":           row["type"],
                    "nullable":       bool(row["nullable"]),
                    "is_primary_key": bool(row["is_primary_key"]),
                    "is_foreign_key": bool(row["is_foreign_key"]),
                    "fk_table":       row["fk_table"],
                    "fk_column":      row["fk_column"],
                }
                for row in rows
            ]
        finally:
            await self._release()

    async def schema_columns(self, schema_name: str) -> dict[str, list[dict]]:
        conn = await self._connect()
        try:
            # tables LEFT JOIN columns: one pass over the schema, and a table
            # with no visible columns still appears (column_name IS NULL).
            # The `type` CASE is a verbatim copy of columns() — see the ABC
            # docstring for why it must not drift from it.
            rows = await conn.fetch("""
                SELECT
                    t.table_name AS table_name,
                    c.column_name AS name,
                    CASE
                        WHEN c.data_type = 'character varying'
                            THEN 'VARCHAR(' || COALESCE(c.character_maximum_length::text, '') || ')'
                        WHEN c.data_type = 'character'
                            THEN 'CHAR(' || COALESCE(c.character_maximum_length::text, '') || ')'
                        WHEN c.data_type IN ('numeric', 'decimal')
                            THEN UPPER(c.data_type)
                              || '(' || COALESCE(c.numeric_precision::text, '')
                              || CASE WHEN c.numeric_scale IS NOT NULL
                                     THEN ',' || c.numeric_scale::text ELSE '' END
                              || ')'
                        WHEN c.data_type = 'integer'     THEN 'INTEGER'
                        WHEN c.data_type = 'bigint'      THEN 'BIGINT'
                        WHEN c.data_type = 'smallint'    THEN 'SMALLINT'
                        WHEN c.data_type = 'real'        THEN 'REAL'
                        WHEN c.data_type = 'double precision' THEN 'DOUBLE PRECISION'
                        WHEN c.data_type = 'boolean'     THEN 'BOOLEAN'
                        WHEN c.data_type = 'text'        THEN 'TEXT'
                        WHEN c.data_type = 'date'        THEN 'DATE'
                        WHEN c.data_type = 'timestamp without time zone' THEN 'TIMESTAMP'
                        WHEN c.data_type = 'timestamp with time zone'    THEN 'TIMESTAMPTZ'
                        WHEN c.data_type = 'uuid'        THEN 'UUID'
                        WHEN c.data_type = 'jsonb'       THEN 'JSONB'
                        WHEN c.data_type = 'json'        THEN 'JSON'
                        ELSE UPPER(c.data_type)
                    END AS type
                FROM information_schema.tables t
                LEFT JOIN information_schema.columns c
                       ON c.table_schema = t.table_schema
                      AND c.table_name   = t.table_name
                WHERE t.table_schema = $1
                ORDER BY t.table_name, c.ordinal_position
            """, schema_name)
            return _group_schema_columns(
                (r["table_name"], r["name"], r["type"]) for r in rows
            )
        finally:
            await self._release()

    async def column_comments(self, schema_name: str) -> dict[str, dict[str, str]]:
        conn = await self._connect()
        try:
            # pg_catalog rather than information_schema: comments live in
            # pg_description, reached through col_description(). attnum > 0
            # skips system columns (ctid, xmin …) and attisdropped skips the
            # ghosts a DROP COLUMN leaves behind in pg_attribute. relkind covers
            # tables, partitioned tables, views, materialized and foreign tables
            # — the same objects a user can browse and annotate.
            rows = await conn.fetch("""
                SELECT
                    c.relname AS table_name,
                    a.attname AS column_name,
                    col_description(c.oid, a.attnum) AS comment
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_attribute a ON a.attrelid = c.oid
                WHERE n.nspname = $1
                  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                  AND col_description(c.oid, a.attnum) IS NOT NULL
                ORDER BY c.relname, a.attnum
            """, schema_name)
            return _group_column_comments(
                (r["table_name"], r["column_name"], r["comment"]) for r in rows
            )
        finally:
            await self._release()

    async def key_columns(self, schema_name: str) -> dict[tuple[str, str], tuple[bool, bool]]:
        conn = await self._connect()
        try:
            # pg_constraint rather than information_schema: conkey gives the
            # constrained columns directly, so one row per (table, column)
            # covers both roles without a join per constraint type.
            rows = await conn.fetch("""
                SELECT
                    cls.relname AS table_name,
                    att.attname AS column_name,
                    bool_or(con.contype = 'p') AS is_primary_key,
                    bool_or(con.contype = 'f') AS is_foreign_key
                FROM pg_constraint con
                JOIN pg_class     cls ON cls.oid = con.conrelid
                JOIN pg_namespace nsp ON nsp.oid = cls.relnamespace
                JOIN LATERAL unnest(con.conkey) AS k(attnum) ON TRUE
                JOIN pg_attribute att ON att.attrelid = cls.oid AND att.attnum = k.attnum
                WHERE nsp.nspname = $1
                  AND con.contype IN ('p', 'f')
                GROUP BY cls.relname, att.attname
            """, schema_name)
            return {
                (str(r["table_name"]).upper(), str(r["column_name"]).upper()):
                    (bool(r["is_primary_key"]), bool(r["is_foreign_key"]))
                for r in rows
            }
        finally:
            await self._release()

    async def discover_relationships(self, schema_name: str) -> list[dict]:
        conn = await self._connect()
        try:
            rows = await conn.fetch("""
                SELECT
                    kcu.table_name  AS from_table,
                    kcu.column_name AS from_column,
                    ccu.table_name  AS to_table,
                    ccu.column_name AS to_column
                FROM information_schema.referential_constraints rc
                JOIN information_schema.key_column_usage kcu
                  ON kcu.constraint_name   = rc.constraint_name
                 AND kcu.constraint_schema = rc.constraint_schema
                JOIN information_schema.constraint_column_usage ccu
                  ON ccu.constraint_name   = rc.unique_constraint_name
                 AND ccu.constraint_schema = rc.unique_constraint_schema
                WHERE rc.constraint_schema = $1
                ORDER BY kcu.table_name, kcu.column_name
            """, schema_name)
            return [
                {
                    "from_table":  row["from_table"],
                    "from_column": row["from_column"],
                    "to_table":    row["to_table"],
                    "to_column":   row["to_column"],
                }
                for row in rows
            ]
        finally:
            await self._release()

# ---------------------------------------------------------------------------
# Oracle Metadata Driver
# ---------------------------------------------------------------------------
#
# Oracle differs significantly from PostgreSQL:
#
#   Oracle Database
#       ├── Schema A
#       ├── Schema B
#       ├── Schema C
#
# Oracle schemas are typically user-owned namespaces.
#
# A single Oracle connection may expose many schemas.
#
# Metadata Sources:
#
#   ALL_OBJECTS
#   ALL_TABLES
#   ALL_TAB_COLUMNS
#
# ALL_* catalog views automatically enforce permission-scoped
# visibility and therefore satisfy User Story 107151.
class OracleDriver(EngineDriver):
    async def _connect(self):
        return await self._connect_pooled()

    async def inspect(self, schema_name: str | None = None) -> dict:
        conn = await self._connect()
        try:
            cursor = conn.cursor()
            try:
                # See the ABC docstring. Unscoped, this enumerates
                # ALL_OBJECTS across EVERY schema the DB user can see, each
                # row paying for a correlated ALL_TAB_COLUMNS COUNT(*) — on an
                # instance backing many schemas (an ERP/HR-suite install is
                # the common case), that is what timed out past 30s and left
                # deviation-detection unusable for a single-schema caller.
                if schema_name is not None:
                    await cursor.execute("""
                        SELECT
                            ao.owner AS schema_name,
                            ao.object_name,
                            ao.object_type,
                            NVL(
                                (SELECT COUNT(*) FROM all_tab_columns atc
                                 WHERE atc.owner = ao.owner AND atc.table_name = ao.object_name),
                                0
                            ) AS column_count
                        FROM all_objects ao
                        WHERE ao.owner = UPPER(:schema_name)
                          AND ao.object_type IN ('TABLE', 'VIEW')
                        ORDER BY ao.owner, ao.object_name
                    """, schema_name=schema_name)
                else:
                    await cursor.execute("""
                        SELECT
                            ao.owner AS schema_name,
                            ao.object_name,
                            ao.object_type,
                            NVL(
                                (SELECT COUNT(*) FROM all_tab_columns atc
                                 WHERE atc.owner = ao.owner AND atc.table_name = ao.object_name),
                                0
                            ) AS column_count
                        FROM all_objects ao
                        WHERE ao.object_type IN ('TABLE', 'VIEW')
                        ORDER BY ao.owner, ao.object_name
                    """)
                rows = await cursor.fetchall()
                col_names = [d[0].lower() for d in cursor.description]
                rows_as_dicts = [dict(zip(col_names, row)) for row in rows]
            finally:
                cursor.close()

            return _build_result(
                rows_as_dicts,
                schema_col="schema_name",
                name_col="object_name",
                type_col="object_type",
                count_col="column_count",
            )
        finally:
            await self._release()

    async def browse(self, schema_name: str, offset: int, limit: int) -> dict:
        conn = await self._connect()
        try:
            cursor = conn.cursor()
            try:
                await cursor.execute("""
                    SELECT
                        SUM(CASE WHEN object_type = 'TABLE' THEN 1 ELSE 0 END) AS total_tables,
                        SUM(CASE WHEN object_type = 'VIEW'  THEN 1 ELSE 0 END) AS total_views
                    FROM all_objects
                    WHERE owner = UPPER(:schema_name)
                      AND object_type IN ('TABLE', 'VIEW')
                """, schema_name=schema_name)
                total_row = await cursor.fetchone()

                await cursor.execute("""
                    SELECT
                        ao.object_name,
                        ao.object_type,
                        NVL(
                            (SELECT COUNT(*) FROM all_tab_columns atc
                             WHERE atc.owner = ao.owner AND atc.table_name = ao.object_name),
                            0
                        ) AS column_count,
                        NVL(
                            (SELECT num_rows FROM all_tables at
                             WHERE at.owner = ao.owner AND at.table_name = ao.object_name),
                            0
                        ) AS row_count
                    FROM all_objects ao
                    WHERE ao.owner = UPPER(:schema_name)
                      AND ao.object_type IN ('TABLE', 'VIEW')
                    ORDER BY
                        CASE WHEN ao.object_type = 'TABLE' THEN 0 ELSE 1 END,
                        ao.object_name
                    OFFSET :offset ROWS FETCH NEXT :limit ROWS ONLY
                """, schema_name=schema_name, offset=offset, limit=limit)
                rows = await cursor.fetchall()
            finally:
                cursor.close()

            objects = [_oracle_object(row) for row in rows]
            # See _live_oracle_row_counts' docstring: ALL_TABLES.NUM_ROWS can
            # be arbitrarily stale, so this replaces it per table with a live
            # count. Bounded to this one already-paginated page (<= `limit`,
            # itself capped at 200 by the router), so this adds at most that
            # many extra round trips, each independently timeout-guarded.
            await _live_oracle_row_counts(conn, schema_name, objects)
            return _build_browse_result(
                objects,
                int(total_row[0] or 0),
                int(total_row[1] or 0),
                offset,
                limit,
            )
        finally:
            await self._release()

    async def search(self, schema_name: str, search_query: str) -> dict:
        conn = await self._connect()
        try:
            cursor = conn.cursor()
            try:
                await cursor.execute("""
                    SELECT
                        ao.object_name,
                        ao.object_type,
                        NVL(
                            (SELECT COUNT(*) FROM all_tab_columns atc
                             WHERE atc.owner = ao.owner AND atc.table_name = ao.object_name),
                            0
                        ) AS column_count,
                        NVL(
                            (SELECT num_rows FROM all_tables at
                             WHERE at.owner = ao.owner AND at.table_name = ao.object_name),
                            0
                        ) AS row_count
                    FROM all_objects ao
                    WHERE ao.owner = UPPER(:schema_name)
                      AND ao.object_type IN ('TABLE', 'VIEW')
                      AND LOWER(ao.object_name) LIKE LOWER(:search_query)
                    ORDER BY
                        CASE WHEN ao.object_type = 'TABLE' THEN 0 ELSE 1 END,
                        ao.object_name
                """, schema_name=schema_name, search_query=f"%{search_query}%")
                rows = await cursor.fetchall()
            finally:
                cursor.close()

            objects = [_oracle_object(row) for row in rows]
            # Same fix as browse() — see _live_oracle_row_counts' docstring.
            await _live_oracle_row_counts(conn, schema_name, objects)
            return {"objects": objects, "total": len(objects)}
        finally:
            await self._release()
    
    async def columns(self, schema_name: str, table_name: str) -> list[dict]:
        conn = await self._connect()
        try:
            cursor = conn.cursor()
            try:
                await cursor.execute("""
                    SELECT
                        atc.column_name AS name,
                        CASE
                            WHEN atc.data_type = 'NUMBER' AND atc.data_precision IS NOT NULL
                                THEN 'NUMBER(' || atc.data_precision
                                  || CASE WHEN atc.data_scale IS NOT NULL AND atc.data_scale != 0
                                          THEN ',' || atc.data_scale ELSE '' END
                                  || ')'
                            WHEN atc.data_type = 'NUMBER' THEN 'NUMBER'
                            WHEN atc.data_type IN ('VARCHAR2','NVARCHAR2','CHAR','NCHAR')
                                THEN atc.data_type || '(' || atc.char_length || ')'
                            ELSE atc.data_type
                        END AS type,
                        CASE atc.nullable WHEN 'Y' THEN 1 ELSE 0 END AS nullable,
                        (SELECT COUNT(*)
                         FROM all_cons_columns acc
                         JOIN all_constraints ac
                           ON ac.constraint_name = acc.constraint_name
                          AND ac.owner           = acc.owner
                         WHERE ac.constraint_type = 'P'
                           AND acc.owner          = UPPER(:schema_name)
                           AND acc.table_name      = :table_name
                           AND acc.column_name     = atc.column_name
                        ) AS is_primary_key,
                        (SELECT COUNT(*)
                         FROM all_cons_columns acc
                         JOIN all_constraints ac
                           ON ac.constraint_name = acc.constraint_name
                          AND ac.owner           = acc.owner
                         WHERE ac.constraint_type = 'R'
                           AND acc.owner          = UPPER(:schema_name)
                           AND acc.table_name      = :table_name
                           AND acc.column_name     = atc.column_name
                        ) AS is_foreign_key,
                        (SELECT ac2.table_name
                         FROM all_cons_columns acc
                         JOIN all_constraints ac
                           ON ac.constraint_name = acc.constraint_name
                          AND ac.owner           = acc.owner
                         JOIN all_cons_columns ac2
                           ON ac2.constraint_name = ac.r_constraint_name
                          AND ac2.owner           = ac.r_owner
                          AND ac2.position        = acc.position
                         WHERE ac.constraint_type = 'R'
                           AND acc.owner          = UPPER(:schema_name)
                           AND acc.table_name      = :table_name
                           AND acc.column_name     = atc.column_name
                           AND ROWNUM = 1
                        ) AS fk_table,
                        (SELECT ac2.column_name
                         FROM all_cons_columns acc
                         JOIN all_constraints ac
                           ON ac.constraint_name = acc.constraint_name
                          AND ac.owner           = acc.owner
                         JOIN all_cons_columns ac2
                           ON ac2.constraint_name = ac.r_constraint_name
                          AND ac2.owner           = ac.r_owner
                          AND ac2.position        = acc.position
                         WHERE ac.constraint_type = 'R'
                           AND acc.owner          = UPPER(:schema_name)
                           AND acc.table_name      = :table_name
                           AND acc.column_name     = atc.column_name
                           AND ROWNUM = 1
                        ) AS fk_column
                    FROM all_tab_columns atc
                    WHERE atc.owner      = UPPER(:schema_name)
                      AND atc.table_name = :table_name
                    ORDER BY atc.column_id
                """, schema_name=schema_name, table_name=table_name)
                rows = await cursor.fetchall()
                col_names = [d[0].lower() for d in cursor.description]
                rows_as_dicts = [dict(zip(col_names, row)) for row in rows]
            finally:
                cursor.close()

            return [
                {
                    "name":           str(r["name"]),
                    "type":           str(r["type"]),
                    "nullable":       bool(r["nullable"]),
                    "is_primary_key": bool(r["is_primary_key"]),
                    "is_foreign_key": bool(r["is_foreign_key"]),
                    "fk_table":       r.get("fk_table"),
                    "fk_column":      r.get("fk_column"),
                }
                for r in rows_as_dicts
            ]
        finally:
            await self._release()

    async def schema_columns(self, schema_name: str) -> dict[str, list[dict]]:
        conn = await self._connect()
        try:
            cursor = conn.cursor()
            try:
                # One pass: ALL_OBJECTS (the same TABLE/VIEW set inspect()
                # lists) LEFT JOIN ALL_TAB_COLUMNS. This also replaces
                # inspect()'s correlated per-row column COUNT(*), which was
                # the other half of drift detection's runtime. The `type`
                # CASE is a verbatim copy of columns() — see the ABC
                # docstring for why it must not drift from it.
                #
                # Rows per owner are in the low thousands, so fetch in big
                # batches rather than the driver default of 100 per round trip.
                cursor.arraysize = 2000
                await cursor.execute("""
                    SELECT
                        ao.object_name AS table_name,
                        atc.column_name AS name,
                        CASE
                            WHEN atc.data_type = 'NUMBER' AND atc.data_precision IS NOT NULL
                                THEN 'NUMBER(' || atc.data_precision
                                  || CASE WHEN atc.data_scale IS NOT NULL AND atc.data_scale != 0
                                          THEN ',' || atc.data_scale ELSE '' END
                                  || ')'
                            WHEN atc.data_type = 'NUMBER' THEN 'NUMBER'
                            WHEN atc.data_type IN ('VARCHAR2','NVARCHAR2','CHAR','NCHAR')
                                THEN atc.data_type || '(' || atc.char_length || ')'
                            ELSE atc.data_type
                        END AS type
                    FROM all_objects ao
                    LEFT JOIN all_tab_columns atc
                           ON atc.owner      = ao.owner
                          AND atc.table_name = ao.object_name
                    WHERE ao.owner       = UPPER(:schema_name)
                      AND ao.object_type IN ('TABLE', 'VIEW')
                    ORDER BY ao.object_name, atc.column_id
                """, schema_name=schema_name)
                rows = await cursor.fetchall()
            finally:
                cursor.close()
            return _group_schema_columns((r[0], r[1], r[2]) for r in rows)
        finally:
            await self._release()

    async def column_comments(self, schema_name: str) -> dict[str, dict[str, str]]:
        conn = await self._connect()
        try:
            cursor = conn.cursor()
            try:
                # ALL_COL_COMMENTS covers tables AND views (COMMENT ON COLUMN
                # works on both). Owner is folded with UPPER() exactly like
                # columns()/schema_columns(), so a schema registered as
                # "orbhrm" still reads ORBHRM's dictionary. Comments are
                # VARCHAR2(4000), so no LOB handling is needed.
                cursor.arraysize = 2000
                await cursor.execute("""
                    SELECT table_name, column_name, comments
                    FROM all_col_comments
                    WHERE owner = UPPER(:schema_name)
                      AND comments IS NOT NULL
                    ORDER BY table_name, column_name
                """, schema_name=schema_name)
                rows = await cursor.fetchall()
            finally:
                cursor.close()
            return _group_column_comments((r[0], r[1], r[2]) for r in rows)
        finally:
            await self._release()

    async def key_columns(self, schema_name: str) -> dict[tuple[str, str], tuple[bool, bool]]:
        conn = await self._connect()
        try:
            cursor = conn.cursor()
            try:
                # 'P' = primary key, 'R' = referential (foreign key). One row
                # per (table, column) regardless of how many constraints it
                # takes part in — a column can be both, e.g. a child table
                # whose PK is also an FK to its parent.
                await cursor.execute("""
                    SELECT
                        acc.table_name  AS table_name,
                        acc.column_name AS column_name,
                        MAX(CASE WHEN ac.constraint_type = 'P' THEN 1 ELSE 0 END) AS is_primary_key,
                        MAX(CASE WHEN ac.constraint_type = 'R' THEN 1 ELSE 0 END) AS is_foreign_key
                    FROM all_cons_columns acc
                    JOIN all_constraints ac
                      ON ac.constraint_name = acc.constraint_name
                     AND ac.owner           = acc.owner
                    WHERE acc.owner = UPPER(:schema_name)
                      AND ac.constraint_type IN ('P', 'R')
                    GROUP BY acc.table_name, acc.column_name
                """, schema_name=schema_name)
                rows = await cursor.fetchall()
            finally:
                cursor.close()
            return {
                (str(t).upper(), str(c).upper()): (bool(pk), bool(fk))
                for t, c, pk, fk in rows
            }
        finally:
            await self._release()

    async def discover_relationships(self, schema_name: str) -> list[dict]:
        conn = await self._connect()
        try:
            cursor = conn.cursor()
            try:
                await cursor.execute("""
                    SELECT
                        fk_cols.table_name  AS from_table,
                        fk_cols.column_name AS from_column,
                        pk_cols.table_name  AS to_table,
                        pk_cols.column_name AS to_column
                    FROM all_constraints fk
                    JOIN all_cons_columns fk_cols
                      ON fk_cols.constraint_name = fk.constraint_name
                     AND fk_cols.owner           = fk.owner
                    JOIN all_constraints pk
                      ON pk.constraint_name = fk.r_constraint_name
                     AND pk.owner           = fk.r_owner
                    JOIN all_cons_columns pk_cols
                      ON pk_cols.constraint_name = pk.constraint_name
                     AND pk_cols.owner           = pk.owner
                     AND pk_cols.position        = fk_cols.position
                    WHERE fk.constraint_type = 'R'
                      AND fk.owner           = UPPER(:schema_name)
                    ORDER BY fk_cols.table_name, fk_cols.column_name
                """, schema_name=schema_name)
                rows = await cursor.fetchall()
                col_names = [d[0].lower() for d in cursor.description]
                rows_as_dicts = [dict(zip(col_names, row)) for row in rows]
            finally:
                cursor.close()
            return [
                {
                    "from_table":  str(r["from_table"]),
                    "from_column": str(r["from_column"]),
                    "to_table":    str(r["to_table"]),
                    "to_column":   str(r["to_column"]),
                }
                for r in rows_as_dicts
            ]
        finally:
            await self._release()

# ---------------------------------------------------------------------------
# Microsoft SQL Server Metadata Driver
# ---------------------------------------------------------------------------
#
# pyodbc is synchronous.
#
# Running pyodbc directly inside async FastAPI endpoints
# would block the event loop.
#
# To preserve async API responsiveness, all MSSQL work is
# executed inside worker threads via:
#
#     asyncio.to_thread(...)
#
# Metadata Sources:
#
#     INFORMATION_SCHEMA.TABLES
#     INFORMATION_SCHEMA.COLUMNS
#     sys.partitions
#
# sys.partitions provides approximate row counts.
class MSSQLDriver(EngineDriver):
    async def inspect(self, schema_name: str | None = None) -> dict:
        return await asyncio.to_thread(self._sync_inspect, schema_name)

    async def browse(self, schema_name: str, offset: int, limit: int) -> dict:
        return await asyncio.to_thread(self._sync_browse, schema_name, offset, limit)

    async def search(self, schema_name: str, search_query: str) -> dict:
        return await asyncio.to_thread(self._sync_search, schema_name, search_query)

    async def columns(self, schema_name: str, table_name: str) -> list[dict]:
        return await asyncio.to_thread(self._sync_columns, schema_name, table_name)

    async def schema_columns(self, schema_name: str) -> dict[str, list[dict]]:
        return await asyncio.to_thread(self._sync_schema_columns, schema_name)

    async def key_columns(self, schema_name: str) -> dict[tuple[str, str], tuple[bool, bool]]:
        return await asyncio.to_thread(self._sync_key_columns, schema_name)

    async def column_comments(self, schema_name: str) -> dict[str, dict[str, str]]:
        return await asyncio.to_thread(self._sync_column_comments, schema_name)

    async def discover_relationships(self, schema_name: str) -> list[dict]:
        return await asyncio.to_thread(self._sync_discover_relationships, schema_name)

    def _connect(self):
        import pyodbc

        auth_method = self.config["auth_method"]
        credentials = self.config["credentials"]
        conn_str = self._connection_string()

        if auth_method == "azure_ad":
            token = credentials["access_token"].encode("utf-16-le")
            token_struct = struct.pack(f"<I{len(token)}s", len(token), token)
            return pyodbc.connect(conn_str, attrs_before={1256: token_struct})

        return pyodbc.connect(conn_str)

    # Build an engine-specific ODBC connection string.
    # Handles:
    #   SQL Authentication
    #   Windows Integrated Authentication
    #   Azure Active Directory Authentication
    # TLS settings are translated into ODBC-compatible
    # Encrypt / TrustServerCertificate flags.
    def _connection_string(self) -> str:
        auth_method = self.config["auth_method"]
        credentials = self.config["credentials"]
        tls = self.config.get("tls") or {}
        encrypt = tls.get("enabled") or auth_method == "azure_ad"

        parts = [
            f"DRIVER={{{_get_odbc_driver()}}}",
            f"SERVER={self.config['host']},{int(self.config['port'])}",
            f"DATABASE={self.config['database']}",
            "Connection Timeout=10",
            f"Encrypt={'yes' if encrypt else 'no'}",
        ]
        if encrypt:
            trust = "no" if tls.get("verify_server_cert", True) else "yes"
            parts.append(f"TrustServerCertificate={trust}")

        if auth_method == "password":
            parts += [f"UID={credentials['username']}", f"PWD={credentials['password']}"]
        elif auth_method == "windows":
            parts.append("Trusted_Connection=yes")
            if credentials.get("domain") and credentials.get("username"):
                parts.append(f"UID={credentials['domain']}\\{credentials['username']}")
                if credentials.get("password"):
                    parts.append(f"PWD={credentials['password']}")
        elif auth_method != "azure_ad":
            raise ValueError(f"MSSQL schema inspection not supported for auth method: {auth_method}")

        return ";".join(parts)

    def _sync_inspect(self, schema_name: str | None = None) -> dict:
        conn = self._connect()
        try:
            cursor = conn.cursor()
            try:
                # See the ABC docstring — same scoped/unscoped split as
                # Postgres and Oracle above.
                if schema_name is not None:
                    cursor.execute("""
                        SELECT
                            t.TABLE_SCHEMA,
                            t.TABLE_NAME,
                            t.TABLE_TYPE,
                            COUNT(c.COLUMN_NAME) AS column_count
                        FROM INFORMATION_SCHEMA.TABLES t
                        LEFT JOIN INFORMATION_SCHEMA.COLUMNS c
                               ON c.TABLE_SCHEMA = t.TABLE_SCHEMA
                              AND c.TABLE_NAME   = t.TABLE_NAME
                        WHERE t.TABLE_SCHEMA = ?
                        GROUP BY t.TABLE_SCHEMA, t.TABLE_NAME, t.TABLE_TYPE
                        ORDER BY t.TABLE_SCHEMA, t.TABLE_NAME
                    """, schema_name)
                else:
                    cursor.execute("""
                        SELECT
                            t.TABLE_SCHEMA,
                            t.TABLE_NAME,
                            t.TABLE_TYPE,
                            COUNT(c.COLUMN_NAME) AS column_count
                        FROM INFORMATION_SCHEMA.TABLES t
                        LEFT JOIN INFORMATION_SCHEMA.COLUMNS c
                               ON c.TABLE_SCHEMA = t.TABLE_SCHEMA
                              AND c.TABLE_NAME   = t.TABLE_NAME
                        GROUP BY t.TABLE_SCHEMA, t.TABLE_NAME, t.TABLE_TYPE
                        ORDER BY t.TABLE_SCHEMA, t.TABLE_NAME
                    """)
                rows = [
                    {
                        "table_schema": row[0],
                        "table_name": row[1],
                        "table_type": row[2],
                        "column_count": row[3],
                    }
                    for row in cursor.fetchall()
                ]
            finally:
                cursor.close()

            return _build_result(
                rows,
                schema_col="table_schema",
                name_col="table_name",
                type_col="table_type",
                count_col="column_count",
            )
        finally:
            conn.close()

    def _sync_browse(self, schema_name: str, offset: int, limit: int) -> dict:
        conn = self._connect()
        try:
            cursor = conn.cursor()
            try:
                cursor.execute("""
                    SELECT
                        SUM(CASE WHEN TABLE_TYPE = 'BASE TABLE' THEN 1 ELSE 0 END) AS total_tables,
                        SUM(CASE WHEN TABLE_TYPE = 'VIEW'       THEN 1 ELSE 0 END) AS total_views
                    FROM INFORMATION_SCHEMA.TABLES
                    WHERE TABLE_SCHEMA = ?
                """, schema_name)
                total_row = cursor.fetchone()

                cursor.execute("""
                    WITH row_counts AS (
                        SELECT object_id, SUM(rows) AS row_count
                        FROM sys.partitions
                        WHERE index_id IN (0, 1)
                        GROUP BY object_id
                    )
                    SELECT
                        t.TABLE_NAME,
                        t.TABLE_TYPE,
                        COUNT(c.COLUMN_NAME) AS column_count,
                        ISNULL(rc.row_count, 0) AS row_count
                    FROM INFORMATION_SCHEMA.TABLES t
                    LEFT JOIN INFORMATION_SCHEMA.COLUMNS c
                           ON c.TABLE_SCHEMA = t.TABLE_SCHEMA
                          AND c.TABLE_NAME   = t.TABLE_NAME
                    LEFT JOIN row_counts rc
                           ON rc.object_id = OBJECT_ID(QUOTENAME(t.TABLE_SCHEMA) + '.' + QUOTENAME(t.TABLE_NAME))
                    WHERE t.TABLE_SCHEMA = ?
                    GROUP BY t.TABLE_NAME, t.TABLE_TYPE, rc.row_count
                    ORDER BY
                        CASE WHEN t.TABLE_TYPE = 'BASE TABLE' THEN 0 ELSE 1 END,
                        t.TABLE_NAME
                    OFFSET ? ROWS FETCH NEXT ? ROWS ONLY
                """, schema_name, offset, limit)
                rows = cursor.fetchall()
            finally:
                cursor.close()

            objects = [_mssql_object(row) for row in rows]
            return _build_browse_result(
                objects,
                int(total_row[0] or 0),
                int(total_row[1] or 0),
                offset,
                limit,
            )
        finally:
            conn.close()

    def _sync_search(self, schema_name: str, search_query: str) -> dict:
        conn = self._connect()
        try:
            cursor = conn.cursor()
            try:
                cursor.execute("""
                    WITH row_counts AS (
                        SELECT object_id, SUM(rows) AS row_count
                        FROM sys.partitions
                        WHERE index_id IN (0, 1)
                        GROUP BY object_id
                    )
                    SELECT
                        t.TABLE_NAME,
                        t.TABLE_TYPE,
                        COUNT(c.COLUMN_NAME) AS column_count,
                        ISNULL(rc.row_count, 0) AS row_count
                    FROM INFORMATION_SCHEMA.TABLES t
                    LEFT JOIN INFORMATION_SCHEMA.COLUMNS c
                           ON c.TABLE_SCHEMA = t.TABLE_SCHEMA
                          AND c.TABLE_NAME   = t.TABLE_NAME
                    LEFT JOIN row_counts rc
                           ON rc.object_id = OBJECT_ID(QUOTENAME(t.TABLE_SCHEMA) + '.' + QUOTENAME(t.TABLE_NAME))
                    WHERE t.TABLE_SCHEMA = ?
                      AND LOWER(t.TABLE_NAME) LIKE LOWER(?)
                    GROUP BY t.TABLE_NAME, t.TABLE_TYPE, rc.row_count
                    ORDER BY
                        CASE WHEN t.TABLE_TYPE = 'BASE TABLE' THEN 0 ELSE 1 END,
                        t.TABLE_NAME
                """, schema_name, f"%{search_query}%")
                rows = cursor.fetchall()
            finally:
                cursor.close()

            objects = [_mssql_object(row) for row in rows]
            return {"objects": objects, "total": len(objects)}
        finally:
            conn.close()

    def _sync_columns(self, schema_name: str, table_name: str) -> list[dict]:
        conn = self._connect()
        try:
            cursor = conn.cursor()
            try:
                # Parameters: schema_name and table_name appear multiple times (positional ?)
                cursor.execute("""
                    SELECT
                        c.COLUMN_NAME AS name,
                        CASE
                            WHEN c.DATA_TYPE IN ('numeric','decimal')
                                THEN UPPER(c.DATA_TYPE) + '('
                                  + CAST(c.NUMERIC_PRECISION AS VARCHAR)
                                  + ',' + CAST(ISNULL(c.NUMERIC_SCALE, 0) AS VARCHAR)
                                  + ')'
                            WHEN c.DATA_TYPE IN ('nvarchar','varchar','char','nchar','binary','varbinary')
                                THEN UPPER(c.DATA_TYPE) + '('
                                  + CASE WHEN c.CHARACTER_MAXIMUM_LENGTH = -1 THEN 'MAX'
                                         ELSE CAST(c.CHARACTER_MAXIMUM_LENGTH AS VARCHAR) END
                                  + ')'
                            ELSE UPPER(c.DATA_TYPE)
                        END AS type,
                        CASE c.IS_NULLABLE WHEN 'YES' THEN 1 ELSE 0 END AS nullable,
                        CASE WHEN EXISTS (
                            SELECT 1 FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
                            JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
                              ON kcu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
                             AND kcu.TABLE_SCHEMA    = tc.TABLE_SCHEMA
                             AND kcu.TABLE_NAME      = tc.TABLE_NAME
                            WHERE tc.CONSTRAINT_TYPE = 'PRIMARY KEY'
                              AND tc.TABLE_SCHEMA    = ?
                              AND tc.TABLE_NAME      = ?
                              AND kcu.COLUMN_NAME    = c.COLUMN_NAME
                        ) THEN 1 ELSE 0 END AS is_primary_key,
                        CASE WHEN EXISTS (
                            SELECT 1 FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
                            JOIN INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
                              ON tc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME
                             AND tc.TABLE_SCHEMA    = kcu.TABLE_SCHEMA
                            WHERE tc.CONSTRAINT_TYPE = 'FOREIGN KEY'
                              AND kcu.TABLE_SCHEMA   = ?
                              AND kcu.TABLE_NAME     = ?
                              AND kcu.COLUMN_NAME    = c.COLUMN_NAME
                        ) THEN 1 ELSE 0 END AS is_foreign_key,
                        (SELECT TOP 1 ccu.TABLE_NAME
                         FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
                         JOIN INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
                           ON tc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME
                          AND tc.TABLE_SCHEMA    = kcu.TABLE_SCHEMA
                         JOIN INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE ccu
                           ON ccu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
                          AND ccu.TABLE_SCHEMA    = tc.TABLE_SCHEMA
                         WHERE tc.CONSTRAINT_TYPE = 'FOREIGN KEY'
                           AND kcu.TABLE_SCHEMA   = ?
                           AND kcu.TABLE_NAME     = ?
                           AND kcu.COLUMN_NAME    = c.COLUMN_NAME
                        ) AS fk_table,
                        (SELECT TOP 1 ccu.COLUMN_NAME
                         FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
                         JOIN INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
                           ON tc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME
                          AND tc.TABLE_SCHEMA    = kcu.TABLE_SCHEMA
                         JOIN INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE ccu
                           ON ccu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
                          AND ccu.TABLE_SCHEMA    = tc.TABLE_SCHEMA
                         WHERE tc.CONSTRAINT_TYPE = 'FOREIGN KEY'
                           AND kcu.TABLE_SCHEMA   = ?
                           AND kcu.TABLE_NAME     = ?
                           AND kcu.COLUMN_NAME    = c.COLUMN_NAME
                        ) AS fk_column
                    FROM INFORMATION_SCHEMA.COLUMNS c
                    WHERE c.TABLE_SCHEMA = ?
                      AND c.TABLE_NAME   = ?
                    ORDER BY c.ORDINAL_POSITION
                """,
                # Parameters in order: pk (schema,table), fk_exists (schema,table),
                # fk_table subq (schema,table), fk_col subq (schema,table), WHERE (schema,table)
                schema_name, table_name,
                schema_name, table_name,
                schema_name, table_name,
                schema_name, table_name,
                schema_name, table_name,
                )
                rows = cursor.fetchall()
            finally:
                cursor.close()

            return [
                {
                    "name":           row[0],
                    "type":           row[1],
                    "nullable":       bool(row[2]),
                    "is_primary_key": bool(row[3]),
                    "is_foreign_key": bool(row[4]),
                    "fk_table":       row[5],
                    "fk_column":      row[6],
                }
                for row in rows
            ]
        finally:
            conn.close()

    def _sync_schema_columns(self, schema_name: str) -> dict[str, list[dict]]:
        conn = self._connect()
        try:
            cursor = conn.cursor()
            try:
                # See PostgresDriver.schema_columns — same shape, T-SQL dialect.
                # The `type` CASE is a verbatim copy of _sync_columns().
                cursor.execute("""
                    SELECT
                        t.TABLE_NAME AS table_name,
                        c.COLUMN_NAME AS name,
                        CASE
                            WHEN c.DATA_TYPE IN ('numeric','decimal')
                                THEN UPPER(c.DATA_TYPE) + '('
                                  + CAST(c.NUMERIC_PRECISION AS VARCHAR)
                                  + ',' + CAST(ISNULL(c.NUMERIC_SCALE, 0) AS VARCHAR)
                                  + ')'
                            WHEN c.DATA_TYPE IN ('nvarchar','varchar','char','nchar','binary','varbinary')
                                THEN UPPER(c.DATA_TYPE) + '('
                                  + CASE WHEN c.CHARACTER_MAXIMUM_LENGTH = -1 THEN 'MAX'
                                         ELSE CAST(c.CHARACTER_MAXIMUM_LENGTH AS VARCHAR) END
                                  + ')'
                            ELSE UPPER(c.DATA_TYPE)
                        END AS type
                    FROM INFORMATION_SCHEMA.TABLES t
                    LEFT JOIN INFORMATION_SCHEMA.COLUMNS c
                           ON c.TABLE_SCHEMA = t.TABLE_SCHEMA
                          AND c.TABLE_NAME   = t.TABLE_NAME
                    WHERE t.TABLE_SCHEMA = ?
                    ORDER BY t.TABLE_NAME, c.ORDINAL_POSITION
                """, schema_name)
                rows = cursor.fetchall()
            finally:
                cursor.close()
            return _group_schema_columns((r[0], r[1], r[2]) for r in rows)
        finally:
            conn.close()

    def _sync_column_comments(self, schema_name: str) -> dict[str, dict[str, str]]:
        conn = self._connect()
        try:
            cursor = conn.cursor()
            try:
                # SQL Server has no COMMENT ON: SSMS and most tools store the
                # description as the 'MS_Description' extended property.
                # class = 1 is OBJECT_OR_COLUMN; minor_id > 0 is a column
                # (minor_id = 0 would be the table's own description). The
                # value is sql_variant, so cast it to text before fetching.
                cursor.execute("""
                    SELECT
                        o.name AS table_name,
                        c.name AS column_name,
                        CAST(ep.value AS NVARCHAR(MAX)) AS comment
                    FROM sys.extended_properties ep
                    JOIN sys.objects o ON o.object_id = ep.major_id
                    JOIN sys.schemas s ON s.schema_id = o.schema_id
                    JOIN sys.columns c ON c.object_id = ep.major_id
                                      AND c.column_id = ep.minor_id
                    WHERE ep.class = 1
                      AND ep.minor_id > 0
                      AND ep.name = 'MS_Description'
                      AND s.name = ?
                    ORDER BY o.name, c.column_id
                """, schema_name)
                rows = cursor.fetchall()
            finally:
                cursor.close()
            return _group_column_comments((r[0], r[1], r[2]) for r in rows)
        finally:
            conn.close()

    def _sync_key_columns(self, schema_name: str) -> dict[tuple[str, str], tuple[bool, bool]]:
        conn = self._connect()
        try:
            cursor = conn.cursor()
            try:
                # KEY_COLUMN_USAGE lists the CONSTRAINED columns for both
                # constraint kinds, which is what a key flag describes.
                # (CONSTRAINT_COLUMN_USAGE would name the REFERENCED column
                # for a foreign key — the parent side, not this one.)
                cursor.execute("""
                    SELECT
                        kcu.TABLE_NAME,
                        kcu.COLUMN_NAME,
                        MAX(CASE WHEN tc.CONSTRAINT_TYPE = 'PRIMARY KEY' THEN 1 ELSE 0 END) AS is_primary_key,
                        MAX(CASE WHEN tc.CONSTRAINT_TYPE = 'FOREIGN KEY' THEN 1 ELSE 0 END) AS is_foreign_key
                    FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
                    JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
                      ON kcu.CONSTRAINT_NAME   = tc.CONSTRAINT_NAME
                     AND kcu.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA
                    WHERE tc.CONSTRAINT_SCHEMA = ?
                      AND tc.CONSTRAINT_TYPE IN ('PRIMARY KEY', 'FOREIGN KEY')
                    GROUP BY kcu.TABLE_NAME, kcu.COLUMN_NAME
                """, schema_name)
                rows = cursor.fetchall()
            finally:
                cursor.close()
            return {
                (str(r[0]).upper(), str(r[1]).upper()): (bool(r[2]), bool(r[3]))
                for r in rows
            }
        finally:
            conn.close()

    def _sync_discover_relationships(self, schema_name: str) -> list[dict]:
        conn = self._connect()
        try:
            cursor = conn.cursor()
            try:
                cursor.execute("""
                    SELECT
                        kcu.TABLE_NAME  AS from_table,
                        kcu.COLUMN_NAME AS from_column,
                        ccu.TABLE_NAME  AS to_table,
                        ccu.COLUMN_NAME AS to_column
                    FROM INFORMATION_SCHEMA.REFERENTIAL_CONSTRAINTS rc
                    JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
                      ON kcu.CONSTRAINT_NAME   = rc.CONSTRAINT_NAME
                     AND kcu.CONSTRAINT_SCHEMA = rc.CONSTRAINT_SCHEMA
                    JOIN INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE ccu
                      ON ccu.CONSTRAINT_NAME   = rc.UNIQUE_CONSTRAINT_NAME
                     AND ccu.CONSTRAINT_SCHEMA = rc.UNIQUE_CONSTRAINT_SCHEMA
                    WHERE rc.CONSTRAINT_SCHEMA = ?
                    ORDER BY kcu.TABLE_NAME, kcu.COLUMN_NAME
                """, schema_name)
                rows = cursor.fetchall()
            finally:
                cursor.close()
            return [
                {
                    "from_table":  row[0],
                    "from_column": row[1],
                    "to_table":    row[2],
                    "to_column":   row[3],
                }
                for row in rows
            ]
        finally:
            conn.close()

# ---------------------------------------------------------------------------
# Delta Lakehouse (Spark Connect) Metadata Driver
# ---------------------------------------------------------------------------
#
#   Spark catalog (config["database"], normally `spark_catalog`)
#       └── Spark database  (= "schema" everywhere else in InsightX)
#             ├── Delta table
#             └── View
#
# Uses SHOW TABLES / DESCRIBE only: a Spark catalog has no information_schema.
# Delta stores no primary or foreign keys, so key roles and relationships come
# back empty and are declared in the data dictionary instead.
#
# Every call runs on the driver's bounded daemon thread, because the Spark
# client is synchronous and its own retries can outlast a request.
class SparkDeltaDriver(EngineDriver):
    def __init__(self, config: dict):
        super().__init__(config)
        self._catalog = (config.get("database") or "spark_catalog").strip()

    async def _run(self, fn, *args, timeout: float = 60.0):
        from app.modules.datasources.drivers.spark_delta_driver import (
            _get_or_create_session, _run_bounded, drop_session, is_stale_session_error,
        )
        session = await _get_or_create_session(self.config)
        try:
            return await _run_bounded(fn, session, *args, timeout=timeout)
        except Exception as exc:
            # The Spark server was restarted: reconnect once.
            if not self.datasource_id or not is_stale_session_error(exc):
                raise
            await drop_session(str(self.datasource_id))
            session = await _get_or_create_session(self.config)
            return await _run_bounded(fn, session, *args, timeout=timeout)

    def _qualified(self, *parts: str) -> str:
        # A backtick inside a name is doubled, so a name can never end the quote.
        return ".".join("`" + p.replace("`", "``") + "`" for p in (self._catalog, *parts))

    def _tables(self, session, schema_name: str) -> list[str]:
        """Names of the permanent tables and views in one database."""
        rows = session.sql(f"SHOW TABLES IN {self._qualified(schema_name)}").collect()
        return sorted(r["tableName"] for r in rows if not r["isTemporary"])

    def _describe(self, session, schema_name: str, table: str) -> tuple[str, list[dict]]:
        """("TABLE" | "VIEW", [{name, type, comment}, ...]) in ONE round trip."""
        rows = session.sql(
            f"DESCRIBE TABLE EXTENDED {self._qualified(schema_name, table)}").collect()
        kind, columns, in_columns = "TABLE", [], True
        for r in rows:
            name = r["col_name"] or ""
            # Columns come first; a blank or "# ..." row starts the metadata.
            if not name or name.startswith("#"):
                in_columns = False
            elif in_columns:
                columns.append({"name": name, "type": str(r["data_type"] or "").upper(),
                                "comment": (r["comment"] or "").strip()})
            elif name == "Type" and "VIEW" in str(r["data_type"]).upper():
                kind = "VIEW"
        return kind, columns

    async def inspect(self, schema_name: str | None = None) -> dict:
        def work(session):
            names = [schema_name] if schema_name else [
                r["namespace"] for r in session.sql(f"SHOW DATABASES IN `{self._catalog}`").collect()]
            rows = []
            for db in names:
                for table in self._tables(session, db):
                    kind, cols = self._describe(session, db, table)
                    rows.append({"schema_name": db, "object_name": table,
                                 "object_type": kind, "column_count": len(cols)})
            return _build_result(rows, schema_col="schema_name", name_col="object_name",
                                 type_col="object_type", count_col="column_count")
        return await self._run(work, timeout=90.0)

    def _object(self, session, schema_name: str, table: str) -> dict:
        kind, cols = self._describe(session, schema_name, table)
        rows = 0
        if kind == "TABLE":
            # Delta answers COUNT(*) from its transaction log, without a scan.
            rows = int(session.sql(
                f"SELECT COUNT(*) FROM {self._qualified(schema_name, table)}").collect()[0][0])
        return {"name": table, "type": kind, "column_count": len(cols), "row_count": rows}

    async def browse(self, schema_name: str, offset: int, limit: int) -> dict:
        def work(session):
            names = self._tables(session, schema_name)
            views = {r["viewName"] for r in session.sql(
                f"SHOW VIEWS IN {self._qualified(schema_name)}").collect() if not r["isTemporary"]}
            page = [self._object(session, schema_name, t) for t in names[offset:offset + limit]]
            return _build_browse_result(page, len(names) - len(views), len(views), offset, limit)
        return await self._run(work)

    async def search(self, schema_name: str, search_query: str) -> dict:
        def work(session):
            # Filtered here, not with SHOW TABLES LIKE: the user's text would
            # otherwise be a pattern (and a quote in it would break the SQL).
            needle = search_query.lower()
            hits = [t for t in self._tables(session, schema_name) if needle in t.lower()]
            objects = [self._object(session, schema_name, t) for t in hits]
            return {"objects": objects, "total": len(objects)}
        return await self._run(work, timeout=30.0)

    async def columns(self, schema_name: str, table_name: str) -> list[dict]:
        _, cols = await self._run(self._describe_for(schema_name, table_name), timeout=30.0)
        return [{"name": c["name"], "type": c["type"], "nullable": True,
                 "is_primary_key": False, "is_foreign_key": False,
                 "fk_table": None, "fk_column": None} for c in cols]

    def _describe_for(self, schema_name: str, table_name: str):
        return lambda session: self._describe(session, schema_name, table_name)

    async def schema_columns(self, schema_name: str) -> dict[str, list[dict]]:
        # One DESCRIBE per table: Spark has no bulk form. Types come from the
        # same _describe() as columns(), which the drift contract requires.
        def work(session):
            return {t: [{"name": c["name"], "type": c["type"]}
                        for c in self._describe(session, schema_name, t)[1]]
                    for t in self._tables(session, schema_name)}
        return await self._run(work)

    async def column_comments(self, schema_name: str) -> dict[str, dict[str, str]]:
        def work(session):
            out = {t: {c["name"]: c["comment"] for c in self._describe(session, schema_name, t)[1]
                       if c["comment"]}
                   for t in self._tables(session, schema_name)}
            return {t: cols for t, cols in out.items() if cols}
        return await self._run(work)

    async def key_columns(self, schema_name: str) -> dict[tuple[str, str], tuple[bool, bool]]:
        return {}   # Delta has no keys

    async def discover_relationships(self, schema_name: str) -> list[dict]:
        return []   # Delta has no keys


_DRIVERS: dict[str, type[EngineDriver]] = {
    "postgresql": PostgresDriver,
    "oracle": OracleDriver,
    "mssql": MSSQLDriver,
    "delta_lakehouse": SparkDeltaDriver,
}

# Entry point used by:
#
#     GET /datasources/{id}/schema
#
# Performs complete schema discovery with a hard timeout.
#
# Timeout protection prevents metadata queries from hanging
# indefinitely against large or unhealthy databases.

async def discover_schema(config: dict, schema_name: str | None = None) -> dict:
    """
    `schema_name`: pass this when the caller only ever consumes ONE namespace
    from the result (deviation detection, connection preview) — see
    `EngineDriver.inspect()`'s docstring for why the unscoped default can time
    out on an Oracle instance backing multiple schemas. Leave it `None` for
    the Schema Discovery tab, which must enumerate every visible schema.
    """
    driver = _get_driver(config)
    return await asyncio.wait_for(driver.inspect(schema_name), timeout=_SCHEMA_TIMEOUT)

# Paginated schema browser.
#
# Intended for UI tree expansion:
#
#     Schema
#         ├── Table A
#         ├── Table B
#         └── View C
#
# Avoids loading thousands of objects at once.
async def browse_schema_tables(
    config: dict,
    schema_name: str,
    offset: int = 0,
    limit: int = 10,
) -> dict:
    driver = _get_driver(config)
    return await asyncio.wait_for(
        driver.browse(schema_name, offset, limit),
        timeout=_SCHEMA_TIMEOUT,
    )

# Schema-level object search.
#
# Used by the Object Browser search box.
#
# Searches table/view names only.
#
# Does not search:
#
#   column names
#   indexes
#   procedures
#
# Those may be added in future releases.
async def search_schema_tables(
    config: dict,
    schema_name: str,
    search_query: str,
) -> dict:
    if not search_query or not search_query.strip():
        raise ValueError("search_query must not be empty")

    driver = _get_driver(config)
    return await asyncio.wait_for(
        driver.search(schema_name, search_query.strip()),
        timeout=_SCHEMA_TIMEOUT,
    )

# Ceiling for one table's live column lookup (the annotation view's Columns
# tab). It used to be _SCHEMA_TIMEOUT (30s), ABOVE the browser's 20s request
# ceiling (web/lib/utils/auth-fetch.utils.ts, REQUEST_TIMEOUT_MS), so whenever
# this call was slow the browser gave up first and the user saw only "signal
# is aborted without reason". The query itself is fast (measured 2026-11-02:
# PYEMPMAS, 116 columns, 1.7s); when it is slow, it is waiting for a pooled
# connection. 18s is chosen deliberately:
#   - above the pool's own acquire timeout (DATASOURCE_POOL_ACQUIRE_TIMEOUT_
#     SECONDS, 15s), so a busy or unreachable pool fails with the pool's own
#     message ("every pooled session is busy" / "could not open a connection")
#     rather than this wait_for cancelling an in-flight acquire — which can
#     strand a pool slot (see datasource_pool._acquire);
#   - below the browser's 20s, so the server always answers first.
_TABLE_COLUMNS_TIMEOUT = 18


async def inspect_table_columns(
    config: dict,
    schema_name: str,
    table_name: str,
) -> list[dict]:
    driver = _get_driver(config)

    return await asyncio.wait_for(
        driver.columns(schema_name, table_name),
        timeout=_TABLE_COLUMNS_TIMEOUT,
    )


# Ceiling for the one-query schema snapshot used by drift detection. Deliberately
# BELOW the browser's 20s request ceiling (web/lib/utils/auth-fetch.utils.ts,
# REQUEST_TIMEOUT_MS) rather than at _SCHEMA_TIMEOUT: if the database is slow,
# the server must answer with a readable error first. Letting the browser abort
# instead gives the user "signal is aborted without reason", leaves the backend
# working on a request nobody is waiting for, and holds a connection from the
# browser's small per-origin pool — the exact starvation that ceiling exists to
# bound. That ceiling therefore stays at 20s; this is what keeps us under it.
_SCHEMA_SNAPSHOT_TIMEOUT = 15


async def discover_schema_columns(
    config: dict,
    schema_name: str,
) -> dict[str, list[dict]]:
    """
    Every table/view in one schema with its columns, in ONE database query —
    see EngineDriver.schema_columns() for the contract. Replaces the
    discover_schema() + inspect_table_columns()-per-table pattern in drift
    detection, which cost one round trip per table.
    """
    driver = _get_driver(config)
    try:
        return await asyncio.wait_for(
            driver.schema_columns(schema_name),
            timeout=_SCHEMA_SNAPSHOT_TIMEOUT,
        )
    except asyncio.TimeoutError:
        raise TimeoutError(
            f"Reading the column metadata for schema '{schema_name}' took longer "
            f"than {_SCHEMA_SNAPSHOT_TIMEOUT}s. The database is reachable but its "
            f"data-dictionary views are responding slowly; try again shortly."
        ) from None


async def discover_column_comments(
    config: dict,
    schema_name: str,
) -> dict[str, dict[str, str]]:
    """
    {table: {column: comment}} for one schema in one query — see
    EngineDriver.column_comments(). Same ceiling as the schema snapshot (below
    the browser's 20s abort) and the same readable timeout, because the
    "Import from column comments" preview runs it inside a user request.
    """
    driver = _get_driver(config)
    try:
        return await asyncio.wait_for(
            driver.column_comments(schema_name),
            timeout=_SCHEMA_SNAPSHOT_TIMEOUT,
        )
    except asyncio.TimeoutError:
        raise TimeoutError(
            f"Reading the column comments for schema '{schema_name}' took longer "
            f"than {_SCHEMA_SNAPSHOT_TIMEOUT}s. The database is reachable but its "
            f"data-dictionary views are responding slowly; try again shortly."
        ) from None


async def discover_key_columns(
    config: dict,
    schema_name: str,
) -> dict[tuple[str, str], tuple[bool, bool]]:
    """
    {(TABLE, COLUMN): (is_primary_key, is_foreign_key)} for a whole schema in
    one query — see EngineDriver.key_columns(). Used to keep the key flags on
    column_annotations current, which is what renders PRIMARY KEY / FOREIGN KEY
    in the DDL the SQL model reads.
    """
    driver = _get_driver(config)
    return await asyncio.wait_for(driver.key_columns(schema_name), timeout=_SCHEMA_TIMEOUT)


async def discover_schema_relationships(
    config: dict,
    schema_name: str,
) -> list[dict]:
    """Discover FK relationships from the target DB schema."""
    driver = _get_driver(config)
    return await asyncio.wait_for(
        driver.discover_relationships(schema_name),
        timeout=_SCHEMA_TIMEOUT,
    )


def _get_driver(config: dict) -> EngineDriver:
    engine = _engine_value(config.get("engine", ""))
    driver_cls = _DRIVERS.get(engine)
    if driver_cls is None:
        raise ValueError(f"Schema inspection not supported for engine: '{engine}'")
    return driver_cls(config)


def _engine_value(engine: Any) -> str:
    return engine.value if hasattr(engine, "value") else str(engine)


# No longer called internally — PostgresDriver/OracleDriver now release
# their connections back to the shared pool via EngineDriver._release()
# instead of closing them outright (see the pooling helpers on EngineDriver
# near the top of this file). Left in place in case anything outside this
# module still imports it.
async def _close_async(conn: Any) -> None:
    try:
        await conn.close()
    except Exception:
        pass


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default

# Normalize engine-specific metadata into a common structure.
#
# Input:
#
#   PostgreSQL row
#   Oracle row
#   MSSQL row
#
# Output:
#
# {
#   "namespaces": [
#       {
#           "name": "public",
#           "tables": [...],
#           "views": [...]
#       }
#   ],
#   "summary": {
#       ...
#   }
# }
#
# This ensures the frontend receives identical JSON
# regardless of database engine.

def _group_schema_columns(rows) -> dict[str, list[dict]]:
    """
    Fold flat `(table_name, column_name, type)` rows — as produced by the
    tables-LEFT-JOIN-columns queries behind `EngineDriver.schema_columns()` —
    into `{table_name: [{"name", "type"}, ...]}`.

    A table with no visible columns arrives as one row whose column_name is
    NULL; it is kept as an empty list rather than dropped, so the caller can
    distinguish "exists, columns not visible" from "does not exist". Row order
    is preserved, which is the ordinal order the queries sort by.
    """
    grouped: dict[str, list[dict]] = {}
    for table_name, column_name, col_type in rows:
        cols = grouped.setdefault(str(table_name), [])
        if column_name is None:
            continue
        cols.append({"name": str(column_name), "type": str(col_type)})
    return grouped


def _group_column_comments(rows) -> dict[str, dict[str, str]]:
    """
    Fold flat `(table_name, column_name, comment)` rows into
    `{table_name: {column_name: comment}}`, dropping NULL and whitespace-only
    comments (a blank COMMENT ON is how some tools "clear" one). The text is
    stripped at the edges only; inner line breaks are kept, since multi-line
    comments are usually deliberate (one line per code value, for instance).
    """
    grouped: dict[str, dict[str, str]] = {}
    for table_name, column_name, comment in rows:
        if table_name is None or column_name is None or comment is None:
            continue
        text = str(comment).strip()
        if not text:
            continue
        grouped.setdefault(str(table_name), {})[str(column_name)] = text
    return grouped


def _build_result(rows: list, *, schema_col: str, name_col: str, type_col: str, count_col: str) -> dict:
    namespaces: dict[str, dict] = {}

    for row in rows:
        schema = str(_row_get(row, schema_col))
        name = str(_row_get(row, name_col))
        obj_type = str(_row_get(row, type_col)).upper()
        col_count = int(_row_get(row, count_col, 0) or 0)

        if schema not in namespaces:
            namespaces[schema] = {"name": schema, "tables": [], "views": []}

        obj = {"name": name, "type": obj_type, "column_count": col_count}
        if "VIEW" in obj_type:
            namespaces[schema]["views"].append(obj)
        else:
            namespaces[schema]["tables"].append(obj)

    ns_list = list(namespaces.values())
    return {
        "namespaces": ns_list,
        "summary": {
            "total_schemas": len(ns_list),
            "total_tables": sum(len(ns["tables"]) for ns in ns_list),
            "total_views": sum(len(ns["views"]) for ns in ns_list),
        },
    }

# Standard paginated response format used by
# all database engines.
#
# has_more is computed server-side so the frontend
# does not need to calculate pagination state.

def _build_browse_result(
    objects: list,
    total_tables: int,
    total_views: int,
    offset: int,
    limit: int,
) -> dict:
    return {
        "objects": objects,
        "total_tables": total_tables,
        "total_views": total_views,
        "offset": offset,
        "limit": limit,
        "has_more": (offset + len(objects)) < (total_tables + total_views),
    }

# Convert PostgreSQL metadata row into
# engine-independent API response shape.
def _postgres_object(row: Any) -> dict:
    return {
        "name": row["table_name"],
        "type": "TABLE" if row["table_type"] == "BASE TABLE" else "VIEW",
        "column_count": int(row["column_count"] or 0),
        "row_count": int(row["row_count"] or 0),
    }


def _oracle_object(row: Any) -> dict:
    return {
        "name": row[0],
        "type": row[1],
        "column_count": int(row[2] or 0),
        "row_count": int(row[3] or 0),
    }


def _quote_oracle_ident(name: str) -> str:
    """
    Double-quote an Oracle identifier, escaping an embedded quote by doubling
    it (standard SQL identifier escaping) rather than rejecting the name.

    `owner`/`object_name` here always come from ALL_OBJECTS — Oracle's own
    catalog view, not raw user input — so this is about correctness for the
    rare legitimate quoted-identifier name (e.g. one containing a space),
    not injection defense.
    """
    return '"' + name.replace('"', '""') + '"'


# If ALL_TABLES.NUM_ROWS already claims a table is at or below this, a live
# COUNT(*) is cheap regardless of whether the estimate is right — either it's
# accurate (fast, nothing scanned twice) or it's stale-and-actually-huge, in
# which case the per-table timeout below catches it. This is the pre-filter
# that keeps _live_oracle_row_counts from becoming O(page size) full table
# scans: verified live against a real 118-table schema, unconditionally
# live-counting every TABLE on a 100-row page (the size the frontend actually
# requests) blew the outer 30s call budget because a handful of genuinely
# large tables (300k+ rows) were among them. Skipping those and trusting their
# stale estimate is also the right trade for THIS bug specifically — "1,708
# vs 37" is confusing because it changes which order of magnitude the user
# thinks they're looking at; "312,400 vs 308,911" on a large table does not.
_ORACLE_LIVE_COUNT_MAX_ESTIMATE = 10_000


async def _live_oracle_row_counts(conn, schema_name: str, objects: list[dict]) -> None:
    """
    Overwrite each SMALL-per-its-own-estimate TABLE object's `row_count` with
    a live SELECT COUNT(*), in place.

    ALL_TABLES.NUM_ROWS is populated ONLY by DBMS_STATS (a manual or scheduled
    gather-stats job) — unlike PostgreSQL's `n_live_tup` or MSSQL's
    `sys.partitions.rows`, which the engine itself keeps current as part of
    ordinary DML bookkeeping, Oracle has no equivalent automatic update. If
    the stats job hasn't run since a bulk delete (or ran once years ago and
    never again), NUM_ROWS can be off by any factor and stays wrong
    indefinitely — this surfaced as a table showing 1,708 rows in the browser
    when it actually held 37, confirmed live in Oracle itself. Views are left
    at their existing value (0 — ALL_TABLES has no row for a view at all, so
    the query this replaces already always returned 0 for them); counting an
    arbitrary view's full result set here could be expensive with no complaint
    ever raised against it, so that's intentionally out of scope for this fix.

    Gated by _ORACLE_LIVE_COUNT_MAX_ESTIMATE — see its comment for why this
    is bounded rather than unconditional.

    Best-effort per table: a failure (privilege, lock, or the per-table
    timeout below) logs a warning and leaves that ONE table on its existing
    NUM_ROWS estimate rather than failing the whole browse/search call.
    Sequential on the same connection — safe (one Oracle async connection is
    not usable for concurrent statements) and, with the size pre-filter above,
    each attempted count is cheap; the per-table timeout remains as a backstop
    for the case where a stale LOW estimate is hiding an actually-huge table.
    """
    quoted_schema = _quote_oracle_ident(schema_name.upper())
    for obj in objects:
        if obj["type"] != "TABLE":
            continue
        if obj["row_count"] > _ORACLE_LIVE_COUNT_MAX_ESTIMATE:
            continue
        count_cursor = conn.cursor()
        try:
            await asyncio.wait_for(
                count_cursor.execute(
                    f"SELECT COUNT(*) FROM {quoted_schema}.{_quote_oracle_ident(obj['name'])}"
                ),
                timeout=_ORACLE_LIVE_COUNT_TIMEOUT,
            )
            row = await count_cursor.fetchone()
            obj["row_count"] = int(row[0] or 0)
        except Exception as exc:
            logger.warning(
                "Live row count failed for %s.%s — keeping stale "
                "ALL_TABLES.NUM_ROWS estimate (%d): %s",
                schema_name, obj["name"], obj["row_count"], exc,
            )
        finally:
            count_cursor.close()


def _mssql_object(row: Any) -> dict:
    return {
        "name": row[0],
        "type": "TABLE" if row[1] == "BASE TABLE" else "VIEW",
        "column_count": int(row[2] or 0),
        "row_count": int(row[3] or 0),
    }

