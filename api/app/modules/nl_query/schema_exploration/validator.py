"""
schema_exploration/validator.py
────────────────────────────────
Grounding — the step that turns the model's JUDGEMENT into an ANSWER made only
of metadata the caller is allowed to see.

The model never gets to put a fact into the response. For every item it
names, this module looks the item up in the `Catalog` the context was
rendered from (which is already access- and governance-filtered) and the
access-filtered edge list, and:

  * a table that is not in the catalog (the access-filtered metadata loaded
    for this request) or is not permitted  -> dropped and logged.
    "In the catalog" rather than "rendered as a <table> block": a budget-
    trimmed table still appears by NAME in the relationships of a shown
    table, and naming it is grounded — its details then come from the
    catalog, never from the model.
  * a column the catalog does not have for that table  -> dropped and logged
  * a relationship that matches no loaded edge          -> dropped and logged
  * a join path with a hop that is not a loaded edge    -> dropped and logged
  * `is_pii` / `sensitivity_tag` / data types / key flags / nullability /
    descriptions            -> ALWAYS taken from the stored metadata,
                               whatever the model wrote
  * `sample_values`         -> always [] (nothing stores them; see schemas.py)
  * a sentence of model prose that names an identifier the caller may not see,
    or one that does not exist  -> removed and counted (see _ProseGuard)

The access re-check (scope.table_allowed) is deliberately redundant with the
SQL filters upstream: defence in depth, and the thing a unit test can assert
without a database.

When nothing survives, the answer says so honestly and lists the top
accessible candidates by name, so the user can refine the question instead
of reading a confident guess.
"""
from __future__ import annotations

import html
import logging
import re
from typing import Iterable, Optional

from app.modules.nl_query.schema_exploration.access import AccessScope
from app.modules.nl_query.schema_exploration.context_builder import Catalog, ColumnMeta, TableMeta
from app.modules.nl_query.schema_exploration.graph import Edge, Join, hops_along
from app.modules.nl_query.schema_exploration.schemas import (
    ColumnOut,
    JoinPathOut,
    LLMOutput,
    RelationshipOut,
    SchemaExplorationResponse,
    TableOut,
)

logger = logging.getLogger(__name__)

_RELEVANCE = {"primary", "supporting"}
_CONFIDENCE = {"high", "medium", "low"}

NO_MATCH_SUMMARY = (
    "I couldn't find a confident match for that in the data dictionary. "
    "The closest accessible tables are listed below — try naming a table, a column, "
    "or a more specific business term."
)


def _column_out(c: ColumnMeta, why: str = "") -> ColumnOut:
    """Build the response column FROM STORED METADATA ONLY; `why` is the model's phrase."""
    return ColumnOut(
        column_name=c.name,
        data_type=c.data_type,
        is_primary_key=c.is_primary_key,
        is_foreign_key=c.is_foreign_key,
        nullable=c.is_nullable,
        description=c.description,
        is_pii=c.pii_flag,                    # the stored flag, never the model's
        sensitivity_tag=c.sensitivity_tag,
        sample_values=[],                     # nothing stores sample values today
        why_relevant=clean_model_text(why, 300),
        synonyms=list(c.synonyms),
        unit=c.unit,
        data_quality=c.data_quality,
    )


def table_role(t: TableMeta) -> Optional[str]:
    """A declared lookup table describes itself; otherwise the curated semantic role."""
    if t.lookup is not None:
        return t.lookup.describe(t)
    return t.semantic_role


def _table_out(t: TableMeta, columns: list[ColumnOut], *, purpose: str, relevance: str) -> TableOut:
    return TableOut(
        table_name=t.name,
        schema_name=t.schema_name,
        purpose=clean_model_text(purpose, 300),
        relevance=relevance if relevance in _RELEVANCE else "supporting",
        columns=columns,
        pii_column_count=sum(1 for c in columns if c.is_pii),
        synonyms=list(t.synonyms),
        grain=t.grain,
        role=table_role(t),
        data_quality=t.data_quality,
    )


# A table card with no columns tells a developer nothing about how to use it.
# When the model names a table but none of its columns, the card is filled
# from metadata: the columns the answer's own joins use, then the columns the
# question matched, then primary keys — at most this many.
_FILL_MAX_COLUMNS = 6


def _fill_columns(meta: TableMeta, rels: list[RelationshipOut], matched: Iterable[str]) -> list[ColumnOut]:
    wanted: list[str] = []
    key = meta.name.upper()
    for r in rels:
        if r.from_table.upper() == key:
            wanted.append(r.from_column)
        if r.to_table.upper() == key:
            wanted.append(r.to_column)
    wanted.extend(matched)
    wanted.extend(c.name for c in meta.columns if c.is_primary_key)
    out: list[ColumnOut] = []
    seen: set[str] = set()
    for name in wanted:
        c = meta.column(name)
        if c is None or c.name.upper() in seen:
            continue
        seen.add(c.name.upper())
        out.append(_column_out(c))
        if len(out) >= _FILL_MAX_COLUMNS:
            break
    return out


def _edge_index(edges: Iterable[Edge]) -> dict[tuple[str, str, str, str], Edge]:
    """Both directions of every edge, so a model that writes it backwards still matches."""
    index: dict[tuple[str, str, str, str], Edge] = {}
    for e in edges:
        index.setdefault(e.key, e)
        index.setdefault((e.key[2], e.key[3], e.key[0], e.key[1]), e)
    return index


def _relationship_out(e: Edge, explanation: str = "") -> RelationshipOut:
    return RelationshipOut(
        from_table=e.from_table, from_column=e.from_column,
        to_table=e.to_table, to_column=e.to_column,
        relationship_type=e.relationship_type,     # type: ignore[arg-type]
        source=e.source,                           # type: ignore[arg-type]
        explanation=clean_model_text(explanation, 300),
    )


# ─────────────────────────────────────────────────────────────────────────────
# Model text → the app's one inline format
# ─────────────────────────────────────────────────────────────────────────────
#
# Every string the model writes (summary, purposes, explanations, caveats,
# join-path descriptions) is shown in a public-facing UI and copied into PDF
# reports. Both renderers understand the SAME small Markdown subset —
# **bold** and `identifier` (web/lib/utils/markdown.utils.tsx,
# app/core/richtext.py) — and NO HTML: a tag is shown as literal text.
#
# Models do not reliably follow a formatting instruction. Measured: asked to
# "mention table and column names", one wrapped every identifier in
# <code>…</code>, which the user saw verbatim ("the <code>applicant</code>
# table"). So the text is normalised here rather than trusted:
#   <code>/<tt>/<kbd>/<samp>/<var>  -> `x`      (an identifier, shown in mono)
#   <b>/<strong>                    -> **x**
#   <br>, </p>                      -> line break
#   any other HTML tag              -> removed, its text kept
#   &lt; &amp; …                    -> the character
# Only real tags are touched: a known tag name, with attributes written
# name=value. Prose such as "balance < 0", "grade <B and salary >5000" or
# "<Unassigned>" is left alone, and so is anything already inside backticks.
# Same list as web/lib/utils/markdown.utils.tsx's TAG_NAMES.
_HTML_TAG_NAMES = (
    "a|abbr|article|b|blockquote|br|caption|center|cite|code|col|colgroup|dd|del|details|div|dl|dt|em|"
    "figcaption|figure|font|footer|h[1-6]|header|hr|i|iframe|img|ins|kbd|li|link|main|mark|meta|nav|ol|p|pre|q|"
    "s|samp|script|section|small|span|strong|style|sub|summary|sup|table|tbody|td|tfoot|th|thead|tr|tt|u|ul|var"
)
_TAG_ATTRS = r"""(?:\s+[\w:-]+\s*=\s*(?:"[^"<>]*"|'[^'<>]*'|[^\s"'<>]+))*"""
_CODE_TAG_RE = re.compile(rf"<(code|tt|kbd|samp|var){_TAG_ATTRS}\s*>(.*?)</\1\s*>", re.IGNORECASE | re.DOTALL)
_BOLD_TAG_RE = re.compile(rf"<(b|strong){_TAG_ATTRS}\s*>(.*?)</\1\s*>", re.IGNORECASE | re.DOTALL)
_BREAK_TAG_RE = re.compile(r"<br\s*/?>|</p\s*>", re.IGNORECASE)
_ANY_TAG_RE = re.compile(rf"</?(?:{_HTML_TAG_NAMES}){_TAG_ATTRS}\s*/?>", re.IGNORECASE)
_BACKTICK_SPLIT_RE = re.compile(r"(`[^`\n]*`)")
_FENCE_RE = re.compile(r"`{3,}[A-Za-z]*")


def clean_model_text(text: Optional[str], limit: int) -> str:
    """Normalise model-written text to plain prose + **bold** + `identifiers`, then clip."""
    if not text:
        return ""
    out = _FENCE_RE.sub("", text)

    def _as_code(m: re.Match) -> str:
        inner = _ANY_TAG_RE.sub("", m.group(2)).replace("`", "").strip()
        return f"`{inner}`" if inner else ""

    def _strip_tags(part: str) -> str:
        part = _CODE_TAG_RE.sub(_as_code, part)
        part = _BOLD_TAG_RE.sub(lambda m: f"**{m.group(2).strip()}**" if m.group(2).strip() else "", part)
        part = _BREAK_TAG_RE.sub("\n", part)
        return _ANY_TAG_RE.sub("", part)

    # Odd pieces of the split are the `backticked` spans: literal, so kept whole.
    pieces = _BACKTICK_SPLIT_RE.split(out)
    out = "".join(p if i % 2 else _strip_tags(p) for i, p in enumerate(pieces))
    out = html.unescape(out)
    # Tidy what tag removal leaves behind, without merging paragraphs.
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out[:limit]


# ─────────────────────────────────────────────────────────────────────────────
# Model text → only identifiers the caller may see
# ─────────────────────────────────────────────────────────────────────────────
#
# Structured facts are rebuilt from the catalog, but the model also writes prose,
# and that prose is stored in chat_messages.content, shown on the card and copied
# into PDF reports. The context carries extended annotations, whose free text can
# name ANY object in the schema, so a steward note naming an ungranted table could
# otherwise be repeated in a summary. The model can also just invent a table name.
#
# So every identifier-shaped token in a model sentence is checked; a sentence with
# one that fails is removed. Removing the sentence, not the word: "see  for salaries"
# would still say that something exists.
#
# WHAT LOOKS LIKE AN IDENTIFIER: anything in backticks (the prompt tells the model
# to write every name that way), a dotted name, a snake_case word, or an ALL-CAPS
# word of four or more characters. "HR" and "PII" are not checked.
#
# WHAT PASSES:
#   1. the tables and columns of the access-filtered catalog, and the caller's
#      granted tables. A dotted T.C must be a column of T itself: governance is
#      table-qualified, so another table's C does not make it visible.
#   2. common SQL and English words (_PROSE_STOPWORDS);
#   3. a word from a stored field the card already shows (descriptions, synonyms,
#      grain...), which covers business terms and code values such as HIKMAH;
#   4. a word from the user's own question, so "there is no EMP_SALARY" survives,
#      UNLESS it appears only in a usage note. A name known only from a note is
#      exactly what must not be confirmed to someone who guessed it.
#
# KNOWN LIMIT: a bare lower-case single word cannot be told apart from English, so
# an ungranted table named `salaries` is caught only when the model backticks it,
# as it is told to. Treating every word that matches a hidden name as a leak would
# remove ordinary sentences containing "district" or "role" on lower-case schemas.
_PROSE_STOPWORDS = frozenset("""
    ALTER AND AVG BETWEEN BIGINT BLOB BOOLEAN CASE CHAR CLOB COLUMN COLUMNS COUNT CROSS DATE DECIMAL
    DELETE DISTINCT DOUBLE ELSE EXISTS FALSE FLOAT FOREIGN FROM FULL GROUP HAVING INNER INSERT INTEGER
    INTERVAL INTO JOIN JOINS LEFT LIKE LONG MASKED MANY NOT NULL NUMBER NUMERIC NVARCHAR ONLY ORDER OUTER
    PRIMARY REAL RIGHT ROWID ROWS SELECT SMALLINT TABLE TABLES TEXT THEN TIME TIMESTAMP TRUE UNION
    UNIQUE UNKNOWN UPDATE VALUE VALUES VARCHAR VARCHAR2 VIEW VIEWS WHEN WHERE WITH
    ALWAYS ALSO DEPRECATED EACH EVERY HTML HTTP JSON MUST NEVER NOTE ORACLE POSTGRESQL MSSQL SCHEMA
    SOME STALE THAT THIS UTF8 WARNING
""".split())
_SENTENCE_SPLIT_RE = re.compile(r"((?<=[.!?])\s+|\n+)")
_BACKTICK_RE = re.compile(r"`([^`]*)`")
_SQL_LITERAL_RE = re.compile(r"'(?:''|[^'])*'")
_NAME_RE = re.compile(r"(?<![\w$#.])[A-Za-z_][\w$#]*(?:\.[A-Za-z_][\w$#]*){0,2}(?![\w$#])")
_WORD_RE = re.compile(r"[A-Za-z_][\w$#]*")


def _words(*texts: Iterable[Optional[str]]) -> set[str]:
    return {w.upper() for group in texts for t in group if t for w in _WORD_RE.findall(t)}


def _looks_like_identifier(name: str) -> bool:
    """Whether a token OUTSIDE backticks is shaped like a name rather than a word."""
    if "." in name:
        # "e.g" and "i.e" are the dotted words prose actually contains.
        return len(name.split(".", 1)[0]) >= 3
    if "_" in name.strip("_"):
        return True
    return name.isupper() and sum(ch.isalpha() for ch in name) >= 4


def _stored_text(meta: TableMeta) -> tuple[list[Optional[str]], list[Optional[str]]]:
    """A table's stored text: (what its card and the annotations UI show, its usage notes)."""
    shown: list[Optional[str]] = [
        meta.description, meta.grain, meta.semantic_role, meta.coverage_note,
        *meta.synonyms, *meta.business_domains,
    ]
    notes: list[Optional[str]] = [meta.extended, meta.business_description]
    for c in meta.columns:
        shown += [c.description, c.unit, c.semantic_role, c.temporal_role, c.code_domain,
                  c.coverage_note, *c.synonyms]
        notes += [c.extended, c.business_description]
    return shown, notes


class _ProseGuard:
    """Removes model sentences naming an identifier outside what the caller may see."""

    def __init__(self, catalog: Catalog, known_tables: Iterable[str], question: str) -> None:
        self._columns = {key: {c.name.upper() for c in meta.columns} for key, meta in catalog.tables.items()}
        self._all_columns = set().union(*self._columns.values()) if self._columns else set()
        self._tables = {*self._columns, *(t.upper() for t in known_tables if t)}
        self._schemas = {meta.schema_name.upper() for meta in catalog.tables.values() if meta.schema_name}
        shown: list[Optional[str]] = []
        notes: list[Optional[str]] = []
        for meta in catalog.tables.values():
            table_shown, table_notes = _stored_text(meta)
            shown += table_shown
            notes += table_notes
        self._shown_words = _words(shown)
        self._note_words = _words(notes)
        self._question_words = _words([question])
        self.removed_sentences = 0

    def _allowed(self, name: str) -> bool:
        parts = name.upper().split(".")
        if len(parts) > 1 and parts[0] in self._schemas:
            parts = parts[1:]
        if len(parts) == 2:
            return parts[1] in self._columns.get(parts[0], ())
        if len(parts) > 2:
            return False
        word = parts[0]
        if word in self._tables or word in self._all_columns or word in _PROSE_STOPWORDS:
            return True
        if word in self._shown_words:
            return True
        return word in self._question_words and word not in self._note_words

    def _unknown_names(self, sentence: str) -> list[str]:
        quoted = [name for inner in _BACKTICK_RE.findall(sentence)
                  for name in _NAME_RE.findall(_SQL_LITERAL_RE.sub(" ", inner))]
        bare = _NAME_RE.findall(_BACKTICK_RE.sub(" ", sentence))
        names = [*quoted, *(n for n in bare if _looks_like_identifier(n))]
        return [n for n in names if not self._allowed(n)]

    def clean(self, text: Optional[str], limit: int) -> str:
        """clean_model_text, minus any sentence that fails the check, then clipped."""
        cleaned = clean_model_text(text, len(text or ""))
        pieces = _SENTENCE_SPLIT_RE.split(cleaned)
        kept: list[str] = []
        for i in range(0, len(pieces), 2):
            unknown = self._unknown_names(pieces[i])
            if unknown:
                self.removed_sentences += 1
                logger.warning("Schema exploration grounding: removed a sentence naming %s.", unknown[:5])
                continue
            kept.append(pieces[i])
            if i + 1 < len(pieces):
                kept.append(pieces[i + 1])
        return "".join(kept).strip()[:limit]


# Join-path wording. The DESCRIPTION is one plain-language phrase saying what
# data the join returns; the technical half (each hop's condition) lives in
# JoinPathOut.via. The model writes the description; for a path only the graph
# walk found, path_summary() builds one from the STORED table descriptions —
# never invented, never the SQL.
_DESCRIPTION_MAX_CHARS = 200
_SUBJECT_MAX_CHARS = 60
# Upper bound on join paths in one answer. Six seeds yield up to fifteen
# pairwise paths (measured: fifteen on ORBHRM), which buries the useful ones.
MAX_JOIN_PATHS = 8


# Stored descriptions often open with a verb phrase ("This table stores ...",
# "Defines and manages ..."), which reads badly once the clause is placed in
# the middle of a sentence. Measured on ORBHRM: "... together with defines and
# manages employee absence approval applications". Only the lead-in is removed;
# the noun phrase after it is the stored text, unchanged.
_LEAD_IN_RE = re.compile(
    r"^(?:(?:this|the)\s+table\s+)?"
    r"(?:is\s+used\s+to\s+)?"
    r"(?:stores?|contains?|holds?|records?|keeps?|tracks?|maintains?|lists?|captures?|"
    r"defines?(?:\s+and\s+manages?)?|manages?)\s+",
    re.IGNORECASE,
)


def _subject(table: TableMeta) -> str:
    """The first clause of the table's stored description, or its name when it has none."""
    desc = (table.description or "").strip()
    clause = re.split(r"[.;(\n]| - | — ", desc, maxsplit=1)[0].strip() if desc else ""
    clause = _LEAD_IN_RE.sub("", clause).strip()
    if not clause:
        return table.name
    if len(clause) > _SUBJECT_MAX_CHARS:
        clause = clause[: _SUBJECT_MAX_CHARS - 1].rstrip() + "…"
    return clause


def _sentence_case(text_: str, *, upper: bool) -> str:
    """
    Fit a clause into a sentence: capitalise it at the start, lower-case its
    first letter in the middle — but only for ordinary prose. An identifier
    ("BRANCH") or a Title-Case name ("Employee Payroll Attendance Log") is left
    alone; lower-casing just its first word would read as a typo.
    """
    if len(text_) < 2 or not text_[1].islower():
        return text_
    if upper:
        return text_[0].upper() + text_[1:]
    title_words = sum(1 for w in text_.split()[1:] if w[:1].isupper())
    if title_words:
        return text_
    return text_[0].lower() + text_[1:]


def path_summary(path: list[str], catalog: Catalog) -> str:
    """
    A short description of what joining `path` returns, from stored metadata:
    "Customer deposit and loan accounts together with bank branches", plus the
    tables it passes through when the path has more than one hop.
    """
    metas = [catalog.get(p) for p in path]
    if len(metas) < 2 or any(m is None for m in metas):
        return ""
    first = _sentence_case(_subject(metas[0]), upper=True)      # type: ignore[arg-type]
    last = _sentence_case(_subject(metas[-1]), upper=False)     # type: ignore[arg-type]
    text_ = f"{first} together with {last}"
    if len(metas) > 2:
        text_ += ", linked through " + ", ".join(m.name for m in metas[1:-1])   # type: ignore[union-attr]
    return text_


def _pick_join(
    joins: list[Join],
    model_named: set[tuple[str, str, str, str]],
    column_hits: dict[str, list[str]],
) -> tuple[Join, bool]:
    """
    Which of a hop's joins `via` should show, and whether anything pointed to it:
    the relationship the model named, else one using a column the question
    matched ("division" -> PYDIVCDE), else the first, which is an unfounded choice.
    """
    for join in joins:
        if any(e.key in model_named for e in join.edges):
            return join, True

    def hit(table: str, column: str) -> bool:
        return column.upper() in {c.upper() for c in column_hits.get(table.upper(), ())}

    for join in joins:
        if any(hit(e.from_table, e.from_column) or hit(e.to_table, e.to_column) for e in join.edges):
            return join, True
    return joins[0], False


def ground(
    output: Optional[LLMOutput],
    *,
    question: str,
    catalog: Catalog,
    shown_tables: Iterable[str],
    edges: Iterable[Edge],
    scope: AccessScope,
    computed_paths: Iterable[list[str]],
    candidate_tables: Iterable[str],
    live_data_note: Optional[str],
    extra_caveats: Iterable[str] = (),
    column_hits: Optional[dict[str, list[str]]] = None,
    known_tables: Iterable[str] = (),
) -> SchemaExplorationResponse:
    """
    Validate `output` against metadata; build the strict response. Pure.

    `column_hits` (UPPER table -> retrieval-matched columns) fills the card of a
    table the model named without any column, and picks between a table pair's
    relationships. `known_tables` is every table the caller is granted, including
    those not loaded into `catalog`, which model prose may still name.
    """
    edges = list(edges)
    column_hits = column_hits or {}
    shown_upper = {t.upper() for t in shown_tables}
    edge_index = _edge_index(edges)
    stats = {
        "retrieved_tables": len(shown_upper),
        "dropped_tables": 0, "dropped_columns": 0,
        "dropped_relationships": 0, "dropped_join_paths": 0,
        "dropped_sample_values": 0, "pii_overwrites": 0,
        "dropped_prose_sentences": 0,
    }
    caveats: list[str] = list(extra_caveats)
    prose = _ProseGuard(catalog, [*known_tables, *shown_tables], question)

    tables_out: list[TableOut] = []
    kept_tables: set[str] = set()
    if output is not None:
        for lt in output.tables:
            name = (lt.table_name or "").strip()
            meta = catalog.get(name)
            if (
                not name or meta is None
                or not scope.table_allowed(name)
                or name.upper() in kept_tables
            ):
                stats["dropped_tables"] += 1
                logger.warning("Schema exploration grounding: dropped table %r (not in accessible metadata).", name)
                continue
            cols: list[ColumnOut] = []
            seen_cols: set[str] = set()
            for lc in lt.columns:
                cname = (lc.column_name or "").strip()
                cmeta = meta.column(cname)
                if cmeta is None or cmeta.name.upper() in seen_cols:
                    stats["dropped_columns"] += 1
                    logger.warning("Schema exploration grounding: dropped column %r.%r.", name, cname)
                    continue
                if lc.is_pii is not None and bool(lc.is_pii) != cmeta.pii_flag:
                    stats["pii_overwrites"] += 1
                if lc.sample_values:
                    stats["dropped_sample_values"] += len(lc.sample_values)
                seen_cols.add(cmeta.name.upper())
                cols.append(_column_out(cmeta, prose.clean(lc.why_relevant, 300)))
            kept_tables.add(meta.name.upper())
            # The stored description's first clause stands in when the guard
            # removed the model's whole purpose: a card still needs one.
            purpose = prose.clean(lt.purpose, 300)
            if lt.purpose and not purpose and meta.description:
                purpose = _subject(meta)
            tables_out.append(_table_out(meta, cols, purpose=purpose, relevance=lt.relevance))

    # ── Relationships: only loaded, access-filtered edges ───────────────────
    rels_out: list[RelationshipOut] = []
    seen_rel: set[tuple[str, str, str, str]] = set()
    if output is not None:
        for lr in output.relationships:
            key = (
                (lr.from_table or "").upper(), (lr.from_column or "").upper(),
                (lr.to_table or "").upper(), (lr.to_column or "").upper(),
            )
            e = edge_index.get(key)
            if e is None or e.key in seen_rel or not (
                scope.table_allowed(e.from_table) and scope.table_allowed(e.to_table)
            ):
                stats["dropped_relationships"] += 1
                logger.warning("Schema exploration grounding: dropped relationship %s.", key)
                continue
            seen_rel.add(e.key)
            rels_out.append(_relationship_out(e, prose.clean(lr.explanation, 300)))
    model_named = set(seen_rel)

    # ── Join paths: every hop must be a loaded edge over permitted tables ───
    paths_out: list[JoinPathOut] = []
    seen_paths: set[tuple[str, ...]] = set()

    def _add_path(path: list[str], description: str, *, from_model: bool) -> None:
        upper = tuple(p.upper() for p in path)
        # A path and its reverse are the same join.
        if len(upper) < 2 or upper in seen_paths or upper[::-1] in seen_paths:
            if from_model:
                stats["dropped_join_paths"] += 1
            return
        if len(paths_out) >= MAX_JOIN_PATHS:
            return
        # A path the graph walk found but the model did not mention is shown
        # only when it connects two tables that are IN the answer — otherwise
        # it explains a join between tables the answer never talks about.
        if not from_model and not (upper[0] in kept_tables and upper[-1] in kept_tables):
            return
        if not all(scope.table_allowed(p) and p in catalog for p in path):
            if from_model:
                stats["dropped_join_paths"] += 1
                logger.warning("Schema exploration grounding: dropped join path %s (inaccessible table).", path)
            return
        hops = hops_along(list(upper), edges)
        if len(hops) != len(upper) - 1:
            if from_model:
                stats["dropped_join_paths"] += 1
                logger.warning("Schema exploration grounding: dropped join path %s (unknown hop).", path)
            return
        seen_paths.add(upper)
        canonical = [catalog.get(p).name for p in path]   # type: ignore[union-attr]
        via: list[str] = []
        alternatives: list[str] = []
        for joins in hops:
            chosen, pointed_to = _pick_join(joins, model_named, column_hits)
            via.append(chosen.condition)
            others = [j.condition for j in joins if j is not chosen]
            alternatives.extend(others)
            if others and not pointed_to:
                e = chosen.edges[0]
                caveats.append(
                    f"`{e.from_table}` and `{e.to_table}` are related in more than one way, and nothing in "
                    "the question says which applies: check the alternatives before using this join."
                )
            # A path's hops are relationships worth listing even if the model
            # named only the path, and every way to make a hop belongs there.
            for join in joins:
                for e in join.edges:
                    if e.key not in seen_rel:
                        seen_rel.add(e.key)
                        rels_out.append(_relationship_out(e))
        paths_out.append(JoinPathOut(
            description=prose.clean(description, _DESCRIPTION_MAX_CHARS) or path_summary(canonical, catalog),
            path=canonical,
            via=via,
            alternatives=list(dict.fromkeys(alternatives)),
        ))

    if output is not None:
        for lp in output.join_paths:
            _add_path([p for p in lp.path if p], lp.description, from_model=True)
    for p in computed_paths:
        _add_path(list(p), "", from_model=False)

    # ── Tables named without columns: fill from metadata ────────────────────
    for t in tables_out:
        if t.columns:
            continue
        meta = catalog.get(t.table_name)
        if meta is None:
            continue
        t.columns = _fill_columns(meta, rels_out, column_hits.get(meta.name.upper(), ()))
        t.pii_column_count = sum(1 for c in t.columns if c.is_pii)
        stats["filled_tables"] = stats.get("filled_tables", 0) + 1

    # ── Summary, confidence, caveats ────────────────────────────────────────
    candidates = [t for t in dict.fromkeys(candidate_tables) if t and scope.table_allowed(t)][:10]
    if output is None or not tables_out:
        summary = NO_MATCH_SUMMARY
        confidence = "low"
        if output is not None and output.summary.strip() and not output.tables:
            # The model itself said nothing matched — keep its wording, it may
            # explain what WOULD be needed.
            summary = prose.clean(output.summary, 1200) or NO_MATCH_SUMMARY
        rels_out, paths_out = [], []
        candidate_list = candidates
    else:
        summary = prose.clean(output.summary, 2000) or "See the tables below."
        confidence = output.confidence if output.confidence in _CONFIDENCE else "low"
        candidate_list = []
        caveats.extend(cleaned for cleaned in (prose.clean(c, 300) for c in output.caveats) if cleaned)
    stats["dropped_prose_sentences"] = prose.removed_sentences

    # Stored data-quality flags are stated whatever the model wrote: a
    # developer told "use PYATNYER" must also be told it stopped in 2023.
    for t in tables_out:
        if t.data_quality:
            caveats.append(f"`{t.table_name}`: {t.data_quality}.")
        for c in t.columns:
            if c.data_quality:
                caveats.append(f"`{t.table_name}.{c.column_name}`: {c.data_quality}.")
    # A curated join condition's NOTE is a warning about that join ("never
    # equate company code 999 with 200") — shown with the join it belongs to.
    shown_rel = {(r.from_table.upper(), r.from_column.upper(), r.to_table.upper(), r.to_column.upper())
                 for r in rels_out}
    for e in edges:
        if e.note and e.key in shown_rel:
            caveats.append(f"Join `{e.from_table}` → `{e.to_table}`: {clean_model_text(e.note, 300)}")
    if any(r.source == "inferred" for r in rels_out):
        caveats.append("Some relationships were inferred from data overlap and reviewed — they are not declared foreign keys.")
    if any(r.relationship_type == "unknown" for r in rels_out):
        caveats.append("Cardinality is unknown for some relationships.")
    dropped = (stats["dropped_tables"] + stats["dropped_columns"] + stats["dropped_relationships"]
               + stats["dropped_join_paths"] + stats["dropped_prose_sentences"])
    if dropped:
        caveats.append(f"{dropped} item(s) the model mentioned were not found in the accessible data dictionary and were removed.")
        if confidence == "high":
            confidence = "medium"

    return SchemaExplorationResponse(
        question=question,
        summary=summary,
        tables=tables_out,
        relationships=rels_out,
        join_paths=paths_out,
        confidence=confidence,   # type: ignore[arg-type]
        caveats=list(dict.fromkeys(caveats)),
        live_data_note=live_data_note,
        candidate_tables=candidate_list,
        stats=stats,
    )


# What to say happened, keyed by reasoner.ReasonResult.status. This used to read
# "was unavailable" for all three, but the model is almost always reachable when
# this fallback runs: it took too long. Telling the user the model is down sends
# them, and whoever they report it to, looking for an outage that does not exist.
_FALLBACK_REASONS = {
    "timeout":     "The language model did not finish in time",
    "invalid":     "The language model did not return a readable answer",
    "unavailable": "The language model could not be used",
}


def deterministic_output(
    *,
    catalog: Catalog,
    ordered_tables: Iterable[str],
    column_hits: dict[str, list[str]],
    edges: Iterable[Edge],
    max_tables: int = 6,
    max_columns: int = 10,
    exact_tables: Iterable[str] = (),
    model_status: str = "unavailable",
) -> LLMOutput:
    """
    A model-free answer from retrieval alone — used when the model timed out,
    was unavailable, or produced nothing parseable twice. Tables the question
    named, then the top-ranked ones, are "primary"; each one's purpose is the
    first clause of its STORED description (never invented); matched columns
    and keys are listed, and relationships among the chosen tables are
    included. ground() still validates it like any other output, so the
    fallback cannot bypass a single rule. `model_status` picks the sentence
    saying why the model's answer is missing.
    """
    from app.modules.nl_query.schema_exploration.schemas import LLMColumn, LLMRelationship, LLMTable

    exact_upper = {t.upper() for t in exact_tables}
    chosen = [t for t in dict.fromkeys(ordered_tables) if catalog.get(t)][:max_tables]
    chosen_upper = {t.upper() for t in chosen}
    tables: list[LLMTable] = []
    for i, name in enumerate(chosen):
        meta = catalog.get(name)
        assert meta is not None
        hits = {h.upper() for h in column_hits.get(name.upper(), [])}
        ordered = sorted(
            meta.columns,
            key=lambda c: (0 if c.name.upper() in hits else 1, 0 if (c.is_primary_key or c.is_foreign_key) else 1, c.name),
        )[:max_columns]
        primary = name.upper() in exact_upper or i < 3
        subject = _subject(meta) if meta.description else ""
        tables.append(LLMTable(
            table_name=meta.name,
            purpose=subject or ("matched the question's terms" if primary else "related table"),
            relevance="primary" if primary else "supporting",
            columns=[LLMColumn(column_name=c.name, why_relevant="matched a term in the question" if c.name.upper() in hits else "") for c in ordered],
        ))
    rels = [
        LLMRelationship(from_table=e.from_table, from_column=e.from_column, to_table=e.to_table, to_column=e.to_column)
        for e in edges
        if e.from_table.upper() in chosen_upper and e.to_table.upper() in chosen_upper
    ]
    reason = _FALLBACK_REASONS.get(model_status, _FALLBACK_REASONS["unavailable"])
    # Asking again is real advice only when the cause passes by itself; it does
    # nothing for a missing API key.
    again = " Asking again usually gives a reviewed answer." if model_status in ("timeout", "invalid") else ""
    return LLMOutput(
        summary=(
            f"{reason}, so this answer was assembled directly from the data dictionary: the tables "
            "below are the closest search matches for the question, with their key and matching "
            f"columns and the relationships recorded between them.{again}"
        ),
        tables=tables,
        relationships=rels,
        confidence="low",
        caveats=["Generated without the language model — relevance comes from the search ranking only."],
    )
