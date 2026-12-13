"""Reject guessed literals on explicitly documented lookup-code columns.

This does not map natural language to codes. Without an approved binding, the
SQL must resolve the requested label using the documented lookup, rather than
guessing a plausible code and reporting an executable zero as fact. Explicit
user-supplied codes remain valid. Unannotated columns are outside this guard.
"""
from __future__ import annotations

import re

from sqlalchemy import select, func, text
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from app.db.models.annotation import ColumnAnnotation


# A reference only counts when the annotation NAMES the lookup it points at.
# Matching the bare word "lookup" also matched the lookup master's OWN key
# columns: PYCODMAS.PYHDRCDE reads "Discriminator identifying which business
# code domain this lookup row belongs to" and PYCODMAS.PYCOMCDE reads
# "Lookup-master namespace or company code". A literal on either of those is
# the documented join pattern ITSELF -- PYHDRCDE = 'ST', PYCOMCDE = '999', and
# the per-datasource dialect REQUIRES the second on every lookup join -- not a
# category value guessed from a label. Guarding them rejected the only correct
# way to resolve a code, so a label lookup could never be written at all:
# measured 2026-10-22 on ERA HR DB, the generator retried three times and the
# turn died with "Could not reliably resolve the requested code values."
#
# Requiring a NAMED target keeps every genuinely referencing column guarded,
# because those annotations say what they point to ("DG + PYCODMAS.PYSOFCDE",
# "AD-prefixed -> PYCODMAS"). Measured on the same datasource: 21 guarded
# columns -> 19, losing exactly PYCODMAS.PYCOMCDE and PYCODMAS.PYHDRCDE.
_LOOKUP_REFERENCE = re.compile(
    r"\b(?:JOIN|cross.references|refers?\s+to)\s+[`\"']?([A-Za-z][A-Za-z0-9_]{3,})", re.I)


def _categorical_code(annotation: str) -> bool:
    if not re.search(r"\bcodes?\b", annotation, re.I):
        return False
    if _LOOKUP_REFERENCE.search(annotation):
        return True
    # A documented type/category enumeration is a categorical code even when
    # its relationship was never registered. Choosing an example code for a
    # different label (annual -> EL001/Earned) is still an ungrounded mapping.
    examples = set(re.findall(r"\b[A-Z]{1,6}\d{2,6}\b", annotation, re.I))
    return len(examples) >= 2 and bool(re.search(r"\b(?:type|category|categories)\b", annotation, re.I))


def _user_supplied_code(value: str, question: str, pattern: bool = False) -> bool:
    token = value.strip("%_") if pattern else value
    if not token:
        return False
    word = r"(?<!\w)" + re.escape(token) + r"(?!\w)"
    if not re.search(word, question, re.I):
        return False
    # 'ACTIVE' appears in a natural-language request but is not thereby an
    # explicit code. Numeric/composite identifiers or explicit code/flag
    # wording distinguish supplied literals from labels to resolve.
    return bool((re.search(r"\d", token) and re.fullmatch(r"[\w-]+", token)) or re.search(
        r"\b(?:codes?|flags?|literal)\b.{0,24}" + word + "|" + word +
        r".{0,20}\b(?:codes?|flags?)\b", question, re.I))


_STRUCTURAL_EQ = re.compile(r"([A-Za-z0-9_]+)\s*=\s*'([^']*)'")


def structural_literals(conditions) -> set[tuple[str, str]]:
    """(COLUMN, literal) pairs this system itself supplies.

    A discriminated lookup join is only expressible by pinning the
    discriminator: PYCODMAS.PYHDRCDE = 'DV' is HOW you reach the division
    domain, not a guess at what the user meant. The same holds for a lookup
    source's row filter (PYCOMCDE = '999').

    Those literals arrive from table_relationships.join_condition and
    m3_code_lookup_sources, both curated by a human. Treating them as
    "ungrounded" rejected the only correct way to write the query, and no
    regeneration could ever satisfy it — measured 2026-10-23 as three
    identical rejections then a hard RuntimeError on "How many employees are
    in the ADMINISTRATION division?".

    Deliberately keyed on (column, literal), not column alone: pinning
    PYHDRCDE to a domain the schema documents is structural, inventing a
    different value for the same column is still a guess.
    """
    grounded: set[tuple[str, str]] = set()
    for condition in conditions:
        for column, value in _STRUCTURAL_EQ.findall(condition or ""):
            grounded.add((column.upper(), value))
    return grounded


def ungrounded_lookup_filters(sql: str, question: str, annotations: dict[tuple[str, str], str],
                             engine: str = "oracle",
                             grounded_literals: set[tuple[str, str]] | None = None) -> list[str]:
    """Inspect equality/IN/LIKE filters and explicit composite lookup joins.

    Aliases are scoped to their SELECT; ambiguous unqualified columns and
    derived expressions are skipped. There is no row-value guessing or SQL
    mutation, and subquery-based lookup resolution is allowed.
    """
    dialect = {"postgresql": "postgres", "mssql": "tsql", "delta_lakehouse": "spark"}.get(engine, engine)
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except Exception:
        return []
    if tree is None:
        return []
    annotated = {(t.upper(), c.upper()): a for (t, c), a in annotations.items()
                 if _categorical_code(a)}
    issues = []
    for scope in traverse_scope(tree):
        sources = {alias.upper(): source.name.upper() for alias, source in scope.sources.items()
                   if isinstance(source, exp.Table)}
        conditions = [scope.expression.args.get(k) for k in ("where", "having")]
        conditions += [c for c in scope.expression.find_all(exp.Case)
                       if c.find_ancestor(exp.Select) is scope.expression]
        conditions += [j.args.get("on") for j in scope.expression.args.get("joins", [])]
        for clause in conditions:
            if clause is None:
                continue
            for predicate in clause.find_all(exp.EQ, exp.NEQ, exp.In, exp.Like, exp.ILike):
                if predicate.find_ancestor(exp.Select) is not scope.expression:
                    continue
                if isinstance(predicate, exp.In) and predicate.args.get("query"):
                    query = predicate.args["query"]
                    child_columns = list(predicate.this.find_all(exp.Column))
                    select_node = query.this if isinstance(query, exp.Subquery) else query
                    lookup_tables = list(query.find_all(exp.Table))
                    if (len(child_columns) == 1 and isinstance(select_node, exp.Select)
                            and len(select_node.expressions) == 1
                            and isinstance(select_node.expressions[0], exp.Column) and len(lookup_tables) == 1):
                        child = child_columns[0]
                        child_table = sources.get(child.table.upper()) if child.table else (
                            next(iter(sources.values())) if len(sources) == 1 else None)
                        a = annotated.get((child_table, child.name.upper()), "")
                        lookup_table = lookup_tables[0].name
                        if (a and ("||" in a or re.search(r"\bconcatenat\w*\b", a, re.I))
                                and re.search(r"\b(?:JOIN|cross.references|refers?\s+to)\s+[`\"']?" +
                                              re.escape(lookup_table) + r"\b", a, re.I)):
                            issues.append(f"{child_table}.{child.name.upper()} requires a composite lookup "
                                          f"reference, not a bare suffix from {lookup_table}. {a[:700]}")
                    continue
                columns = list(predicate.find_all(exp.Column))
                # Comparing a prefixed child code to only the lookup's suffix
                # is another executable false-zero path. An explicit composite
                # JOIN PATTERN is a structural constraint, not model judgment.
                if (isinstance(predicate, exp.EQ) and len(columns) == 2
                        and not list(predicate.find_all(exp.DPipe, exp.Concat))):
                    for child, lookup in (columns, list(reversed(columns))):
                        child_table = sources.get(child.table.upper()) if child.table else None
                        lookup_table = sources.get(lookup.table.upper()) if lookup.table else None
                        a = annotated.get((child_table, child.name.upper()), "")
                        if (a and lookup_table and ("||" in a or re.search(r"\bconcatenat\w*\b", a, re.I))
                                and re.search(r"\b(?:JOIN|cross.references|refers?\s+to)\s+[`\"']?" +
                                              re.escape(lookup_table) + r"\b", a, re.I)):
                            issues.append(f"{child_table}.{child.name.upper()} is a composite lookup code, "
                                          f"not a bare {lookup_table}.{lookup.name.upper()} value. "
                                          f"Use the documented composite JOIN PATTERN. {a[:700]}")
                if len(columns) != 1:
                    continue
                col = columns[0]
                if col.table:
                    table = sources.get(col.table.upper())
                else:
                    candidates = [t for t in sources.values() if (t, col.name.upper()) in annotated]
                    table = candidates[0] if len(candidates) == 1 and len(sources) == 1 else None
                annotation = annotated.get((table, col.name.upper()))
                if not annotation:
                    continue
                literals = [str(v.this) for v in predicate.find_all(exp.Literal)]
                invented = [v for v in literals if not _user_supplied_code(
                    v, question, isinstance(predicate, (exp.Like, exp.ILike)))
                    and (col.name.upper(), v) not in (grounded_literals or set())]
                if invented:
                    issues.append(f"{table}.{col.name.upper()} compares to ungrounded code(s) "
                                  f"{', '.join(repr(v) for v in invented)}. Resolve the requested "
                                  f"label through its documented lookup instead. {annotation[:700]}")
    return list(dict.fromkeys(issues))


async def lookup_filter_issues(*, sql: str, question: str, datasource_id: str,
                              tenant_id: str, schema_name: str, known_columns: dict,
                              engine: str, db) -> list[str]:
    if db is None or not known_columns:
        return []
    # Restrict to the same authorized columns the generator/column validator
    # saw. No annotation for a masked column reaches feedback or diagnostics.
    rows = (await db.execute(select(ColumnAnnotation.table_name, ColumnAnnotation.column_name,
                                   ColumnAnnotation.annotation).where(
        ColumnAnnotation.datasource_id == datasource_id, ColumnAnnotation.tenant_id == tenant_id,
        ColumnAnnotation.schema_name == schema_name,
        func.upper(ColumnAnnotation.table_name).in_([t.upper() for t in known_columns]),
    ))).all()
    permitted = {(t.upper(), c.upper()) for t, columns in known_columns.items() for c in columns}
    annotations = {(t.upper(), c.upper()): a for t, c, a in rows
                   if a and (t.upper(), c.upper()) in permitted}
    # Literals the curated metadata itself supplies are grounded by
    # construction — see structural_literals().
    conditions: list[str] = []
    try:
        rows = (await db.execute(text("""
            SELECT join_condition FROM table_relationships
            WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
              AND schema_name = :schema
              AND coalesce(btrim(join_condition), '') <> ''
        """), {"ds": str(datasource_id), "tid": tenant_id, "schema": schema_name})).all()
        conditions = [r[0] for r in rows]
        src = (await db.execute(text("""
            SELECT filter_column, filter_value FROM m3_code_lookup_sources
            WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
              AND schema_name = :schema
              AND coalesce(btrim(filter_column), '') <> ''
        """), {"ds": str(datasource_id), "tid": tenant_id, "schema": schema_name})).all()
        conditions += [f"{c} = '{v}'" for c, v in src if c and v is not None]
    except Exception:
        # Fail OPEN on the exemption, never on the guard: a metadata read that
        # fails leaves the guard exactly as strict as it was before.
        conditions = []
    return ungrounded_lookup_filters(sql, question, annotations, engine,
                                     structural_literals(conditions))


async def missing_lookup_tables(issues: list[str], *, datasource_id: str, tenant_id: str,
                                schema_name: str, selected_tables: list[str], allowed_tables,
                                db) -> list[str]:
    """Complete a rejected filter's documented lookup context, never its code.

    Retrieval can omit a lookup when the relationship catalog is incomplete.
    Only registered, non-stale annotated lookup sources explicitly named by a
    column's JOIN/reference annotation qualify. The caller's table grant still
    applies; an empty grant authorizes nothing. At most two extra dependencies
    are allowed in this bounded syntax-repair cycle.
    """
    if db is None or (allowed_tables is not None and not allowed_tables):
        return []
    rows = (await db.execute(text("""
        SELECT DISTINCT s.table_name FROM m3_code_lookup_sources s
        JOIN table_annotations a ON a.datasource_id=s.datasource_id
          AND a.tenant_id=s.tenant_id AND a.schema_name=s.schema_name
          AND UPPER(a.table_name)=UPPER(s.table_name)
        WHERE s.datasource_id=CAST(:ds AS uuid) AND s.tenant_id=:tid
          AND s.schema_name=:schema AND a.is_stale=false
    """), {"ds": str(datasource_id), "tid": tenant_id, "schema": schema_name})).scalars().all()
    selected = {t.upper() for t in selected_tables}
    allowed = {t.upper() for t in allowed_tables} if allowed_tables is not None else None
    repairs = []
    for table in rows:
        name = table.upper()
        if name in selected or (allowed is not None and name not in allowed):
            continue
        if any(re.search(r"\b(?:JOIN|cross.references|refers?\s+to)\s+[`\"']?" +
                         re.escape(table) + r"\b", issue, re.I) for issue in issues):
            repairs.append(table)
    return sorted(repairs)[:2]
