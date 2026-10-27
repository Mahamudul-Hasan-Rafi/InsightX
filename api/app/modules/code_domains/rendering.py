"""
app/modules/code_domains/rendering.py
─────────────────────────────────────
PURE text builders for value grounding — no I/O, fully unit-testable.

Three outputs, each with a different reader:

  build_domain_document()   -> the text EMBEDDED per domain (read by the
                               embedding model; decides retrieval)
  render_code_domain_block()-> the "### CODE DOMAINS" block in the SQL prompt
                               (read by the SQL model; decides the codes used)
  render_resolved_terms_block() -> the "### RESOLVED BUSINESS TERMS" block
                               (a hard constraint, read by the SQL model AND
                               checked deterministically by the critic)

THE SIZE RULE (measured on ORBHRM, do not skip it)
──────────────────────────────────────────────────
64 of 76 PYCODMAS domains have ≤40 values and together total only 569 rows,
so those are injected in full. The other 12 are large (`IN` 5,881 values,
`CM` 1,647, `DG` 809, ...); injecting `IN` alone would blow the prompt. For
those, only values whose label contains a question token are injected (capped),
plus a note telling the model to filter by label instead of guessing codes.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# ≤ this many values -> inject the whole domain.
FULL_DOMAIN_MAX_VALUES = 40
# > FULL_DOMAIN_MAX_VALUES -> inject at most this many token-matched values.
LARGE_DOMAIN_MATCH_CAP = 25
# The embedding document lists at most this many labels. Large domains beyond
# this are represented by a sample: the document's job is to make "sick leave"
# retrieve the LEAVE domain, which the first labels already do, not to embed
# 5,881 institution names into one vector (which would dilute it to noise).
DOC_MAX_LABELS = 120

# Minimal English stopword list for label matching. Deliberately small: a
# missed stopword only costs a few extra matched values (additive), while an
# over-eager list could drop the one business word that matters.
_STOPWORDS = frozenset("""
a an and any are as at be by can did do does each every for from had has have
how in is it its list many me much my of on or per show that the their them
there these this those to total was were what when where which who whom whose
why will with all employee employees number count give find get tell
""".split())

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")


def question_tokens(question: str) -> list[str]:
    """
    Content tokens used to filter large domains: lower-cased, ≥3 chars, not a
    stopword, with a trailing plural 's'/'es' folded so "leaves" matches the
    label "ANNUAL LEAVE". Order-preserving and de-duplicated.
    """
    out: list[str] = []
    seen: set[str] = set()
    for raw in _TOKEN_RE.findall(question or ""):
        tok = raw.lower()
        if len(tok) < 3 or tok in _STOPWORDS or tok.isdigit():
            continue
        # Fold simple plurals. "leaves" -> "leave", "categories" -> "categori"
        # would be wrong, so only strip a bare trailing "s" (not "ies"/"ss").
        if tok.endswith("s") and not tok.endswith(("ss", "ies")) and len(tok) > 3:
            tok = tok[:-1]
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def select_values_for_prompt(
    values: list[dict[str, str]],
    question: str,
    always_include_codes: Iterable[str] = (),
) -> tuple[list[dict[str, str]], bool]:
    """
    Apply the size rule. Returns (values_to_show, is_partial).

    `always_include_codes` are codes a resolved business term pinned — they are
    shown even when the domain is large and no question token matches them,
    because a hard constraint whose code the model cannot see is useless.
    """
    pinned = {str(c).strip() for c in always_include_codes}
    if len(values) <= FULL_DOMAIN_MAX_VALUES:
        return list(values), False

    tokens = question_tokens(question)
    matched: list[dict[str, str]] = []
    for v in values:
        # A row annotation's note (0026) is matched too — it holds the words
        # the organisation actually uses for the code.
        label = ((v.get("label") or "") + " " + (v.get("note") or "")).lower()
        if v.get("code") in pinned or any(t in label for t in tokens):
            matched.append(v)
    # Pinned codes first so the cap can never drop them.
    matched.sort(key=lambda v: 0 if v.get("code") in pinned else 1)
    return matched[:LARGE_DOMAIN_MATCH_CAP], True


def join_idiom(
    table: str,
    discriminator_column: str,
    discriminator_value: str,
    code_column: str,
    reference_format: str,
) -> str:
    """
    The join a referencing column needs to decode a code from this domain.

    concatenated (ORBHRM): referencing columns store discriminator||code, so
      PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = <referencing column>
      AND PYCODMAS.PYHDRCDE = 'LV'
    code_only: referencing columns store the bare code.

    The discriminator predicate is ALWAYS part of the idiom: omitting it is
    exactly how case 18 joined the absence-reason domain instead of the
    employee-category domain (both have a code '001').
    """
    v = _sql_literal(discriminator_value)
    if reference_format == "code_only":
        return (f"{table}.{code_column} = <referencing column> "
                f"AND {table}.{discriminator_column} = {v}")
    return (f"{table}.{discriminator_column} || {table}.{code_column} = <referencing column> "
            f"AND {table}.{discriminator_column} = {v}")


def stored_reference(discriminator_value: str, code: str, reference_format: str) -> str:
    """What a referencing column actually contains for this code ('LV003' or '003')."""
    return code if reference_format == "code_only" else f"{discriminator_value}{code}"


def domain_heading(discriminator_column: str, discriminator_value: str, approved_label: str | None) -> str:
    """
    Only an APPROVED label is ever used. An unapproved LLM proposal is never
    shown — the label steers which domain the model trusts, and a wrong label
    is worse than an honest "unlabelled".
    """
    if approved_label:
        return approved_label
    return f"{discriminator_column}={discriminator_value} (unlabelled)"


def build_domain_document(
    *,
    table: str,
    discriminator_column: str,
    discriminator_value: str,
    code_column: str,
    label_column: str,
    reference_format: str,
    approved_label: str | None,
    values: list[dict[str, str]],
) -> str:
    """The exact text embedded for one domain (plan §B1 format)."""
    # Notes (0026 row annotations) join their label so a domain is retrievable
    # by the organisation's own wording. No note -> the label alone, which
    # keeps every pre-0026 document byte-identical (no needless re-embed).
    labels = [
        (v.get("label") or "") + (f" ({v['note']})" if v.get("note") else "")
        for v in values
    ]
    shown = labels[:DOC_MAX_LABELS]
    more = "" if len(labels) <= DOC_MAX_LABELS else f", ... ({len(labels) - DOC_MAX_LABELS} more)"
    return "\n".join([
        f"CODE DOMAIN: {domain_heading(discriminator_column, discriminator_value, approved_label)}",
        f"TABLE: {table}   DISCRIMINATOR: {discriminator_column} = {_sql_literal(discriminator_value)}",
        f"JOIN: {join_idiom(table, discriminator_column, discriminator_value, code_column, reference_format)}",
        f"LABEL COLUMN: {label_column}",
        f"VALUES ({len(labels)}): " + ", ".join(shown) + more,
    ])


def render_code_domain_block(
    domains: list[dict[str, Any]],
    question: str,
    schema_name: str,
) -> str:
    """
    Render the prompt block for the retrieved domains.

    Each `domains` entry: table, discriminator_column, discriminator_value,
    code_column, label_column, reference_format, domain_label (approved or
    None), values (list of {code, label}), pinned_codes (optional).
    Returns "" for no domains, so the prompt is unchanged.
    """
    if not domains:
        return ""
    lines = [
        "### CODE DOMAINS — real lookup values relevant to this question",
        "-- Use ONLY codes listed here; never invent a code. Always include the",
        "-- discriminator predicate in the join — codes repeat across domains.",
    ]
    for d in domains:
        fmt = d.get("reference_format") or "concatenated"
        values = d.get("values") or []
        shown, partial = select_values_for_prompt(values, question, d.get("pinned_codes") or ())
        lines.append("")
        lines.append(
            f"CODE DOMAIN: {domain_heading(d['discriminator_column'], d['discriminator_value'], d.get('domain_label'))}"
            f"   [{schema_name}.{d['table']}, {len(values)} values]"
        )
        lines.append("JOIN: " + join_idiom(
            d["table"], d["discriminator_column"], d["discriminator_value"], d["code_column"], fmt,
        ))
        example = stored_reference(d["discriminator_value"], shown[0]["code"], fmt) if shown else None
        if fmt == "concatenated" and example:
            lines.append(f"-- Referencing columns store {d['discriminator_column']}||code, e.g. '{example}'.")
        if partial:
            lines.append(
                f"-- (domain has {len(values)} values — only label matches shown; filter with "
                f"UPPER({d['table']}.{d['label_column']}) LIKE '%...%' rather than guessing codes)"
            )
        if shown:
            # A value's `note` is the annotation of its source row (0026) —
            # rendered inline so the model reads the steward's meaning right
            # next to the code it explains.
            lines.append("VALUES (code = label): " + "; ".join(
                f"{v['code']} = {v.get('label') or ''}" + (f" [{v['note']}]" if v.get("note") else "")
                for v in shown
            ))
        else:
            lines.append("VALUES: (no label matched the question)")
    return "\n".join(lines) + "\n"


def render_resolved_terms_block(terms: list[dict[str, Any]], schema_name: str) -> str:
    """
    Render the hard-constraint block for glossary terms bound to codes.

    Each entry: keyword, table, discriminator, discriminator_value,
    code_column, codes, note, reference_format.
    """
    if not terms:
        return ""
    lines = [
        "### RESOLVED BUSINESS TERMS — use these exact codes",
        "-- Organisation-specific meanings confirmed by a human. They OVERRIDE any",
        "-- code whose label merely looks similar.",
    ]
    for t in terms:
        codes = ", ".join(_sql_literal(c) for c in t["codes"])
        fmt = t.get("reference_format") or "concatenated"
        lines.append(
            f"\"{t['keyword']}\" -> {schema_name}.{t['table']} "
            f"{t['discriminator']} = {_sql_literal(t['discriminator_value'])} "
            f"AND {t['code_column']} IN ({codes})"
        )
        if fmt == "concatenated":
            stored = ", ".join(_sql_literal(stored_reference(t["discriminator_value"], c, fmt)) for c in t["codes"])
            lines.append(f"   (referencing columns store {stored})")
        if t.get("note"):
            lines.append(f"   {t['note']}")
    return "\n".join(lines) + "\n"


def _sql_literal(value: Any) -> str:
    """Single-quoted SQL literal with embedded quotes doubled (display only)."""
    return "'" + str(value).replace("'", "''") + "'"


# ─────────────────────────────────────────────────────────────────────────────
# Annotated lookup ROWS (0026) — the structure-free grounding unit
# ─────────────────────────────────────────────────────────────────────────────

# Non-key snapshot columns shown per row, and the per-value cap. A row's job in
# the document is to be FOUND by its meaning; the annotation carries that, the
# other columns only add the identifying words a user might type.
ROW_DOC_MAX_EXTRA_COLUMNS = 8
ROW_DOC_VALUE_MAX = 60
# A fingerprint key is the whole row; only this many of its columns are shown
# as "the key" in the prompt (the rest add nothing the model can join on).
ROW_KEY_DISPLAY_MAX = 3


def _short(v: Any, limit: int = ROW_DOC_VALUE_MAX) -> str:
    s = "" if v is None else str(v)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def display_key(row_key: dict[str, Any], key_kind: str, code_column: str | None) -> list[tuple[str, Any]]:
    """
    The (column, value) pairs that IDENTIFY a row in prompt text. A real key
    (declared or primary) is shown whole. A fingerprint is the entire row, so
    the declared code column is preferred, else its first few columns.
    """
    items = list((row_key or {}).items())
    if key_kind != "fingerprint":
        return items
    if code_column:
        hit = [(k, v) for k, v in items if k.upper() == code_column.upper()]
        if hit:
            return hit
    return items[:ROW_KEY_DISPLAY_MAX]


def build_row_document(
    *,
    table: str,
    row_key: dict[str, Any],
    key_kind: str,
    code_column: str | None,
    label_column: str | None,
    snapshot: dict[str, Any],
    annotation: str,
    synonyms: list[str] | None,
) -> str:
    """
    The exact text embedded (and lexically indexed) for one annotated row.

    The annotation and synonyms lead, deliberately: they are the human signal
    and the reason the row is indexed at all. Snapshot values follow so a
    question naming the row's own label or code still finds it.
    """
    key = display_key(row_key, key_kind, code_column)
    key_cols = {k.upper() for k, _ in key}
    lines = [
        f"LOOKUP ROW: {table}",
        f"MEANING: {annotation.strip()}",
    ]
    if synonyms:
        lines.append("ALSO CALLED: " + ", ".join(synonyms))
    lines.append("KEY: " + ", ".join(f"{k} = {_short(v)}" for k, v in key))
    label = None
    if label_column:
        label = next((v for k, v in (snapshot or {}).items() if k.upper() == label_column.upper()), None)
        if label:
            lines.append(f"LABEL: {_short(label)}")
    extra = [
        (k, v) for k, v in (snapshot or {}).items()
        if v not in (None, "") and k.upper() not in key_cols
        and not (label_column and k.upper() == label_column.upper())
    ][:ROW_DOC_MAX_EXTRA_COLUMNS]
    if extra:
        lines.append("OTHER VALUES: " + "; ".join(f"{k} = {_short(v)}" for k, v in extra))
    return "\n".join(lines)


def row_join_hint(table: str, source: dict[str, Any], key: list[tuple[str, Any]]) -> str:
    """
    How a referencing table matches this row, as far as the declaration says.

      category + concatenated : <table>.<disc> || <table>.<code> = <referencing column>
      parts (composite key)   : one equality per key column
      otherwise               : the key column(s) equal the referencing column(s)
    """
    disc = source.get("discriminator_column")
    code = source.get("code_column")
    fmt = source.get("reference_format") or "code_only"
    if disc and code and fmt == "concatenated":
        return f"{table}.{disc} || {table}.{code} = <referencing column>"
    cols = [k for k, _ in key]
    if fmt == "parts" or len(cols) > 1:
        return " AND ".join(f"{table}.{c} = <referencing {c}>" for c in cols)
    if code:
        return f"{table}.{code} = <referencing column>"
    return f"{table}.{cols[0]} = <referencing column>" if cols else ""


def render_code_row_block(rows: list[dict[str, Any]], schema_name: str) -> str:
    """
    The "### CODE VALUES" prompt block for retrieved annotated rows, grouped
    per table. Each entry: table, source (declaration view), row_key,
    key_kind, snapshot, annotation, synonyms. Returns "" for no rows, so the
    prompt is byte-identical when nothing matched.
    """
    if not rows:
        return ""
    lines = [
        "### CODE VALUES — annotated lookup rows relevant to this question",
        "-- A data steward wrote each meaning. Use these exact key values; never invent a code.",
    ]
    by_table: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_table.setdefault(r["table"], []).append(r)
    for table, items in by_table.items():
        source = items[0].get("source") or {}
        label_col = source.get("label_column")
        first_key = display_key(items[0]["row_key"], items[0]["key_kind"], source.get("code_column"))
        lines.append("")
        lines.append(f"TABLE {schema_name}.{table}")
        hint = row_join_hint(table, source, first_key)
        if hint:
            lines.append(f"JOIN: {hint}")
        for r in items:
            key = display_key(r["row_key"], r["key_kind"], source.get("code_column"))
            key_txt = ", ".join(f"{k} = {_sql_literal(v) if v is not None else 'NULL'}" for k, v in key)
            label = None
            if label_col:
                label = next((v for k, v in (r.get("snapshot") or {}).items() if k.upper() == label_col.upper()), None)
            entry = f"{key_txt}" + (f"  ({_short(label)})" if label else "")
            lines.append(entry)
            meaning = r["annotation"].strip().replace("\n", " ")
            if r.get("synonyms"):
                meaning += "  [also called: " + ", ".join(r["synonyms"]) + "]"
            lines.append(f"   -- meaning: {meaning}")
    return "\n".join(lines) + "\n"
