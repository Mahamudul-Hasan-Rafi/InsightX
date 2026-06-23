# api/app/modules/datasources/schema_inspector.py
#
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
import struct
from abc import ABC, abstractmethod
from typing import Any

import asyncpg

from app.modules.datasources.drivers.mssql_driver import _get_odbc_driver
from app.modules.datasources.drivers.oracle_driver import _build_connect_string
from app.modules.datasources.drivers.postgres_driver import _build_ssl_context


_SCHEMA_TIMEOUT = 30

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

    @abstractmethod
    async def inspect(self) -> dict:
        """Return all visible schemas with table/view groups."""

    @abstractmethod
    async def browse(self, schema_name: str, offset: int, limit: int) -> dict:
        """Return one page of tables/views for a schema."""

    @abstractmethod
    async def search(self, schema_name: str, search_query: str) -> dict:
        """Return tables/views matching a name search within a schema."""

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
        credentials = self.config["credentials"]
        return await asyncpg.connect(
            host=self.config["host"],
            port=int(self.config["port"]),
            database=self.config["database"],
            user=credentials["username"],
            password=credentials["password"],
            ssl=_build_ssl_context(self.config.get("tls") or {}),
            timeout=10.0,
        )
    # Retrieve all visible user schemas, tables, and views.
    # Column counts are computed using information_schema.columns.
    # Only permission-visible objects are returned.
    # PostgreSQL automatically hides objects the current user cannot access.
    async def inspect(self) -> dict:
        conn = await self._connect()
        try:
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
            await _close_async(conn)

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
            await _close_async(conn)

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
            await _close_async(conn)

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
        import oracledb

        auth_method = self.config["auth_method"]
        credentials = self.config["credentials"]
        dsn = _build_connect_string(self.config)

        if auth_method == "password":
            return await oracledb.connect_async(
                user=credentials["username"],
                password=credentials["password"],
                dsn=dsn,
                tcp_connect_timeout=10,
            )

        if auth_method == "wallet":
            return await oracledb.connect_async(
                dsn=dsn,
                wallet_location=credentials["wallet_location"],
                wallet_password=credentials.get("wallet_password"),
                user=credentials.get("username") or None,
                tcp_connect_timeout=10,
            )

        if auth_method == "kerberos":
            return await oracledb.connect_async(
                user=f"/{credentials['principal']}",
                dsn=dsn,
                externalauth=True,
                tcp_connect_timeout=10,
            )

        raise ValueError(f"Oracle schema inspection not supported for auth method: {auth_method}")

    # Discover all visible Oracle TABLE and VIEW objects.
    # ALL_OBJECTS:
    #     Lists all objects accessible to current user.
    # ALL_TAB_COLUMNS:
    #     Used to compute column counts.
    # Results are grouped by OWNER, which corresponds to the schema name.
    async def inspect(self) -> dict:
        conn = await self._connect()
        try:
            cursor = conn.cursor()
            try:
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
            await _close_async(conn)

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
            return _build_browse_result(
                objects,
                int(total_row[0] or 0),
                int(total_row[1] or 0),
                offset,
                limit,
            )
        finally:
            await _close_async(conn)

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
            return {"objects": objects, "total": len(objects)}
        finally:
            await _close_async(conn)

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
    async def inspect(self) -> dict:
        return await asyncio.to_thread(self._sync_inspect)

    async def browse(self, schema_name: str, offset: int, limit: int) -> dict:
        return await asyncio.to_thread(self._sync_browse, schema_name, offset, limit)

    async def search(self, schema_name: str, search_query: str) -> dict:
        return await asyncio.to_thread(self._sync_search, schema_name, search_query)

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

    def _sync_inspect(self) -> dict:
        conn = self._connect()
        try:
            cursor = conn.cursor()
            try:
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


_DRIVERS: dict[str, type[EngineDriver]] = {
    "postgresql": PostgresDriver,
    "oracle": OracleDriver,
    "mssql": MSSQLDriver,
}

# Entry point used by:
#
#     GET /datasources/{id}/schema
#
# Performs complete schema discovery with a hard timeout.
#
# Timeout protection prevents metadata queries from hanging
# indefinitely against large or unhealthy databases.
async def discover_schema(config: dict) -> dict:
    driver = _get_driver(config)
    return await asyncio.wait_for(driver.inspect(), timeout=_SCHEMA_TIMEOUT)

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


def _get_driver(config: dict) -> EngineDriver:
    engine = _engine_value(config.get("engine", ""))
    driver_cls = _DRIVERS.get(engine)
    if driver_cls is None:
        raise ValueError(f"Schema inspection not supported for engine: '{engine}'")
    return driver_cls(config)


def _engine_value(engine: Any) -> str:
    return engine.value if hasattr(engine, "value") else str(engine)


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


def _mssql_object(row: Any) -> dict:
    return {
        "name": row[0],
        "type": "TABLE" if row[1] == "BASE TABLE" else "VIEW",
        "column_count": int(row[2] or 0),
        "row_count": int(row[3] or 0),
    }
