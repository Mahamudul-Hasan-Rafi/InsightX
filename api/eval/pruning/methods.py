"""
eval/pruning/methods.py
───────────────────────
Column-selection methods, behind one interface, so they can be scored against
the same ground truth on recall, precision and token cost.

Every method answers one question: given the tables retrieval already chose and
the user's question, WHICH COLUMNS belong in the DDL? None of them changes which
TABLES are selected — that is a separate lever, and mixing the two would make
the comparison unreadable.

THE SHARED FLOOR: STRUCTURAL COLUMNS ARE NEVER DROPPED
──────────────────────────────────────────────────────
Primary keys, foreign keys, declared join columns, lookup code/label/
discriminator columns and declared display labels are kept by every method
except `full`. This is not a hedge — it is the one point every paper in this
area agrees on. CHESS (arXiv 2405.16755) keeps keys unconditionally through all
three of its stages, and the functional-dependency work (arXiv 2512.16083)
builds its sub-schema as a connected graph over exactly these edges. A pruner
that drops a join key does not produce a smaller correct query, it produces an
unanswerable one.

WHY A DATE/TIMESTAMP RULE IS NOT IN THE SHARED FLOOR
────────────────────────────────────────────────────
The existing in-tree pruner keeps every DATE column unconditionally. On this
schema that is expensive: the attendance and payroll tables carry many dated
audit columns that no question touches. It is kept as part of `deterministic`
because that is what the shipped code does and the comparison must include the
shipped behaviour, but it is deliberately NOT inherited by the other methods, so
its cost shows up as a difference between them rather than hiding in all of them.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Optional

# Columns matched by name against the question, capped. Mirrors the in-tree
# pruner so `deterministic` reproduces shipped behaviour rather than a variant.
_MATCH_BUDGET = 15
_MIN_COLUMNS_TO_PRUNE = 20
_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "what", "which", "who",
    "how", "many", "much", "are", "was", "were", "has", "have", "had", "did",
    "does", "show", "list", "give", "get", "all", "any", "per", "each", "their",
    "them", "they", "our", "its", "into", "over", "under", "between", "during",
    "number", "total", "count", "employee", "employees",
}


def terms(question: str) -> set[str]:
    import re
    return {w for w in re.findall(r"[a-z0-9]+", (question or "").lower())
            if len(w) > 2 and w not in _STOPWORDS}


def _matches(term: str, haystack: str) -> bool:
    """Substring hit, plus the regular English singular of a plural term."""
    if term in haystack:
        return True
    if term.endswith("es") and len(term) >= 5 and term[-3] in "sxzho":
        return term[:-2] in haystack
    if term.endswith("s") and not term.endswith("ss") and len(term) >= 4:
        return term[:-1] in haystack
    return False


class SchemaMeta:
    """Everything the methods need about the schema, loaded once."""

    def __init__(self, cols: dict[str, list[dict]], structural: dict[str, set[str]],
                 rule_columns: set[str] | None = None):
        self.cols = cols                # TABLE -> [{col, ann, pk, fk, dt}]
        self.structural = structural    # TABLE -> {join/lookup/label columns}
        # Column identifiers named anywhere in the curated rules/dialect.
        # Schema-wide rather than per-table: a convention like "always scope by
        # company" applies to whichever table carries that column.
        self.rule_columns = rule_columns or set()

    @classmethod
    async def load(cls, *, datasource_id: str, schema_name: str, tenant_id: str, db):
        from sqlalchemy import text
        rows = (await db.execute(text(
            """SELECT upper(table_name) t, upper(column_name) c,
                      coalesce(annotation,'') a, is_primary_key, is_foreign_key,
                      coalesce(data_type,'') dt
               FROM column_annotations
               WHERE datasource_id = CAST(:d AS uuid) AND tenant_id = :tid
                 AND schema_name = :s AND COALESCE(is_stale,false) = false"""),
            {"d": datasource_id, "tid": tenant_id, "s": schema_name})).all()
        cols: dict[str, list[dict]] = defaultdict(list)
        for t, c, a, pk, fk, dt in rows:
            cols[t].append({"col": c, "ann": (a or "").lower(),
                            "pk": bool(pk), "fk": bool(fk), "dt": (dt or "").upper()})

        structural: dict[str, set[str]] = defaultdict(set)
        joins = (await db.execute(text(
            """SELECT upper(from_table), upper(from_column), upper(to_table), upper(to_column)
               FROM table_relationships
               WHERE datasource_id = CAST(:d AS uuid) AND tenant_id = :tid
                 AND schema_name = :s"""),
            {"d": datasource_id, "tid": tenant_id, "s": schema_name})).all()
        for ft, fc, tt, tc in joins:
            structural[ft].add(fc)
            structural[tt].add(tc)
        lookups = (await db.execute(text(
            """SELECT upper(table_name), upper(code_column), upper(label_column),
                      upper(discriminator_column)
               FROM m3_code_lookup_sources
               WHERE datasource_id = CAST(:d AS uuid) AND tenant_id = :tid
                 AND schema_name = :s"""),
            {"d": datasource_id, "tid": tenant_id, "s": schema_name})).all()
        for t, code_c, label_c, disc_c in lookups:
            for c in (code_c, label_c, disc_c):
                if c:
                    structural[t].add(c)
        labels = (await db.execute(text(
            """SELECT upper(table_name), upper(display_label_column)
               FROM table_annotations
               WHERE datasource_id = CAST(:d AS uuid) AND tenant_id = :tid
                 AND schema_name = :s AND display_label_column IS NOT NULL"""),
            {"d": datasource_id, "tid": tenant_id, "s": schema_name})).all()
        for t, lbl in labels:
            if lbl:
                structural[t].add(lbl)

        # Rule-named columns. Every identifier-shaped token in the enabled
        # query rules and the curated dialect that is ALSO a real column name
        # somewhere in this schema. Intersecting against real columns is what
        # keeps prose words ("EMPLOYEE", "ACTIVE") out of the set.
        import re
        all_cols = {c["col"] for cs in cols.values() for c in cs}
        blob_parts: list[str] = []
        try:
          async with db.begin_nested():
            rule_rows = (await db.execute(text(
                """SELECT coalesce(rule_text,'') || ' ' || coalesce(example_sql,'')
                   FROM m3_query_rules
                   WHERE datasource_id = CAST(:d AS uuid) AND tenant_id = :tid
                     AND schema_name = :s AND enabled"""),
                {"d": datasource_id, "tid": tenant_id, "s": schema_name})).scalars().all()
          blob_parts.extend(rule_rows)
        except Exception:  # noqa: BLE001 — rules are optional context
            pass
        # The dialect lives in `datasource_dialects` with the business text split
        # across syntax_notes / business_rules / code_domain_map. Read inside a
        # SAVEPOINT: a failed statement aborts the whole asyncpg transaction, so
        # an optional read that errors would poison every query after it — which
        # is exactly what happened on the first attempt here.
        try:
            async with db.begin_nested():
                dia = (await db.execute(text(
                    """SELECT coalesce(syntax_notes,'') || ' ' ||
                              coalesce(business_rules,'') || ' ' ||
                              coalesce(code_domain_map::text,'')
                       FROM datasource_dialects
                       WHERE datasource_id = CAST(:d AS uuid) AND tenant_id = :tid
                         AND COALESCE(is_active, true)"""),
                    {"d": datasource_id, "tid": tenant_id})).scalars().all()
            blob_parts.extend(dia)
        except Exception:  # noqa: BLE001 — dialect is optional context
            pass
        blob = " ".join(blob_parts).upper()
        rule_cols = {tok for tok in re.findall(r"[A-Z][A-Z0-9_]{2,}", blob)
                     if tok in all_cols}
        return cls(dict(cols), dict(structural), rule_cols)

    def floor(self, table: str) -> set[str]:
        """
        Columns no method may drop: keys, declared structural columns, and any
        column a curated RULE names.

        The rule component is the one that measurement forced. Scoring the first
        three methods showed their recall misses were not random: they were
        PYCOMCDE / COMPANY_CODE / COMPCODE, plus PYSTRDTE / PYENDDTE /
        ABSENT_FROM / ABSENT_TO / PYVLDFLG / PYJOINDT / PYSTDATE. Those are the
        company-scope, validity-window and employment-window columns the
        datasource rules require on essentially every query — and the user's
        question never names any of them, so NO question-driven selector can
        recover them, whether it ranks by string match or by embedding.

        That is a general property, not a quirk of this schema: a column
        required by a business convention is invisible to the question. Methods
        in the literature do not hit it because their benchmarks have no
        convention layer. Keeping rule-named columns costs roughly one column
        per table and is what makes aggressive pruning safe here.
        """
        import re as _re
        items = self.cols.get(table, [])
        present = {i["col"] for i in items}
        # Validity-RANGE columns. Measured addition: PYWKNMAS.EFFDTFROM /
        # EFFDTTO were dropped by every question-driven budget, for the same
        # reason the company-scope columns were — they bound a row's period of
        # validity and no question names them. The rules name PYSTRDTE/PYENDDTE
        # for PYATTSDL, so those arrive via rule_columns, but the equivalent
        # pair on other tables does not. This is a narrow NAME pattern over
        # date-typed columns only, not the blanket "keep every DATE" rule that
        # was removed for costing 86 columns a case.
        # The type test cannot be used: data_type is NULL for every column on
        # several tables (migration 019 added it with no backfill), PYWKNMAS
        # among them — which is exactly where the miss was. So the rule keys on
        # the NAME, requiring BOTH a date token and a range token. That keeps
        # EFFDTFROM / EFFDTTO / PYSTRDTE / PYENDDTE and still excludes the audit
        # columns CREATEDT / UPDATEDT, which carry a date token and no range
        # token.
        ranges = {i["col"] for i in items
                  if ("DT" in i["col"] or "DATE" in i["col"])
                  and _re.search(r"(FROM|FRM|_TO|DTTO|STR|START|END|EFF)", i["col"])}
        return ({i["col"] for i in items if i["pk"] or i["fk"]}
                | set(self.structural.get(table, set()))
                | (present & self.rule_columns)
                | ranges)


# ── methods ──────────────────────────────────────────────────────────────────

def m_full(tables: list[str], question: str, meta: SchemaMeta, **_) -> dict[str, set[str]]:
    """Baseline: every column of every selected table."""
    return {t: {i["col"] for i in meta.cols.get(t, [])} for t in tables}


def m_deterministic(tables: list[str], question: str, meta: SchemaMeta,
                    **_) -> dict[str, set[str]]:
    """
    The shipped in-tree rule, reproduced: structural floor + every DATE column
    + the top `_MATCH_BUDGET` columns whose name or annotation matches a
    question term. Tables under `_MIN_COLUMNS_TO_PRUNE` columns are untouched.
    """
    q = terms(question)
    out: dict[str, set[str]] = {}
    for t in tables:
        items = meta.cols.get(t, [])
        if len(items) < _MIN_COLUMNS_TO_PRUNE:
            out[t] = {i["col"] for i in items}
            continue
        keep = meta.floor(t) | {i["col"] for i in items
                                if "DATE" in i["dt"] or "TIMESTAMP" in i["dt"]}
        scored = sorted(((sum(1 for w in q if _matches(w, i["col"].lower() + " " + i["ann"])),
                          i["col"]) for i in items if i["col"] not in keep), reverse=True)
        keep |= {c for s, c in scored[:_MATCH_BUDGET] if s > 0}
        out[t] = keep
    return out


def m_lexical_tight(tables: list[str], question: str, meta: SchemaMeta,
                    top_k: int = 8, **_) -> dict[str, set[str]]:
    """
    `deterministic` without the unconditional DATE rule and with a tighter
    budget. Isolates what that rule costs: on this schema the attendance and
    payroll tables carry many dated audit columns no question asks about.
    """
    q = terms(question)
    out: dict[str, set[str]] = {}
    for t in tables:
        items = meta.cols.get(t, [])
        keep = meta.floor(t)
        scored = sorted(((sum(1 for w in q if _matches(w, i["col"].lower() + " " + i["ann"])),
                          i["col"]) for i in items if i["col"] not in keep), reverse=True)
        keep |= {c for s, c in scored[:top_k] if s > 0}
        out[t] = keep or {i["col"] for i in items[:3]}
    return out


async def m_embedding(tables: list[str], question: str, meta: SchemaMeta,
                      *, embedder, top_k: int = 10, **_) -> dict[str, set[str]]:
    """
    Rank each candidate column by cosine similarity between the question and
    "TABLE.COLUMN - annotation", keep the top `top_k` per table above the
    structural floor.

    One embedding call for the question plus one batch for the columns of the
    selected tables. Embeddings are local (snowflake), so this costs no money
    and no cloud latency - the practical reason to prefer it over an LLM filter
    if the two score alike.
    """
    import math
    cand: list[tuple[str, str, str]] = []
    for t in tables:
        floor = meta.floor(t)
        for i in meta.cols.get(t, []):
            if i["col"] not in floor:
                cand.append((t, i["col"], f"{t}.{i['col']} - {i['ann']}"[:300]))
    if not cand:
        return {t: meta.floor(t) for t in tables}

    vecs = await embedder.aembed_documents([question] + [c[2] for c in cand])
    qv = vecs[0]

    def cos(a, b):
        na = math.sqrt(sum(x * x for x in a)); nb = math.sqrt(sum(x * x for x in b))
        return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0

    by_table: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for (t, c, _txt), v in zip(cand, vecs[1:]):
        by_table[t].append((cos(qv, v), c))

    out: dict[str, set[str]] = {}
    for t in tables:
        keep = meta.floor(t)
        keep |= {c for _s, c in sorted(by_table.get(t, []), reverse=True)[:top_k]}
        out[t] = keep
    return out


def render_ddl(selection: dict[str, set[str]], meta: SchemaMeta,
               compact: bool = False) -> str:
    """
    Render the chosen columns the way the prompt would.

    `compact` is the "table(col type -- comment)" form the brief asks to compare
    against CREATE TABLE. It is a pure formatting change over the SAME columns,
    so any difference it makes is attributable to format alone.
    """
    parts: list[str] = []
    for t in sorted(selection):
        items = [i for i in meta.cols.get(t, []) if i["col"] in selection[t]]
        if not items:
            continue
        if compact:
            inner = ", ".join(
                f"{i['col']} {i['dt'].lower()}" + (f" -- {i['ann'][:60]}" if i["ann"] else "")
                for i in items)
            parts.append(f"{t}({inner})")
        else:
            lines = [f"-- Table: {t}", f"CREATE TABLE {t} ("]
            lines += [f"    {i['col']} {i['dt']}"
                      + (f",  -- {i['ann'][:80]}" if i["ann"] else ",") for i in items]
            lines.append(");")
            parts.append("\n".join(lines))
    return "\n\n".join(parts)
