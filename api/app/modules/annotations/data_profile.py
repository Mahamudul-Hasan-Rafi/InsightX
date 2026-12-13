"""
api/app/modules/annotations/data_profile.py

A governed, bounded data profile of ONE table, given to the "Generate with AI"
model alongside the column names and types (2026-10-27).

WHY
───
Annotations are educated guesses. A column called STATUS_CD with type
VARCHAR2(2) could mean anything; the same column whose sample shows
'A' 71%, 'I' 24%, 'P' 5% is a far better-constrained guess. The model sees a
statistical sketch of each column, never the table itself.

WHAT LEAVES THIS MODULE — the governance rule (owner decision)
──────────────────────────────────────────────────────────────
Governance is applied at the STRICTEST setting (no clearance), the same as
everything else this app stores or sends on behalf of a shared feature, and
the same for local and cloud models:

  restricted          name + type only. Never selected — the value never
                      leaves the target database.
  confidential / PII  selected, but only STATISTICS leave: non-null %,
                      distinct count, length range and the character
                      "shapes" (AA-9999). No value, no min/max, no top value.
  LOB / binary / XML  name + type only (not readable portably, and their
                      content is not a short value anyway).
  everything else     statistics + the ~10 most frequent values with counts
                      + up to ~10 random distinct values, each truncated.

Classification comes from the stored annotation rows (pii_flag /
sensitivity_tag) passed in by the caller, through column_governance's own pure
policy (build_governance) — not a second copy of the rules.

BOUNDED
───────
One SELECT per table, at most `annotation_sample_rows` rows, under a deadline.
When the table is larger than the sample, the rows come from the engine's own
random sampling (TABLESAMPLE / SAMPLE) rather than "the first N rows", which
on most tables means "the oldest N rows". The row estimate that decides this
is the one the schema browser already shows. Any failure — sampling clause
refused, timeout, permissions — falls back once to the first N rows, and
after that to no profile at all: generation then proceeds from the schema
alone, with a warning. A profile is an aid, never a reason to fail.

Everything that decides what is selected or sent is a pure function, so the
governance contract is unit-testable without a database.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Optional

from app.core.config import settings
from app.modules.code_domains.data_browser import table_ref
from app.modules.code_domains.indexer import quote_ident
from app.modules.nl_query.column_governance import build_governance

logger = logging.getLogger(__name__)

# Types never selected for a sample: unreadable portably (LOBs, binary) or
# documents rather than values (XML, spatial).
_UNSAMPLEABLE_TYPE_RE = re.compile(
    r"\b(CLOB|NCLOB|BLOB|BFILE|LOB|LONG|RAW|XML|XMLTYPE|BYTEA|IMAGE|BINARY|VARBINARY|"
    r"GEOMETRY|GEOGRAPHY|SDO_GEOMETRY|ROWID|UROWID)\b",
    re.IGNORECASE,
)
_NUMERIC_TYPE_RE = re.compile(
    r"\b(NUMBER|NUMERIC|DECIMAL|INT|INTEGER|SMALLINT|BIGINT|TINYINT|FLOAT|REAL|DOUBLE|MONEY)\b",
    re.IGNORECASE,
)
_TEMPORAL_TYPE_RE = re.compile(r"\b(DATE|TIME|TIMESTAMP|DATETIME|DATETIME2|TIMESTAMPTZ)\b", re.IGNORECASE)

TOP_VALUES = 10            # most frequent values shown per column
RANDOM_VALUES = 10         # extra random distinct values shown per column
VALUE_MAX_CHARS = 60       # each value shown is cut to this
SHAPES_SHOWN = 3           # character shapes shown for a governed column
PROFILE_TIMEOUT_S = 15.0   # below the browser's 20s ceiling, like the drift snapshot
# Character budget for the whole profile block in one prompt. Per column it is
# budget / columns, floored and capped, so a 300-column table stays bounded.
PROFILE_PROMPT_BUDGET = 24_000
_PER_COLUMN_MIN, _PER_COLUMN_MAX = 120, 700


@dataclass
class ColumnPlan:
    """Which columns are sampled, and how much of each may be shown."""
    values: list[str] = field(default_factory=list)       # stats + values
    stats_only: list[str] = field(default_factory=list)   # confidential / PII
    name_only: list[str] = field(default_factory=list)    # restricted / LOB / binary

    @property
    def selected(self) -> list[str]:
        """Columns read from the database — never a restricted one."""
        return self.values + self.stats_only


@dataclass
class TableProfile:
    """What the generator receives. `columns` holds rendered text per column."""
    columns: dict[str, str] = field(default_factory=dict)
    sampled_rows: int = 0
    row_estimate: Optional[int] = None
    method: str = "none"          # random_sample | first_rows | whole_table | none
    governed: list[str] = field(default_factory=list)    # stats only
    name_only: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ─────────────────────────────────────────────────────────────────────────────
# Pure: what may be selected
# ─────────────────────────────────────────────────────────────────────────────

def plan_columns(table_name: str, columns: list[dict], annotations: list[dict]) -> ColumnPlan:
    """
    Split the live columns by what may be read and shown.

    `annotations` are the stored column annotation rows (column_name,
    pii_flag, sensitivity_tag). build_governance with NO clearance is the
    strictest reading of the app's own four-tier policy: restricted columns
    are blocked, and confidential / PII / restricted ones are masked.
    """
    governance = build_governance(
        [{**a, "table_name": table_name} for a in annotations], clearance=None,
    )
    plan = ColumnPlan()
    for col in columns:
        name, ctype = col["name"], str(col.get("type") or "")
        if governance.is_restricted_column(name, table_name) or _UNSAMPLEABLE_TYPE_RE.search(ctype):
            plan.name_only.append(name)
        elif governance.should_mask(name, table_name):
            plan.stats_only.append(name)
        else:
            plan.values.append(name)
    return plan


def sample_percent(row_estimate: Optional[int], sample_rows: int) -> Optional[float]:
    """
    The engine sampling percentage, or None when the whole table fits in the
    sample (or the size is unknown, in which case the row cap alone bounds
    the read). Three times the needed fraction: block-level sampling returns
    uneven row counts, and the row cap trims any excess.
    """
    if not row_estimate or row_estimate <= sample_rows:
        return None
    pct = min(100.0, max(0.01, sample_rows * 3 * 100.0 / row_estimate))
    return round(pct, 4)


def build_sample_sql(
    *,
    engine: str,
    schema: Optional[str],
    table: str,
    columns: list[str],
    sample_rows: int,
    percent: Optional[float],
) -> str:
    """
    The one read-only SELECT behind a profile. Identifiers go through the
    code-domain module's validating quote_ident; nothing user-typed is
    interpolated. Row capping per engine: PostgreSQL LIMIT, MSSQL TOP,
    Oracle FETCH FIRST (the executor also caps fetched rows).
    """
    cols = ", ".join(quote_ident(c, engine) for c in columns)
    source = table_ref(engine, schema, table)
    n = int(sample_rows)
    if engine == "postgresql":
        sample = f" TABLESAMPLE SYSTEM ({percent})" if percent else ""
        return f"SELECT {cols} FROM {source}{sample} LIMIT {n}"
    if engine == "mssql":
        sample = f" TABLESAMPLE ({percent} PERCENT)" if percent else ""
        return f"SELECT TOP {n} {cols} FROM {source}{sample}"
    if engine == "oracle":
        sample = f" SAMPLE ({percent})" if percent else ""
        return f"SELECT {cols} FROM {source}{sample} FETCH FIRST {n} ROWS ONLY"
    if engine == "delta_lakehouse":
        sample = f" TABLESAMPLE ({percent} PERCENT)" if percent else ""
        return f"SELECT {cols} FROM {source}{sample} LIMIT {n}"
    raise ValueError(f"Data profiling is not supported for engine {engine!r}")


# ─────────────────────────────────────────────────────────────────────────────
# Pure: statistics from sampled rows
# ─────────────────────────────────────────────────────────────────────────────

def value_shape(value: str, limit: int = 24) -> str:
    """Letters -> A, digits -> 9, everything else kept: 'AB-1234' -> 'AA-9999'.
    Says how a value is FORMED without saying what it is."""
    out = []
    for ch in value[:limit]:
        out.append("A" if ch.isalpha() else "9" if ch.isdigit() else ch)
    return "".join(out) + ("…" if len(value) > limit else "")


def _short(value: Any) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= VALUE_MAX_CHARS else text[: VALUE_MAX_CHARS - 1] + "…"


def _as_number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def profile_column(
    values: list[Any],
    *,
    col_type: str,
    show_values: bool,
    rng: Optional[random.Random] = None,
) -> dict:
    """
    Statistics for one column from its sampled values. With show_values=False
    (a governed column) the result carries NO value, minimum, maximum or
    frequent value — only counts, lengths and shapes.
    """
    total = len(values)
    present = [v for v in values if v is not None and str(v) != ""]
    texts = [str(v) for v in present]
    out: dict[str, Any] = {
        "rows": total,
        "non_null_pct": round(100.0 * len(present) / total, 1) if total else 0.0,
        "distinct": len(set(texts)),
    }
    if texts:
        lengths = [len(t) for t in texts]
        out["length"] = (min(lengths), max(lengths))
    if not show_values:
        shapes = Counter(value_shape(t) for t in texts)
        out["shapes"] = [s for s, _ in shapes.most_common(SHAPES_SHOWN)]
        return out

    if present and (_NUMERIC_TYPE_RE.search(col_type) or all(_as_number(v) is not None for v in present)):
        numbers = [n for n in (_as_number(v) for v in present) if n is not None]
        if numbers:
            out["min"], out["max"] = min(numbers), max(numbers)
    elif present and _TEMPORAL_TYPE_RE.search(col_type):
        # The executor serialises dates as ISO strings, which sort correctly.
        out["min"], out["max"] = min(texts), max(texts)

    counts = Counter(texts)
    out["top"] = [(_short(v), c) for v, c in counts.most_common(TOP_VALUES)]
    shown = {v for v, _ in counts.most_common(TOP_VALUES)}
    rest = [v for v in counts if v not in shown]
    (rng or random.Random(0)).shuffle(rest)
    out["random"] = [_short(v) for v in rest[:RANDOM_VALUES]]
    return out


def _fmt_num(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else f"{n:.6g}"


def render_column(stats: dict, *, budget: int) -> str:
    """One compact line block per column, cut to `budget` characters."""
    parts = [f"{stats['non_null_pct']}% non-null", f"{stats['distinct']} distinct in sample"]
    if "length" in stats:
        lo, hi = stats["length"]
        parts.append(f"length {lo}" if lo == hi else f"length {lo}-{hi}")
    if "min" in stats:
        lo, hi = stats["min"], stats["max"]
        if isinstance(lo, float):
            lo, hi = _fmt_num(lo), _fmt_num(hi)
        parts.append(f"range {lo} .. {hi}")
    text = "; ".join(parts)
    if stats.get("shapes"):
        text += "; value shapes: " + ", ".join(stats["shapes"]) + " (values withheld: governed column)"
    if stats.get("top"):
        text += "; most frequent: " + ", ".join(f"{v!r} x{c}" for v, c in stats["top"])
    if stats.get("random"):
        text += "; other examples: " + ", ".join(repr(v) for v in stats["random"])
    return text if len(text) <= budget else text[: budget - 1] + "…"


def per_column_budget(column_count: int) -> int:
    if column_count <= 0:
        return _PER_COLUMN_MAX
    return max(_PER_COLUMN_MIN, min(_PER_COLUMN_MAX, PROFILE_PROMPT_BUDGET // column_count))


def build_profile(
    plan: ColumnPlan,
    columns: list[dict],
    result_columns: list[str],
    rows: list[list[Any]],
) -> dict[str, str]:
    """Rendered text per sampled column from the executor's result."""
    types = {c["name"]: str(c.get("type") or "") for c in columns}
    index = {name.upper(): i for i, name in enumerate(result_columns)}
    budget = per_column_budget(len(plan.selected))
    rng = random.Random(len(rows))  # deterministic per sample size
    out: dict[str, str] = {}
    for name in plan.selected:
        i = index.get(name.upper())
        if i is None:
            continue
        values = [r[i] for r in rows]
        stats = profile_column(values, col_type=types.get(name, ""),
                               show_values=name in plan.values, rng=rng)
        out[name] = render_column(stats, budget=budget)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# The one database read
# ─────────────────────────────────────────────────────────────────────────────

async def _row_estimate(config: dict, schema: str, table: str) -> Optional[int]:
    """The estimate the schema browser shows (Oracle: live count for small
    tables). Best-effort — None means "unknown", and the row cap still
    bounds the read."""
    from app.modules.datasources.schema_inspector import search_schema_tables
    try:
        found = await search_schema_tables(config, schema, table)
        for obj in found.get("objects") or []:
            if str(obj.get("name", "")).upper() == table.upper():
                return int(obj.get("row_count") or 0) or None
    except Exception as exc:  # noqa: BLE001 — an estimate is optional
        logger.info("Row estimate unavailable for %s.%s: %s", schema, table, exc)
    return None


async def profile_table(
    *,
    config: dict,
    schema_name: str,
    table_name: str,
    columns: list[dict],
    annotations: list[dict],
) -> TableProfile:
    """
    Sample and profile one table. NEVER raises: any failure is reported in
    `warnings` and the profile is simply emptier.
    """
    from app.modules.nl_query.executor import execute_sql

    plan = plan_columns(table_name, columns, annotations)
    profile = TableProfile(governed=list(plan.stats_only), name_only=list(plan.name_only))
    if not plan.selected:
        profile.warnings.append("No column could be sampled (all governed or binary).")
        return profile

    engine = str(config.get("engine") or "").lower()
    if hasattr(config.get("engine"), "value"):
        engine = str(config["engine"].value).lower()
    sample_rows = max(50, int(settings.annotation_sample_rows))
    config = {**config, "schema_name": schema_name}
    estimate = await _row_estimate(config, schema_name, table_name)
    profile.row_estimate = estimate
    percent = sample_percent(estimate, sample_rows)

    attempts = [("random_sample", percent)] if percent else []
    attempts.append(("whole_table" if estimate and estimate <= sample_rows else "first_rows", None))

    for method, pct in attempts:
        try:
            sql = build_sample_sql(engine=engine, schema=schema_name, table=table_name,
                                   columns=plan.selected, sample_rows=sample_rows, percent=pct)
            result = await asyncio.wait_for(
                execute_sql(config, sql, max_rows=sample_rows), timeout=PROFILE_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            profile.warnings.append(f"Sampling {table_name} took longer than {PROFILE_TIMEOUT_S:.0f}s.")
            continue
        except Exception as exc:  # noqa: BLE001
            # Never echo driver text that might quote data; the type is enough.
            logger.info("Profile query (%s) failed for %s.%s: %s", method, schema_name, table_name, exc)
            profile.warnings.append(f"Sampling ({method.replace('_', ' ')}) failed: {type(exc).__name__}.")
            continue
        rows = result.get("rows") or []
        if method == "random_sample" and not rows:
            continue  # a tiny sample percentage can return nothing; try first rows
        profile.columns = build_profile(plan, columns, list(result.get("columns") or []), rows)
        profile.sampled_rows = len(rows)
        profile.method = method
        return profile

    profile.warnings.append("No data sample could be read; suggestions use names and types only.")
    return profile


def render_profile_header(profile: TableProfile) -> str:
    """One line describing where the numbers came from, for the prompt."""
    if not profile.sampled_rows:
        return "No data sample is available for this table."
    how = {
        "random_sample": "a random sample",
        "first_rows": "the first rows returned (not random)",
        "whole_table": "the whole table",
    }.get(profile.method, "a sample")
    size = f" (about {profile.row_estimate:,} rows in total)" if profile.row_estimate else ""
    return (f"Data sample: {profile.sampled_rows:,} rows from {how}{size}. "
            "Counts are for the sample, not the whole table.")
