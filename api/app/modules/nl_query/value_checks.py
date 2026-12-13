"""
app/modules/nl_query/value_checks.py
────────────────────────────────────
Phase B2 — DETERMINISTIC verification that generated SQL honours every
resolved business term (a glossary term bound to exact lookup codes).

WHY DETERMINISTIC, AND WHY IN THE CRITIC
────────────────────────────────────────
A resolved term is a hard constraint: "sick leave" -> LV codes ('003'). The
LLM critic gets a seventh category for it too, but a binding is exactly the
kind of rule a parser can check with certainty, so it is checked BEFORE any
model call — same placement and rationale as `check_cartesian_join`:
  * free (no model round trip),
  * runs for simple queries as well (a one-table "count sick leave" query is
    precisely the shape the hard-query gate skips),
  * cannot be argued out of it.

WHAT COUNTS AS A VIOLATION
──────────────────────────
For each resolved term with discriminator value D and allowed codes C:
  1. WRONG CODE  — a string literal compared (=, <>, IN) against the term's
     code column that is not in C, OR a literal of the concatenated form
     D+x (e.g. 'LV004') where x is not in C. This is the "picked SICK LEAVE
     WITH HALF PAY" failure.
  2. MISSING     — none of the allowed codes appears in the SQL in either form
     ('003' or 'LV003'). The model ignored the binding, e.g. by filtering the
     label with LIKE '%SICK%' — which selects the literally-named codes.

FAIL-OPEN: SQL that sqlglot cannot parse produces no finding here. The LLM
critic and execution still run; this check only ever ADDS a catch.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import sqlglot
from sqlglot import exp

logger = logging.getLogger(__name__)

_DIALECTS = {"postgresql": "postgres", "oracle": "oracle", "mssql": "tsql", "mysql": "mysql", "delta_lakehouse": "spark"}


def _string_literals(node: exp.Expression) -> set[str]:
    return {lit.this for lit in node.find_all(exp.Literal) if lit.is_string}


def _compared_literals(parsed: exp.Expression, column_upper: str) -> set[str]:
    """String literals compared (=, <>, IN) against a column named `column_upper`."""
    out: set[str] = set()
    for node in parsed.find_all(exp.EQ, exp.NEQ):
        left, right = node.this, node.expression
        for col, lit in ((left, right), (right, left)):
            if isinstance(col, exp.Column) and col.name.upper() == column_upper \
                    and isinstance(lit, exp.Literal) and lit.is_string:
                out.add(lit.this)
    for node in parsed.find_all(exp.In):
        col = node.this
        if isinstance(col, exp.Column) and col.name.upper() == column_upper:
            out.update(e.this for e in node.expressions if isinstance(e, exp.Literal) and e.is_string)
    return out


def check_resolved_codes(sql: str, resolved_terms: list[dict[str, Any]], engine: str = "postgresql") -> list[str]:
    """
    Return one issue string per violated resolved term ([] when compliant,
    when there are no terms, or when the SQL cannot be parsed).

    Each issue starts with "RESOLVED BUSINESS TERM" so it is categorised
    consistently with the LLM critic's own category prefixes.
    """
    if not resolved_terms or not (sql or "").strip():
        return []
    try:
        parsed = sqlglot.parse_one(sql, dialect=_DIALECTS.get(engine, "postgres"))
    except Exception:  # noqa: BLE001 — fail open, see module docstring
        return []
    if parsed is None:
        return []

    all_literals = _string_literals(parsed)
    issues: list[str] = []
    for term in resolved_terms:
        codes = [str(c) for c in term.get("codes") or []]
        disc_value = str(term.get("discriminator_value") or "")
        code_col = str(term.get("code_column") or "").upper()
        if not codes or not disc_value:
            continue
        allowed_bare = set(codes)
        allowed_concat = {disc_value + c for c in codes}
        code_lengths = {len(c) for c in codes}

        wrong: set[str] = set()
        # 1a. bare codes compared against the code column
        for lit in _compared_literals(parsed, code_col):
            if lit not in allowed_bare and lit != disc_value:
                wrong.add(lit)
        # 1b. concatenated references (D + code) anywhere in the SQL. Only
        # literals shaped like a code of this domain (same prefix, a suffix
        # the same length as the bound codes, alphanumeric) are considered,
        # so an unrelated string that merely starts with 'LV' is ignored.
        for lit in all_literals:
            if lit.startswith(disc_value) and lit not in allowed_concat:
                suffix = lit[len(disc_value):]
                if suffix and suffix.isalnum() and len(suffix) in code_lengths:
                    wrong.add(lit)

        present = bool(all_literals & (allowed_bare | allowed_concat))
        keyword = term.get("keyword") or "term"
        expected = ", ".join(f"'{c}'" for c in codes)
        if wrong:
            issues.append(
                f"RESOLVED BUSINESS TERM – \"{keyword}\" must use exactly code(s) {expected} "
                f"(domain {term.get('discriminator')}='{disc_value}'), but the SQL uses "
                + ", ".join(f"'{w}'" for w in sorted(wrong))
            )
        elif not present:
            issues.append(
                f"RESOLVED BUSINESS TERM – \"{keyword}\" must be filtered by code(s) {expected} "
                f"(domain {term.get('discriminator')}='{disc_value}', column {term.get('code_column')}); "
                "the SQL does not use them (do not filter by label text instead)"
            )
    return issues


def resolved_codes_feedback(issues: list[str]) -> Optional[str]:
    """Feedback block for sql_generator, in the critic's established format."""
    if not issues:
        return None
    return (
        "-- A CHECK FOUND YOUR SQL IGNORES A CONFIRMED BUSINESS-TERM MAPPING:\n"
        + "\n".join(f"--   * {i}" for i in issues)
        + "\n-- Regenerate the query using EXACTLY the codes listed under\n"
          "-- 'RESOLVED BUSINESS TERMS'. Change nothing else.\n"
    )
