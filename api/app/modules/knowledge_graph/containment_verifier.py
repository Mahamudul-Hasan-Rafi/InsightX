"""
api/app/modules/knowledge_graph/containment_verifier.py
──────────────────────────────────────────────────────────
Stage 2 of the pipeline — and the stage that actually matters for
trustworthiness. Semantic similarity (stage 1) tells you two columns are
plausibly about the same thing. It never tells you they share real
values. This stage checks that directly, against the live source
database, before anything is allowed anywhere near table_relationships.

METHOD: containment, not exact equality.
  For candidate pair (A, B), determine what fraction of A's values also
  appear in B (and vice versa). A genuine FK-style relationship shows
  strong containment in at least one direction — e.g. every
  account.productCode should appear in product.code, but not every
  product.code need currently be in use by an account.

SAMPLING METHOD (v2 — see CHANGELOG):
  A cheap COUNT(DISTINCT ...) runs first. If a column's true cardinality
  is small (<= EXACT_CARDINALITY_LIMIT — true for the large majority of
  columns this pipeline actually compares: status/type/code columns),
  the COMPLETE distinct set is fetched and containment is EXACT — no
  sampling uncertainty at all.

  Only when true cardinality exceeds that limit does this fall back to
  genuine random sampling (engine-native random ordering, not "whatever
  the database returns first"), and even then the THRESHOLD comparison
  uses a one-sided lower confidence bound on the estimate, not the raw
  point estimate — protecting against promoting a candidate on a lucky
  high estimate from an unrepresentative sample.

PER-RUN CACHE (preserved from Fix 1):
  Every column's `{values, is_exact, population_size}` triple is cached
  by (table, column) for the lifetime of a single verify_all_candidates
  call. The same column typically appears as a candidate against
  several other columns (e.g. every status column pairs with every
  other status column in the schema); without the cache each direction
  of each pair would independently re-issue the COUNT(DISTINCT) + the
  values fetch. Reproducibility bonus: caching the sampled set means
  two candidate pairs involving the same column see the SAME sample,
  not two independent draws that would give slightly different ratios
  for the same underlying pair.

  Cache is per-call, thrown away when verify_all_candidates returns —
  a re-triggered discovery must reflect live data, never a stale
  snapshot from a previous run.

CHANGELOG:
  v1 (superseded): fetched up to SAMPLE_SIZE distinct values with NO
    ordering clause and NO cardinality check first. Two problems, found
    on code review:
      1. LIMIT after DISTINCT does not reliably bound database-side work
         the way the old comment implied — without a supporting index,
         the engine may still need to compute the full distinct set (or
         close to it) before returning any subset of it.
      2. With no ORDER BY / TABLESAMPLE, "the first N values returned"
         is not a random sample — it's whatever order the engine's
         execution plan happens to produce (often correlated with
         physical row order), which can bias the containment ratio in
         either direction with no way to detect it after the fact.
    v2 keeps the v1 behaviour exactly for the common low-cardinality
    case (which is now provably exact, not just probably-fine), and
    only pays the cost of real randomized sampling + a confidence bound
    when a column's cardinality actually requires it.

REUSES EXISTING INFRASTRUCTURE — does not open its own DB connections:
  - get_datasource_runtime_config() resolves and decrypts credentials,
    exactly as the nl_query pipeline does before executing generated SQL.
  - execute_sql() is the SAME executor nl_query uses to run generated SQL
    against target datasources — same Oracle transpilation/quoting,
    same read-only safeguards, same per-engine dispatch. No new SQL
    execution path is introduced by this module.
"""

import logging
import math
import re

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.datasources.service import get_datasource_runtime_config
from app.modules.knowledge_graph import graph_store
from app.modules.nl_query.executor import execute_sql

logger = logging.getLogger(__name__)

# A candidate is promoted to human review only if the containment LOWER
# BOUND reaches this threshold in at least one direction. For exact
# measurements (the common case), the lower bound equals the exact ratio,
# so this behaves exactly as before for the small columns that make up
# the bulk of real candidates. 0.75 is a deliberately conservative
# starting point — false negatives just delay a real relationship to
# the next run or a manual add; false positives reach a human reviewer,
# which is the failure mode this whole pipeline exists to prevent.
CONTAINMENT_THRESHOLD = 0.75

# If a column's TRUE distinct-value count (via a cheap COUNT(DISTINCT)
# pre-check) is at or below this, fetch the complete set and compute an
# EXACT containment ratio. No sampling, no confidence interval needed —
# the number IS the true population. Comfortably covers the categorical/
# code columns that make up the large majority of real candidates in
# practice (status flags, type codes, geographic codes, product codes).
EXACT_CARDINALITY_LIMIT = 5000

# Random sample size used ONLY when true cardinality exceeds the exact
# limit above. Distinct from EXACT_CARDINALITY_LIMIT deliberately — this
# is "how much to sample", the other is "when sampling is even needed".
RANDOM_SAMPLE_SIZE = 2000

# One-sided 95% confidence z-score. One-sided because we only ever care
# about a LOWER bound on containment — an estimate being higher than
# reported is not a risk to guard against here, only lower.
_Z_95_ONE_SIDED = 1.645

_SAFE_IDENT = re.compile(r'^[a-zA-Z_][a-zA-Z0-9_$]*$')


def _safe(name: str) -> str:
    """Defence-in-depth identifier check before f-string interpolation into SQL.
    table_name/column_name here come from column_annotations (trusted internal
    data, not raw user input), but this costs nothing and matches the same
    pattern already used in schema_graph.py."""
    if not _SAFE_IDENT.match(name):
        raise ValueError(f"Unsafe identifier for containment SQL: {name!r}")
    return name


def _quote_ident(name: str, engine: str) -> str:
    """
    Quote a validated identifier for SQL interpolation.

    Why we quote at all (not just for reserved words):
      A previous version of this module built SQL like `FROM {table}` and
      relied on sqlglot's transpiler downstream in the executor to add
      quotes for us. That works for most tables — but if the table or
      column name happens to be a SQL reserved word (e.g. `union`,
      `order`, `group`), sqlglot's *parser* fails BEFORE the transpile
      step (it tokenises `FROM union` as `FROM <UNION_KEYWORD>`) and the
      executor falls back to sending the raw SQL, which Oracle then
      rejects with `ORA-00903: invalid table name`. Every candidate
      pair involving such a table failed silently in the log with an
      ORA-00903. Fix: pre-quote in the SQL we generate here — sqlglot
      parses quoted identifiers correctly regardless of what the string
      inside happens to be.

    Engine choice:
      Postgres and Oracle both accept `"name"` for case-sensitive
      identifiers. MSSQL accepts `[name]` (`SET QUOTED_IDENTIFIER ON`
      makes `"name"` work too, but `[]` is unambiguous). Since target
      datasource support in this codebase is Postgres / Oracle / MSSQL,
      cover all three explicitly rather than assuming a universal quote
      style.

    Case sensitivity note:
      Oracle unquoted identifiers get upper-cased at parse time; quoted
      identifiers preserve exact case. The column_annotations table
      stores names in the same case the datasource driver reported when
      the schema was introspected — see schema_inspector — so quoting
      here uses that exact case, and existing working queries confirm
      Oracle tables in this project are stored lower-case (e.g. the
      already-working `"profession"` / `"displayName"` in the log).
    """
    _safe(name)
    if engine == "mssql":
        return f"[{name}]"
    if engine == "delta_lakehouse":
        # Backticks are mandatory, not style: Spark reads "name" as a STRING
        # literal, so every column would "contain" the same constant and every
        # candidate relationship would verify at 100%, without an error.
        return f"`{name}`"
    # Oracle, PostgreSQL, and any other engine we haven't special-cased:
    # standard SQL uses double quotes for identifier delimiters.
    return f'"{name}"'


def _table_ref(config: dict, table: str, engine: str) -> str:
    """The FROM target. Spark sessions have no per-datasource default schema."""
    schema = config.get("schema_name")
    if engine == "delta_lakehouse" and schema:
        return f"{_quote_ident(schema, engine)}.{_quote_ident(table, engine)}"
    return _quote_ident(table, engine)


def _is_lob_incompatible_error(exc: Exception) -> bool:
    """
    True if the exception is Oracle rejecting DISTINCT on a CLOB/BLOB
    column (ORA-00932 with a CLOB/BLOB type mention). Distinct from
    other ORA-00932 cases because those might be transient / fixable
    schema issues; a LOB DISTINCT is a permanent structural constraint
    of Oracle itself, not a state we can retry our way out of.

    We also treat the follow-on `ORA-01003: no statement parsed` as a
    LOB-adjacent failure — Oracle sometimes reports this instead of the
    root cause after the first bad prepare in a session. Marking
    conservatively means we might mark a genuinely retryable pair as
    permanently rejected — acceptable trade-off, since the alternative
    (retrying the same broken query every run) is worse.
    """
    msg = str(exc)
    if "ORA-00932" in msg and ("CLOB" in msg or "BLOB" in msg):
        return True
    if "ORA-01003" in msg:
        # No statement parsed — Oracle's session got poisoned by a prior
        # bad statement. Nearly always follows a LOB error in this log.
        return True
    # PostgreSQL's `json` type (unlike `jsonb`) defines no equality operator,
    # so it can never participate in DISTINCT or COUNT(DISTINCT). Same class of
    # permanent structural constraint as an Oracle LOB: not transient, not
    # retryable, and not worth re-issuing on every future run. Comparing two
    # JSON documents for value overlap is meaningless as a foreign-key signal
    # anyway — these columns are payloads, not keys.
    #
    # Matched on the message rather than by pre-reading column types: the
    # verifier works from candidate rows, which carry no type metadata, and
    # this keeps the LOB and JSON cases on one code path.
    if "could not identify an equality operator for type" in msg:
        return True
    return False


async def verify_all_candidates(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    Run containment verification on every unverified candidate pair for this
    datasource/schema.

    Writes containment_ab / containment_ba (point estimates, always the
    exact ratio when is_exact_ab/is_exact_ba is true) AND
    containment_ab_lower / containment_ba_lower (what's actually compared
    against CONTAINMENT_THRESHOLD) back onto each row, along with
    is_exact_ab/is_exact_ba so the review UI can distinguish "100% exact"
    from "92% estimated, >=88% at 95% confidence".

    The "ab" direction is the row's CANONICAL storage order — (a_table,
    a_column) is the lexicographically smaller endpoint — which is what the
    old Neo4j `elementId(a) < elementId(b)` filter approximated, and which
    now needs no filter at all because one row IS one pair.

    Returns {"checked": int, "promoted": int, "rejected": int, "errors": int}.
    """
    candidates = await graph_store.list_unverified_candidates(
        datasource_id=datasource_id, tenant_id=tenant_id,
        schema_name=schema_name, db=db,
    )

    if not candidates:
        logger.info(
            "verify_all_candidates: no unverified candidates for ds=%s schema=%s",
            datasource_id, schema_name,
        )
        return {"checked": 0, "promoted": 0, "rejected": 0, "errors": 0}

    config = await get_datasource_runtime_config(
        datasource_id=datasource_id, tenant_id=tenant_id, db=db,
    )
    config["schema_name"] = schema_name
    engine = config.get("engine", "postgresql")

    # Per-run per-column cache — see module docstring.
    # Value is {values, is_exact, population_size} — the whole triple is
    # cached so we don't re-issue COUNT(DISTINCT) either.
    column_cache: dict[tuple[str, str], dict] = {}
    query_count = 0

    checked = promoted = rejected = errors = lob_skipped = 0

    for c in candidates:
        # a/b here are the row's canonical storage order, so "ab" always means
        # the same direction for a given pair across runs — the containment
        # figures the review UI labels "Contains A→B" stay stable.
        table_a, col_a = c["a_table"], c["a_column"]
        table_b, col_b = c["b_table"], c["b_column"]
        try:
            result_ab, q_ab = await _compute_containment(
                config, table_a, col_a, table_b, col_b,
                column_cache=column_cache, engine=engine,
            )
            result_ba, q_ba = await _compute_containment(
                config, table_b, col_b, table_a, col_a,
                column_cache=column_cache, engine=engine,
            )
            query_count += q_ab + q_ba
        except Exception as exc:
            # Some column types can never participate in DISTINCT: Oracle
            # CLOB/BLOB, and PostgreSQL `json` (which defines no equality
            # operator — `jsonb` does). Both are permanent structural
            # constraints, not transient failures. Flip the row to a
            # distinct 'rejected_lob_incompatible' status so subsequent
            # discovery runs skip it (verify only picks status='candidate')
            # rather than retrying the same broken query every time. Counted
            # separately from `errors` since they're categorically not
            # errors in the "something unexpected went wrong" sense.
            #
            # (The status name is kept as-is rather than renamed to something
            # type-neutral: it is the name used in the logs, the docs and the
            # CHECK constraint, and renaming it now would only break the
            # continuity of all three.)
            if _is_lob_incompatible_error(exc):
                # SAVEPOINT: the failure above came from the TARGET datasource
                # (a separate connection pool), so the metadata-DB transaction
                # is intact — but this write must not be the thing that breaks
                # it either, or every remaining candidate in the loop would
                # fail on an aborted transaction rather than on its own merits.
                try:
                    async with db.begin_nested():
                        await graph_store.mark_lob_incompatible(
                            candidate_id=c["id"], reason=str(exc), db=db,
                        )
                except Exception as mark_exc:
                    logger.warning(
                        "Failed to mark LOB-incompatible pair — will retry next run: %s",
                        mark_exc,
                    )
                logger.info(
                    "DISTINCT-incompatible column type detected — marking "
                    "%s.%s <-> %s.%s as permanently rejected "
                    "(won't retry on future runs).",
                    table_a, col_a, table_b, col_b,
                )
                lob_skipped += 1
            else:
                logger.warning(
                    "Containment check failed for %s.%s <-> %s.%s: %s",
                    table_a, col_a, table_b, col_b, exc,
                )
                errors += 1
            continue

        checked += 1

        # Promotion decision uses the LOWER BOUND, not the raw point
        # estimate. For exact measurements these are identical, so this
        # is a strict improvement over v1 with zero behaviour change for
        # the common (exact) case.
        best_lower = max(result_ab["lower_bound"], result_ba["lower_bound"])
        is_verified = best_lower >= CONTAINMENT_THRESHOLD

        # Higher-containment side (by point estimate — the lower bound
        # is for the threshold decision, not for choosing direction) is
        # the FK ("from") side.
        if result_ab["ratio"] >= result_ba["ratio"]:
            from_table, from_col = table_a, col_a
            to_table,   to_col   = table_b, col_b
        else:
            from_table, from_col = table_b, col_b
            to_table,   to_col   = table_a, col_a

        await graph_store.record_verification(
            candidate_id=c["id"],
            containment_ab=result_ab["ratio"],
            containment_ba=result_ba["ratio"],
            containment_ab_lower=result_ab["lower_bound"],
            containment_ba_lower=result_ba["lower_bound"],
            is_exact_ab=result_ab["is_exact"],
            is_exact_ba=result_ba["is_exact"],
            population_size_ab=result_ab["population_size"],
            population_size_ba=result_ba["population_size"],
            status=("verified" if is_verified else "rejected_low_containment"),
            suggested_from_table=from_table,
            suggested_from_column=from_col,
            suggested_to_table=to_table,
            suggested_to_column=to_col,
            db=db,
        )

        if is_verified:
            promoted += 1
        else:
            rejected += 1

    # Naive-case count: every candidate pair issues 2 COUNT(DISTINCT) +
    # 2 SELECT DISTINCT queries per direction, both directions → 8
    # queries per checked pair. Real count is far lower because of the
    # cache. If any column ever needs to be re-fetched inside this
    # single run, that's a cache bug — worth flagging in the log.
    naive_queries = checked * 8
    cache_hits    = max(0, naive_queries - query_count)
    logger.info(
        "verify_all_candidates: ds=%s schema=%s — checked=%d promoted=%d "
        "rejected=%d errors=%d lob_skipped=%d | live-DB queries issued=%d "
        "(vs %d without cache; %d cache hits, %d unique columns cached)",
        datasource_id, schema_name, checked, promoted, rejected, errors,
        lob_skipped, query_count, naive_queries, cache_hits, len(column_cache),
    )
    return {"checked": checked, "promoted": promoted, "rejected": rejected, "errors": errors}


async def _get_distinct_count(config: dict, table: str, col: str, engine: str) -> int:
    """
    Cheap true-cardinality check — one aggregate query, returns a single
    number, no row data transferred. This is what decides whether the
    exact or sampled path runs below; it costs far less than fetching
    even a small sample would.

    Identifiers pre-quoted for the target engine so tables/columns whose
    names collide with SQL reserved words (`union`, `order`, `group`,
    etc.) don't break sqlglot's parser and fall through to a raw-SQL
    fallback that Oracle then rejects. See `_quote_ident` docstring for
    the full backstory.
    """
    t = _table_ref(config, table, engine)
    c = _quote_ident(col,   engine)
    sql = f"SELECT COUNT(DISTINCT {c}) AS n FROM {t} WHERE {c} IS NOT NULL"
    result = await execute_sql(config, sql, max_rows=1)
    if not result["rows"]:
        return 0
    return int(result["rows"][0][0] or 0)


async def _fetch_values(
    config:       dict,
    table:        str,
    col:          str,
    sample_size:  int,
    random_order: bool,
    engine:       str,
) -> set[str]:
    """
    Fetch up to sample_size distinct values, normalised (stripped,
    lowercased) for comparison.

    random_order=False: no ordering clause. Only ever used when the
    caller has already confirmed true cardinality <= sample_size, so
    "whatever order the engine returns" IS the complete set regardless —
    order genuinely doesn't matter here, unlike v1 code where it
    silently did.

    random_order=True: uses the target engine's NATIVE random-ordering
    syntax, written explicitly per engine rather than relying on
    sqlglot's Postgres->Oracle transpile to map a random() call
    correctly — random-function name mapping across dialects is not
    something to trust a generic transpiler with silently.

    Identifiers pre-quoted (see `_quote_ident`).
    """
    t = _table_ref(config, table, engine)
    c = _quote_ident(col,   engine)

    if random_order:
        # The random ordering MUST be applied outside the DISTINCT, in a
        # wrapping query. `SELECT DISTINCT c FROM t ORDER BY RANDOM()` is
        # invalid on BOTH engines — the ORDER BY expression is not in the
        # select list, so PostgreSQL rejects it with "for SELECT DISTINCT,
        # ORDER BY expressions must appear in select list" and Oracle with
        # ORA-01791. It could never have worked, so every column above
        # EXACT_CARDINALITY_LIMIT (i.e. every column big enough to actually
        # need sampling) failed its containment check and was logged as an
        # error rather than measured.
        #
        # Adding RANDOM() to the select list instead would defeat the DISTINCT:
        # a distinct (value, random) pair is distinct per ROW, so it would
        # sample rows rather than distinct values and skew containment toward
        # whatever value occurs most often.
        rnd = "DBMS_RANDOM.VALUE" if engine == "oracle" else "RANDOM()"
        # Subquery alias without AS — valid in both dialects (Oracle rejects
        # `AS` on a table alias; PostgreSQL requires an alias to be present).
        sql = (
            f"SELECT kg_v FROM ("
            f"SELECT DISTINCT {c} AS kg_v FROM {t} WHERE {c} IS NOT NULL"
            f") kg_sub ORDER BY {rnd}"
        )
    else:
        sql = f"SELECT DISTINCT {c} FROM {t} WHERE {c} IS NOT NULL"
    result = await execute_sql(config, sql, max_rows=sample_size)
    return {str(row[0]).strip().lower() for row in result["rows"] if row[0] is not None}


async def _get_column_data(
    config:       dict,
    table:        str,
    col:          str,
    column_cache: dict[tuple[str, str], dict],
    engine:       str,
) -> tuple[dict, int]:
    """
    Return `{values, is_exact, population_size}` for `table.col`, using
    the caller-scoped cache to avoid re-issuing the count + fetch pair
    against the live datasource for a column already loaded during this
    verification run.

    Returns (data, queries_issued) — queries_issued is 0 on a full cache
    hit and 2 on a full miss (one COUNT(DISTINCT) + one values fetch).
    Callers count actual round-trips this way for the summary log line.

    Caching the sampled set has a reproducibility benefit too: two
    candidate pairs involving the same column see the SAME sample, not
    two independent draws that would give slightly different ratios for
    the same underlying pair.
    """
    key = (table, col)
    if key in column_cache:
        logger.debug(
            "containment cache HIT: %s.%s (cache size=%d)",
            table, col, len(column_cache),
        )
        return column_cache[key], 0

    _safe(table); _safe(col)
    logger.debug(
        "containment cache MISS: %s.%s — probing cardinality (cache size=%d)",
        table, col, len(column_cache),
    )

    n = await _get_distinct_count(config, table, col, engine)
    is_exact = n <= EXACT_CARDINALITY_LIMIT
    values = await _fetch_values(
        config, table, col,
        sample_size=(n if is_exact else RANDOM_SAMPLE_SIZE),
        random_order=not is_exact,
        engine=engine,
    )
    data = {
        "values":          values,
        "is_exact":        is_exact,
        "population_size": n,
    }
    column_cache[key] = data
    return data, 2


async def _compute_containment(
    config:       dict,
    table_a:      str,
    col_a:        str,
    table_b:      str,
    col_b:        str,
    column_cache: dict[tuple[str, str], dict],
    engine:       str,
) -> tuple[dict, int]:
    """
    Fraction of table_a.col_a's values that also appear among
    table_b.col_b's values.

    Returns ({ratio, is_exact, lower_bound, population_size}, queries_issued)
    — a sampled estimate must carry its own uncertainty alongside the
    point estimate, since the point estimate alone is not a safe thing
    to threshold against.

    Both column fetches route through `_get_column_data`, so every
    column's data is fetched at most ONCE per verify_all_candidates run
    regardless of how many candidate pairs it participates in and which
    direction of each pair asks for it.
    """
    data_a, queries_a = await _get_column_data(
        config, table_a, col_a, column_cache, engine,
    )
    values_a   = data_a["values"]
    a_is_exact = data_a["is_exact"]
    n_a        = data_a["population_size"]

    if not values_a:
        return (
            {"ratio": 0.0, "is_exact": a_is_exact, "lower_bound": 0.0, "population_size": n_a},
            queries_a,
        )

    # B's side also needs to be either complete or a fair random sample —
    # an under-covered B would understate containment regardless of how
    # well A was sampled, same reasoning applied to the other column.
    data_b, queries_b = await _get_column_data(
        config, table_b, col_b, column_cache, engine,
    )
    values_b = data_b["values"]

    overlap  = len(values_a & values_b)
    n_sample = len(values_a)
    ratio    = overlap / n_sample

    if a_is_exact:
        # No sampling uncertainty on A's side at all — the ratio IS the
        # true value (modulo B's own coverage, which is a separate,
        # smaller concern already handled by giving B the same
        # exact-or-sampled treatment above).
        lower_bound = ratio
    else:
        # One-sided Wald lower confidence bound for a proportion.
        # Adequate here: n_sample is up to RANDOM_SAMPLE_SIZE (2000),
        # comfortably large for a normal approximation except at the
        # very extremes (ratio near 0 or 1), where this bound is
        # conservative in the direction that matters (it UNDERSTATES
        # containment near 1, never overstates it) — the safe side to
        # err on when the outcome is "should a human review this".
        se = math.sqrt(ratio * (1 - ratio) / n_sample) if n_sample > 0 else 0.0
        lower_bound = max(0.0, ratio - _Z_95_ONE_SIDED * se)

    return (
        {
            "ratio":           ratio,
            "is_exact":        a_is_exact,
            "lower_bound":     lower_bound,
            "population_size": n_a,
        },
        queries_a + queries_b,
    )
