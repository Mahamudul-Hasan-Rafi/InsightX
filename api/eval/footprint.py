"""
eval/footprint.py
─────────────────
Phase A4 — the GOLD SCHEMA FOOTPRINT of a golden case: which tables, columns
and join edges any correct answer needs.

Derived from the reference SQL with sqlglot (so it does not depend on the
document's fabricated result rows), then adjusted by per-case overrides for
legitimately equivalent formulations.

Why this exists: end-to-end accuracy on these suites has a measured ±7pp noise
floor, so a retrieval change smaller than that is invisible there. Retrieval
itself is near-deterministic — whether the gold tables made it into the prompt
is a yes/no fact per run — so measuring against a footprint gives a usable
signal UNDERNEATH the end-to-end noise.

Names are upper-cased: ORBHRM identifiers are upper-case and Oracle folds
unquoted identifiers, so case must never decide a match.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
import json
from pathlib import Path


@dataclass
class Footprint:
    tables: set[str] = field(default_factory=set)
    columns: set[tuple[str, str]] = field(default_factory=set)
    # Direction-agnostic join edges between two DIFFERENT real tables:
    # frozenset({(TABLE, COLUMN), (TABLE, COLUMN)}). Composite / transformed
    # ON clauses (PYHDRCDE || PYSOFCDE = PYCATCDE) are recorded against every
    # column on each side, so "any of them present" counts as the bridge.
    joins: set[frozenset] = field(default_factory=set)
    # Joins whose ON clause is not a plain column equality (concatenation,
    # SUBSTR, RPAD...) — these need a relationship join_rule (plan §C2).
    transformed_joins: set[frozenset] = field(default_factory=set)
    # {table: {equivalent tables}} — any member satisfies the requirement.
    acceptable: dict[str, set[str]] = field(default_factory=dict)
    acceptable_columns: dict[tuple[str, str], set[tuple[str, str]]] = field(default_factory=dict)
    parse_error: str = ""

    def satisfied_tables(self, selected: set[str]) -> set[str]:
        """Required tables covered by `selected`, honouring equivalents."""
        sel = {s.upper() for s in selected}
        return {t for t in self.tables if t in sel or (self.acceptable.get(t, set()) & sel)}


def _real_tables(parsed: exp.Expression) -> tuple[dict[str, str], set[str]]:
    """alias/name -> real table (upper), and the set of real tables. CTE names excluded."""
    cte_names = {c.alias_or_name.upper() for c in parsed.find_all(exp.CTE)}
    alias_to_table: dict[str, str] = {}
    tables: set[str] = set()
    for t in parsed.find_all(exp.Table):
        name = (t.name or "").upper()
        if not name or name in cte_names or name == "DUAL":
            continue
        tables.add(name)
        alias_to_table[(t.alias or t.name).upper()] = name
    return alias_to_table, tables


def extract_footprint(sql: str, overrides: dict | None = None, dialect: str = "oracle") -> Footprint:
    """Build the footprint for one reference SQL. Never raises."""
    fp = Footprint()
    try:
        parsed = sqlglot.parse_one(sql, dialect=dialect)
    except Exception as exc:  # noqa: BLE001
        fp.parse_error = f"{type(exc).__name__}: {exc}"
        return fp
    if parsed is None:
        fp.parse_error = "empty"
        return fp

    alias_to_table, tables = _real_tables(parsed)
    fp.tables = set(tables)

    def local_tables(col: exp.Column) -> list[str]:
        """Real tables in the FROM/JOINs of the SELECT that directly encloses `col`."""
        select = col.find_ancestor(exp.Select)
        if select is None:
            return []
        out: list[str] = []
        sources = []
        # The FROM arg key is "from_" in current sqlglot and "from" in older
        # releases — accept either rather than silently resolving nothing.
        from_node = select.args.get("from_") or select.args.get("from")
        if from_node is not None:
            sources.append(from_node.this)
        sources.extend(j.this for j in select.args.get("joins") or [])
        for src in sources:
            if isinstance(src, exp.Table) and (src.name or "").upper() in tables:
                out.append(src.name.upper())
        return out

    def resolve(col: exp.Column) -> list[str]:
        q = (col.table or "").upper()
        if q:
            real = alias_to_table.get(q)
            return [real] if real else []
        # Unqualified: attribute only when the ENCLOSING SELECT reads exactly
        # one real table (a subquery over one table is unambiguous even when
        # the statement as a whole reads several). Otherwise the footprint
        # would claim columns that may not exist on that table.
        local = local_tables(col)
        if len(local) == 1:
            return local
        return list(tables) if len(tables) == 1 else []

    for col in parsed.find_all(exp.Column):
        if not col.name:
            continue
        for t in resolve(col):
            fp.columns.add((t, col.name.upper()))

    for join in parsed.find_all(exp.Join):
        on = join.args.get("on")
        if on is None:
            continue
        for eq in on.find_all(exp.EQ):
            left_cols = [(t, c.name.upper()) for c in eq.this.find_all(exp.Column) for t in resolve(c)]
            right_cols = [(t, c.name.upper()) for c in eq.expression.find_all(exp.Column) for t in resolve(c)]
            transformed = not (isinstance(eq.this, exp.Column) and isinstance(eq.expression, exp.Column))
            for lc in left_cols:
                for rc in right_cols:
                    if lc[0] == rc[0]:
                        continue  # same-table predicate, not a bridge
                    edge = frozenset({lc, rc})
                    fp.joins.add(edge)
                    if transformed:
                        fp.transformed_joins.add(edge)

    ov = overrides or {}
    for t in ov.get("ignore", []) or []:
        fp.tables.discard(t.upper())
    for t in ov.get("extra_required", []) or []:
        fp.tables.add(t.upper())
    for req, alts in (ov.get("acceptable_tables") or {}).items():
        fp.acceptable[req.upper()] = {a.upper() for a in alts}
    for table, column in ov.get("required_columns", []) or []:
        fp.columns.add((table.upper(), column.upper()))
    for table, column in ov.get("ignore_columns", []) or []:
        fp.columns.discard((table.upper(), column.upper()))
    for req, alts in (ov.get("acceptable_columns") or {}).items():
        table, column = req.split(".", 1)
        fp.acceptable_columns[(table.upper(), column.upper())] = {
            tuple(part.upper() for part in alt.split(".",1)) for alt in alts}
    return fp


def edge_tables(edge: frozenset) -> frozenset:
    """The pair of tables an edge connects (ignoring columns)."""
    return frozenset(t for t, _ in edge)


def column_footprint(case: dict, suite_name: str) -> Footprint:
    """Reviewed column-only corrections, isolated from the existing table gate."""
    overrides = dict(case.get("footprint") or {})
    # The test-dump suite intentionally reuses the reviewed ORBHRM questions
    # and footprints, while keeping its scorecards and result fingerprints
    # under a separate suite name.
    footprint_suite = "orbhrm" if suite_name == "orbhrm_dump" else suite_name
    path = Path(__file__).parent / "datasets" / f"{footprint_suite}_column_footprints.json"
    review = json.loads(path.read_text(encoding="utf-8"))["cases"].get(case["id"],{}) if path.exists() else {}
    for key in ("required_columns", "ignore_columns"):
        overrides[key] = list(overrides.get(key) or []) + list(review.get(key) or [])
    overrides["acceptable_columns"] = {**(overrides.get("acceptable_columns") or {}),
                                       **(review.get("acceptable_columns") or {})}
    return extract_footprint(case["golden_sql"], overrides)
