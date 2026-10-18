"""
tests/test_statement_boundary.py
────────────────────────────────
Regression for a false "your SQL was too long" failure.

`extract_sql_from_llm_output` used to end the statement at the FIRST `;` in the
text, including one inside a string literal. A report-style query that folds
rows with `LISTAGG(x, '; ')` was therefore cut at `';`, the tokenizer failed on
the dangling quote, and the model was told a complete 1.2K-char query was "too
long" — so every retry reproduced the same defect.

The two fixtures below are the actual statements the model produced (persisted
in nl_query_history) for "Tell me about his address, education, number of
leaves, language proficiency, prior work experience, …" on ORBHRM.

Pure unit tests: no database, no network.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.sql_validator import (
    TRUNCATED_SQL_ERROR,
    _scan_sql,
    extract_sql_from_llm_output,
    validate_sql,
)

# Real model output. Note `'; '` in the LISTAGG separators and the trailing `;`.
LISTAGG_SEMICOLON_REPORT = """SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  a."ADDRTYPE" AS "ADDRESS_TYPE",
  (SELECT LISTAGG(p."REMARKS2", ', ') WITHIN GROUP (ORDER BY p."LEVLCODE")
     FROM orbhrm."PYPRFMAS" p
    WHERE p."EMPLCODE" = e."PYEMPCDE"
      AND p."PROFCATG" = 'PCEDN') AS "EDUCATION",
  (SELECT LISTAGG(p."REMARKS1" || ' - ' || p."REMARKS2", '; ') WITHIN GROUP (ORDER BY p."LEVLCODE")
     FROM orbhrm."PYPRFMAS" p
    WHERE p."EMPLCODE" = e."PYEMPCDE"
      AND p."PROFCATG" = 'PCEXP') AS "PRIOR_EXPERIENCE",
  (SELECT LISTAGG(c."ACTVDESC" || ': S='||c."SPEAKFLG"||' R='||c."READFLAG", '; ')
          WITHIN GROUP (ORDER BY c."ACTVCODE")
     FROM orbhrm."PYEXTCUR" c
    WHERE c."EMPLCODE" = e."PYEMPCDE"
      AND c."ACTVCODE" LIKE 'LG%') AS "LANGUAGE_PROFICIENCY"
FROM orbhrm."PYEMPMAS" e
LEFT JOIN orbhrm."PYADDMAS" a
  ON a."EMPLCODE" = e."PYEMPCDE"
 AND a."ADDRTYPE" = 'AY001'   -- present address
WHERE UPPER(e."PYEMPNAM") LIKE '%NAHID%'
  AND UPPER(e."PYEMPNAM") LIKE '%CHOWDHURY%'
FETCH FIRST 1 ROW ONLY;"""


# ── The reported bug ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("engine", ["oracle", "postgresql"])
def test_semicolon_inside_a_literal_does_not_end_the_statement(engine):
    result = validate_sql(LISTAGG_SEMICOLON_REPORT, engine=engine)
    assert result.is_valid, result.error
    assert result.error is None


def test_extraction_keeps_the_whole_statement():
    out = extract_sql_from_llm_output(LISTAGG_SEMICOLON_REPORT)
    assert out.endswith("FETCH FIRST 1 ROW ONLY;")
    assert out.count("'; '") == 2


def test_the_statement_still_ends_at_its_real_semicolon():
    """Prose after the statement is still discarded — the point of the truncation."""
    raw = LISTAGG_SEMICOLON_REPORT + "\n\nThis query returns the employee's profile."
    out = extract_sql_from_llm_output(raw)
    assert out.endswith("FETCH FIRST 1 ROW ONLY;")
    assert "This query returns" not in out


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT ';' AS x FROM dual;", "SELECT ';' AS x FROM dual;"),
        ("SELECT 'a;b;c' FROM dual; SELECT 2 FROM dual;", "SELECT 'a;b;c' FROM dual;"),
        ("SELECT 'it''s; ok' FROM dual;", "SELECT 'it''s; ok' FROM dual;"),        # escaped quote
        ('SELECT "COL;NAME" FROM t;', 'SELECT "COL;NAME" FROM t;'),                # quoted identifier
        ("SELECT 1 -- a; b\nFROM dual;", "SELECT 1 -- a; b\nFROM dual;"),          # line comment
        ("SELECT 1 /* a; b */ FROM dual;", "SELECT 1 /* a; b */ FROM dual;"),      # block comment
        ("SELECT 1 FROM dual", "SELECT 1 FROM dual"),                              # no terminator
    ],
)
def test_statement_boundary_ignores_quoted_text_and_comments(sql, expected):
    assert extract_sql_from_llm_output(sql) == expected


def test_an_apostrophe_in_a_comment_is_not_an_open_quote():
    end, open_at_eof = _scan_sql("SELECT 1 -- employee's id\nFROM dual;")
    assert not open_at_eof and end == len("SELECT 1 -- employee's id\nFROM dual;") - 1


# ── Safety: stacked statements are still cut off ─────────────────────────────
def test_a_second_statement_is_still_dropped():
    out = extract_sql_from_llm_output("SELECT 1 FROM dual; DROP TABLE PYEMPMAS;")
    assert out == "SELECT 1 FROM dual;"
    assert validate_sql("SELECT 1 FROM dual; DROP TABLE PYEMPMAS;", "oracle").is_valid


def test_a_semicolon_hidden_in_a_literal_cannot_smuggle_a_write():
    """
    `'; DROP TABLE x; --` inside a literal is DATA. The literal is never closed,
    so the text is rejected rather than split, and the DML pre-check still sees
    the DROP when it is real code.
    """
    result = validate_sql("SELECT '; DROP TABLE PYEMPMAS; -- FROM dual", "oracle")
    assert result.is_valid is False

    result = validate_sql("SELECT 'x' FROM dual WHERE a = 'b'; DROP TABLE t", "oracle")
    assert result.is_valid  # truncated at the real `;`, the DROP never reaches the parser


# ── TokenError labelling ─────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "sql",
    [
        'SELECT e."PYEMPCDE", e."PYMARTST", e."PYMA',          # cut mid-identifier
        "SELECT * FROM emp WHERE name = 'RAHEM",               # cut mid-literal
        "SELECT 1 FROM dual /* never closed",                   # cut inside a comment
    ],
)
def test_genuinely_cut_off_sql_still_gets_the_shorter_query_instruction(sql):
    result = validate_sql(sql, engine="oracle")
    assert result.is_valid is False
    assert result.error == TRUNCATED_SQL_ERROR


def test_scan_reports_when_text_ends_inside_an_open_token():
    assert _scan_sql("SELECT 'abc")[1] is True
    assert _scan_sql('SELECT "abc')[1] is True
    assert _scan_sql("SELECT 'abc'")[1] is False
    assert _scan_sql("SELECT 1 -- trailing comment, no newline")[1] is False


def test_a_tokenizer_error_on_complete_sql_is_not_called_too_long(monkeypatch):
    """
    If the tokenizer rejects text that does NOT end inside an open token, the
    model must be told what is wrong — not to shorten a query that is not long.
    """
    import sqlglot

    def boom(*_a, **_k):
        raise sqlglot.errors.TokenError("Error tokenizing 'SELECT 1 FROM dual'\nsecond line")

    monkeypatch.setattr(sqlglot, "parse", boom)
    result = validate_sql("SELECT 1 FROM dual", engine="oracle")
    assert result.is_valid is False
    assert result.error != TRUNCATED_SQL_ERROR
    assert result.error.startswith("SQL syntax error:")
    assert "second line" not in result.error      # first line only; no SQL echo
