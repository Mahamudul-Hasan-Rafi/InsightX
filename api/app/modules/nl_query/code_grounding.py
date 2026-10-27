"""
app/modules/nl_query/code_grounding.py
───────────────────────────────────────
Tell the SQL model what a CODE COLUMN's values actually are.

THE GAP
───────
The model sees the schema and never the data. Asked "how many sick leave
applications in April?", it must write

    WHERE PYLEVAPR.PYLEVTYP = ???

and no amount of reasoning over column names reaches a code literal. So it
invents one — a query that parses, runs, returns zero rows, and is reported as
"there were no sick leave applications".

Worse, the labels actively mislead. ORBHRM's LV domain contains

    003  MEDICAL LEAVE            <- what this business calls "sick leave"
    004  SICK LEAVE WITH HALF PAY
    005  SICK LEAVE WITHOUT PAY

so anything that picks a "best matching" value by text lands on 004 or 005 and
is confidently wrong. That is precisely why a SMALL domain is rendered in FULL
rather than filtered to the question's terms: the model sees all sixteen and can
reason, and the curated binding (glossary_terms.resolves_to, not yet wired) is
what will settle a case where the organisation's vocabulary and the data's
disagree. Filtering the value list would have dropped the correct answer here.

SELECTION IS STRUCTURAL, NOT SEMANTIC — A MEASURED DECISION
───────────────────────────────────────────────────────────
The obvious design is a vector search over the 76 embedded domains. It was
measured first and it does not work:

    "how many sick leave applications ..."   Leave Code  0.2386   <- CORRECT
    "late arrivals by division name ..."     Leave Code  0.3236   <- WRONG
    "how many holidays in March ..."         Leave Code  0.1875   <- irrelevant

A wrong hit outscores a correct one, so no absolute floor separates them — the
similarity tracks the question's wording, not the domain's relevance. A naming
trap in the same data compounds it: discriminator 'DV' is labelled "Department
Names" while "Division or Department" is a DIFFERENT discriminator, 'GR'. Ranking
on domain_label would answer a division question with the wrong domain even if
the scale behaved.

The join graph already carries the answer exactly. table_relationships.
join_condition (migration 0015) stores the composite condition for a
discriminated lookup, discriminator literal included:

    ORBHRM."PYCODMAS"."PYHDRCDE" || ORBHRM."PYCODMAS"."PYSOFCDE"
        = ORBHRM."PYEMPMAS"."PYDIVCDE"
      AND ORBHRM."PYCODMAS"."PYHDRCDE" = 'DV'

which IS a deterministic (referencing column -> code domain) mapping. Given the
tables retrieval already chose, the reachable domains follow with no model, no
embedding, and no threshold to tune.

REACHABLE IS NOT RELEVANT — WHY THERE IS A SECOND GATE
──────────────────────────────────────────────────────
Structural reachability alone was built and smoke-tested, and it injected noise
on most questions. "How many sick leave applications in April 2023?" selected
PYATNYER somewhere in its twelve tables and therefore grounded three domains —
GR, DV and DG — every one irrelevant to leave, none able to offer a literal, for
~500 characters of instruction the model had no use for. Meanwhile the domain it
needed could not appear at all (see COVERAGE below).

So a domain must also be RELEVANT: some term of the question has to appear in
the domain's own label, in one of its value labels, or in the referencing
column's annotation. That gate is what distinguishes "the question names a
value, so a literal is needed" from "this column happens to be a code".

    "sick leave applications"   -> LV matches on 'sick'/'leave'   -> ground it
    "employees with designation"-> nothing matches CT's values     -> skip
    "holidays in March"         -> nothing matches anything        -> skip

The large-domain path deliberately does NOT fall back to rendering the join
idiom on its own: build_sql_prompt already renders every resolved relationship's
join condition, so that would duplicate prompt content the model has anyway.

reference_format IS THE CORRECTNESS-CRITICAL FIELD
──────────────────────────────────────────────────
m3_code_lookup_sources.reference_format says how OTHER tables store a reference:
'concatenated' means the child column holds discriminator || code ('LV003'),
'code_only' the bare code ('003'). Rendering the wrong one yields valid SQL that
matches nothing and reports zero — the worst failure shape this module can have —
so the literal is composed from that column and never assumed.

COVERAGE IS THE LIMIT TODAY, NOT THE MECHANISM
──────────────────────────────────────────────
Measured on ORBHRM: only SIX table_relationships rows point at a registered
lookup source, all from PYEMPMAS and PYATNYER. PYLEVAPR — the leave-application
table whose PYLEVTYP column motivated this module — has ZERO relationship rows,
so the leave questions ground nothing until that relationship is declared. This
is deliberately not worked around with a semantic fallback: the fallback was
measured above and is unusable, and a guess here becomes a wrong number in a
report. Declaring the relationship is the fix, and it is a data task.

MEASURED ON ORBHRM, AND THE HONEST NUMBER IS +1 CASE
────────────────────────────────────────────────────
Single pass, 20 cases:      60.0% off -> 70.0% on, 3 fixed / 1 broke.
Repeat-3 on the 4 changed:  1 fixed (H17), 0 broke.

So THREE of the four single-pass movements were noise. H13 and H15 "fixed" are
FAIL_ROWS on both arms at 100% stability; H19 "broke" is FAIL_COLUMNS on both
arms at 100% stability, so its single-pass PASS was the fluke rather than the
regression. H17 - "leave applications by division name" - is the one real win,
and it sits at 67% stability on both arms, which is the edge of what a 20-case
set can resolve against the 6.9-point spread in eval/VARIANCE.md.

+1 case is why this stays OFF by default. It is not evidence against the
feature; it is the instrument being unable to resolve the feature.

IT OVER-FIRES, AND THAT IS THE NEXT EXPERIMENT
──────────────────────────────────────────────
Measured: a block was injected on 18 of 20 questions, averaging ~1,400 chars
(~350 tokens), including ones needing no literal at all - "How many employees
joined in 2023?" (640 chars), "How many holidays were there in March 2023?"
(1,029). The cause is is_relevant() accepting a match on the domain label or the
column annotation, and in an HR schema a single common word like "employee"
matches one of those almost by construction.

The VALUE-label match is the strong signal - it is what correctly identifies
"sick leave" as needing a literal. Restricting the gate to value matches alone
is the obvious tightening and is deliberately NOT done here: it would be a
threshold tuned against the same 20 cases used to measure it.

FAIL OPEN, ALWAYS
─────────────────
Every failure path returns "", leaving the prompt exactly as it is today. Off by
default (`settings.code_domain_grounding_enabled`).
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

logger = logging.getLogger(__name__)

# At most this many domains reach the prompt.
_MAX_DOMAINS = 4

# How many referencing columns one domain may claim. Without this, a domain
# reachable from several columns takes every slot and crowds out the domain
# the question actually names.
_MAX_PER_DOMAIN = 2

# A domain at or below this many values has every value listed — which is what
# lets the model write a literal directly, and what preserves the
# MEDICAL-LEAVE-means-sick-leave case that value filtering would destroy.
_FULL_VALUE_LIMIT = 40

# Above the limit, only values matching the question's terms are shown, capped
# here. A long list of near-matches is as useless as none.
_MATCHED_VALUE_LIMIT = 12

# Hard ceiling on the injected block. The DDL is already ~14,300 tokens; this
# must stay a rounding error against it whatever the data does.
_MAX_BLOCK_CHARS = 3_000

# Terms too common to carry relevance. Deliberately small: this filters the
# QUESTION's tokens, and over-filtering would silently stop grounding a
# legitimate question.
_STOPWORDS = {
    "the", "a", "an", "of", "in", "for", "and", "or", "by", "with", "how",
    "many", "show", "list", "what", "which", "who", "their", "there", "was",
    "were", "are", "is", "each", "all", "most", "top", "that", "have", "has",
    "had", "did", "do", "per", "on", "at", "to", "me", "from", "give", "count",
    "number", "total",
}


def question_terms(question: str) -> set[str]:
    """Tokens worth matching on — longer than two characters, not a stopword."""
    return {
        w for w in re.findall(r"[a-z0-9]+", (question or "").lower())
        if len(w) > 2 and w not in _STOPWORDS
    }


def extract_discriminator(condition: str, discriminator_column: str) -> Optional[str]:
    """
    Pull the discriminator literal out of a stored join condition.

    Matches only where the column is IMMEDIATELY followed by `= '...'`, which is
    what separates the equality clause from the same column's appearance in the
    concatenation on the left:

        "PYHDRCDE" || "PYSOFCDE" = ... AND "PYHDRCDE" = 'DV'
         ^ no match (followed by ||)         ^ matches -> 'DV'

    Returns None rather than guessing when no discriminator is carried — an
    ordinary FK is a normal shape here, not an error.
    """
    if not condition or not discriminator_column:
        return None
    pattern = re.compile(
        r'"?' + re.escape(discriminator_column) + r'"?\s*=\s*\'([^\']+)\'',
        re.IGNORECASE,
    )
    found = pattern.search(condition)
    return found.group(1) if found else None


def reference_literal(
    discriminator_value: str, code: str, reference_format: str
) -> str:
    """
    The literal a REFERENCING column actually stores for this code.

    'concatenated' -> discriminator || code  ('LV' + '003' = 'LV003')
    'code_only'    -> the bare code          ('003')

    Backwards, this yields SQL that parses, runs, and silently returns nothing.
    """
    if (reference_format or "").lower() == "code_only":
        return code
    return f"{discriminator_value}{code}"


def _values_of(raw: Any) -> list[dict]:
    """values_json as a list of {code,label}; [] for anything unexpected."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return []
    return [v for v in raw if isinstance(v, dict)] if isinstance(raw, list) else []


def _term_variants(term: str) -> tuple[str, ...]:
    """
    A question term plus its singular form, for substring matching.

    The match below is CONTAINMENT of the term in the stored text, and that
    direction is asymmetric: a singular term finds a plural label
    ("executive" in "executives") but a plural term can never find a singular
    one ("executives" in "executive" is False). English puts the plural on the
    side we search WITH and the singular on the side we search IN — questions
    read "who are the executives?" while PYCODMAS stores EXECUTIVE, OFFICER,
    SUPPORT STAFF — so without this the whole plural-question class silently
    missed. Measured 2026-10-22: "Who are the executives?" grounded 0 domains
    with CT structurally reachable and holding the literal EXECUTIVE.

    Deliberately just the two regular English suffixes, not a stemmer: the
    suffix rule is a property of the language, so it cannot be tuned toward any
    particular case, and there is no stemmer in this dependency set to add one.
    Trimming never goes below three characters, so a short term cannot decay
    into a fragment that matches everything.
    """
    if term.endswith("es") and len(term) >= 5 and term[-3] in "sxzho":
        # -es only follows a sibilant or -o (classes, boxes, matches, heroes).
        # Without that restriction "status" also yielded "statu" and
        # "executives" also yielded "executiv" — fragments that match nothing
        # the full variant misses, but that can match an unrelated longer word.
        return (term, term[:-2])
    if term.endswith("s") and not term.endswith("ss") and len(term) >= 4:
        return (term, term[:-1])
    return (term,)


def is_relevant(
    terms: set[str], domain_label: str, column_annotation: str, values: list[dict]
) -> bool:
    """
    Does the question actually reach this domain?

    True when any question term appears in the domain's label, in the
    referencing column's annotation, or in any value label. Matching the VALUES
    is the important one — it is what recognises that a question naming "sick
    leave" needs a leave-code literal, while one asking for a designation only
    needs the label and no literal at all.

    Singular/plural variants (`_term_variants`) apply to the VALUE labels ONLY,
    not to the domain label or the column annotation. That split is deliberate
    and was measured, not assumed:

      * On the VALUE channel the variants fix a real miss. "Who are the
        executives?" names a value — CT stores EXECUTIVE — and naming a value
        is exactly the signal that the model needs a literal. Measured
        2026-10-22: 0 domains before, CT grounded after.
      * On the label/annotation channel they make a defect this module's own
        docstring already records strictly worse. "employees" is in nearly
        every question against an HR schema, and depluralising it matches the
        label or annotation of every employee-referencing domain by
        construction. Measured on the same pass: "How many employees joined in
        2023?" — a question needing no literal at all — went from one grounded
        domain (777 chars) to four (1,807).

    So the broader match is applied where it discriminates and withheld where
    it only adds volume. This does not touch the separate question of whether
    the label/annotation channel should exist at all; see IT OVER-FIRES in the
    module docstring, which still stands and is still unmeasured.
    """
    if not terms:
        return False
    headings = [(domain_label or "").lower(), (column_annotation or "").lower()]
    if any(t in h for t in terms for h in headings if h):
        return True
    value_labels = [str(v.get("label", "")).lower() for v in values]
    return any(
        variant in h
        for t in terms
        for variant in _term_variants(t)
        for h in value_labels
        if h
    )


async def select_domains(
    *,
    datasource_id:   str,
    schema_name:     str,
    tenant_id:       str,
    question:        str,
    selected_tables: list[str],
    db:              AsyncSession,
) -> list[dict[str, Any]]:
    """
    Code domains that are BOTH structurally reachable from `selected_tables` and
    relevant to `question`, as (referencing column -> domain) facts.

    Only `label_status = 'approved'` domains are returned. The migration is
    explicit that an LLM-proposed label must never reach the prompt before a
    human approves it, because it feeds a hard constraint into generation and a
    wrong label is worse than an absent one. Measured on ORBHRM: 73 approved,
    1 proposed, 2 rejected.
    """
    terms = question_terms(question)
    if not selected_tables or not terms:
        return []

    names = [t.upper() for t in selected_tables]
    try:
        rows = (await db.execute(
            text("""
                SELECT tr.from_table, tr.from_column,
                       tr.join_condition,
                       d.domain_label, d.discriminator_column,
                       d.discriminator_value, d.code_column, d.label_column,
                       d.join_idiom, d.value_count, d.values_json,
                       d.table_name AS lookup_table,
                       s.reference_format,
                       coalesce(ca.annotation, '') AS column_annotation
                FROM table_relationships tr
                JOIN m3_code_lookup_sources s
                  ON  s.datasource_id = tr.datasource_id
                  AND s.tenant_id     = tr.tenant_id
                  AND s.schema_name   = tr.schema_name
                  AND UPPER(s.table_name) = UPPER(tr.to_table)
                JOIN m3_code_domains d
                  ON  d.source_id = s.id
                LEFT JOIN column_annotations ca
                  ON  ca.datasource_id = tr.datasource_id
                  AND ca.tenant_id     = tr.tenant_id
                  AND ca.schema_name   = tr.schema_name
                  AND UPPER(ca.table_name)  = UPPER(tr.from_table)
                  AND UPPER(ca.column_name) = UPPER(tr.from_column)
                WHERE tr.datasource_id = CAST(:ds AS uuid)
                  AND tr.tenant_id   = :tid
                  AND tr.schema_name = :schema
                  AND UPPER(tr.from_table) = ANY(:names)
                  AND d.label_status = 'approved'
                  -- Discriminator-keyed matching below is CATEGORY semantics;
                  -- hierarchy groups (0026) reuse the columns with a different
                  -- meaning (parent column / parent code) and are excluded.
                  AND d.domain_kind = 'category'
                ORDER BY d.value_count ASC, tr.from_table, tr.from_column
            """),
            {"ds": str(uuid.UUID(datasource_id)), "tid": tenant_id,
             "schema": schema_name, "names": names},
        )).mappings().all()
    except Exception as exc:
        # Fail OPEN. These tables are created by migration 0019, and a database
        # that has not run it must cost nothing.
        logger.warning("Code-domain grounding skipped (%s).", exc)
        return []

    # One relationship row joins to EVERY domain of its lookup table — PYCODMAS
    # holds 76 — so the discriminator in the condition is what narrows it to the
    # one domain this column really references. A row carrying none cannot be
    # resolved and is dropped rather than guessed.
    # ── Which candidates survive the cap — MEASURED 2026-10-23 ──────────────
    # The SQL orders by value_count ASC, which on its own starves exactly the
    # domains a specific question needs. "How many employees are in the
    # ADMINISTRATION division?" selected FD(4) and GR(48) three times over, and
    # never reached DV(376) — the division domain, whose values literally
    # contain '001=ADMINISTRATION'. The answer was unreachable.
    #
    # Two independent causes, fixed together:
    #
    #   1. A domain whose own VALUES match the question is ranked ahead of one
    #      matching only its label or the column annotation. The module already
    #      calls the value match "the strong signal"; it just never ordered by
    #      it. Within each tier the original value_count ASC is kept, so the
    #      cheap full-list rendering still wins ties.
    #
    #   2. `seen` is keyed on (table, column), so ONE domain reached through
    #      three referencing columns consumed three of the four slots. The cap
    #      is per-domain as well now, which is what _MAX_DOMAINS always read as.
    rows = sorted(rows, key=lambda r: domain_rank(r, terms))

    picked: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    per_domain: dict[str, int] = {}
    for r in rows:
        wanted = extract_discriminator(
            r["join_condition"] or "", r["discriminator_column"]
        )
        if not wanted or wanted.upper() != (r["discriminator_value"] or "").upper():
            continue
        key = (r["from_table"].upper(), r["from_column"].upper())
        if key in seen:
            continue
        domain = (r["discriminator_value"] or "").upper()
        if per_domain.get(domain, 0) >= _MAX_PER_DOMAIN:
            continue

        values = _values_of(r["values_json"])
        if not is_relevant(terms, r["domain_label"], r["column_annotation"], values):
            continue

        seen.add(key)
        per_domain[domain] = per_domain.get(domain, 0) + 1
        entry = dict(r)
        entry["values"] = values
        picked.append(entry)
        if len(picked) >= _MAX_DOMAINS:
            break
    return picked


def domain_rank(row: dict[str, Any], terms: set[str]) -> tuple:
    """Sort key for one candidate domain. Lower sorts first.

    MEASURED 2026-10-23. The query orders by value_count ASC, and the picker
    kept the first _MAX_DOMAINS. That makes SIZE the relevance signal, which it
    is not — it is a COST signal, and it ranks the most informative domain last.

    "How many employees are in the ADMINISTRATION division?" against ORBHRM:

        FD   4 values   'HEAD OF DIVISION'        matches 1 term
        GR  48 values   'MARKETING DIVISION'      matches 1 term
        BN 111 values                             matches 0 terms
        DV 376 values   'ADMINISTRATION' EXACTLY  matches 2 terms  <- the answer

    DV sorted last and was cut, so the model joined GR (grade) instead, found
    no ADMINISTRATION there, and reported 0 employees as fact.

    Ranked by match QUALITY instead:
      1. a value label equal to a question term — the strongest evidence a
         literal is needed, and what distinguishes the domain the question
         names from one that merely shares a common word
      2. how many distinct question terms appear in the values at all
      3. value_count ASC, kept as the original tiebreak so a small domain
         (rendered in full, no truncation) still wins an otherwise equal race

    MEASURED on eval/datasets/orbhrm_codelookup_golden (15 cases, 13 scoreable;
    domain recall@_MAX_DOMAINS against the domain each golden SQL needs).
    Metadata-only A/B, no generation; three runs, byte-identical every time.

        ERA HR DB    (94 join rules)   old 8/13 -> new 10/13   HL02, HL15 fixed
        HR Database  ( 4 join rules)   old 4/11 -> new  4/11   no change

    Nothing regressed. The second row is the honest limit: ranking can only
    reorder domains that are REACHABLE, and reachability comes from
    table_relationships.join_condition. Where that is thin the ranking cannot
    help, which is why coverage is the prerequisite and this is the refinement.

    Still missed on ERA HR DB, and not a ranking problem:
      HL07  "how many employees currently?" selects NO domain — is_relevant
            matches nothing against ST's values ('ACTIVE'...). A gate problem.
      HL13  "which division has the most employees?" names no VALUE, only the
            generic word 'division', which GR's values contain too. Compare
            HL15, which names 'Software Operations' and now resolves. Value
            matching cannot disambiguate a question that names no value; that
            needs the referencing column's own name, and is_relevant already
            over-fires on column annotations (18 of 20 questions, measured).
    """
    labels = [str(v.get("label", "")).lower() for v in _values_of(row.get("values_json"))]
    exact = any(label in terms for label in labels)
    matched = sum(1 for t in terms if any(t in label for label in labels))
    return (not exact, -matched, row.get("value_count") or 0)


def _render_domain(d: dict[str, Any], terms: set[str]) -> str:
    """
    One domain as prompt text.

    small (<= _FULL_VALUE_LIMIT) -> EVERY value, so the model can filter the
        referencing column directly and needs no join. Unfiltered on purpose:
        see the MEDICAL LEAVE note in the module docstring.
    large -> only the values whose label matches a question term, because the
        full list cannot be shown and a truncated one reads as complete.

    The join idiom is rendered with the REFERENCING COLUMN substituted for its
    `<referencing column>` placeholder — unsubstituted, the model was being
    shown a literal placeholder.
    """
    fq = f"{d['from_table']}.{d['from_column']}"
    label = d["domain_label"] or f"{d['discriminator_value']} codes"
    out = [
        f"{fq}  ->  \"{label}\"  "
        f"({d['lookup_table']} where {d['discriminator_column']} "
        f"= '{d['discriminator_value']}')"
    ]

    values = d.get("values") or []
    if d["value_count"] <= _FULL_VALUE_LIMIT:
        shown, complete = values, True
    else:
        shown = [
            v for v in values
            if any(t in str(v.get("label", "")).lower() for t in terms)
        ][:_MATCHED_VALUE_LIMIT]
        complete = False

    if shown:
        pairs = "; ".join(
            f"{reference_literal(d['discriminator_value'], v.get('code', ''), d['reference_format'])}"
            f"={v.get('label', '')}"
            for v in shown
        )
        if complete:
            out.append(f"    all {d['value_count']} values — compare {fq} to one of:")
        else:
            out.append(
                f"    matching values ({len(shown)} of {d['value_count']}) — "
                f"compare {fq} to one of:"
            )
        out.append(f"    {pairs}")

    idiom = d.get("join_idiom") or ""
    if idiom:
        out.append(f"    for the readable label: {idiom.replace('<referencing column>', fq)}")
        out.append(f"    label column: {d['lookup_table']}.{d['label_column']}")
    return "\n".join(out)


def build_grounding_block(domains: list[dict[str, Any]], question: str) -> str:
    """
    The prompt block, or "" when there is nothing to say. Empty is the common
    case and must stay cheap.
    """
    if not domains:
        return ""
    terms = question_terms(question)

    body: list[str] = []
    for d in domains:
        chunk = _render_domain(d, terms)
        # Stop at the ceiling rather than truncating a domain mid-list, which
        # would reintroduce the "looks complete, isn't" hazard.
        if sum(len(b) for b in body) + len(chunk) > _MAX_BLOCK_CHARS:
            logger.info("Code-domain block capped at %d of %d domain(s).",
                        len(body), len(domains))
            break
        body.append(chunk)

    if not body:
        return ""
    return "\n\n".join([
        "-- CODE VALUES -----------------------------------------------------",
        "These columns store CODES, not readable text. Compare them to the "
        "literals given below — do not invent a code, and do not compare the "
        "column itself to a label string.",
        *body,
        "-- END CODE VALUES -------------------------------------------------",
    ])


async def grounding_for_question(
    *,
    datasource_id:   str,
    schema_name:     str,
    tenant_id:       str,
    question:        str,
    selected_tables: list[str],
    db:              AsyncSession,
) -> str:
    """
    The single entry point sql_generator calls. Returns "" when the feature is
    off or nothing is grounded, so the caller needs no branch beyond falsiness.
    """
    if not settings.code_domain_grounding_enabled:
        return ""
    domains = await select_domains(
        datasource_id=datasource_id, schema_name=schema_name,
        tenant_id=tenant_id, question=question,
        selected_tables=selected_tables, db=db,
    )
    block = build_grounding_block(domains, question)
    if block:
        logger.info(
            "Code-domain grounding: %d domain(s), %d chars, for: %.60s",
            len(domains), len(block), question,
        )
    return block
