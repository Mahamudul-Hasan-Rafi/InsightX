"""Authorized relationship retrieval and bounded graph-first bridge recovery.

The relational store is the authority. AGE may propose paths, but every edge
and every referenced join identifier is checked against current metadata before
it can influence a candidate pool or prompt. No knowledge-graph candidate or
column embedding storage is read here.
"""
from __future__ import annotations

import asyncio
from collections import deque
import re
import uuid

from sqlalchemy import text
import sqlglot
from sqlglot import exp

from app.modules.nl_query.column_governance import hide_restricted_columns

TRUSTED_METHODS = ("manual", "fk_constraint", "value_overlap_verified")
_IDENT = r'[A-Za-z_][A-Za-z0-9_$#]*'
_QUALIFIED = re.compile(rf'(?<![\w$#])(?:"?({_IDENT})"?\.)?"?({_IDENT})"?\."?({_IDENT})"?(?![\w$#])')
_TOKEN = re.compile(rf'(?<![\w$#])({_IDENT})(?![\w$#])')


def join_rule_column_pairs(rule) -> list[tuple[str, str]]:
    """Physical qualified references in a curated predicate and its note.

    This helper marks extra transformed-key columns for deep context; the
    validator below separately checks AST-only unqualified references.
    """
    no_literals = re.sub(r"'(?:''|[^'])*'", "''", rule or "")
    return list(dict.fromkeys((table, column) for _, table, column
                             in _QUALIFIED.findall(no_literals)))


def relationship_key(edge: dict) -> tuple:
    """Case-insensitive and direction-independent physical edge identity."""
    return tuple(sorted((
        ((edge.get("from_table") or "").casefold(), (edge.get("from_column") or "").casefold()),
        ((edge.get("to_table") or "").casefold(), (edge.get("to_column") or "").casefold()),
    )))


def join_condition_is_visible(rule, visible_columns, *, schema_name=None,
                              endpoints=None, forbidden_columns=None) -> bool:
    """Fail closed on unbindable SQL identifiers, including transformed joins.

    Existing curated rules may carry a trailing NOTE. Preserve that warning,
    but inspect its physical identifiers as well as the executable predicate.
    A hidden bare-column token in a note rejects the complete rule rather than
    leaking it or silently discarding a business-critical warning.
    """
    if not rule or not rule.strip():
        return True
    visible = {str(t).casefold(): {str(c).casefold() for c in cols}
               for t, cols in visible_columns.items()}
    endpoint_set = {str(t).casefold() for t in endpoints or visible}
    # Remove SQL literals before scanning prose; code values aren't identifiers.
    no_literals = re.sub(r"'(?:''|[^'])*'", "''", rule)
    # Qualified columns are checked against their OWN table below. A hidden
    # B.NAME must not veto an otherwise permitted A.NAME (the governance
    # module deliberately avoids that historical schema-wide-name bug).
    unqualified_text = _QUALIFIED.sub(" ", no_literals)
    tokens = {m.group(1).casefold() for m in _TOKEN.finditer(unqualified_text)}
    if tokens.intersection({str(c).casefold() for c in forbidden_columns or ()}):
        return False
    for schema, table, column in _QUALIFIED.findall(no_literals):
        if schema and schema_name and schema.casefold() != schema_name.casefold():
            return False
        if column.casefold() not in visible.get(table.casefold(), set()):
            return False
    predicate = re.split(r"(?:^|\n)\s*NOTE\s*:", rule, maxsplit=1, flags=re.I)[0].strip()
    try:
        statements = sqlglot.parse("SELECT 1 WHERE " + predicate, read="oracle")
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            return False
        query = statements[0]
        # Join conditions are predicates, never subqueries or additional SQL.
        if query.args.get("from") or query.args.get("from_") or query.args.get("joins"):
            return False
        if len(list(query.find_all(exp.Select))) != 1 or any(query.find_all(exp.Table)):
            return False
        for column in query.find_all(exp.Column):
            name = column.name.casefold()
            table = column.table.casefold()
            schema = column.db.casefold()
            if schema and schema_name and schema != schema_name.casefold():
                return False
            if table:
                if name not in visible.get(table, set()):
                    return False
            elif sum(name in visible.get(t, set()) for t in endpoint_set) != 1:
                # An unqualified ambiguous column would force the model to guess.
                return False
        return bool(query.args.get("where"))
    except (sqlglot.errors.ParseError, ValueError):
        return False


async def load_column_visibility(datasource_id, schema_name, tenant_id, db, *,
                                 allowed_tables=None, clearance=None):
    """Current metadata visibility, including tables without prose/index rows.

    No limit is applied before authorization. Restricted metadata is kept only
    in an internal deny set to vet join-rule prose and is never returned as a
    visible object. Binary columns follow the existing generation/validation
    policy, so a bridge cannot depend on a column DDL would omit.
    """
    from app.modules.nl_query.context_builder import BINARY_COLUMN_TYPE_PATTERN
    params = {"ds": str(uuid.UUID(str(datasource_id))), "tenant": tenant_id,
              "schema": schema_name}
    grant = ""
    if allowed_tables is not None:
        grant = " AND c.table_name=ANY(:allowed)"
        params["allowed"] = sorted(allowed_tables)
    rows = (await db.execute(text("""
        SELECT c.table_name,c.column_name,c.sensitivity_tag,c.data_type
        FROM column_annotations c
        WHERE c.datasource_id=CAST(:ds AS uuid) AND c.tenant_id=:tenant
          AND c.schema_name=:schema AND NOT coalesce(c.is_stale,false)
          AND NOT EXISTS (SELECT 1 FROM table_annotations t
              WHERE t.datasource_id=c.datasource_id AND t.tenant_id=c.tenant_id
                AND t.schema_name=c.schema_name AND t.table_name=c.table_name
                AND coalesce(t.is_stale,false))
    """ + grant + " ORDER BY c.table_name,c.column_name"), params)).mappings().all()
    hide = hide_restricted_columns(clearance)
    visible, forbidden = {}, {}
    for row in rows:
        table, column = row["table_name"], row["column_name"]
        if ((hide and (row["sensitivity_tag"] or "").casefold() == "restricted")
                or re.search(BINARY_COLUMN_TYPE_PATTERN, row["data_type"] or "", re.I)):
            forbidden.setdefault(table, set()).add(column)
            continue
        visible.setdefault(table, {})[column] = dict(row)
    return visible, forbidden


async def load_trusted_relationships(datasource_id, schema_name, tenant_id, db, *,
                                     allowed_tables=None, clearance=None,
                                     visibility=None) -> list[dict]:
    """Only currently usable, authorized relationships from approved storage."""
    if visibility is None:
        visibility = await load_column_visibility(datasource_id, schema_name, tenant_id, db,
            allowed_tables=allowed_tables, clearance=clearance)
    visible, forbidden = visibility
    tables = {t.casefold(): t for t in visible}
    columns = {t.casefold(): {c.casefold(): c for c in cols} for t, cols in visible.items()}
    params = {"ds": str(uuid.UUID(str(datasource_id))), "tenant": tenant_id,
              "schema": schema_name, "methods": list(TRUSTED_METHODS)}
    grant = ""
    if allowed_tables is not None:
        grant = " AND r.from_table=ANY(:allowed) AND r.to_table=ANY(:allowed)"
        params["allowed"] = sorted(allowed_tables)
    rows = (await db.execute(text("""
        SELECT r.id,r.from_table,r.from_column,r.to_table,r.to_column,
               r.relationship_type,r.join_condition,r.discovery_method,r.is_discovered
        FROM table_relationships r
        WHERE r.datasource_id=CAST(:ds AS uuid) AND r.tenant_id=:tenant
          AND r.schema_name=:schema AND r.discovery_method=ANY(:methods)
    """ + grant + " ORDER BY r.from_table,r.from_column,r.to_table,r.to_column,r.id"), params)).mappings().all()
    out, seen = [], set()
    for row in rows:
        edge = dict(row)
        f, t = edge["from_table"].casefold(), edge["to_table"].casefold()
        fc, tc = edge["from_column"].casefold(), edge["to_column"].casefold()
        if fc not in columns.get(f, {}) or tc not in columns.get(t, {}):
            continue
        edge.update(from_table=tables[f], to_table=tables[t],
                    from_column=columns[f][fc], to_column=columns[t][tc],
                    id=str(edge["id"]))
        denied = set().union(*(cols for table, cols in forbidden.items()
                              if table.casefold() in (f, t)))
        if not join_condition_is_visible(edge.get("join_condition"), visible,
                schema_name=schema_name, endpoints=(tables[f], tables[t]), forbidden_columns=denied):
            continue
        edge["required_tables"] = list(dict.fromkeys([tables[f], tables[t]] +
            [tables[name.casefold()] for name, _ in join_rule_column_pairs(edge.get("join_condition"))]))
        key = relationship_key(edge)
        # Prefer a curated transformed condition over a duplicate equality.
        if key in seen:
            existing = next(e for e in out if relationship_key(e) == key)
            if edge.get("join_condition") and not existing.get("join_condition"):
                out[out.index(existing)] = edge
            continue
        seen.add(key)
        out.append(edge)
    return out


def shortest_trusted_paths(edges, seeds, *, max_hops=2):
    """Complete deterministic BFS, independent of AGE health or row caps."""
    max_hops = max(1, min(3, int(max_hops)))
    adjacency = {}
    for edge in sorted(edges, key=lambda e: (relationship_key(e), e.get("id", ""))):
        f, t = edge["from_table"], edge["to_table"]
        adjacency.setdefault(f, []).append((t, edge))
        adjacency.setdefault(t, []).append((f, edge))
    paths = []
    for index, start in enumerate(seeds):
        queue = deque([(start, [start], [])])
        visited, found = {start}, {}
        while queue:
            current, nodes, joins = queue.popleft()
            if len(joins) >= max_hops:
                continue
            for neighbor, edge in adjacency.get(current, []):
                if neighbor in visited:
                    continue
                visited.add(neighbor)
                path = (nodes + [neighbor], joins + [edge])
                found[neighbor] = path
                queue.append((neighbor, *path))
        for end in seeds[index + 1:]:
            if end in found:
                nodes, joins = found[end]
                paths.append({"tables": nodes, "edges": joins,
                              "hop_count": len(joins), "source": "table_relationships"})
    return sorted(paths, key=lambda p: (p["hop_count"], seeds.index(p["tables"][0]),
                   seeds.index(p["tables"][-1]), tuple(p["tables"])))


async def expand_candidates(datasource_id, schema_name, tenant_id, db, *,
                            semantic_candidates, protected_tables=None,
                            allowed_tables=None, clearance=None, max_hops=2,
                            top_k=12, max_extra=12):
    """Recover bridge components without consuming an unbounded context budget.

    Only final-window seeds and explicit protected seeds require connectivity.
    The rest of the 24 semantic candidates remain available to the reranker;
    connecting arbitrary low-ranked candidates would protect unrelated tables.
    """
    max_hops = max(1,min(3,int(max_hops)))
    # Legacy callers pass twelve. The model-first policy may complete a
    # fourteen-table selection plus bounded required bridges afterward.
    top_k = max(1,min(36,int(top_k)))
    max_extra = max(0,min(12,int(max_extra)))
    visibility = await load_column_visibility(datasource_id, schema_name, tenant_id, db,
        allowed_tables=allowed_tables, clearance=clearance)
    visible, _ = visibility
    canonical = {t.casefold(): t for t in visible}
    candidates = list(dict.fromkeys(canonical[t.casefold()] for t in semantic_candidates
                                   if t.casefold() in canonical))[:24]
    protected = {canonical[t.casefold()] for t in protected_tables or ()
                 if t.casefold() in canonical}
    # Protected exact evidence must not disappear at candidate truncation.
    candidates += sorted(protected.difference(candidates), key=lambda t: (t.casefold(), t))
    if len(protected) > top_k:
        raise ValueError("retrieval_insufficient: protected exact tables exceed table ceiling")
    edges = await load_trusted_relationships(datasource_id, schema_name, tenant_id, db,
        allowed_tables=allowed_tables, clearance=clearance, visibility=visibility)
    seeds = list(dict.fromkeys(candidates[:top_k] + [t for t in candidates if t in protected]))
    diagnostics = {"trusted_relationship_count": len(edges), "age_validated_edges": 0,
                   "age_rejected_edges": 0, "age_status": "unavailable",
                   "admitted_components": [], "rejected_components": [], "max_hops": min(3,max_hops)}
    # AGE is advisory; BFS still finds omitted paths and chooses the shortest.
    try:
        from app.core.config import settings
        from app.modules.nl_query.schema_graph import find_join_paths_sync
        age = await asyncio.to_thread(find_join_paths_sync, settings.database_url,
            str(datasource_id), seeds, min(3,max_hops), tenant_id=tenant_id, schema_name=schema_name)
        authoritative = {relationship_key(e) for e in edges}
        diagnostics["age_validated_edges"] = sum(relationship_key(e) in authoritative for e in age)
        diagnostics["age_rejected_edges"] = len(age) - diagnostics["age_validated_edges"]
        diagnostics["age_status"] = "validated" if age else "empty_or_unavailable"
    except Exception as exc:
        diagnostics["age_status"] = "fallback:" + type(exc).__name__
    admitted, extra = [], set()
    for path in shortest_trusted_paths(edges, seeds, max_hops=max_hops):
        # A curated transformed rule may also name a third permitted table.
        # Admit that structural dependency with the whole path so generation
        # receives DDL for every table the trusted predicate references.
        required = set().union(*(set(e.get("required_tables") or
                                    (e["from_table"],e["to_table"])) for e in path["edges"]))
        component = set(path["tables"]) | required
        ordered_component = path["tables"] + sorted(component.difference(path["tables"]),
                                                     key=lambda t: (t.casefold(),t))
        bridges = component.difference((path["tables"][0],path["tables"][-1]))
        if not bridges:
            admitted.append(path)
            continue
        addition = component.difference(candidates)
        reason = None
        if len(protected | component) > top_k:
            reason = "protected_context_ceiling"
        elif len(extra | addition) > min(12,max_extra) or len(candidates) + len(addition) > 36:
            reason = "structural_candidate_ceiling"
        record = {"tables": ordered_component, "bridges": sorted(bridges),
                  "relationship_ids": [e["id"] for e in path["edges"]]}
        if reason:
            diagnostics["rejected_components"].append({**record, "reason": reason})
            continue
        protected |= component
        extra |= addition
        candidates += [t for t in ordered_component if t not in candidates]
        admitted.append({**path, "tables": ordered_component})
        diagnostics["admitted_components"].append(record)
    # Do not return a direct edge whose endpoints lose final selection; caller
    # filters all paths again to selected tables before building SQL context.
    join_paths = []
    seen = set()
    for path in admitted:
        for edge in path["edges"]:
            key = relationship_key(edge)
            if key not in seen:
                join_paths.append({**edge, "graph_source": "table_relationships",
                                   "path_tables": path["tables"], "path_hops": path["hop_count"]})
                seen.add(key)
    return {"candidate_tables": candidates, "protected_tables": sorted(protected),
            "join_paths": join_paths, "diagnostics": diagnostics}
