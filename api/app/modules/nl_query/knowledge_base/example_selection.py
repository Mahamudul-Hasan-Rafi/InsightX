"""Conservative task-shape matching for reviewed demonstrations.

Inspired by structure-aware demonstration retrieval, without inventing a draft
SQL or spending a preliminary generation call. Shape signals rank patterns;
they never decide the user's SQL or relax topic/permission checks.
"""
from __future__ import annotations

import re
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope


def question_shape(question: str) -> set[str]:
    q = question.casefold()
    shapes = set()
    for name, pattern in {
        "count": r"\b(how many|number of|headcount|count)\b",
        "list": r"\b(list|show|which|who|what is|what are)\b",
        "rank": r"\b(top|most|least|highest|lowest|rank)\b",
        "group": r"\b(per|by|each|breakdown)\b",
        "duration": r"\b(days|hours|duration|minutes)\b",
        "ratio": r"\b(percentage|percent|rate|ratio|utilization)\b",
        "absence": r"\b(absent|absence|attendance|late|punch|overtime)\b",
        "leave": r"\b(leave|entitlement|encashable)\b",
        "person": r"\b(employee|employees|designation|division|category)\b",
    }.items():
        if re.search(pattern, q):
            shapes.add(name)
    return shapes


def clean_example_sql(sql: str, engine: str = "oracle", *, schema_name: str | None = None) -> str:
    """Remove benchmark/editorial comments, retain the complete SQL pattern.

    With `schema_name`, every PHYSICAL table written without a schema is shown
    qualified (`PYBNSDTL` -> `ORBHRM.PYBNSDTL`), the way the DDL and the
    prompt's own rules present it. Curated examples were written with bare
    names, so the example contradicted the "qualify every table" instruction
    in the same prompt. Only the displayed text changes, never the stored SQL.
    CTE references, Oracle's DUAL and already-qualified tables are left as they
    are; the identifier is unquoted, matching the manifest's `SCHEMA.` prefix.
    """
    dialect = {"postgresql": "postgres", "mssql": "tsql", "delta_lakehouse": "spark"}.get(engine, engine)
    tree = sqlglot.parse_one(sql, read=dialect)
    if schema_name:
        # traverse_scope resolves which FROM sources are real tables: a CTE
        # reference appears there as a Scope, not as an exp.Table.
        for scope in traverse_scope(tree):
            for source in scope.sources.values():
                if (isinstance(source, exp.Table) and not source.db and source.name
                        and not (engine == "oracle" and source.name.upper() == "DUAL")):
                    source.set("db", exp.to_identifier(schema_name))
    return tree.sql(dialect=dialect, pretty=True, comments=False)


def structural_precedent(question: str, previous: str) -> bool:
    """Permit a scoped pattern transfer without using generic employee overlap."""
    target, other = question_shape(question), question_shape(previous)
    def domain(shape):
        return shape & {"absence", "leave"} or shape & {"person"}
    operations = {"count", "list", "rank", "group", "duration", "ratio"}
    return bool(domain(target)) and domain(target) == domain(other) and bool(target & operations) and (
        target & operations == other & operations)


def choose_examples(candidates: list[dict], question: str, similarities: list[float], *, limit: int = 4) -> list[dict]:
    """Prefer matching analytical patterns, then diversity over near duplicates.

    Upstream eligibility has already enforced a shared topic and complete table
    scope. We do not add irrelevant examples to meet a minimum count.
    """
    target = question_shape(question)
    exact = " ".join(question.casefold().split())
    scored = []
    for i, row in enumerate(candidates):
        shape = question_shape(row["question"])
        overlap = len(target & shape) / max(1, len(target | shape))
        same = " ".join(row["question"].casefold().split()) == exact
        score = (2.0 if same else 0) + .5 * similarities[i] + .5 * overlap
        scored.append((score, i, row, shape))
    scored.sort(key=lambda x: (-x[0], x[1]))
    selected, seen = [], set()
    for score, _, row, shape in scored:
        if selected and score < .20:
            continue
        # Do not spend all slots repeating the same question pattern.
        key = (frozenset(shape), re.sub(r"\d+", "?", row["question"].casefold()))
        if key in seen:
            continue
        seen.add(key)
        selected.append(row)
        if len(selected) >= limit:
            break
    return selected
