"""
app/modules/code_domains/declarations.py
────────────────────────────────────────
Live-schema checks for lookup-table declarations (0026).

A lookup table may only be declared if it EXISTS in the target database, and
every column a structure hint names must exist on it. The UI only offers live
tables (list_table_options), but the server re-checks — a client that skips
the dropdown must not be able to declare a phantom table (the PYLEVDTL1
incident: annotations for tables that did not exist fed retrieval for weeks).

Names are CANONICALISED to the live casing here. The indexer and the data
browser quote identifiers exactly as stored, and Oracle treats a quoted name
case-sensitively, so storing what the user typed ("pycodmas") would make
every later read fail with ORA-00942.

Both functions read the schema with ONE data-dictionary query
(schema_inspector.discover_schema_columns, ~0.3 s warm on ORBHRM). The table
browse/search endpoints are deliberately NOT reused: on Oracle they run a live
COUNT(*) per small table, far too slow for a dropdown.
"""

from __future__ import annotations

from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession


async def _snapshot(datasource_id: str, tenant_id: str, schema_name: str, db: AsyncSession) -> tuple[dict, dict]:
    """(runtime config, {TABLE_UPPER: (canonical_table, {COL_UPPER: canonical_col})})."""
    from app.modules.datasources.schema_inspector import discover_schema_columns
    from app.modules.datasources.service import get_datasource_runtime_config

    config = await get_datasource_runtime_config(datasource_id, tenant_id, db)
    config["schema_name"] = schema_name
    tables = await discover_schema_columns(config, schema_name)
    index = {
        str(t).upper(): (str(t), {str(c["name"]).upper(): str(c["name"]) for c in cols or []})
        for t, cols in (tables or {}).items()
    }
    return config, index


def _allowed(name: str, allowed_tables: Optional[set[str]]) -> bool:
    """None = unrestricted (the admin sentinel); otherwise case-insensitive membership."""
    return allowed_tables is None or name.upper() in {t.upper() for t in allowed_tables}


async def list_table_options(
    datasource_id: str, tenant_id: str, schema_name: str,
    allowed_tables: Optional[set[str]], db: AsyncSession,
) -> list[dict[str, Any]]:
    """Every live table/view in the schema the caller may see, with its column count."""
    _, index = await _snapshot(datasource_id, tenant_id, schema_name, db)
    return sorted(
        ({"name": canon, "column_count": len(cols)}
         for canon, cols in index.values() if _allowed(canon, allowed_tables)),
        key=lambda t: t["name"].upper(),
    )


async def validate_declaration(
    payload: Any,
    *,
    datasource_id: str,
    tenant_id: str,
    schema_name: str,
    table_name: str,
    allowed_tables: Optional[set[str]],
    db: AsyncSession,
) -> str:
    """
    Check a structure against the live table and canonicalise every name ON
    THE PAYLOAD (mutated in place). Returns the canonical table name.

    Raises ValueError with a message that starts with "Invalid" (-> 422 via
    the router) for anything that does not exist, and PermissionError when
    the caller may not see the table.
    """
    _, index = await _snapshot(datasource_id, tenant_id, schema_name, db)
    entry = index.get(table_name.upper())
    if entry is None:
        raise ValueError(f"Invalid table: {table_name} is not present in schema {schema_name}.")
    canon_table, cols = entry
    if not _allowed(canon_table, allowed_tables):
        raise PermissionError(f"You don't have permission to access table {canon_table}.")

    def col(name: Optional[str], role: str) -> Optional[str]:
        if not name:
            return name
        hit = cols.get(name.upper())
        if hit is None:
            raise ValueError(f"Invalid {role}: {name} is not a column of {canon_table}.")
        return hit

    payload.key_columns = [col(c, "key column") for c in payload.key_columns] if payload.key_columns else None
    payload.code_column = col(payload.code_column, "code column")
    payload.label_column = col(payload.label_column, "label column")
    payload.discriminator_column = col(payload.discriminator_column, "category column")
    payload.parent_column = col(payload.parent_column, "parent column")
    if payload.parent_column and payload.code_column and payload.parent_column == payload.code_column:
        raise ValueError("Invalid hierarchy: the parent column must differ from the code column.")
    for f in payload.row_filters or []:
        f.column = col(f.column, "row filter column")
    return canon_table
