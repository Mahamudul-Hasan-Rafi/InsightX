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
        label = (v.get("label") or "").lower()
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
    labels = [v.get("label") or "" for v in values]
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
            lines.append("VALUES (code = label): " + "; ".join(
                f"{v['code']} = {v.get('label') or ''}" for v in shown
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
