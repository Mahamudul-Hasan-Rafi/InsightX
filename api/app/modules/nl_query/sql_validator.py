"""
api/app/modules/nl_query/sql_validator.py
──────────────────────────────────────────
SQL validation layer between LLM output and the database executor.

Three responsibilities:
  1.  Strip ANSI escape codes from LLM output
        Some models embed terminal colour/underline codes (\\x1b[4m etc.) in
        their output when running through Ollama.  sqlglot also uses them in
        error messages.  Strip before any processing.

  2.  Extract raw SQL from LLM output
        Models wrap SQL in markdown code blocks, add preamble text, or (with
        the old SELECT-suffix prompts) return only a partial statement.
        We handle all common patterns, including a SELECT reconstruction pass.

  3.  Validate syntax and guard against write operations
        Uses sqlglot AST parsing — not regex — so aliases named DELETE or
        string literals containing UPDATE don't fool the guard.
"""

import logging
import re
from dataclasses import dataclass
from typing import Optional

import sqlglot
import sqlglot.errors
import sqlglot.expressions as exp

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# ANSI escape code stripping
# ─────────────────────────────────────────────────────────────────────────────

# Matches the full set of ANSI CSI sequences (colour, underline, bold, etc.)
# and single-char ESC sequences.  This covers what sqlglot embeds in errors
# and what some Ollama models include in their output.
_ANSI_RE = re.compile(r'\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')


def strip_ansi(text: str) -> str:
    """Remove ANSI terminal escape codes from a string."""
    return _ANSI_RE.sub("", text)


# ─────────────────────────────────────────────────────────────────────────────
# Dialect mapping  (matches Datasource.engine values from M1)
# ─────────────────────────────────────────────────────────────────────────────

_DIALECT_MAP: dict[str, str] = {
    "postgresql": "postgres",
    "mssql":      "tsql",
    "oracle":     "oracle",
    "mysql":      "mysql",
}

# ─────────────────────────────────────────────────────────────────────────────
# DML keyword quick-check pattern
# ─────────────────────────────────────────────────────────────────────────────

_DML_RE = re.compile(
    r'\b(INSERT|UPDATE|DELETE|DROP|TRUNCATE|CREATE|ALTER|GRANT|REVOKE'
    r'|EXEC|EXECUTE|MERGE|COPY|CALL)\b',
    re.IGNORECASE,
)

# Single-quoted SQL string literals, with '' treated as an escaped quote.
_STRING_LITERAL_RE = re.compile(r"'(?:[^']|'')*'")


def strip_string_literals(sql: str) -> str:
    """
    Blank out single-quoted literals so the DML keyword pre-check reads only
    CODE, never DATA.

    `_DML_RE` runs over raw SQL text before anything is parsed, so a perfectly
    ordinary read query was blocked outright:

        SELECT COUNT(*) FROM activity_log WHERE action = 'DELETE'

    matched `\\bDELETE\\b` inside the literal and was rejected as a write, with
    no retry — the user just saw "Write operation 'DELETE' detected." for a
    SELECT. Status/action/event columns holding values like 'DELETE', 'UPDATE'
    or 'CREATE' are entirely normal, so this was not an edge case.

    SAFETY — this does NOT weaken write protection:
      * Only the *contents* of single-quoted literals are removed. Every SQL
        keyword outside them survives, so `DELETE FROM t WHERE x = 'a'` still
        matches on its leading DELETE.
      * Replacement is `''` (an empty literal), not deletion, so the statement's
        token structure is preserved and nothing new can be spliced together.
      * Double-quoted text is left alone: those are IDENTIFIERS in Postgres and
        Oracle, not literals, and blanking them could hide a real object name.
      * This only affects the fast pre-check. The sqlglot AST write-node walk
        and the database-enforced read-only transaction are untouched, and
        remain the layers that actually guarantee read-only.
    """
    return _STRING_LITERAL_RE.sub("''", sql)


# ─────────────────────────────────────────────────────────────────────────────
# Result type
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ValidationResult:
    is_valid: bool
    sql:      str
    error:    Optional[str] = None


# Fed to the SQL model's retry prompt (sql_generator_node appends
# state["syntax_error"]) when the generated SQL was cut off mid-token — see
# the TokenError branch in validate_sql. Worded as an instruction, because the
# fix is a shorter query, not a corrected token.
TRUNCATED_SQL_ERROR = (
    "SQL syntax error: the SQL was cut off before it finished (an unterminated "
    "quote or identifier) — it was too long. Write a much shorter query: select "
    "only the columns the question needs (at most 20), never list every column "
    "of a table, and never repeat a column."
)


# ─────────────────────────────────────────────────────────────────────────────
# SQL extraction from LLM output
# ─────────────────────────────────────────────────────────────────────────────

def extract_sql_from_llm_output(raw: str) -> str:
    """
    Extract a SQL statement from whatever the LLM returned.

    Handles, in order:
      1.  Strip ANSI codes — models and sqlglot both embed these.
      2.  Markdown code block — ```sql ... ``` or ``` ... ```.
      3.  SELECT / WITH statement anywhere in the text — handles preamble prose.
      4.  SELECT reconstruction — if the output looks like a partial SELECT
          (starts with column name or qualifier) and has no SELECT, prepend it.
          This is the safety net for models that still drop the SELECT keyword.
      5.  Return raw stripped text as last resort.
    """
    # Step 1: strip ANSI codes
    text = strip_ansi(raw).strip()
 
    if not text:
        return ""
 
    # Step 2: markdown code block (most reliable extraction path — requires
    # BOTH an opening and closing fence)
    md_match = re.search(
        r'```(?:sql|SQL|postgresql|pgsql|postgres)?\s*(.*?)```',
        text,
        re.DOTALL,
    )
    if md_match:
        return _sanitize_sql(md_match.group(1).strip())
 
    # Step 3: find SELECT or WITH statement anywhere in the text
    select_match = re.search(
        r'((?:--[^\n]*\n\s*)*(?:WITH\s|SELECT\s|\(SELECT).*)',
        text,
        re.DOTALL | re.IGNORECASE,
    )
    if select_match:
        candidate = select_match.group(1).strip()
        candidate = _truncate_after_first_statement(candidate)
        return _sanitize_sql(candidate)
 
    # Step 4: SELECT reconstruction for partial outputs (missing SELECT keyword)
    if _looks_like_select_continuation(text):
        logger.info("SQL missing SELECT keyword — prepending it (model produced partial statement).")
        reconstructed = "SELECT " + text.strip()
        return _sanitize_sql(_truncate_after_first_statement(reconstructed))
 
    # Step 5: last resort — return the cleaned text
    return _sanitize_sql(_truncate_after_first_statement(text))

def _sanitize_sql(sql: str) -> str:
    """
    Strip orphan markdown fence markers that survive extraction.
 
    This handles the case where the model opens a ```sql fence but a `stop`
    token (configured in llm_client.generate_sql) or a retry cuts the
    response off before a closing fence appears. The primary md_match regex
    in extract_sql_from_llm_output requires BOTH fences to match, so an
    unclosed opening fence falls through to the SELECT-detection regex,
    which has no concept of markdown and will happily include a stray ```
    line as part of the "SQL" text — breaking sqlglot parsing downstream.
 
    Also strips a stray fence anywhere else in the string (e.g. a fence that
    appears mid-statement because the model echoed part of a previous turn),
    not just at the start/end, since the exact position varies.
    """
    if not sql:
        return sql
 
    # Remove any standalone fence-marker line (``` alone, or ```sql etc.)
    # wherever it appears — start, middle, or end of the string.
    sql = re.sub(r'```\w*', '', sql)
 
    # A fence strip can leave a trailing/leading blank line — trim it.
    return sql.strip()


def _looks_like_select_continuation(text: str) -> bool:
    """
    Heuristic: does this text look like the tail end of a SELECT statement?
    Triggers when the text starts with a column/table reference (not a keyword)
    and contains FROM somewhere.
    """
    stripped = text.strip()
    # Must contain FROM to look like a SELECT body
    if not re.search(r'\bFROM\b', stripped, re.IGNORECASE):
        return False
    # Must NOT already start with a SQL statement keyword
    if re.match(r'^\s*(SELECT|WITH|INSERT|UPDATE|DELETE|CREATE|DROP|ALTER)\b', stripped, re.IGNORECASE):
        return False
    # Should start with a word character (column name or alias)
    return bool(re.match(r'^\s*\w', stripped))


def _truncate_after_first_statement(sql: str) -> str:
    """
    Truncate LLM output after the first SQL statement ends.

    Models often output:
        SELECT ... FROM table;
        -- This query returns ...
        [explanation prose]

    We want only the SQL statement.  Stop at the first semicolon that appears
    at the end of a line (with optional whitespace), or at a blank line after
    the SQL, or at a line that starts with `--` that is immediately followed
    by more explanation prose.
    """
    # If there's a semicolon, take everything up to and including it.
    semi_match = re.search(r';', sql)
    if semi_match:
        sql = sql[:semi_match.end()]
    return _strip_stray_fence(sql.strip())


# Matches a leading OR trailing markdown fence marker (3+ backticks, optional
# language tag on the leading one) with any surrounding whitespace.
_STRAY_FENCE_RE = re.compile(r'^\s*`{3,}\w*\s*|\s*`{3,}\s*$')


def _strip_stray_fence(sql: str) -> str:
    """
    Remove an UNBALANCED leading/trailing markdown fence marker.

    extract_sql_from_llm_output()'s step 2 only strips a fence when BOTH an
    opening and closing ``` are present in one regex match — it can't match
    at all when a model emits just a single stray fence (e.g. a trailing ```
    with no matching opening one, which happens when the model doesn't wrap
    its whole answer in a code block but still tacks on a closing fence out
    of habit). A lone ``` is never valid SQL and breaks sqlglot's parser at
    whatever line it lands on, so this is a final safety-net cleanup applied
    regardless of which extraction step (3, 4, or 5) produced the candidate.

    Requires 3+ backticks to match, so a single-backtick-quoted identifier
    (e.g. MySQL's `column_name`) is never mistaken for a fence.
    """
    return _STRAY_FENCE_RE.sub('', sql).strip()


# ─────────────────────────────────────────────────────────────────────────────
# Main validation entry point
# ─────────────────────────────────────────────────────────────────────────────

def repair_single_group_order_by(statement) -> bool:
    """
    Remove an ORDER BY from a query that returns exactly ONE row.

    `SELECT COUNT(*) ... ORDER BY attendance_date` is invalid on Oracle
    (ORA-00937: not a single-group group function) and meaningless everywhere
    else: a one-row result has nothing to order. Measured with
    qwen3-coder:30b, this one habit produced TEN of the ten Oracle errors in a
    benchmark run, each burning the retry budget and ending as "I wasn't able
    to get a working query" — for SQL whose WHERE clause was entirely correct.

    Repaired rather than reported: there is exactly one correct fix, the intent
    is unambiguous, and spending two model round trips to rediscover it serves
    nobody.

    Fires only when ALL hold, so a legitimate ORDER BY is never lost:
      * every selected expression is an aggregate (no bare columns),
      * there is no GROUP BY — with one, the result is many rows and the
        ORDER BY is meaningful,
      * the ORDER BY names a column that is not itself aggregated.

    Returns True when it changed the statement.
    """
    select = statement.find(exp.Select)
    if select is None or select.args.get("group"):
        return False
    order = select.args.get("order")
    if order is None:
        return False

    projections = select.expressions or []
    if not projections:
        return False
    if not all(p.find(exp.AggFunc) for p in projections):
        return False

    # ORDER BY over aggregates only (ORDER BY COUNT(*)) is legal; one naming a
    # plain column is the broken case.
    if not any(e.find(exp.Column) and not e.find(exp.AggFunc) for e in order.expressions):
        return False

    select.set("order", None)
    return True


def validate_sql(raw_sql: str, engine: str = "postgresql") -> ValidationResult:
    """
    Validate SQL produced by the LLM.

    Steps:
      1.  Extract SQL from raw model output (handles markdown, preamble, ANSI)
      2.  Quick DML regex pre-check (fast fail before the parser)
      3.  Parse with sqlglot to get AST
      4.  Walk AST for write-operation nodes (defence-in-depth)
      5.  Confirm the top-level statement is SELECT / WITH / EXPLAIN

    Args:
        raw_sql:  The raw text returned by the LLM (may contain markdown, ANSI).
        engine:   Target database engine.  Maps to sqlglot dialect.

    Returns:
        ValidationResult with is_valid, cleaned sql, and error description.
    """
    # Step 1: extract
    sql = extract_sql_from_llm_output(raw_sql)
    if not sql:
        return ValidationResult(
            is_valid=False,
            sql="",
            error="LLM returned empty output or only preamble text.",
        )

    # Step 2: quick DML pre-check — on code only, never on literal contents.
    dml_match = _DML_RE.search(strip_string_literals(sql))
    if dml_match:
        return ValidationResult(
            is_valid=False,
            sql=sql,
            error=(
                f"Write operation detected: '{dml_match.group().upper()}'. "
                "Only SELECT statements are permitted."
            ),
        )

    # Step 3: parse with sqlglot
    dialect = _DIALECT_MAP.get(engine, "postgres")
    try:
        statements = sqlglot.parse(sql, dialect=dialect, error_level=sqlglot.ErrorLevel.RAISE)
    except sqlglot.errors.TokenError:
        # The TOKENIZER failed, before any parsing — almost always because the
        # SQL was CUT OFF mid-token (an unterminated quote or identifier).
        # Measured: asked for "all details" on a 116-column employee table,
        # the model listed every column, fell into a repetition loop
        # ("PYMARTST", "PYMARTST", …) and hit its output-token limit.
        #
        # TokenError is a SIBLING of ParseError (both subclass SqlglotError),
        # so the handler below never caught it: the exception escaped
        # syntax_validator_node, aborted the pipeline without using its
        # bounded retry loop, and showed the raw sqlglot text to the user.
        #
        # Returned as an ordinary syntax error so the retry loop runs. The
        # message deliberately does NOT echo the SQL back (sqlglot's own
        # message repeats the whole runaway column list) and tells the model
        # what to change.
        return ValidationResult(
            is_valid=False,
            sql=sql,
            error=TRUNCATED_SQL_ERROR,
        )
    except sqlglot.errors.SqlglotError as e:
        # ParseError and any other sqlglot failure: a normal syntax error.
        # sqlglot error messages contain ANSI codes AND quote back the
        # surrounding SQL text verbatim — including any stray fence marker
        # that caused the parse failure in the first place. This error
        # string gets injected into the NEXT retry prompt (sql_generator_node
        # appends state["syntax_error"] to the retry prompt), so a fence left
        # unstripped here reproduces itself on every subsequent retry.
        clean_msg = strip_ansi(str(e))
        clean_msg = re.sub(r'```\w*', '', clean_msg)  # strip any leaked fence
        return ValidationResult(
            is_valid=False,
            sql=sql,
            error=f"SQL syntax error: {clean_msg}",
        )
    # sqlglot may occasionally return None entries in the parsed list (e.g. when
    # it encounters only comments or non-statements). Filter those out and
    # treat an empty result as a parse failure.
    if statements:
        statements = [s for s in statements if s is not None]

    if not statements:
        return ValidationResult(
            is_valid=False,
            sql=sql,
            error="No SQL statement found in LLM output.",
        )

    if len(statements) > 1:
        logger.warning(
            "LLM returned %d statements; using only the first.", len(statements)
        )

    # At this point statements[0] is guaranteed not-None because of the
    # filtering above. Still guard attribute access when re-rendering.
    statement = statements[0]
    # Repaired BEFORE re-rendering, so the executor never sees the form Oracle
    # rejects — see repair_single_group_order_by().
    if repair_single_group_order_by(statement):
        logger.info("Dropped a meaningless ORDER BY from a single-group aggregate.")
    try:
        sql = statement.sql(dialect=dialect)
    except Exception:
        # If re-rendering fails, fall back to the extracted SQL string.
        pass

    # Step 4: AST-level write operation check (defence-in-depth)
    write_types = (
        exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create,
        exp.Alter, exp.Grant, exp.Revoke, exp.Merge, exp.Command,
        exp.TruncateTable,
    )
    for node in statement.walk():
        if isinstance(node, write_types):
            return ValidationResult(
                is_valid=False,
                sql=sql,
                error=(
                    f"Write operation '{type(node).__name__}' found in AST. "
                    "Only SELECT is permitted."
                ),
            )

    # Step 5: top-level statement must be SELECT-like
    allowed_top_level = (exp.Select, exp.With, exp.Subquery, exp.Union)
    if not isinstance(statement, allowed_top_level):
        return ValidationResult(
            is_valid=False,
            sql=sql,
            error=(
                f"Statement type '{type(statement).__name__}' is not a SELECT. "
                "Only SELECT statements are permitted."
            ),
        )

    # Re-render through sqlglot to normalise formatting.
    try:
        clean_sql = statement.sql(dialect=dialect, pretty=True)
    except Exception:
        clean_sql = sql   # render failure is non-fatal; use extracted sql

    logger.debug("SQL validation passed.  First 120 chars: %s", clean_sql[:120])
    return ValidationResult(is_valid=True, sql=clean_sql)


# ─────────────────────────────────────────────────────────────────────────────
# Oracle schema qualification
# ─────────────────────────────────────────────────────────────────────────────

def qualify_oracle_tables(
    sql:         str,
    schema_name: str,
    table_names: list[str],
) -> str:
    """
    AST-based safety net: add Oracle schema prefix to unqualified table refs.

    The primary fix is in context_builder (DDL now shows SCHEMA.table) so the
    LLM generates schema-qualified SQL directly. This function catches any
    remaining unqualified references the model still produces.

    Lives here (not in service.py) so graph nodes can import it without
    creating a circular dependency through service.py → graph.py → node → service.py.
    """
    if not table_names or not schema_name:
        return sql
    try:
        known_tables = {t.lower() for t in table_names}
        parsed = sqlglot.parse_one(sql, dialect="oracle")
        if parsed is None:
            return sql

        added = False
        for tbl in parsed.find_all(exp.Table):
            name = tbl.name
            if not name or name.lower() not in known_tables:
                continue
            if tbl.args.get("db"):
                continue
            tbl.set("db", exp.to_identifier(schema_name, quoted=False))
            added = True

        if not added:
            return sql

        qualified = parsed.sql(dialect="oracle", pretty=True)
        if qualified and qualified.strip():
            logger.warning(
                "Oracle safety net: added '%s.' prefix.\n  Before: %s\n  After:  %s",
                schema_name, sql[:120], qualified[:120],
            )
            return qualified
    except Exception as exc:
        logger.debug("Oracle qualification skipped (%s).", exc)
    return sql


# ─────────────────────────────────────────────────────────────────────────────
# Hallucinated-column detection
# ─────────────────────────────────────────────────────────────────────────────

def find_hallucinated_columns(
    sql:           str,
    known_columns: dict[str, set[str]],
    engine:        str = "postgresql",
) -> list[str]:
    """
    AST-based pre-execution check: catches column references that don't exist
    in `known_columns` — the exact set the LLM was shown in the DDL — BEFORE
    the query ever reaches the real database.

    Why this matters: sqlglot's syntax parser has no concept of a "real"
    schema — `rg."grading"` is perfectly valid SQL grammar even if
    risk_grading has no such column. That kind of mistake previously sailed
    straight through syntax_validator and only surfaced as a live database
    error (e.g. Oracle's ORA-00904), a much slower and more expensive round
    trip than catching it locally here.

    known_columns: {table_name: {column_name, ...}} — normally built by
    context_builder.get_known_columns() from the SAME column_annotations
    rows used to build the DDL shown to the model, so this checks against
    exactly what the model was actually told exists.

    Conservative by design — only flags a column when its table alias can be
    confidently resolved to a table we have data for. Unqualified columns
    (no table prefix) and tables outside `known_columns` are skipped rather
    than guessed at, to avoid false positives breaking a valid query.

    Returns a list of "alias.column" strings for any hallucinated
    references found (empty list = nothing suspicious).
    """
    dialect = _DIALECT_MAP.get(engine, "postgres")
    try:
        parsed = sqlglot.parse_one(sql, dialect=dialect)
    except Exception:
        return []  # a genuine parse failure is validate_sql's job to report, not ours

    if parsed is None or not known_columns:
        return []

    alias_to_table, _sources = _source_tables(parsed)

    known_lower: dict[str, set[str]] = {
        table.lower(): {col.lower() for col in cols}
        for table, cols in known_columns.items()
    }

    problems: list[str] = []
    for col in parsed.find_all(exp.Column):
        if not col.name or not col.table:
            continue  # unqualified — can't confidently resolve, skip

        real_table = alias_to_table.get(col.table.lower())
        if not real_table or real_table.lower() not in known_lower:
            continue  # alias didn't resolve to a table we have column data for

        if col.name.lower() not in known_lower[real_table.lower()]:
            problems.append(f"{col.table}.{col.name}")

    return problems


# ─────────────────────────────────────────────────────────────────────────────
# Table-level permission enforcement
# ─────────────────────────────────────────────────────────────────────────────

def find_unauthorized_tables(
    sql:            str,
    allowed_tables: set[str] | None,
    engine:         str = "postgresql",
) -> list[str]:
    """
    AST-based pre-execution check: catches references to real tables the
    caller doesn't hold a table:{name}:read role for — the hard gate right
    before a query would run, since candidate-filtering upstream
    (table_selector_node / context_builder.select_relevant_tables) can be
    bypassed entirely by a user hand-editing SQL via the /execute
    preview-and-edit flow.

    allowed_tables=None means unrestricted (admin bypass) — always returns
    [] without even parsing the SQL.

    Deliberately simpler than find_hallucinated_columns(): only walks
    exp.Table nodes (same pattern as qualify_oracle_tables()), no alias
    resolution or column logic needed. A CTE name can theoretically be
    misidentified as a "table" here (sqlglot doesn't distinguish a CTE
    reference from a real table reference without further resolution) —
    for a permission check, over-blocking a legitimate CTE-using query is
    the safe failure direction, unlike hallucination-detection where false
    positives are just an annoyance.

    Returns the sorted list of unauthorized table names found (empty list =
    nothing to block).
    """
    if allowed_tables is None:
        return []

    dialect = _DIALECT_MAP.get(engine, "postgres")
    try:
        parsed = sqlglot.parse_one(sql, dialect=dialect)
    except Exception:
        return []  # a genuine parse failure is validate_sql's job to report, not ours

    if parsed is None:
        return []

    allowed_lower = {t.lower() for t in allowed_tables}
    unauthorized: set[str] = set()
    for tbl in parsed.find_all(exp.Table):
        if not tbl.name:
            continue
        if tbl.name.lower() not in allowed_lower:
            unauthorized.add(tbl.name)

    return sorted(unauthorized)

def find_restricted_columns(
    sql: str,
    is_restricted,
    engine: str = "postgresql",
) -> list[str]:
    """
    Column references in `sql` that name a `sensitivity_tag='restricted'`
    column — layer 2 of the governance stack (see column_governance.py).

    WHY THIS IS NEEDED WHEN THE CONTEXT IS ALREADY FILTERED
    ────────────────────────────────────────────────────────
    Filtering the LLM's context stops the MODEL naming a restricted column.
    It does nothing about POST /nl-query/{ds}/execute, which takes SQL the
    user typed or edited by hand and never passed through a prompt. That is a
    supported feature, not an abuse case, so the guard has to live at the SQL
    layer rather than the prompt layer.

    It is also the ONLY layer that survives aliasing. Output masking matches
    on returned column NAMES, so `SELECT ssn AS x` defeats it entirely — but
    the underlying column still appears as a Column node in the AST, so this
    catches it.

    `is_restricted(column, table)` is passed in rather than a set so the
    caller owns the case-folding and table-qualification rules — Oracle folds
    unquoted identifiers to uppercase, and getting that comparison wrong
    silently disables the check.

    Scans EVERY Column node, not just the projection: a restricted column in a
    WHERE clause leaks it just as effectively through row selection
    (`WHERE ssn = '...'` confirms whether a value exists), and one in a
    GROUP BY leaks it through the grouping.

    FAILS CLOSED on an unparseable statement — unlike find_unauthorized_tables
    above, which returns [] and relies on validate_sql having already
    rejected. The difference is deliberate: this function may be called from
    paths that do not run validate_sql first, and "we could not read the SQL"
    must never mean "there is nothing restricted in it".
    """
    dialect = _DIALECT_MAP.get(engine, "postgres")
    try:
        parsed = sqlglot.parse_one(sql, dialect=dialect)
    except Exception:
        raise ValueError(
            "Could not parse this SQL well enough to check it against the "
            "restricted-column policy, so it was refused."
        )

    if parsed is None:
        raise ValueError("Empty SQL — nothing to check.")

    alias_to_table, source_tables = _source_tables(parsed)

    found: set[str] = set()
    for col in parsed.find_all(exp.Column):
        name = col.name
        if not name:
            continue
        qualifier = (col.table or "").lower()
        if qualifier:
            # `t.col` or `alias.col` — resolve the alias, falling back to the
            # literal qualifier when it is a real table name.
            candidates = [alias_to_table.get(qualifier, col.table)]
        else:
            # Unqualified. sqlglot cannot narrow this further without a schema,
            # so check every table THIS STATEMENT reads.
            #
            # This is the fix for what got governance disabled. The old code
            # passed `None` here and ColumnGovernance fell back to a bare-name
            # set spanning the whole schema, so tagging `applicant.name`
            # restricted `country.name`, `district.name`, `role.name` and 7
            # others. Scoping to the query's own FROM/JOIN sources is exact for
            # a single-table query and, for a join, over-checks only within
            # tables the user is already reading — and a bare column name that
            # is genuinely ambiguous across two joined tables is SQL the engine
            # would reject anyway.
            candidates = source_tables
        if any(is_restricted(name, t) for t in candidates):
            found.add(name)

    # A bare `SELECT *` cannot be expanded without the real schema, so it is
    # NOT caught here — output masking (layer 3) is what covers it.
    return sorted(found)


def _source_tables(parsed) -> tuple[dict[str, str], list[str]]:
    """
    (alias-or-name -> real table name, [real table names]) for one statement.

    Extracted so the three walkers that need it — find_hallucinated_columns,
    find_restricted_columns and map_output_columns — share one definition
    instead of three copies that can drift.
    """
    alias_to_table: dict[str, str] = {}
    tables: list[str] = []
    for tbl in parsed.find_all(exp.Table):
        if not tbl.name:
            continue
        alias_to_table[(tbl.alias or tbl.name).lower()] = tbl.name
        if tbl.name not in tables:
            tables.append(tbl.name)
    return alias_to_table, tables


def map_output_columns(
    sql: str,
    engine: str = "postgresql",
) -> tuple[dict[str, set[str]], list[str], bool]:
    """
    Bind each OUTPUT column name to the source table(s) its value can come from.

    Returns (bindings, source_tables, has_star):
      bindings      lower(output name) -> {real table names}
      source_tables every table the statement reads — the fallback scope
      has_star      the projection contains `*` or `t.*`, which sqlglot cannot
                    expand without the real schema

    This exists because a result set gives the masker column NAMES and nothing
    else: `SELECT name FROM applicant` and `SELECT name FROM country` both come
    back as a column called "name". Without the binding, masking one meant
    masking both.

    Uses `alias_or_name`, so `SELECT ssn AS x` binds `x` to the ssn column's
    table — which also means a computed expression over a governed column
    (`SELECT SUBSTR(name,1,1) AS initial FROM applicant`) is bound and masked.
    That closes the residual gap this module's docstring used to concede.

    NEVER RAISES. A parse failure returns ({}, [], True): no bindings, and
    has_star set so the caller takes its widest fallback. That is the opposite
    posture to find_restricted_columns, which refuses the query — deliberately,
    because this feeds MASKING. Refusing to answer because the SQL is odd would
    be worse than redacting a cell that did not need it.
    """
    dialect = _DIALECT_MAP.get(engine, "postgres")
    try:
        parsed = sqlglot.parse_one(sql, dialect=dialect)
    except Exception:
        return {}, [], True
    if parsed is None:
        return {}, [], True

    alias_to_table, source_tables = _source_tables(parsed)
    bindings: dict[str, set[str]] = {}
    has_star = False

    def _resolve(col) -> str | None:
        qualifier = (col.table or "").lower()
        if qualifier:
            return alias_to_table.get(qualifier, col.table)
        # Unqualified in the projection: any of the query's tables could own
        # it. Bind to all of them — over-binding over-masks, the safe way.
        return None

    for select in parsed.find_all(exp.Select):
        for expr in select.expressions:
            if isinstance(expr, exp.Star) or (
                isinstance(expr, exp.Column) and isinstance(expr.this, exp.Star)
            ):
                has_star = True
                continue
            out_name = (getattr(expr, "alias_or_name", "") or "").lower()
            if not out_name:
                continue
            for col in expr.find_all(exp.Column):
                if not col.name:
                    continue
                resolved = _resolve(col)
                targets = [resolved] if resolved else source_tables
                bindings.setdefault(out_name, set()).update(t for t in targets if t)

    return bindings, source_tables, has_star


# ─────────────────────────────────────────────────────────────────────────────
# Filter carry-over on a refinement turn
# ─────────────────────────────────────────────────────────────────────────────
#
# MEASURED, on a real two-turn conversation:
#
#   T1  "How many holidays were there in March 2023?"
#       SELECT COUNT(*) ... WHERE EXTRACT(YEAR FROM "PYHOLDTE") = 2023
#                             AND EXTRACT(MONTH FROM "PYHOLDTE") = 3     -> 3
#   T2  "and in April?"
#       SELECT COUNT(*) ... WHERE EXTRACT(MONTH FROM "PYHOLDTE") = 4     -> 37
#
# 37 holidays in one April, when March had 3. The month moved and the YEAR
# predicate silently vanished, so it counted every April in the table. The
# narrative stated it as fact: "the exact count for the month of April".
#
# This is NOT a context problem. format_conversation_history() renders the
# previous SQL into the prompt verbatim, and sql_history_for() scoped it
# correctly for a refinement. The model had the right SQL in front of it and
# dropped a conjunct while editing.
#
# WHY A STRUCTURAL CHECK RATHER THAN A BETTER PROMPT OR A CRITIC
# ──────────────────────────────────────────────────────────────
# The LLM semantic critic's single most frequent complaint was literally
# "MISSING FILTERS" - and it was measured NET HARMFUL (+25 points from turning
# it off) because it cried wolf on queries that were correct. It was guessing
# at missing filters from the question text alone.
#
# Here both SQL statements exist. "Did this predicate survive?" is arithmetic
# over two parse trees, not a judgement, so it belongs in code - the same
# lesson the intent guards learned.
#
# THE KEY DISTINCTION: a refinement is SUPPOSED to change predicate VALUES.
# "do the same for 2022" changes YEAR from 2023 to 2022 and that is the whole
# point. So this keys on the COLUMN, never the value: a column that had a
# predicate and now has none is the defect; a column whose value changed is the
# feature.

# EXTRACT(YEAR FROM col) and EXTRACT(MONTH FROM col) are different filters on
# the same column, so the part is part of the key. Without this, changing the
# month would look like the year surviving.
_DATE_PART_WORDS = {
    "YEAR": ("year", "annual", "yearly"),
    "MONTH": ("month", "monthly"),
    "DAY": ("day", "daily", "date"),
    "QUARTER": ("quarter", "quarterly"),
    "WEEK": ("week", "weekly"),
}


def _predicate_key(node) -> Optional[str]:
    """
    A stable name for what a comparison filters on.

    "PYHOLDTE"                      -> PYHOLDTE
    EXTRACT(YEAR FROM "PYHOLDTE")   -> PYHOLDTE:YEAR
    TRUNC(e."PYJOINDT")             -> PYJOINDT
    """
    cols = list(node.find_all(exp.Column))
    if not cols:
        return None
    name = str(cols[0].this).strip('"').upper()
    for extract in node.find_all(exp.Extract):
        part = str(extract.this).strip('"').upper()
        if part:
            return f"{name}:{part}"
    return name


def where_bindings(sql: str, dialect: str = "oracle") -> Optional[dict[str, set[str]]]:
    """
    {predicate key -> the literal values compared against it} across WHERE and
    HAVING. None when the SQL will not parse — callers must fail OPEN, because a
    parse failure says nothing about whether a filter was dropped.
    """
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except Exception:
        return None
    if tree is None:
        return None

    bindings: dict[str, set[str]] = {}
    clauses = list(tree.find_all(exp.Where)) + list(tree.find_all(exp.Having))
    for clause in clauses:
        for cmp_type in (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE,
                         exp.Like, exp.ILike, exp.In, exp.Between):
            for node in clause.find_all(cmp_type):
                key = _predicate_key(node.this) if node.this is not None else None
                if not key:
                    key = _predicate_key(node)
                if not key:
                    continue
                values = {str(lit.this).strip().upper()
                          for lit in node.find_all(exp.Literal)}
                bindings.setdefault(key, set()).update(values)
    return bindings


def _source_table_names(sql: str, dialect: str = "oracle") -> set[str]:
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except Exception:
        return set()
    return {str(t.name).strip('"').upper() for t in tree.find_all(exp.Table) if t.name}


def dropped_filters(
    previous_sql: str, new_sql: str, follow_up: str, dialect: str = "oracle",
) -> list[str]:
    """
    Predicates present in `previous_sql` and absent from `new_sql` that the user
    never asked to remove. Empty list means nothing was silently lost.

    FAILS OPEN on every uncertainty — an unparseable statement, no previous SQL,
    or a query whose tables changed. A false alarm costs one regeneration; a
    false silence is a wrong number presented as fact, so the check only speaks
    when it is sure.

    A dropped predicate is EXCUSED when the follow-up mentions:
      * the column name           "ignore PYHOLDTE"
      * one of its values         "not just 2023"
      * the date part             "across all years"
      * an explicit widening      "all", "every", "overall", "any", "total"
    """
    if not previous_sql or not new_sql:
        return []
    before, after = where_bindings(previous_sql, dialect), where_bindings(new_sql, dialect)
    if before is None or after is None:
        return []

    # A refinement that changes the tables is a different question, and comparing
    # its predicates to the previous one's is meaningless.
    if _source_table_names(previous_sql, dialect) != _source_table_names(new_sql, dialect):
        return []

    text_ = (follow_up or "").upper()
    widened = any(w in text_ for w in
                  (" ALL ", "ALL ", " EVERY", "OVERALL", " ANY ", "TOTAL",
                   "REGARDLESS", "IGNORE", "WITHOUT"))

    lost: list[str] = []
    for key, values in before.items():
        if key in after:
            continue                       # value may have changed - that is the point
        column, _, part = key.partition(":")
        if column in text_:
            continue
        if any(v and v in text_ for v in values):
            continue
        if part and any(w.upper() in text_ for w in _DATE_PART_WORDS.get(part, ())):
            continue
        if widened:
            continue
        shown = ", ".join(sorted(v for v in values if v)) or "a value"
        lost.append(f"{key} = {shown}")
    return sorted(lost)
