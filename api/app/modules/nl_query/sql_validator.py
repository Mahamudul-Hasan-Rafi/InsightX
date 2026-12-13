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
    # Delta Lakehouse runs Spark SQL.
    "delta_lakehouse": "spark",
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
    # Take everything up to and including the first semicolon that actually
    # ENDS the statement. A bare re.search(r';') cut inside string literals, so
    # `LISTAGG(x, '; ')` — a perfectly ordinary list separator — truncated the
    # query at `';`, the tokenizer then failed on the dangling quote, and the
    # model was told its (complete) query was "too long". Quoted text and
    # comments are scanned past instead.
    end, _ = _scan_sql(sql)
    if end != -1:
        sql = sql[:end + 1]
    return _strip_stray_fence(sql.strip())


def _scan_sql(sql: str) -> tuple[int, bool]:
    """
    One pass over `sql`, aware of everything a `;` can legitimately hide in.

    Returns `(end, open_at_eof)`:
      * `end` — index of the first `;` that is real code, i.e. outside a
        single-quoted literal, a double-quoted identifier, a `--` line comment
        and a `/* */` block comment; `-1` if there is none.
      * `open_at_eof` — True when the text finishes INSIDE a literal,
        identifier or block comment. That is the signature of output cut off
        mid-token, as opposed to a complete statement the tokenizer rejects
        for some other reason.

    `''` inside a literal (an escaped quote) toggles twice and lands back in the
    literal, so it needs no special case. Oracle `q'[...]'` literals work for
    the usual delimiters because their contents are still bracketed by quotes.
    """
    i, n = 0, len(sql)
    quote: str | None = None          # "'" or '"' while inside one
    while i < n:
        ch = sql[i]
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "-" and sql.startswith("--", i):
            nl = sql.find("\n", i)
            if nl == -1:
                return -1, False       # comment runs to EOF: nothing open
            i = nl
        elif ch == "/" and sql.startswith("/*", i):
            close = sql.find("*/", i + 2)
            if close == -1:
                return -1, True        # unterminated block comment
            i = close + 1
        elif ch == ";":
            return i, False
        i += 1
    return -1, quote is not None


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
    except sqlglot.errors.TokenError as e:
        # The TOKENIZER failed, before any parsing. TokenError is a SIBLING of
        # ParseError (both subclass SqlglotError), so the handler below never
        # caught it: the exception escaped syntax_validator_node, aborted the
        # pipeline without using its bounded retry loop, and showed the raw
        # sqlglot text to the user. It is returned as an ordinary syntax error
        # so the retry loop runs.
        #
        # Only the CUT-OFF case earns the "too long" instruction. Measured:
        # asked for "all details" on a 116-column employee table, the model
        # listed every column, fell into a repetition loop ("PYMARTST",
        # "PYMARTST", …) and hit its output-token limit, leaving the text
        # ending inside an open quote. Every TokenError used to get that
        # message, including ones on COMPLETE statements — which told the
        # model to shorten a query that was never too long, so it retried
        # with the same defect. Whether the text really ends inside an open
        # quote/identifier/comment is decided by the same scanner used to find
        # the statement boundary.
        _, cut_off = _scan_sql(sql)
        if cut_off:
            # Deliberately does NOT echo the SQL back (sqlglot's own message
            # repeats the whole runaway column list) and tells the model what
            # to change.
            return ValidationResult(is_valid=False, sql=sql, error=TRUNCATED_SQL_ERROR)

        # A complete statement the tokenizer still rejects. Report what is
        # actually wrong, but keep it to sqlglot's first line: the full message
        # quotes the surrounding SQL, and this string is fed to the retry
        # prompt and (logged) — same reasoning as the ParseError branch below.
        clean_msg = strip_ansi(str(e))
        clean_msg = re.sub(r'```\w*', '', clean_msg).strip()
        clean_msg = (clean_msg.splitlines() or ["tokenizer error"])[0][:200]
        return ValidationResult(
            is_valid=False,
            sql=sql,
            error=f"SQL syntax error: {clean_msg}",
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

    known_lower: dict[str, set[str]] = {
        table.lower(): {col.lower() for col in cols}
        for table, cols in known_columns.items()
    }

    # SCOPE-AWARE RESOLUTION (2026-10-18). This used to resolve every
    # qualifier through ONE statement-wide alias map (_source_tables), which
    # flattens scopes: an alias reused inside and outside a CTE resolved to
    # whichever table was visited last, and a CTE's own output columns were
    # checked against the DDL of a base table that happened to share the alias.
    # Measured: two valid CTE queries rejected with "These columns don't
    # exist: e.emp_code, d.day", forcing regenerations that produced WORSE SQL.
    #
    # Now each column's qualifier is resolved in THAT column's own scope
    # (walking up to enclosing scopes for correlated references):
    #   * resolves to a base table      -> checked exactly as before;
    #   * resolves to a CTE / derived table -> skipped: its columns are that
    #     CTE's own output, which the DDL never lists (the real base-table
    #     columns inside the CTE body are checked in the CTE's own scope).
    # sqlglot 30.12.0's optimizer.scope.traverse_scope (pinned in
    # requirements.txt) provides the scopes.
    try:
        from sqlglot.optimizer.scope import traverse_scope
        scopes = traverse_scope(parsed)
    except Exception:
        # Same posture as a parse failure: this is an advisory pre-check, and
        # validate_sql / the database remain the authority. Failing CLOSED here
        # would re-introduce exactly the false positives this fixes.
        return []

    problems: list[str] = []
    seen: set[int] = set()
    for scope in scopes:
        for col in scope.columns:
            if id(col) in seen:
                continue
            seen.add(id(col))
            if not col.name or not col.table:
                continue  # unqualified — can't confidently resolve, skip

            source = _resolve_in_scope(scope, col.table)
            if not isinstance(source, exp.Table) or not source.name:
                continue  # a CTE/derived table (its own outputs) or unresolved

            real_table = source.name.lower()
            if real_table not in known_lower:
                continue  # a table we have no column data for — don't guess

            if col.name.lower() not in known_lower[real_table]:
                problems.append(f"{col.table}.{col.name}")

    return problems


def _resolve_in_scope(scope, qualifier: str):
    """
    The source (exp.Table or a child Scope) a column qualifier names, looked
    up in `scope` and then in each enclosing scope — a correlated subquery may
    reference an alias defined outside it. Case-insensitive, like the rest of
    this module. None when nothing in the chain defines it.
    """
    key = (qualifier or "").lower()
    current = scope
    while current is not None:
        for name, source in current.sources.items():
            if name.lower() == key:
                return source
        current = current.parent
    return None


def _cte_names(parsed) -> set[str]:
    """Every CTE name defined anywhere in the statement, lower-cased."""
    return {
        (cte.alias_or_name or "").lower()
        for cte in parsed.find_all(exp.CTE)
        if cte.alias_or_name
    }


def _alias_union(parsed) -> tuple[dict[str, set[str]], list[str]]:
    """
    (alias-or-name -> EVERY real table that alias names in ANY scope,
     [real tables the statement reads]).

    The fail-safe replacement for _source_tables in the SECURITY / reference
    walkers (find_restricted_columns, find_referenced_columns,
    map_output_columns). _source_tables keeps one table per alias, so an alias
    reused inside and outside a CTE (or a correlated subquery) resolved to
    whichever was visited last, and a restricted column could be checked
    against the wrong table and missed. Here a reused alias maps to ALL the
    tables it names, and each caller checks against all of them: at worst it
    over-blocks / over-masks, never under — the governance module's stated
    direction ("an over-masked cell costs one answer, a leaked value cannot be
    recalled"). CTE references are excluded from the real-table list (a CTE
    name is not a table); they still appear as alias keys mapping to the CTE
    name, which governance never matches.
    """
    ctes = _cte_names(parsed)
    alias_map: dict[str, set[str]] = {}
    tables: list[str] = []
    for tbl in parsed.find_all(exp.Table):
        if not tbl.name:
            continue
        alias_map.setdefault((tbl.alias or tbl.name).lower(), set()).add(tbl.name)
        is_cte_ref = not tbl.db and tbl.name.lower() in ctes
        if not is_cte_ref and tbl.name not in tables:
            tables.append(tbl.name)
    return alias_map, tables


# ─────────────────────────────────────────────────────────────────────────────
# Table-level permission enforcement
# ─────────────────────────────────────────────────────────────────────────────

def find_unauthorized_tables(
    sql:            str,
    allowed_tables: set[str] | None,
    engine:         str = "postgresql",
    schema_name:    str | None = None,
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

    Walks exp.Table nodes (same pattern as qualify_oracle_tables()), with two
    deliberate exemptions (2026-10-18):

    * CTE NAMES ARE NOT TABLES. This used to treat a reference to a CTE as a
      table the caller has no grant for, so for every non-admin caller EVERY
      CTE query was terminally blocked in syntax_validator — and the
      attendance questions are answered with CTEs. Every CTE name defined
      anywhere in the statement (any nesting level) is collected, and an
      UNQUALIFIED reference to one is skipped. That is safe: within the
      statement a CTE name shadows a same-named table, so such a reference can
      only ever read the CTE — and every REAL table referenced inside the CTE
      body is still an exp.Table node checked below. A schema-qualified
      reference (`HR.emp`) is always a real table and is always checked.
    * ORACLE DUAL. On an Oracle datasource only, DUAL is exempt when it is
      unqualified, qualified with SYS, or qualified with the configured
      schema (the executor rewrites that form to bare DUAL). It is Oracle's
      one-row dummy table, holds no data, and calendar queries
      (`FROM dual CONNECT BY LEVEL <= n`) need it — without this, every such
      query was blocked for non-admins too.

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

    ctes = _cte_names(parsed)
    schema_cf = (schema_name or "").casefold()
    allowed_lower = {t.lower() for t in allowed_tables}
    unauthorized: set[str] = set()
    for tbl in parsed.find_all(exp.Table):
        if not tbl.name:
            continue
        qualifier = tbl.db or ""
        if not qualifier and not tbl.catalog and tbl.name.lower() in ctes:
            continue  # a CTE reference — see the docstring
        if (engine == "oracle" and tbl.name.upper() == "DUAL" and not tbl.catalog
                and (not qualifier or qualifier.upper() == "SYS"
                     or (schema_cf and qualifier.casefold() == schema_cf))):
            continue  # Oracle's dummy table — see the docstring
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

    # _alias_union, not _source_tables (2026-10-18): an alias reused in two
    # scopes maps to EVERY table it names, so the column is checked against
    # all of them — fail-safe (may over-block, never under).
    alias_to_tables, source_tables = _alias_union(parsed)

    found: set[str] = set()
    for col in parsed.find_all(exp.Column):
        name = col.name
        if not name:
            continue
        qualifier = (col.table or "").lower()
        if qualifier:
            # `t.col` or `alias.col` — resolve the alias, falling back to the
            # literal qualifier when it is a real table name.
            candidates = sorted(alias_to_tables.get(qualifier) or {col.table})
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


def find_referenced_columns(
    sql: str,
    engine: str = "postgresql",
) -> tuple[set[tuple[str, str]], set[str], bool]:
    """
    Every (table, column) pair and every table an executed statement touches,
    lower-cased — used by Phase C1 to decide whether a narrative must carry a
    data-quality caveat (masked / stale / deprecated objects).

    Returns (columns, tables, has_star).

    Same AST walk and alias resolution as find_restricted_columns, with two
    deliberate differences, because this feeds an ADVISORY caveat rather than
    a security boundary:
      * FAILS OPEN — an unparseable statement returns empty sets. Refusing an
        answer because we could not attach a warning to it would turn a guard
        rail into an outage.
      * An unqualified column binds to EVERY table the statement reads. For a
        caveat that over-reports (harmless — an extra warning) rather than
        under-reports (a confident answer over a masked column).
    `has_star` is True for `SELECT *` / `t.*`, which cannot be expanded
    without the live schema; the caller treats it as touching every column of
    the tables read.
    """
    dialect = _DIALECT_MAP.get(engine, "postgres")
    try:
        parsed = sqlglot.parse_one(sql, dialect=dialect)
    except Exception:
        return set(), set(), False
    if parsed is None:
        return set(), set(), False

    # _alias_union (2026-10-18): a reused alias binds to every table it names
    # (over-reports a caveat rather than missing one), and CTE names are no
    # longer reported as tables the statement reads.
    alias_to_tables, source_tables = _alias_union(parsed)
    tables = {t.lower() for t in source_tables}
    columns: set[tuple[str, str]] = set()
    for col in parsed.find_all(exp.Column):
        if not col.name:
            continue
        qualifier = (col.table or "").lower()
        candidates = sorted(alias_to_tables.get(qualifier) or {col.table}) if qualifier else source_tables
        for t in candidates:
            if t:
                columns.add((t.lower(), col.name.lower()))
    has_star = any(True for _ in parsed.find_all(exp.Star))
    return columns, tables, has_star


# _source_tables (a statement-wide, one-table-per-alias map) was removed on
# 2026-10-18: it flattened scopes, and all four of its callers now use either
# scope-aware resolution (find_hallucinated_columns) or the fail-safe
# _alias_union (the three security / reference walkers).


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

    # _alias_union (2026-10-18): a reused alias binds to every table it names
    # — over-binding over-masks, the safe direction. Note this binds output
    # names to TABLES only; renamed values (`SELECT ssn AS x`, or a column
    # renamed inside a CTE) are covered by map_output_origins below, which
    # mask_rows consults as well.
    alias_to_tables, source_tables = _alias_union(parsed)
    bindings: dict[str, set[str]] = {}
    has_star = False

    def _resolve(col) -> set[str] | None:
        qualifier = (col.table or "").lower()
        if qualifier:
            return alias_to_tables.get(qualifier) or {col.table}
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
                targets = resolved if resolved else source_tables
                bindings.setdefault(out_name, set()).update(t for t in targets if t)

    return bindings, source_tables, has_star


# A table-wide origin: "some column of this table, which one is unknown".
# mask_rows treats it as governed when the table has ANY governed column.
ANY_COLUMN = None


def map_output_origins(
    sql: str,
    engine: str = "postgresql",
) -> dict[str, set[tuple[str, str | None]]] | None:
    """
    Bind each OUTPUT column name to the (base table, source column) pairs its
    value can come from, resolving through aliases, CTEs and derived tables.

    WHY (2026-10-18, a pre-existing masking gap found while testing the CTE
    alias fix). Masking matched the OUTPUT column name against governance:
    `SELECT name AS x FROM applicant` came back with `x` unmasked even though
    `applicant.name` is confidential, because governance holds `name`, not
    `x`. The same happened to a column renamed inside a CTE and selected again
    outside it. Layer 2 (find_restricted_columns) refuses a RESTRICTED column
    anywhere in the AST, but CONFIDENTIAL / PII columns are deliberately
    queryable-but-masked, so for them masking is the only layer — and a rename
    defeated it.

    Resolution, per output column:
      * qualifier resolves to a base table           -> (table, column);
      * qualifier resolves to a CTE / derived table  -> recurse into that
        scope's projection of the same name;
      * unqualified -> the SELECT's actual sources, excluding unused CTEs;
      * stars inside a CTE -> trace the requested column through the star;
      * unresolved projections -> (table, ANY_COLUMN) for every possible base
        table: mask if any column is governed. Nested-query filter columns
        control membership; only projected values contribute value lineage.

    Returns None when the statement cannot be parsed or scoped — mask_rows then
    falls back to its existing name/table rungs, exactly as before.
    """
    dialect = _DIALECT_MAP.get(engine, "postgres")
    try:
        from sqlglot.optimizer.scope import build_scope
        parsed = sqlglot.parse_one(sql, dialect=dialect)
        root = build_scope(parsed) if parsed is not None else None
    except Exception:
        return None
    if root is None or not isinstance(root.expression, exp.Select):
        return None   # set operations etc. — keep the existing rungs

    scopes = {id(s.expression): s for s in root.traverse()}
    all_tables = set(_alias_union(parsed)[1])

    def _selected(scope):
        # sources also contains visible, unused CTEs. They cannot contribute
        # a value merely because their name is in scope.
        return [source for _node, source in scope.selected_sources.values()]

    def _base_tables(scope, depth=0) -> set[str]:
        """Every base table a scope reads, through nested CTE/derived scopes."""
        out: set[str] = set()
        if depth > 10:
            return all_tables
        for source in _selected(scope):
            if isinstance(source, exp.Table):
                if source.name:
                    out.add(source.name)
            else:
                out |= _base_tables(source, depth + 1)
        return out

    def _origins(expr, scope, depth=0) -> set[tuple[str, str | None]]:
        if depth > 10:   # a recursive CTE, or pathological nesting: give up wide
            return {(t, ANY_COLUMN) for t in _base_tables(scope)}
        found: set[tuple[str, str | None]] = set()
        for col in expr.find_all(exp.Column):
            if not col.name:
                continue
            parent_select = col.find_ancestor(exp.Select)
            if parent_select is not None and parent_select is not scope.expression:
                # A nested query's WHERE/ON columns control membership, just
                # like an ordinary WHERE. Only its projected values flow out.
                if not any(any(n is col for n in item.walk()) for item in parent_select.expressions):
                    continue
            owner = scopes.get(id(parent_select), scope)
            if col.table:
                sources = [_resolve_in_scope(owner, col.table)]
            else:
                sources = _selected(owner)
            for source in sources:
                if source is None:
                    found |= {(t, ANY_COLUMN) for t in _base_tables(owner)}
                    continue
                found |= _source_value(source, col.name, depth + 1)
        return found

    def _source_value(source, name, depth):
        if isinstance(source, exp.Table):
            return {(source.name, name)} if source.name else set()
        if depth > 10:
            return {(t, ANY_COLUMN) for t in _base_tables(source)}
        child = getattr(source, "expression", None)
        if isinstance(child, exp.Select):
            for item in child.expressions:
                if item.alias_or_name.casefold() == name.casefold():
                    return _origins(item, source, depth + 1)
            stars = [item for item in child.expressions if item.is_star]
            if stars:
                found = set()
                for star in stars:
                    qualifier = star.table if isinstance(star, exp.Column) else ""
                    bases = [_resolve_in_scope(source, qualifier)] if qualifier else _selected(source)
                    for base in bases:
                        found |= (_source_value(base, name, depth + 1) if base is not None else
                                  {(t, ANY_COLUMN) for t in _base_tables(source)})
                return found
        return {(t, ANY_COLUMN) for t in _base_tables(source)}

    origins: dict[str, set[tuple[str, str | None]]] = {}
    try:
        for item in root.expression.expressions:
            if isinstance(item, exp.Star) or (isinstance(item, exp.Column) and isinstance(item.this, exp.Star)):
                continue   # `*` stays with mask_rows' query_tables rung
            out_name = (getattr(item, "alias_or_name", "") or "").lower()
            if out_name:
                origins.setdefault(out_name, set()).update(_origins(item, root))
    except Exception:
        return None  # Unknown scope shapes retain conservative name/table masking.
    return origins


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

    # A single-record filter dropped by a population question is the fix, not
    # the defect — see the "Single-record filters" section below. Computed once;
    # None (unparseable) leaves every predicate subject to the normal rules.
    population = asks_about_a_population(follow_up)
    entity_cols = set((entity_filters(previous_sql, dialect) or {}).keys()) if population else set()

    lost: list[str] = []
    for key, values in before.items():
        if key in after:
            continue                       # value may have changed - that is the point
        if key.partition(":")[0] in entity_cols:
            continue                       # widened from one record to many, on purpose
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


# ─────────────────────────────────────────────────────────────────────────────
# Single-record ("entity") filters across a follow-up
# ─────────────────────────────────────────────────────────────────────────────
#
# THE PRODUCTION LEAK. "give me details of employee 000041" followed by "give me
# distribution of active and resigned employees" produced
#     ... WHERE PYEMPCDE = '000041' GROUP BY status
# — one employee's status, presented as the workforce distribution. Nothing
# errored; the number was simply about the wrong population.
#
# Two mechanisms could produce it, and both are closed here:
#   * the model COPIES the earlier WHERE clause out of the history SQL
#     (inherited_entity_filters, checked by the semantic critic), and
#   * dropped_filters() — built to stop "and in June?" losing its YEAR — saw the
#     employee filter vanish from a correctly-widened query and DEMANDED IT BACK.
#     A check written for one bug was re-creating the other.
#
# The class is deliberately NARROW: a filter that pins ONE RECORD — an
# identifier-like literal ('000041', '000323') or a search on a NAME column.
# Periods, status flags and categories are NOT entity filters and keep the
# existing carry-over protection unchanged: "and in June?" must still keep 2023
# and PYLATEFL = 1.

# A literal that identifies a record: three or more digits, LIKE wildcards
# allowed. Dates are excluded separately (_DATE_LITERAL_RE) because '2023-06-01'
# is digit-heavy too.
_IDENTIFIER_LITERAL_RE = re.compile(r"^%?\s*[A-Z]{0,3}\d{3,}\s*%?$", re.IGNORECASE)
_DATE_LITERAL_RE = re.compile(r"\d{4}-\d{1,2}(-\d{1,2})?|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}")
# A column holding a person's or record's name, searched by value.
_NAME_COLUMN_RE = re.compile(r"(NAM|NAME)$", re.IGNORECASE)
# Organizational/tenant scopes are shared by many records. A three-digit
# string on one of these columns cannot establish a single-person restriction.
# Keep them OUT of the record-leak heuristic: otherwise it asks the generator
# to remove a required company scope. dropped_filters still protects their loss.
_SCOPE_COLUMN_RE = re.compile(
    r"(?:PYCOMCDE|(?:TENANT|COMPANY|COMP|ORGANIZATION|ORGANISATION|ORG)(?:ID|CODE|CDE))$",
    re.IGNORECASE,
)

# The follow-up asks about a POPULATION, not the record it followed.
# Plural record nouns and scope words only — never "by"/"per", which a
# single-record follow-up uses too ("show his attendance by month").
_POPULATION_RE = re.compile(
    r"\b(all|every|each|everyone|everybody|overall|total|distribution|breakdown|"
    r"across|workforce|headcount|employees|staff|people|persons|members|"
    r"divisions|departments|designations|branches|grades)\b",
    re.IGNORECASE,
)
# ...and does NOT point back at that one record. A back-reference wins: "how
# many employees report to him?" is still about him.
_BACK_REFERENCE_RE = re.compile(
    r"\b(he|she|him|his|her|hers)\b|"
    r"\b(this|that|the\s+same|same)\s+(employee|person|individual|staff\s+member|record)\b",
    re.IGNORECASE,
)


def asks_about_a_population(follow_up: str) -> bool:
    """True when the follow-up widens to many records and points back at none."""
    text_ = follow_up or ""
    return bool(_POPULATION_RE.search(text_)) and not _BACK_REFERENCE_RE.search(text_)


def entity_filters(sql: str, dialect: str = "oracle") -> Optional[dict[str, set[str]]]:
    """
    {column -> literal values} for the predicates in WHERE/HAVING that pin a
    single record. None when the SQL does not parse — callers fail OPEN.
    """
    try:
        tree = sqlglot.parse_one(sql or "", read=dialect)
    except Exception:
        return None
    if tree is None:
        return None
    found: dict[str, set[str]] = {}
    clauses = list(tree.find_all(exp.Where)) + list(tree.find_all(exp.Having))
    for clause in clauses:
        for node in clause.find_all(exp.EQ, exp.In, exp.Like, exp.ILike):
            cols = list(node.find_all(exp.Column))
            if not cols:
                continue
            column = str(cols[0].this).strip('"').upper()
            if _SCOPE_COLUMN_RE.fullmatch(column.replace("_", "")):
                continue
            for lit in node.find_all(exp.Literal):
                if not lit.is_string:
                    continue
                value = str(lit.this).strip()
                if _DATE_LITERAL_RE.search(value):
                    continue
                if _IDENTIFIER_LITERAL_RE.match(value) or _NAME_COLUMN_RE.search(column):
                    found.setdefault(column, set()).add(value.upper())
    return found


def inherited_entity_filters(
    previous_sql: str, new_sql: str, follow_up: str, dialect: str = "oracle",
) -> list[str]:
    """
    Single-record filters the new query COPIED from the previous one although
    the follow-up asks about a population and never names that record.

    Empty list means nothing suspicious. Fails OPEN on every uncertainty, like
    dropped_filters(): a false silence costs what it always cost, a false alarm
    costs one regeneration.
    """
    if not previous_sql or not new_sql or not asks_about_a_population(follow_up):
        return []
    before, after = entity_filters(previous_sql, dialect), entity_filters(new_sql, dialect)
    if not before or not after:
        return []
    text_ = (follow_up or "").upper()
    inherited: list[str] = []
    for column, values in after.items():
        carried = values & before.get(column, set())
        # Named in the follow-up itself? Then the user asked for it.
        carried = {v for v in carried if v.strip("% ") not in text_}
        if carried:
            inherited.append(f"{column} = {', '.join(sorted(carried))}")
    return sorted(inherited)
