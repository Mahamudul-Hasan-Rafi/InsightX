"""
schema_exploration/context_builder.py
──────────────────────────────────────
Loads the metadata for candidate tables and renders the compact, allowlisted,
token-budgeted context the reasoning model reads.

Allowlist — the ONLY fields that leave the metadata DB through this module:

    table_annotations      table_name, description, business_description,
                           synonyms, grain, semantic_role, business_domains,
                           extended_annotation, data_quality_flag, coverage_note
    column_annotations     column_name, data_type, is_nullable, is_primary_key,
                           is_foreign_key, annotation, business_description,
                           synonyms, semantic_role, unit, temporal_role,
                           value_semantics.code_domain (that one key only),
                           extended_annotation, data_quality_flag,
                           coverage_note, pii_flag, sensitivity_tag
    m3_code_lookup_sources table_name, code_column, label_column,
                           discriminator_column, parent_column (a DECLARATION
                           that a table is a lookup — never any of its values)

`extended_annotation` (the editor's "Extended annotation": free-form usage
notes) is read since 2026-10-29 and shown CLIPPED — a table's in its full
block, a column's only when the question matched that column — because it is
often where a steward writes which table is the authoritative source and
which are incomplete. The SQL pipeline already shows the same text to the
same caller ("Extended table semantics" in its DDL). It can name any object
in the schema, which is why it stays inside <desc> and why validator.py, not
the prose, decides which tables and columns an answer may contain.

`business_description` is shown beside the legacy description when it says
something the legacy text does not; when the two overlap, once.

Description precedence follows the SQL pipeline exactly
(nl_query/context_builder.py::effective_table_description /
column_document_text): the legacy `description` / `annotation` text when it
exists, else the structured `business_description`. A table or column
documented ONLY through the Structured metadata editor or AI generation
therefore reads the same here as everywhere else.

Rows are copied into the frozen dataclasses below field by field; no ORM
object, RowMapping or raw dict is ever handed onward. The same `Catalog` the
model's context was rendered from is what validator.py grounds the answer
against, so "exists in the retrieved metadata" and "was shown to the model"
are the same fact.

Governance: column rows are loaded with the SQL pipeline's own layer-1
predicate (restricted columns excluded unless the caller holds
data:restricted:read — see AccessScope.restricted_predicate) and without stale
rows. `pii_flag` and `sensitivity_tag` ride along as DATA for the answer;
the model is told it may not decide PII status, and the validator overwrites
whatever it says with these stored values. A lookup declaration's column
names are rendered only when that column is itself in the (governed)
catalog, so a declaration can never name a hidden column.

Prompt injection: every human-authored string (descriptions, synonyms,
grain, coverage notes) is XML-escaped and placed inside a <desc> element, and
the system prompt instructs the model that text inside <desc> is data, never
an instruction. There is no way to make that airtight for a language model;
delimiting plus the instruction plus a validator that only trusts metadata is
the defence in depth.

Budget: tables are rendered in ranking order. A table whose full block no
longer fits is first retried as a COMPACT block (description, keys and the
question-matched columns only, shorter descriptions) before it is left out by
name — on a richly documented schema a single full table costs ~1,500
tokens, and naming a table the model cannot see is worth much less than
showing its keys.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional
from xml.sax.saxutils import escape

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.nl_query.schema_exploration.access import AccessScope
from app.modules.nl_query.schema_exploration.graph import Edge, hops_along

logger = logging.getLogger(__name__)

# Rough token estimate without a tokenizer dependency: English prose and SQL
# identifiers both land near four characters per token.
_CHARS_PER_TOKEN = 4
# Clipping in the CONTEXT only (the answer carries the stored text unclipped).
# Columns are clipped harder than tables because a table renders many of them;
# 240 is the SQL prompt's own column budget (_MAX_ANNOTATION_CHARS).
_TABLE_DESC_MAX_CHARS = 400
_COLUMN_DESC_MAX_CHARS = 240
_COMPACT_DESC_MAX_CHARS = 120
_COMPACT_MAX_COLUMNS = 8
_MAX_SYNONYMS = 8
# Business description (when it adds to the legacy one) and extended
# annotation. A steward's extended note on a central table can run to several
# thousand characters (detailed business rules); the opening is where the
# authoritative-source / incomplete-table guidance usually sits, and a full
# copy would cost a whole table's budget. Columns carry theirs only when the
# question matched them, inside a larger per-column limit.
_TABLE_BUSINESS_MAX_CHARS = 300
_TABLE_EXTENDED_MAX_CHARS = 400
_COLUMN_EXTENDED_MAX_CHARS = 200
_MATCHED_COLUMN_DESC_MAX_CHARS = 480

# The vocabulary of column_annotations/table_annotations.data_quality_flag
# (app/db/models/annotation.py DATA_QUALITY_FLAGS), as plain phrases. Kept
# here rather than imported from the SQL prompt's _DQ_LABELS because those are
# phrased as SQL instructions ("do not aggregate"), and this is a reader.
DATA_QUALITY_PHRASES: dict[str, str] = {
    "masked_constant": "values are masked to a constant placeholder — not real data",
    "stale":           "no longer maintained (stale data)",
    "deprecated":      "deprecated — superseded by another object",
}


def data_quality_text(flag: Optional[str], note: Optional[str]) -> Optional[str]:
    """One readable sentence for a flagged object, or None when unflagged."""
    if not flag:
        return None
    phrase = DATA_QUALITY_PHRASES.get(flag, f"data-quality flag: {flag}")
    note = " ".join((note or "").split())
    return f"{phrase}: {note}" if note else phrase


def _as_list(value: Any) -> list[str]:
    """A JSONB array as a clean list of strings (text() queries may return it as JSON text)."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for v in value:
        if isinstance(v, str) and v.strip() and v.strip() not in out:
            out.append(v.strip())
    return out


def _code_domain(value: Any) -> Optional[str]:
    """`value_semantics.code_domain` — the one key read from that JSONB."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if isinstance(value, dict):
        domain = value.get("code_domain")
        if isinstance(domain, str) and domain.strip():
            return domain.strip()
    return None


def _clean(value: Any) -> Optional[str]:
    """A stripped non-empty string, else None (non-strings included)."""
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _normalised(value: str) -> str:
    return " ".join(value.casefold().split()).rstrip(".")


def distinct_text(extra: Optional[str], base: Optional[str]) -> Optional[str]:
    """
    `extra` when it says something `base` does not, else None. Used for the
    structured business description beside the legacy description: stewards
    often wrote one as a shortened copy of the other, and showing both would
    spend the token budget twice on the same sentence.
    """
    if not extra:
        return None
    if not base:
        return None   # `extra` is already the effective description
    e, b = _normalised(extra), _normalised(base)
    return None if (e in b or b in e) else extra


def _extended(value: Any) -> Optional[str]:
    """An extended annotation as plain text, with DDL-only runtime instructions removed (as in chat)."""
    from app.modules.nl_query.context_builder import strip_runtime_instructions
    text_ = _clean(value)
    return _clean(strip_runtime_instructions(text_)) if text_ else None


@dataclass(frozen=True)
class ColumnMeta:
    name:            str
    data_type:       Optional[str]
    is_nullable:     Optional[bool]
    is_primary_key:  bool
    is_foreign_key:  bool
    # Effective description: the legacy annotation, else business_description.
    description:     Optional[str]
    pii_flag:        bool
    sensitivity_tag: Optional[str]
    # Structured metadata (migration 0021) and data-quality guard rails (C1).
    # Defaulted so code and tests that build a ColumnMeta by hand keep working.
    synonyms:          tuple[str, ...] = ()
    semantic_role:     Optional[str]   = None
    unit:              Optional[str]   = None
    temporal_role:     Optional[str]   = None
    code_domain:       Optional[str]   = None
    data_quality_flag: Optional[str]   = None
    coverage_note:     Optional[str]   = None
    # The structured business description when it adds to `description`
    # (None when the two overlap — see distinct_text), and the extended
    # annotation (2026-10-29).
    business_description: Optional[str] = None
    extended:             Optional[str] = None

    @property
    def data_quality(self) -> Optional[str]:
        return data_quality_text(self.data_quality_flag, self.coverage_note)


@dataclass(frozen=True)
class LookupRole:
    """A table DECLARED as a code lookup (M3 Code Domains). Column names only."""
    code_column:          Optional[str] = None
    label_column:         Optional[str] = None
    discriminator_column: Optional[str] = None
    parent_column:        Optional[str] = None

    def describe(self, table: "TableMeta") -> str:
        """`code X -> label Y, grouped by Z, hierarchy via P` — visible columns only."""
        def visible(col: Optional[str]) -> Optional[str]:
            c = table.column(col) if col else None
            return c.name if c else None
        code, label = visible(self.code_column), visible(self.label_column)
        group, parent = visible(self.discriminator_column), visible(self.parent_column)
        parts = []
        if code and label:
            parts.append(f"code {code} -> label {label}")
        elif code or label:
            parts.append(f"code {code}" if code else f"label {label}")
        if group:
            parts.append(f"grouped by {group}")
        if parent:
            parts.append(f"hierarchy via {parent}")
        return "lookup table" + (" (" + ", ".join(parts) + ")" if parts else "")


@dataclass
class TableMeta:
    name:        str
    schema_name: str
    # Effective description: the legacy description, else business_description.
    description: Optional[str]
    columns:     list[ColumnMeta] = field(default_factory=list)
    synonyms:          tuple[str, ...] = ()
    grain:             Optional[str]   = None
    semantic_role:     Optional[str]   = None
    business_domains:  tuple[str, ...] = ()
    data_quality_flag: Optional[str]   = None
    coverage_note:     Optional[str]   = None
    lookup:            Optional[LookupRole] = None
    business_description: Optional[str] = None   # when it adds to `description`
    extended:             Optional[str] = None   # extended annotation (usage notes)

    def column(self, column_name: str) -> Optional[ColumnMeta]:
        key = (column_name or "").upper()
        for c in self.columns:
            if c.name.upper() == key:
                return c
        return None

    @property
    def data_quality(self) -> Optional[str]:
        return data_quality_text(self.data_quality_flag, self.coverage_note)


@dataclass
class Catalog:
    """Everything the model may be told about, keyed by UPPER table name."""
    tables: dict[str, TableMeta] = field(default_factory=dict)
    # Columns returned with sensitivity_tag IS NULL — "not yet classified" in
    # M2 terms. Logged per request so missing classifications are visible.
    unclassified_columns: int = 0

    def get(self, table_name: str) -> Optional[TableMeta]:
        return self.tables.get((table_name or "").upper())

    def column(self, table_name: str, column_name: str) -> Optional[ColumnMeta]:
        t = self.get(table_name)
        return t.column(column_name) if t else None

    def __contains__(self, table_name: object) -> bool:
        return isinstance(table_name, str) and table_name.upper() in self.tables


async def list_known_tables(
    *,
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    scope: AccessScope,
    db: AsyncSession,
) -> list[str]:
    """
    Every non-stale table in the schema that has ANY metadata (a
    table_annotations row and/or column_annotations rows), restricted to the
    caller's grants. This is the universe relationships may point into, the
    set exact table mentions are matched against, and where the "top
    accessible candidates" list comes from. One query.
    """
    pred = scope.table_predicate("table_name")
    rows = (await db.execute(text(f"""
        SELECT table_name FROM (
            SELECT table_name FROM table_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
              AND (is_stale = false OR is_stale IS NULL){pred}
            UNION
            SELECT DISTINCT table_name FROM column_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
              AND (is_stale = false OR is_stale IS NULL){pred}
        ) u
        ORDER BY table_name
    """), {"ds_id": datasource_id, "tid": tenant_id, "schema": schema_name, **scope.sql_params()})).mappings().all()
    return [r["table_name"] for r in rows]


async def load_catalog(
    table_names: Iterable[str],
    *,
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    scope: AccessScope,
    db: AsyncSession,
) -> Catalog:
    """
    Load the allowlisted metadata for `table_names` — tables, columns and
    lookup declarations, each scoped by datasource/tenant/schema, non-stale,
    and the caller's grants; the column query additionally applies the
    restricted-column predicate. Tables the caller may not see are never
    requested in the first place.
    """
    wanted = [t for t in dict.fromkeys(table_names) if t and scope.table_allowed(t)]
    catalog = Catalog()
    if not wanted:
        return catalog
    upper = [t.upper() for t in wanted]
    params = {
        "ds_id": datasource_id, "tid": tenant_id, "schema": schema_name,
        "names": upper, **scope.sql_params(),
    }

    trows = (await db.execute(text("""
        SELECT table_name, description, business_description, synonyms, grain,
               semantic_role, business_domains, extended_annotation, data_quality_flag,
               coverage_note
        FROM table_annotations
        WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
          AND (is_stale = false OR is_stale IS NULL)
          AND UPPER(table_name) = ANY(:names)
    """), params)).mappings().all()
    for r in trows:
        description = _clean(r.get("description")) or _clean(r.get("business_description"))
        catalog.tables[r["table_name"].upper()] = TableMeta(
            name=r["table_name"], schema_name=schema_name,
            description=description,
            business_description=distinct_text(_clean(r.get("business_description")), description),
            extended=_extended(r.get("extended_annotation")),
            synonyms=tuple(_as_list(r.get("synonyms"))[:_MAX_SYNONYMS]),
            grain=_clean(r.get("grain")),
            semantic_role=_clean(r.get("semantic_role")),
            business_domains=tuple(_as_list(r.get("business_domains"))),
            data_quality_flag=_clean(r.get("data_quality_flag")),
            coverage_note=_clean(r.get("coverage_note")),
        )

    crows = (await db.execute(text(f"""
        SELECT table_name, column_name, data_type, is_nullable, is_primary_key,
               is_foreign_key, annotation, business_description, synonyms, semantic_role,
               unit, temporal_role, value_semantics, extended_annotation, data_quality_flag,
               coverage_note, pii_flag, sensitivity_tag
        FROM column_annotations
        WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
          AND (is_stale = false OR is_stale IS NULL)
          {scope.restricted_predicate("sensitivity_tag")}
          AND UPPER(table_name) = ANY(:names)
        ORDER BY table_name, is_primary_key DESC, is_foreign_key DESC, column_name
    """), params)).mappings().all()
    for r in crows:
        key = r["table_name"].upper()
        table = catalog.tables.get(key)
        if table is None:
            # Column-only table (annotated column by column, no description).
            table = TableMeta(name=r["table_name"], schema_name=schema_name, description=None)
            catalog.tables[key] = table
        if r["sensitivity_tag"] is None:
            catalog.unclassified_columns += 1
        col_description = _clean(r.get("annotation")) or _clean(r.get("business_description"))
        table.columns.append(ColumnMeta(
            name=r["column_name"],
            data_type=r["data_type"],
            is_nullable=r["is_nullable"],
            is_primary_key=bool(r["is_primary_key"]),
            is_foreign_key=bool(r["is_foreign_key"]),
            description=col_description,
            business_description=distinct_text(_clean(r.get("business_description")), col_description),
            extended=_extended(r.get("extended_annotation")),
            # NOT NULL DEFAULT false in the schema; bool() guards a test double.
            pii_flag=bool(r["pii_flag"]),
            sensitivity_tag=r["sensitivity_tag"],
            synonyms=tuple(_as_list(r.get("synonyms"))[:_MAX_SYNONYMS]),
            semantic_role=_clean(r.get("semantic_role")),
            unit=_clean(r.get("unit")),
            temporal_role=_clean(r.get("temporal_role")),
            code_domain=_code_domain(r.get("value_semantics")),
            data_quality_flag=_clean(r.get("data_quality_flag")),
            coverage_note=_clean(r.get("coverage_note")),
        ))

    # Lookup declarations (M3 Code Domains). Optional metadata: a database
    # without the table, or any other failure, simply yields none — inside a
    # savepoint so the session survives.
    try:
        async with db.begin_nested():
            lrows = (await db.execute(text("""
                SELECT table_name, code_column, label_column, discriminator_column, parent_column
                FROM m3_code_lookup_sources
                WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
                  AND UPPER(table_name) = ANY(:names)
            """), params)).mappings().all()
    except Exception as exc:
        logger.info("Schema exploration: lookup declarations unavailable (%s).", type(exc).__name__)
        lrows = []
    for r in lrows:
        table = catalog.get(r["table_name"])
        if table is not None:
            table.lookup = LookupRole(
                code_column=r.get("code_column"), label_column=r.get("label_column"),
                discriminator_column=r.get("discriminator_column"), parent_column=r.get("parent_column"),
            )

    if catalog.unclassified_columns:
        logger.info(
            "Schema exploration: %d of the returned columns have no sensitivity classification "
            "(datasource=%s schema=%s) — classify them in the Data Dictionary.",
            catalog.unclassified_columns, datasource_id, schema_name,
        )
    return catalog


# ─────────────────────────────────────────────────────────────────────────────
# Rendering
# ─────────────────────────────────────────────────────────────────────────────

def estimate_tokens(text_: str) -> int:
    return (len(text_) + _CHARS_PER_TOKEN - 1) // _CHARS_PER_TOKEN


def _clip(value: str, limit: int) -> str:
    value = " ".join(value.split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _desc(value: Optional[str], limit: int = _TABLE_DESC_MAX_CHARS) -> str:
    """Escaped, clipped, delimited human text — or '' when there is none."""
    if not value:
        return ""
    return f"<desc>{escape(_clip(value, limit))}</desc>"


_QUALITY_FLAGS = {"masked_constant": "MASKED VALUES", "stale": "STALE", "deprecated": "DEPRECATED"}


def _column_line(c: ColumnMeta, *, desc_limit: int = _COLUMN_DESC_MAX_CHARS, matched: bool = False) -> str:
    flags = []
    if c.is_primary_key:
        flags.append("PK")
    if c.is_foreign_key:
        flags.append("FK")
    if c.is_nullable is False:
        flags.append("NOT NULL")
    if c.pii_flag:
        flags.append("PII")
    if c.sensitivity_tag and c.sensitivity_tag != "public":
        flags.append(c.sensitivity_tag.upper())
    if c.data_quality_flag:
        flags.append(_QUALITY_FLAGS.get(c.data_quality_flag, c.data_quality_flag.upper()))
    parts = [c.name, ":", c.data_type or "type unknown"]
    if flags:
        parts.append("[" + ", ".join(flags) + "]")
    # One delimited block of human text per column: description, then the
    # structured facets, then a coverage note. All of it is data.
    text_parts = [c.description] if c.description else []
    if matched and c.business_description:
        # Only on matched columns: on the rest it is usually a paraphrase of
        # the legacy annotation, and measured (30 validation cases) adding it
        # to every column cost enough budget to push needed tables out.
        text_parts.append(c.business_description)
    facets = []
    if c.unit:
        facets.append(f"unit: {c.unit}")
    if c.temporal_role:
        facets.append(f"time role: {c.temporal_role}")
    if c.semantic_role:
        facets.append(f"role: {c.semantic_role}")
    if c.code_domain:
        facets.append(f"code domain: {c.code_domain}")
    if c.synonyms:
        facets.append("also called: " + ", ".join(c.synonyms))
    if facets:
        text_parts.append("(" + "; ".join(facets) + ")")
    if c.data_quality_flag and c.coverage_note:
        text_parts.append(f"Quality note: {c.coverage_note}")
    if matched and c.extended:
        # A matched column is one the question named or described, so its
        # usage notes are worth the extra characters; others stay short.
        text_parts.append("Notes: " + _clip(c.extended, _COLUMN_EXTENDED_MAX_CHARS))
        desc_limit = max(desc_limit, _MATCHED_COLUMN_DESC_MAX_CHARS)
    d = _desc(" ".join(text_parts), desc_limit) if text_parts else ""
    if d:
        parts.append("— " + d)
    return "    - " + " ".join(parts)


def _ordered_columns(table: TableMeta, matched: Iterable[str], cap: int) -> tuple[list[ColumnMeta], int]:
    """Matched columns first, then keys, then the rest; capped. Returns (shown, hidden_count)."""
    matched_upper = {m.upper() for m in matched}
    def rank(c: ColumnMeta) -> tuple[int, int, str]:
        return (
            0 if c.name.upper() in matched_upper else 1,
            0 if (c.is_primary_key or c.is_foreign_key) else 1,
            c.name,
        )
    ordered = sorted(table.columns, key=rank)
    return ordered[:cap], max(0, len(ordered) - cap)


def _compact_columns(table: TableMeta, matched: Iterable[str]) -> tuple[list[ColumnMeta], int]:
    """The compact block's columns: matched and key columns only, capped."""
    matched_upper = {m.upper() for m in matched}
    keep = [c for c in table.columns
            if c.name.upper() in matched_upper or c.is_primary_key or c.is_foreign_key]
    keep, _ = _ordered_columns(TableMeta(table.name, table.schema_name, None, keep), matched_upper, _COMPACT_MAX_COLUMNS)
    return keep, len(table.columns) - len(keep)


def _table_block(
    table: TableMeta,
    rank: int,
    rels: list[Edge],
    *,
    matched: Iterable[str],
    max_columns: int,
    compact: bool,
) -> str:
    matched = list(matched)
    if compact:
        cols, hidden = _compact_columns(table, matched)
        desc_limit = _COMPACT_DESC_MAX_CHARS
    else:
        cols, hidden = _ordered_columns(table, matched, max_columns)
        desc_limit = _COLUMN_DESC_MAX_CHARS
    lines = [f'<table name="{escape(table.name)}" schema="{escape(table.schema_name)}" rank="{rank}"'
             + (' detail="compact"' if compact else "") + ">"]
    d = _desc(table.description, _COMPACT_DESC_MAX_CHARS * 2 if compact else _TABLE_DESC_MAX_CHARS)
    lines.append("  description: " + (d or "(none)"))
    if table.business_description and not compact:
        lines.append("  business description: " + _desc(table.business_description, _TABLE_BUSINESS_MAX_CHARS))
    if table.synonyms:
        lines.append("  also called: " + _desc(", ".join(table.synonyms)))
    if table.data_quality_flag:
        lines.append("  data quality: " + _QUALITY_FLAGS.get(table.data_quality_flag, table.data_quality_flag.upper())
                     + (" — " + _desc(table.coverage_note) if table.coverage_note else ""))
    if not compact:
        if table.grain:
            lines.append("  grain: " + _desc(table.grain))
        role = table.lookup.describe(table) if table.lookup else None
        role = role or table.semantic_role
        if role:
            lines.append("  role: " + escape(role))
        if table.business_domains:
            lines.append("  business domains: " + escape(", ".join(table.business_domains)))
        if table.extended:
            lines.append("  notes: " + _desc(table.extended, _TABLE_EXTENDED_MAX_CHARS))
    else:
        # Compact blocks keep the cheap classification lines (a few words
        # each) — they are what tells the model what kind of table this is.
        role = table.lookup.describe(table) if table.lookup else table.semantic_role
        if role:
            lines.append("  role: " + escape(role))
        if table.business_domains:
            lines.append("  business domains: " + escape(", ".join(table.business_domains)))
    lines.append("  columns:")
    matched_upper = {m.upper() for m in matched}
    lines.extend(_column_line(c, desc_limit=desc_limit, matched=c.name.upper() in matched_upper) for c in cols)
    if hidden:
        lines.append(f"    (+{hidden} more columns not shown)")
    if rels:
        lines.append("  relationships:")
        seen: set[tuple] = set()
        for e in rels:
            if e.key in seen:
                continue
            seen.add(e.key)
            # The curated condition replaces the naive equality (see
            # graph.Edge.condition); its note is human text, so delimited.
            how = f"join: {escape(e.condition)}" if e.predicate else ""
            note = f" {_desc('note: ' + e.note, _COMPACT_DESC_MAX_CHARS * 2)}" if (e.note and not compact) else ""
            lines.append(
                f"    - {e.from_table}.{e.from_column} -> {e.to_table}.{e.to_column} "
                f"({e.relationship_type}, {e.source}" + (f", {how}" if how else "") + ")" + note
            )
    lines.append("</table>")
    return "\n".join(lines)


@dataclass
class RenderedContext:
    text:           str
    shown_tables:   list[str]   # stored casing, in rendered order
    omitted_tables: list[str]   # candidates that did not fit the budget
    approx_tokens:  int
    # Tables shown as a compact block because the full one did not fit.
    compact_tables: list[str] = field(default_factory=list)


def render_context(
    catalog: Catalog,
    ordered_tables: Iterable[str],
    edges: Iterable[Edge],
    *,
    column_hits: dict[str, list[str]],
    budget_tokens: int,
    max_columns: int,
    related_not_shown: Iterable[str] = (),
    must_show: Iterable[str] = (),
) -> RenderedContext:
    """
    Render tables in ranking order until the token budget is spent. A table
    whose full block does not fit is retried compact; one that does not fit
    even then is left out and listed by NAME at the end (so the model can ask
    for it in its single expansion round) — names only, never their columns.

    `must_show` bypasses the budget: the tables the model explicitly asked
    for in its expansion round are rendered whatever the budget says,
    otherwise the round could trim out the very table it exists to add.
    """
    edges = list(edges)
    forced = {t.upper() for t in must_show if t}
    by_table: dict[str, list[Edge]] = {}
    for e in edges:
        by_table.setdefault(e.from_table.upper(), []).append(e)
        by_table.setdefault(e.to_table.upper(), []).append(e)

    blocks: list[str] = []
    shown: list[str] = []
    compacted: list[str] = []
    omitted: list[str] = []
    used = 0
    for rank, name in enumerate(dict.fromkeys(t for t in ordered_tables if t), start=1):
        table = catalog.get(name)
        if table is None:
            continue
        rels = by_table.get(table.name.upper(), [])
        matched = column_hits.get(name.upper(), ())
        block = _table_block(table, rank, rels, matched=matched, max_columns=max_columns, compact=False)
        cost = estimate_tokens(block) + 1
        over = bool(shown) and used + cost > budget_tokens and table.name.upper() not in forced
        if over:
            block = _table_block(table, rank, rels, matched=matched, max_columns=max_columns, compact=True)
            cost = estimate_tokens(block) + 1
            if used + cost > budget_tokens:
                omitted.append(table.name)
                continue
            compacted.append(table.name)
        blocks.append(block)
        shown.append(table.name)
        used += cost

    tail = [t for t in dict.fromkeys(related_not_shown) if t and t.upper() not in {s.upper() for s in shown}]
    tail = list(dict.fromkeys(omitted + tail))
    if tail:
        blocks.append("<related_tables_not_shown>" + ", ".join(escape(t) for t in tail[:40]) + "</related_tables_not_shown>")
    text_ = "\n".join(blocks) if blocks else "(no accessible tables matched the question)"
    return RenderedContext(text=text_, shown_tables=shown, omitted_tables=tail,
                           approx_tokens=estimate_tokens(text_), compact_tables=compacted)


def render_suggested_paths(
    paths: Iterable[list[str]],
    edges: Iterable[Edge],
    catalog: Catalog,
    *,
    limit: int = 10,
) -> str:
    """
    The shortest join paths the graph walk found between the top-ranked
    tables, rendered for the model so it can say in plain words what each
    join returns (validator.py attaches the conditions itself).

    Only paths whose every table is in the access-filtered catalog and whose
    every hop is a loaded edge are listed — the same rule the validator
    applies — so this block can name nothing the caller may not see.
    """
    edges = list(edges)
    lines: list[str] = []
    for path in paths:
        metas = [catalog.get(t) for t in path]
        if len(path) < 2 or any(m is None for m in metas):
            continue
        hops = hops_along(list(path), edges)
        if len(hops) != len(path) - 1:
            continue
        # Each name escaped on its own, so the "->" separator stays readable.
        names = " -> ".join(escape(m.name) for m in metas)   # type: ignore[union-attr]
        # A hop with several different relationships lists them all: only the
        # model can tell from the question which one the meaning calls for.
        conditions = "; ".join(
            escape(joins[0].condition) if len(joins) == 1
            else "one of: " + " | ".join(escape(j.condition) for j in joins)
            for joins in hops
        )
        lines.append(f"  - {names}  ({conditions})")
        if len(lines) >= limit:
            break
    if not lines:
        return ""
    return "<suggested_join_paths>\n" + "\n".join(lines) + "\n</suggested_join_paths>"
