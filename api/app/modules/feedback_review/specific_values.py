"""
app/modules/feedback_review/specific_values.py
──────────────────────────────────────────────
Spot values in a curator's corrected SQL that belong to ONE question rather
than to the pattern the example teaches.

WHY THIS EXISTS
───────────────
A corrected SQL is stored as a few-shot example and shown in OTHER users'
prompts. Written straight from the rejected answer it usually keeps that
answer's filter — measured on 2026-10-30, the correction for "Tell me about
Mahamudul Hasan's educational status?" carried
`UPPER(e.PYEMPNAM) LIKE '%MAHAMUDUL%'`. Stored as is, that literal would put a
real person's name into prompts about other people, and a model copying the
example may filter on it for the wrong person.

WHAT IS FLAGGED (a warning the curator may override — never a block)
────────────────────────────────────────────────────────────────────
Only comparisons between a column and a literal are examined:

  1. LIKE / ILIKE whose pattern holds 4+ letters once wildcards are removed —
     a free-text search ('%MAHAMUDUL%'), not a code prefix ('LV%').
  2. = / <> / IN with a string literal of two or more words containing
     letters ('MAHAMUDUL HASAN') — codes in this domain are single tokens
     ('PCEDN', 'ST', '200').
  3. = / <> / IN with a string literal of 5+ digits ('000323') — a record
     identifier such as an employee number; short numeric codes ('200',
     '999') and 4-digit years are not flagged.
  4. Any literal compared with a governed column (PII / confidential /
     restricted in column governance) — the value itself is personal data.

Deliberately NOT flagged: numeric thresholds (`> 50000`), dates, and short
code literals — they are the pattern. The heuristics favour false positives
because the cost is one extra click ("keep these values"), while a missed
name leaks into every matching prompt.
"""

from __future__ import annotations

import re
from typing import Callable, Optional

import sqlglot
from sqlglot import exp

# Free-text LIKE patterns: letters left after stripping SQL wildcards.
_MIN_LIKE_LETTERS = 4
# Record identifiers: an all-digit string at least this long.
_MIN_ID_DIGITS = 5
_SHOWN_LITERAL = 40


def _dialect(engine: str) -> str:
    return {"postgresql": "postgres", "mssql": "tsql", "delta_lakehouse": "spark"}.get(engine, engine)


def _column_in(node: exp.Expression) -> Optional[exp.Column]:
    """The column a comparison side refers to, through UPPER()/TRIM()/casts."""
    if isinstance(node, exp.Column):
        return node
    found = node.find(exp.Column) if isinstance(node, exp.Expression) else None
    return found


def _show(column: exp.Column, op: str, literal: str) -> str:
    value = literal if len(literal) <= _SHOWN_LITERAL else literal[:_SHOWN_LITERAL] + "…"
    return f"{column.sql()} {op} '{value}'"


def _letters(value: str) -> int:
    return sum(ch.isalpha() for ch in value)


def specific_value_findings(
    sql: str,
    engine: str = "oracle",
    is_governed: Optional[Callable[[str, Optional[str]], bool]] = None,
) -> list[str]:
    """
    Human-readable descriptions of question-specific literals in `sql`
    (empty when none). `is_governed(column, table)` reports a governed column;
    unparseable SQL returns [] because _check_example_sql has already refused
    anything that does not parse.
    """
    try:
        tree = sqlglot.parse_one(sql, read=_dialect(engine))
    except sqlglot.errors.SqlglotError:
        return []

    # alias / name -> physical table name, for the governed-column check.
    aliases: dict[str, str] = {}
    for table in tree.find_all(exp.Table):
        aliases[(table.alias_or_name or "").upper()] = table.name.upper()
    all_tables = sorted(set(aliases.values()))

    def governed(column: exp.Column) -> bool:
        if is_governed is None:
            return False
        name = column.name
        if column.table:
            table = aliases.get(column.table.upper(), column.table.upper())
            return is_governed(name, table)
        # Unqualified: any table the query reads may own it (over-warn on doubt).
        return any(is_governed(name, t) for t in all_tables)

    findings: list[str] = []

    def check(column: Optional[exp.Column], op: str, literal: exp.Literal) -> None:
        if column is None:
            return
        value = str(literal.this)
        if governed(column):
            findings.append(_show(column, op, value) + " (governed column)")
        elif op in ("LIKE", "ILIKE"):
            if literal.is_string and _letters(re.sub(r"[%_]", "", value)) >= _MIN_LIKE_LETTERS:
                findings.append(_show(column, op, value) + " (text search)")
        elif literal.is_string:
            words = value.split()
            if len(words) >= 2 and _letters(value) >= 2:
                findings.append(_show(column, op, value) + " (looks like a name or free text)")
            elif value.isdigit() and len(value) >= _MIN_ID_DIGITS:
                findings.append(_show(column, op, value) + " (looks like a record identifier)")

    for node in tree.walk():
        if isinstance(node, (exp.EQ, exp.NEQ, exp.Like, exp.ILike)):
            op = {exp.EQ: "=", exp.NEQ: "<>", exp.Like: "LIKE", exp.ILike: "ILIKE"}[type(node)]
            left, right = node.this, node.expression
            if isinstance(right, exp.Literal):
                check(_column_in(left), op, right)
            elif isinstance(left, exp.Literal):
                check(_column_in(right), op, left)
        elif isinstance(node, exp.In):
            column = _column_in(node.this)
            for item in node.expressions:
                if isinstance(item, exp.Literal):
                    check(column, "IN", item)

    # One line per distinct comparison.
    return list(dict.fromkeys(findings))
