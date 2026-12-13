"""
app/modules/code_domains/data_browser.py
────────────────────────────────────────
Row-level access to DECLARED lookup tables (0026): the TOAD-like data grid,
row identity, and the governed row snapshot that row annotations store.

WHY ROW LEVEL
─────────────
Structure hints (category column, parent/child hierarchy) let the indexer
build whole groups of codes automatically, but many real code tables have no
usable structure — or one too odd to describe. The worst-case fallback is a
human saying what an individual ROW means. This module is everything that
needs to touch target-table DATA (not metadata) to make that possible.

THREE RULES THAT KEEP IT SAFE
─────────────────────────────
1. Only DECLARED lookup tables are ever read here. This is a lookup-table
   viewer, not a general data viewer — the router enforces it.
2. Nothing from a request is spliced into SQL unvalidated. Identifiers pass
   `indexer.quote_ident` (validated + quoted); values become escaped literals
   via `sql_literal`. Everything runs through nl_query.executor.execute_sql,
   so it inherits the pool, the read-only transaction, the statement timeout
   and the row cap.
3. Column governance applies twice, with two different clearances:
     * the GRID is governed by the CALLER's clearance — restricted columns are
       not selected at all, confidential/PII values are masked;
     * anything STORED (row keys, snapshots, embedded documents) is governed
       at the STRICTEST setting (no clearance), whoever is annotating, so the
       metadata DB never becomes a copy of governed data and a cleared
       annotator cannot leak a value to an uncleared reader through a note.

ROW IDENTITY
────────────
A row annotation needs a stable key. In order of preference:
    declared key_columns  ->  primary key  ->  fingerprint
The fingerprint is every ungoverned column's value; if any of them changes,
the row no longer matches and its annotation is reported STALE on the next
index instead of being silently re-attached to a different row. A key column
that is itself governed cannot be stored, so it degrades to the fingerprint.

Matching is done in PYTHON on normalised strings (`norm_value`), never by
trusting a database-side cast: a date or a padded CHAR prints differently per
engine and per session NLS setting, but the driver->JSON serialisation the
executor already performs is the same every time. SQL predicates are only
used to NARROW the read (on string/number key columns, which compare safely),
then the exact match is verified here.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import Any, Optional

from app.modules.code_domains.indexer import quote_ident

logger = logging.getLogger(__name__)

# Grid page size ceiling (the router enforces it too).
MAX_PAGE_ROWS = 200
# Rows read when a row has to be found by Python-side matching.
MAX_MATCH_ROWS = 100_000
# Stored snapshot values are cut to this many characters each.
SNAPSHOT_VALUE_MAX = 200
# Contains-filter text: short, and it only ever becomes an escaped literal.
FILTER_TEXT_MAX = 100
# Column metadata is cached briefly so paging through a grid does not
# re-run the data-dictionary query on every click.
_COLUMN_CACHE_TTL_S = 60.0
_column_cache: dict[tuple[str, str, str], tuple[float, list[dict]]] = {}

# Types whose values cannot be compared or ordered portably (Oracle refuses to
# ORDER BY a LOB; JSON has no equality operator in PostgreSQL).
_UNORDERABLE_TYPE_RE = re.compile(
    r"\b(CLOB|NCLOB|BLOB|BFILE|LOB|LONG|RAW|XML|XMLTYPE|JSON|JSONB|BYTEA|IMAGE|NTEXT|TEXT|GEOMETRY|GEOGRAPHY)\b",
    re.IGNORECASE,
)
# Types that compare safely against a literal in a WHERE clause on all three
# engines (strings and plain numbers — NOT dates, whose literal format depends
# on the session's NLS settings).
_COMPARABLE_TYPE_RE = re.compile(
    r"\b(CHAR|VARCHAR|VARCHAR2|NCHAR|NVARCHAR|NVARCHAR2|CHARACTER|STRING|"
    r"NUMBER|NUMERIC|DECIMAL|INT|INTEGER|SMALLINT|BIGINT|TINYINT)\b",
    re.IGNORECASE,
)
_NUMERIC_TYPE_RE = re.compile(r"\b(NUMBER|NUMERIC|DECIMAL|INT|INTEGER|SMALLINT|BIGINT|TINYINT)\b", re.IGNORECASE)
_NUMERIC_LITERAL_RE = re.compile(r"^-?\d{1,30}(\.\d{1,30})?$")


# ─────────────────────────────────────────────────────────────────────────────
# Pure helpers (unit-tested without a database)
# ─────────────────────────────────────────────────────────────────────────────

def norm_value(value: Any) -> Optional[str]:
    """
    The ONE string form of a cell used for keys, hashes and snapshots.

    Strings are right-trimmed (legacy CHAR columns pad with spaces) and an
    empty string is None (Oracle stores '' as NULL, so treating them alike
    keeps keys identical across engines). Integral floats print without ".0".
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    text = str(value).rstrip()
    return text if text != "" else None


def row_key_hash(row_key: dict[str, Any]) -> str:
    """md5 of the canonical JSON of a row key (column names upper-cased)."""
    canon = {str(k).upper(): norm_value(v) for k, v in (row_key or {}).items()}
    blob = json.dumps(canon, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.md5(blob.encode("utf-8")).hexdigest()


def sql_literal(value: Any, *, numeric: bool = False) -> str:
    """
    Render a value as an SQL literal. Numbers stay unquoted only when the
    column is numeric AND the text is a plain number; everything else is a
    single-quoted string with embedded quotes doubled (standard SQL, valid on
    all three engines). Never used for identifiers.
    """
    text = norm_value(value)
    if text is None:
        return "NULL"
    if numeric and _NUMERIC_LITERAL_RE.match(text):
        return text
    return "'" + text.replace("'", "''") + "'"


def is_orderable(col_type: str) -> bool:
    return not _UNORDERABLE_TYPE_RE.search(col_type or "")


def is_comparable(col_type: str) -> bool:
    return bool(_COMPARABLE_TYPE_RE.search(col_type or "")) and is_orderable(col_type)


def is_numeric(col_type: str) -> bool:
    return bool(_NUMERIC_TYPE_RE.search(col_type or ""))


def effective_row_filters(source: dict[str, Any]) -> list[dict[str, str]]:
    """
    The declared AND-ed row filters, falling back to the legacy single
    (filter_column, filter_value) pair for a row whose 0026 data copy has not
    run (the DDL may have been applied by hand without the UPDATE).
    """
    filters = source.get("row_filters")
    if filters:
        return [{"column": f["column"], "value": str(f["value"])} for f in filters if f.get("column")]
    if source.get("filter_column") and source.get("filter_value") is not None:
        return [{"column": source["filter_column"], "value": str(source["filter_value"])}]
    return []


def resolve_row_key(
    *,
    declared: Optional[list[str]],
    pk_columns: list[str],
    storable_columns: list[str],
) -> tuple[list[str], str]:
    """
    Decide which columns identify a row and how: (key_columns, key_kind).

    `storable_columns` are the ungoverned columns (strictest clearance) in
    table order. A declared or primary key containing a governed column cannot
    be stored, so it degrades to the fingerprint — never to a partial key,
    which could silently attach one annotation to several rows.
    """
    storable = {c.upper() for c in storable_columns}
    if declared and all(c.upper() in storable for c in declared):
        return list(declared), "declared"
    if pk_columns and all(c.upper() in storable for c in pk_columns):
        return list(pk_columns), "pk"
    return list(storable_columns), "fingerprint"


def extract_key(row: dict[str, Any], key_columns: list[str]) -> dict[str, Optional[str]]:
    """The key dict for one row (values normalised)."""
    upper = {k.upper(): v for k, v in row.items()}
    return {c: norm_value(upper.get(c.upper())) for c in key_columns}


def snapshot_of(row: dict[str, Any], storable_columns: list[str]) -> dict[str, Optional[str]]:
    """Ungoverned column values of a row, each capped — what may be stored."""
    upper = {k.upper(): v for k, v in row.items()}
    out: dict[str, Optional[str]] = {}
    for c in storable_columns:
        v = norm_value(upper.get(c.upper()))
        out[c] = v[:SNAPSHOT_VALUE_MAX] if v is not None else None
    return out


def table_ref(engine: str, schema: Optional[str], table: str) -> str:
    """
    The FROM target. PostgreSQL and MSSQL are schema-qualified (the executor
    sets no search_path / default schema for them, so an unqualified name
    resolves to public / dbo). Oracle stays unqualified on purpose: the
    executor issues ALTER SESSION SET CURRENT_SCHEMA, and its transpiler
    canonicalises the owner's case — qualifying here would bypass that.
    """
    if engine in ("postgresql", "mssql", "delta_lakehouse") and schema:
        return f"{quote_ident(schema, engine)}.{quote_ident(table, engine)}"
    return quote_ident(table, engine)


def _where_clauses(
    engine: str,
    filters: list[dict[str, str]],
    contains: Optional[tuple[str, str]],
    types: dict[str, str],
) -> list[str]:
    """Declared row filters (equality) + one optional case-insensitive contains."""
    out: list[str] = []
    for f in filters:
        col = f["column"]
        out.append(f"{quote_ident(col, engine)} = {sql_literal(f['value'], numeric=is_numeric(types.get(col.upper(), '')))}")
    if contains:
        col, needle = contains
        needle = (needle or "").strip()[:FILTER_TEXT_MAX]
        if needle:
            cast = {"postgresql": "TEXT", "oracle": "VARCHAR2(4000)", "mssql": "NVARCHAR(4000)", "delta_lakehouse": "STRING"}.get(engine, "VARCHAR(4000)")
            pattern = "'%" + needle.upper().replace("'", "''") + "%'"
            out.append(f"UPPER(CAST({quote_ident(col, engine)} AS {cast})) LIKE {pattern}")
    return out


def build_page_sql(
    *,
    engine: str,
    schema: Optional[str] = None,
    table: str,
    columns: list[str],
    types: dict[str, str],
    order_columns: list[str],
    descending: bool,
    offset: int,
    limit: int,
    filters: list[dict[str, str]],
    contains: Optional[tuple[str, str]] = None,
) -> str:
    """
    One page of a lookup table, engine-native pagination. Fetches limit+1 rows
    so the caller can tell whether more exist without a COUNT.

    Oracle uses OFFSET .. FETCH NEXT (12c+), which the executor's sqlglot
    round-trip preserves and its row-cap regex recognises (no second limit is
    appended). MSSQL requires ORDER BY for OFFSET, which is always present.
    """
    if not columns:
        raise ValueError("No visible columns to select.")
    sel = ", ".join(quote_ident(c, engine) for c in columns)
    tbl = table_ref(engine, schema, table)
    where = _where_clauses(engine, filters, contains, types)
    where_sql = f" WHERE {' AND '.join(where)}" if where else ""
    order = [c for c in order_columns if is_orderable(types.get(c.upper(), ""))] or \
            [c for c in columns if is_orderable(types.get(c.upper(), ""))][:3]
    direction = " DESC" if descending else ""
    order_sql = (" ORDER BY " + ", ".join(f"{quote_ident(c, engine)}{direction}" for c in order)) if order else ""
    off, lim = max(0, int(offset)), max(1, min(int(limit), MAX_PAGE_ROWS)) + 1
    if engine in ("postgresql", "delta_lakehouse"):
        return f"SELECT {sel} FROM {tbl}{where_sql}{order_sql} LIMIT {lim} OFFSET {off}"
    if engine == "mssql":
        order_sql = order_sql or " ORDER BY (SELECT NULL)"
        return f"SELECT {sel} FROM {tbl}{where_sql}{order_sql} OFFSET {off} ROWS FETCH NEXT {lim} ROWS ONLY"
    # oracle
    return f"SELECT {sel} FROM {tbl}{where_sql}{order_sql} OFFSET {off} ROWS FETCH NEXT {lim} ROWS ONLY"


def build_count_sql(*, engine: str, schema: Optional[str] = None, table: str, types: dict[str, str],
                    filters: list[dict[str, str]], contains: Optional[tuple[str, str]] = None) -> str:
    where = _where_clauses(engine, filters, contains, types)
    where_sql = f" WHERE {' AND '.join(where)}" if where else ""
    return f"SELECT COUNT(*) AS n FROM {table_ref(engine, schema, table)}{where_sql}"


def build_match_sql(
    *,
    engine: str,
    schema: Optional[str] = None,
    table: str,
    columns: list[str],
    types: dict[str, str],
    filters: list[dict[str, str]],
    row_key: dict[str, Optional[str]],
) -> str:
    """
    A read NARROWED by the key's string/number columns. The exact match is
    then verified in Python (see the module docstring), so a predicate that
    could not be expressed safely is simply omitted, never approximated.
    """
    sel = ", ".join(quote_ident(c, engine) for c in columns)
    where = _where_clauses(engine, filters, None, types)
    for col, val in row_key.items():
        ctype = types.get(col.upper(), "")
        if not is_comparable(ctype):
            continue
        if val is None:
            where.append(f"{quote_ident(col, engine)} IS NULL")
        else:
            where.append(f"{quote_ident(col, engine)} = {sql_literal(val, numeric=is_numeric(ctype))}")
    where_sql = f" WHERE {' AND '.join(where)}" if where else ""
    return f"SELECT {sel} FROM {table_ref(engine, schema, table)}{where_sql}"


def rows_as_dicts(result: dict[str, Any]) -> list[dict[str, Any]]:
    cols = result.get("columns") or []
    return [dict(zip(cols, r)) for r in (result.get("rows") or [])]


# ─────────────────────────────────────────────────────────────────────────────
# Live reads
# ─────────────────────────────────────────────────────────────────────────────

async def table_columns(config: dict, schema_name: str, table_name: str) -> list[dict]:
    """
    [{name, type, is_primary_key}] for one table, briefly cached. Raises
    ValueError when the table has no visible columns (dropped or not granted).
    """
    from app.modules.datasources.schema_inspector import inspect_table_columns

    key = (str(config.get("datasource_id")), schema_name.upper(), table_name.upper())
    hit = _column_cache.get(key)
    if hit and time.monotonic() - hit[0] < _COLUMN_CACHE_TTL_S:
        return hit[1]
    cols = await inspect_table_columns(config, schema_name, table_name)
    cols = [{"name": c["name"], "type": c.get("type") or "", "is_primary_key": bool(c.get("is_primary_key"))}
            for c in cols or []]
    if not cols:
        raise ValueError(f"Table {table_name} is not present in schema {schema_name} (or has no visible columns).")
    _column_cache[key] = (time.monotonic(), cols)
    return cols


def forget_columns(datasource_id: str) -> None:
    """Drop cached column metadata for a datasource (after a re-declaration)."""
    for k in [k for k in _column_cache if k[0] == str(datasource_id)]:
        _column_cache.pop(k, None)


class TableShape:
    """
    Everything one declared table needs for reading: its columns with types,
    which are storable (strict governance), and the row key. Built once per
    request from live metadata + strict governance.
    """

    def __init__(self, source: dict[str, Any], cols: list[dict], strict_governance: Any):
        self.source = source
        self.schema = source.get("schema_name")
        self.table = source["table_name"]
        self.columns = [c["name"] for c in cols]
        self.types = {c["name"].upper(): c["type"] for c in cols}
        self.storable = [
            c for c in self.columns
            if not strict_governance.should_mask(c, self.table)
            and not strict_governance.is_restricted_column(c, self.table)
        ]
        pk = [c["name"] for c in cols if c["is_primary_key"]]
        self.key_columns, self.key_kind = resolve_row_key(
            declared=source.get("key_columns") or None, pk_columns=pk, storable_columns=self.storable,
        )
        self.filters = effective_row_filters(source)

    def matchable_columns(self) -> list[str]:
        """Columns read when locating a row: key + storable (for the snapshot)."""
        seen: list[str] = []
        for c in [*self.key_columns, *self.storable]:
            if c not in seen:
                seen.append(c)
        return seen


async def load_shape(config: dict, schema_name: str, source: dict[str, Any],
                     tenant_id: str, db) -> TableShape:
    """Live columns + STRICT governance (no clearance) for one declared table."""
    from app.modules.nl_query.column_governance import load_governance

    cols = await table_columns(config, schema_name, source["table_name"])
    strict = await load_governance(
        datasource_id=str(config["datasource_id"]), schema_name=schema_name,
        tenant_id=tenant_id, db=db, clearance=None,
    )
    return TableShape(source, cols, strict)


async def find_row(config: dict, shape: TableShape, row_key: dict[str, Any]) -> Optional[dict[str, Any]]:
    """
    Locate ONE live row by key. Returns the row dict or None when no row (or
    more than one — an ambiguous fingerprint is treated as not found rather
    than guessed) matches.
    """
    from app.modules.nl_query.executor import execute_sql

    wanted = {c: norm_value(row_key.get(c, row_key.get(c.upper()))) for c in shape.key_columns}
    sql = build_match_sql(
        engine=config.get("engine", "postgresql"), schema=shape.schema, table=shape.table,
        columns=shape.matchable_columns(), types=shape.types, filters=shape.filters, row_key=wanted,
    )
    result = await execute_sql(config, sql, max_rows=MAX_MATCH_ROWS)
    target = row_key_hash(wanted)
    matches = [r for r in rows_as_dicts(result) if row_key_hash(extract_key(r, shape.key_columns)) == target]
    return matches[0] if len(matches) == 1 else None


async def read_all_rows(config: dict, shape: TableShape, max_rows: int = MAX_MATCH_ROWS) -> list[dict[str, Any]]:
    """Every (filtered) row's matchable columns — used by the indexer's stale check."""
    from app.modules.nl_query.executor import execute_sql

    sql = build_match_sql(
        engine=config.get("engine", "postgresql"), schema=shape.schema, table=shape.table,
        columns=shape.matchable_columns(), types=shape.types, filters=shape.filters, row_key={},
    )
    return rows_as_dicts(await execute_sql(config, sql, max_rows=max_rows))


async def browse(
    *,
    config: dict,
    schema_name: str,
    source: dict[str, Any],
    tenant_id: str,
    clearance: Any,
    db,
    offset: int,
    limit: int,
    sort: Optional[str],
    descending: bool,
    filter_column: Optional[str],
    filter_text: Optional[str],
    apply_filters: bool,
) -> dict[str, Any]:
    """
    One page of the TOAD-like grid. Returns columns (with their governance
    state for THIS caller), rows (masked for this caller), each row's key and
    key hash, whether more rows exist, and — on the first page only — a
    best-effort total count.
    """
    from app.modules.nl_query.column_governance import MASK_PLACEHOLDER, load_governance
    from app.modules.nl_query.executor import execute_sql

    engine = config.get("engine", "postgresql")
    shape = await load_shape(config, schema_name, source, tenant_id, db)
    caller_gov = await load_governance(
        datasource_id=str(config["datasource_id"]), schema_name=schema_name,
        tenant_id=tenant_id, db=db, clearance=clearance,
    )

    # Restricted-for-this-caller columns are never selected at all.
    hidden = [c for c in shape.columns if caller_gov.is_restricted_column(c, shape.table)]
    visible = [c for c in shape.columns if c not in hidden]
    masked = {c for c in visible if caller_gov.should_mask(c, shape.table)}
    # Key columns are always read (they identify the row). They are a subset of
    # the STRICTLY ungoverned columns (resolve_row_key), so returning their
    # values in `row_key` can never expose a governed value to anyone.
    read_cols = list(dict.fromkeys([*visible, *shape.key_columns]))

    by_upper = {c.upper(): c for c in shape.columns}
    sort_col = by_upper.get((sort or "").upper())
    order = [sort_col] if sort_col and sort_col in visible else shape.key_columns
    contains = None
    if filter_column and filter_text and (filter_column.upper() in by_upper):
        fcol = by_upper[filter_column.upper()]
        if fcol in visible and fcol not in masked and is_orderable(shape.types.get(fcol.upper(), "")):
            contains = (fcol, filter_text)
    filters = shape.filters if apply_filters else []

    sql = build_page_sql(
        engine=engine, schema=shape.schema, table=shape.table, columns=read_cols, types=shape.types,
        order_columns=order, descending=descending, offset=offset, limit=limit,
        filters=filters, contains=contains,
    )
    result = await execute_sql(config, sql, max_rows=MAX_PAGE_ROWS + 1)
    rows = rows_as_dicts(result)
    has_more = len(rows) > limit
    rows = rows[:limit]

    total: Optional[int] = None
    if offset == 0:
        try:
            cnt = await execute_sql(
                config,
                build_count_sql(engine=engine, schema=shape.schema, table=shape.table, types=shape.types,
                                filters=filters, contains=contains),
                max_rows=1,
            )
            total = int((cnt.get("rows") or [[0]])[0][0])
        except Exception as exc:  # noqa: BLE001 — a count is a nicety, never fatal
            logger.info("Row count for %s failed: %s", shape.table, exc)

    out_rows = []
    for r in rows:
        upper = {k.upper(): v for k, v in r.items()}
        key = extract_key(r, shape.key_columns)
        values = []
        for c in visible:
            v = upper.get(c.upper())
            values.append(MASK_PLACEHOLDER if (c in masked and v is not None) else v)
        out_rows.append({"values": values, "row_key": key, "row_key_hash": row_key_hash(key)})

    return {
        "table_name": shape.table,
        "key_kind": shape.key_kind,
        "key_columns": shape.key_columns,
        "columns": [
            {"name": c, "type": shape.types.get(c.upper(), ""), "is_key": c in shape.key_columns,
             "masked": c in masked}
            for c in visible
        ],
        "hidden_columns": hidden,
        "rows": out_rows,
        "offset": offset,
        "limit": limit,
        "has_more": has_more,
        "total": total,
        "filters_applied": filters,
    }
