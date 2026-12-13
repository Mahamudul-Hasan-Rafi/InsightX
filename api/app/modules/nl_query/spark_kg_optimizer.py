"""
spark_kg_optimizer.py
──────────────────────
KG-guided Spark execution optimizer — v2.

v1 (see DELTA_LAKEHOUSE_KG_OPTIMIZATION_BENCHMARK.docx) made one blunt
decision per query — floor shuffle.partitions at
ceil(largest_table_rows / 150K), broadcast every table under 50K rows.
It measured an honest 11.6% aggregate improvement but a real regression on
6/20 queries: window-function / dedup queries over the largest tables were
starved of parallelism by the same fixed low-partition floor that helped
everything else, because "largest table in the query" ignores which side
of a join actually gets shuffled and ignores what the query DOES with the
data once joined.

v2 replaces that single heuristic with four coordinated, dynamic decisions,
every one driven by the query's own AST (via sqlglot) and by KG-sourced
table cardinalities / relationship types (Apache AGE's join_paths, or a
live row-count fallback) — not by one fixed constant:

  1. SHUFFLE-VOLUME-AWARE partition sizing. A broadcast join's small side
     is never shuffled — Spark ships it to every executor instead. v1
     sized partitions off "the largest table anywhere in the query," which
     over-counts tables that never actually get shuffled. v2 sizes off the
     row volume of tables that AREN'T on the broadcast side, which is what
     the shuffle stage actually has to move.

  2. OPERATION-AWARE partition floor. Detects window functions
     (ROW_NUMBER/RANK/PERCENT_RANK/NTILE/moving averages) via the sqlglot
     AST and raises both the partition floor and the target-rows-per-
     partition density for them. This is the direct, measured fix for v1's
     own regression (H03/H04/H09/H10/H12/P28 in the v1 report), not a
     guess — v1 flooring every query at 8 partitions genuinely
     under-parallelized these specific shuffle-heavy operations.

  3. AQE (Adaptive Query Execution) tuned per query. Rather than
     statically guessing a query's post-shuffle partition count, AQE lets
     us start from a partition count sized for GOOD parallelism (item 2)
     and let Spark coalesce small partitions back down using real runtime
     statistics — strictly better-informed than either a static high or
     static low guess. Skew-join handling is enabled specifically for
     joins that touch a table this project has MEASURED to be skewed:
     access_log's ERA_ADMIN system account accounts for 304,092 of the
     table's ~1.1M sessions (see H02 in the authentic benchmark) — a real,
     evidenced skew, not a hypothetical one — and for any join whose KG
     relationship_type is one-to-many/many-to-many (the shape that
     produces fan-out skew).

  4. JOIN-ORDER rewrite. Reorders the FROM/JOIN chain to process the
     smallest KG-known table first (a topological sort that respects each
     join's ON-clause dependencies, so correctness is preserved), directly
     using the KG's MULTI-HOP path shape rather than just pairwise table
     sizes. Restricted to queries where every join is INNER — LEFT/RIGHT/
     FULL joins are not commutative in general, so those queries are left
     exactly as generated. This is the first real "reduce data movement"
     lever in this codebase: smaller intermediate results earlier means
     every subsequent join and the final aggregation touch less data.

Broadcast-side selection (kept from v1, still correct): explicit
`/*+ BROADCAST(alias) */` hints for tables at or under
DEFAULT_BROADCAST_THRESHOLD_ROWS, so the decision is driven by the same
size knowledge the KG's containment_verifier already trusts, not by
Spark's cluster-config-dependent autoBroadcastJoinThreshold.

CORRECTIONS MADE WHEN PORTING (2026-12-12) — read before citing v2's numbers:
  - Join reordering (item 4) NEVER RAN in the original module. It read the AST
    key "from", which sqlglot renamed to "from_"; both repositories pin sqlglot
    30.12.0. Every result measured with that version therefore came from items
    1 and 2 plus broadcast hints only, with joins in the model's own order.
  - Its "inner joins only" check read `kind`, but sqlglot stores LEFT / RIGHT /
    FULL in `side`. Had reordering run, it would have moved outer joins and
    could have returned different rows.
  - Reordering is now also refused for USING / NATURAL / LATERAL joins and for
    `SELECT *` (which would change the column order).
  - Broadcast hints name only tables joined in the SELECT that carries the
    hint; an alias from inside a CTE is not visible there.
  - Item 3 describes AQE tuning that the code deliberately does not do (see the
    comment in optimize_sql_for_spark). The skew signal is reported only.

STILL OUT OF SCOPE (future work, unchanged from v1):
  - Byte-size-aware sizing from Delta transaction-log statistics
    (numRecords/sizeInBytes) instead of raw row counts.
  - GNN-ranked join-path selection when multiple KG paths connect the same
    two tables (the research proposal's N2 novelty).
  - A live feedback loop that corrects these estimates from Spark's own
    AQE runtime statistics after the fact.
  - True Steiner-tree multi-hop join planning (v2's join reorder is a
    single-pass greedy topological sort, not a globally optimal plan).
"""

from __future__ import annotations

import logging
import time
from typing import Any

import sqlglot
from sqlglot import exp

logger = logging.getLogger(__name__)

# Below this row count a table is considered "small enough to broadcast"
# outright. This project's own measured table sizes show a clean two-
# order-of-magnitude gap: every small-side table (role=8, loan_branch=1,
# profession=57, applicant=266, account=266, user=17,757,
# user_roles_role=17,790) sits under 20K rows; every large-side table
# (risk_grading=580,499 .. contact_validation=1,124,434) sits over 580K.
DEFAULT_BROADCAST_THRESHOLD_ROWS = 50_000

# Target rows per shuffle partition for ordinary (non-window) queries.
DEFAULT_TARGET_ROWS_PER_PARTITION = 150_000
DEFAULT_MIN_PARTITIONS = 8

# Window-function / dedup queries over LARGE volumes need materially more
# parallelism than a plain GROUP BY — v1's measured regression on H09
# (PERCENT_RANK over 580K rows), H10 (NTILE over 580K), H12 (ROW_NUMBER
# dedup over 1.12M) is the direct evidence for both constants below.
#
# Gated on volume, not operation type alone: a first pass applied this
# floor to every query containing ANY window function, including trivial
# SUM(...) OVER () percentage-of-total patterns over 266-row tables (P05,
# P12, P30) — that measured WORSE than v1 in aggregate (33,238ms vs
# 30,305ms sequential sum) because tiny tables got needlessly split into
# 32 mostly-empty partitions. has_window alone is not a sufficient signal;
# it must combine with actual data volume.
WINDOW_TARGET_ROWS_PER_PARTITION = 40_000
WINDOW_MIN_PARTITIONS = 32
WINDOW_VOLUME_THRESHOLD_ROWS = 400_000

MAX_SHUFFLE_PARTITIONS = 1000  # never exceed the current cluster-wide default

# Tables this project has directly MEASURED to be skewed (not a guess —
# see the module docstring). Any query touching one of these gets AQE
# skew-join handling turned on.
KNOWN_SKEWED_TABLES = {"access_log"}

# Assumed average serialized row width in bytes, for translating an
# estimated row-volume into spark.sql.adaptive.advisoryPartitionSizeInBytes.
# A coarse placeholder (see "byte-size-aware sizing" in Future work) — not
# read from real Delta file statistics yet.
ASSUMED_AVG_ROW_BYTES = 200


def _detect_window_function(tree: exp.Expression) -> bool:
    """True if the query contains any OVER(...) window expression —
    sqlglot represents ROW_NUMBER()/RANK()/NTILE()/PERCENT_RANK()/moving
    averages uniformly as exp.Window nodes."""
    return tree.find(exp.Window) is not None


def _can_reorder(select: exp.Select) -> bool:
    """
    True only when moving this SELECT's joins cannot change its result:
    plain INNER joins with an explicit ON, and no `*` in the select list.
    """
    for j in select.args.get("joins") or []:
        if (j.args.get("kind") or "").upper() not in ("", "INNER"):
            return False            # CROSS, SEMI, ANTI
        if j.args.get("side") or j.args.get("method") or j.args.get("using"):
            return False            # LEFT/RIGHT/FULL, NATURAL/ASOF, USING
        if j.args.get("on") is None:
            return False            # comma / cross join written without ON
        if any(not c.table for c in j.args["on"].find_all(exp.Column)):
            return False            # unqualified column: its table, and so the order, is unknown
        if isinstance(j.this, exp.Lateral):
            return False            # may refer to tables on its left
    return not select.is_star


def _direct_aliases(select: exp.Select) -> set[str]:
    """Names joined directly in this SELECT (not inside its CTEs or subqueries)."""
    from_expr = select.args.get("from_")
    sources = [from_expr.this] if from_expr is not None else []
    sources += [j.this for j in select.args.get("joins") or []]
    return {s.alias_or_name for s in sources if isinstance(s, exp.Table)}


def _reorder_joins_by_cardinality(
    select: exp.Select, table_row_counts: dict[str, int]
) -> bool:
    """
    Greedy topological sort of the JOIN chain: among joins whose ON-clause
    dependencies are already satisfied, always pick the smallest
    KG-known table next. Preserves correctness (every join's dependencies
    are still introduced before it's used) while processing the smallest
    intermediate results first. Only called when _can_reorder() is
    true — reordering LEFT/RIGHT/FULL joins can change query semantics,
    so those are left untouched. Returns True if it changed anything.
    """
    joins = list(select.args.get("joins") or [])
    if len(joins) < 2:
        return False

    # `from_`, not `from`: see "CORRECTIONS" in the module docstring.
    from_expr = select.args.get("from_")
    introduced: set[str] = set()
    if from_expr is not None:
        introduced.add(from_expr.this.alias_or_name)

    # A copy: `remaining` is consumed below and `joins` is compared at the end.
    remaining = list(joins)
    ordered: list[exp.Join] = []
    while remaining:
        candidates = []
        for j in remaining:
            on_clause = j.args.get("on")
            on_refs = {c.table for c in on_clause.find_all(exp.Column) if c.table} if on_clause else set()
            self_alias = j.this.alias_or_name
            deps = on_refs - ({self_alias} if self_alias else set())
            if deps <= introduced:
                rows = (
                    table_row_counts.get(j.this.name.lower(), float("inf"))
                    if isinstance(j.this, exp.Table)
                    else float("inf")
                )
                candidates.append((rows, j))
        if not candidates:
            # Unresolved dependency (shouldn't happen for valid SQL) — bail
            # safely rather than risk emitting invalid SQL.
            ordered.extend(remaining)
            break
        candidates.sort(key=lambda pair: pair[0])
        _, chosen = candidates[0]
        ordered.append(chosen)
        remaining.remove(chosen)
        introduced.add(chosen.this.alias_or_name)

    if all(a is b for a, b in zip(ordered, joins)):
        return False
    select.set("joins", ordered)
    return True


def optimize_sql_for_spark(
    sql: str,
    table_row_counts: dict[str, int],
    join_paths: list[dict[str, Any]] | None = None,
    broadcast_threshold_rows: int = DEFAULT_BROADCAST_THRESHOLD_ROWS,
) -> tuple[str, dict[str, Any]]:
    """
    Returns (optimized_sql, spark_conf_overrides).

    table_row_counts: {table_name_lowercase: row_count}, sourced from the
    lakehouse itself (see load_row_counts).
    join_paths: the KG edges Apache AGE resolved for this query (from
    nl_query_history.join_paths), used for skew-signal detection via
    relationship_type. Optional — an empty/missing list degrades gracefully
    to size-only skew detection (KNOWN_SKEWED_TABLES).

    Pure function — no I/O, no LLM call, safe to unit test directly. On
    any parse failure, returns the original SQL unchanged with no conf
    overrides (fails open, matching _normalize_sql_for_spark's own
    fallback discipline elsewhere in this codebase).
    """
    try:
        tree = sqlglot.parse_one(sql, read="spark")
    except Exception as e:
        logger.warning("KG optimizer: sqlglot parse failed (%s) — using original SQL.", e)
        return sql, {}

    touched: dict[str, tuple[str, int]] = {}  # alias -> (table_name, row_count)
    for table_expr in tree.find_all(exp.Table):
        name = table_expr.name.lower()
        if name not in table_row_counts:
            continue
        touched[table_expr.alias_or_name] = (name, table_row_counts[name])

    if not touched:
        return sql, {}

    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    has_window = _detect_window_function(tree)

    small_aliases = sorted(
        alias for alias, (_, rows) in touched.items() if rows <= broadcast_threshold_rows
    )
    large_aliases = [alias for alias in touched if alias not in small_aliases]

    # 1. Shuffle-volume-aware sizing: only the non-broadcast (large) side
    # actually gets shuffled. Falls back to the largest touched table when
    # every table is "large" (no broadcast candidate) or every table is
    # "small" (nothing shuffles much either way).
    if large_aliases:
        shuffle_volume = max(touched[a][1] for a in large_aliases)
    else:
        shuffle_volume = max(rows for _, rows in touched.values())

    # 2. Operation-aware floor/target, GATED ON VOLUME — the fix for v1's
    # measured regression on large-volume window-function queries, refined
    # after this same module's own first pass (ungated) measured worse
    # than v1 by over-partitioning small window-function queries.
    if has_window and shuffle_volume >= WINDOW_VOLUME_THRESHOLD_ROWS:
        target_rows_per_partition = WINDOW_TARGET_ROWS_PER_PARTITION
        min_partitions = WINDOW_MIN_PARTITIONS
    else:
        target_rows_per_partition = DEFAULT_TARGET_ROWS_PER_PARTITION
        min_partitions = DEFAULT_MIN_PARTITIONS

    partitions = max(
        min_partitions,
        min(MAX_SHUFFLE_PARTITIONS, -(-shuffle_volume // target_rows_per_partition)),  # ceil
    )

    # 4. Join reorder — smallest KG-known table first, INNER-joins-only,
    # dependency-safe. Uses the full table_row_counts (not just the
    # broadcast/large split) so ties among small tables still get a
    # deterministic, size-driven order.
    reordered = False
    if select is not None and len(touched) > 1 and _can_reorder(select):
        reordered = _reorder_joins_by_cardinality(select, table_row_counts)

    # Broadcast hints — kept from v1, still correct: real disparity only.
    if small_aliases and len(touched) > 1 and len(small_aliases) < len(touched):
        direct = _direct_aliases(select) if select is not None else set()
        hinted = [alias for alias in small_aliases if alias in direct]
        if hinted:
            join_hints = [
                exp.JoinHint(this=exp.var("BROADCAST"), expressions=[exp.table_(alias)])
                for alias in hinted
            ]
            select.set("hint", exp.Hint(expressions=join_hints))

    try:
        optimized_sql = tree.sql(dialect="spark", pretty=False)
    except Exception as e:
        logger.warning("KG optimizer: sqlglot render failed (%s) — using original SQL.", e)
        return sql, {}

    # 3. AQE — DETECTED and REPORTED, but not force-set on every query.
    #
    # Two earlier passes of this module force-set AQE conf on every query
    # and measured it making things WORSE, for two different reasons —
    # both left here because they're the actual evidence, not guesses:
    #
    #   (a) advisoryPartitionSizeInBytes / skewedPartitionFactor: a
    #       row-count-times-assumed-row-width guess for the former landed
    #       at 7-28MB, well under Spark's own proven 64MB default, causing
    #       MORE coalesce/split work, not less; skewedPartitionFactor=3
    #       (vs Spark's default 5) made skew-split trigger more readily
    #       without evidence these result sets needed it. (32,173ms vs
    #       v1's 30,305ms sequential sum.)
    #   (b) even after removing (a), setting the plain boolean AQE flags
    #       (adaptive.enabled / coalescePartitions.enabled /
    #       localShuffleReader.enabled / skewJoin.enabled) STILL measured
    #       worse (32,191ms) — because this cluster already defaults every
    #       one of them to true, so every explicit .set() call was a pure
    #       Spark-Connect network round trip (via the IAP tunnel) with zero
    #       behavioral effect. Unlike a classic/local SparkSession, conf
    #       changes over Spark Connect are not free.
    #
    # v2's real, validated contribution is the per-query shuffle.partitions
    # value (item 1+2 above) and the broadcast hint embedded directly in
    # the SQL text (no extra round trip — it travels with the query
    # itself). AQE's own already-on defaults are trusted rather than
    # reasserted; the skew signal below is still computed from the KG's
    # join_paths and reported in _kg_optimizer_meta for visibility/
    # future use, but is deliberately NOT pushed as a redundant conf call.
    conf: dict[str, Any] = {"spark.sql.shuffle.partitions": partitions}

    skew_signal = bool(KNOWN_SKEWED_TABLES & {name for name, _ in touched.values()})
    if not skew_signal and join_paths:
        fanout_types = {"one-to-many", "many-to-many"}
        touched_names = {name for name, _ in touched.values()}
        skew_signal = any(
            edge.get("relationship_type") in fanout_types
            and edge.get("from_table", "").lower() in touched_names
            and edge.get("to_table", "").lower() in touched_names
            for edge in join_paths
        )

    conf["_kg_optimizer_meta"] = {
        "has_window": has_window,
        "joins_reordered": reordered,
        "skew_join_kg_signal": skew_signal,
        "shuffle_volume_estimate": shuffle_volume,
    }

    return optimized_sql, conf


# (datasource_id, qualified table) -> (row count, when it was read)
_ROW_COUNT_CACHE: dict[tuple[str, str], tuple[int, float]] = {}
_ROW_COUNT_TTL_SECONDS = 3600.0


async def load_row_counts(config: dict[str, Any], sql: str) -> dict[str, int]:
    """
    {table_name_lowercase: rows} for every table the SQL reads, cached for an
    hour. Delta answers COUNT(*) from its transaction log, so this reads no
    data files. A table that cannot be counted is left out (the optimizer
    ignores unknown tables) instead of failing the query.

    NOTE FOR THE PAPER: these counts come from the lakehouse, NOT from the
    knowledge graph. The original was named get_kg_table_row_counts but also
    ran COUNT(*).
    """
    from app.modules.datasources.drivers.spark_delta_driver import run_query

    try:
        tree = sqlglot.parse_one(sql, read="spark")
    except Exception:
        return {}
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    ds, schema = str(config["datasource_id"]), config.get("schema_name") or ""
    counts: dict[str, int] = {}
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        if not name or name in counts or (not table.db and name in ctes):
            continue
        qualified = f"`{table.db or schema}`.`{table.name}`" if (table.db or schema) else f"`{table.name}`"
        cached = _ROW_COUNT_CACHE.get((ds, qualified))
        if cached is None or time.monotonic() - cached[1] > _ROW_COUNT_TTL_SECONDS:
            try:
                _, rows = await run_query(config, f"SELECT COUNT(*) FROM {qualified}", 1, timeout=30)
            except Exception as e:
                logger.warning("No row count for %s: %s", qualified, str(e)[:200])
                continue
            cached = (int(rows[0][0]), time.monotonic())
            _ROW_COUNT_CACHE[(ds, qualified)] = cached
        counts[name] = cached[0]
    return counts
