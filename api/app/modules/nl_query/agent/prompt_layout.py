"""
app/modules/nl_query/agent/prompt_layout.py
────────────────────────────────────────────
Section registry for the SQL-generation prompt.

WHY THIS EXISTS
───────────────
The ORDER of prompt sections measurably changes what the model produces, and
until now the order was implicit — spread across five f-string templates in
`context_builder.build_sql_prompt` plus four prepends and four appends in
`sql_generator`. There was no way to try a different order without forking the
builder.

Measured here on 2026-10-19, and the reason this module exists: the rule
"approved means PYLEVSTS IN ('APR','CLO'), never = 'APR'" (the wrong form
returns 0 rows where the answer is 1,585) sat roughly 6,000 characters into a
9,300-character rules block. The model violated it in 3 of 3 trials. Moving
THE IDENTICAL TEXT to the front of that block produced 3 correct of 3. Nothing
else changed. That is a local replication of the "Lost in the Middle" result
(Liu et al., TACL 2024): accuracy peaks at the beginning and end of a context
and sags 15-25 points in the middle, from a U-shaped attention bias.

A layout is therefore only an ORDERED TUPLE OF SECTION NAMES. Content is never
altered by a layout — `v2b`'s short reminder is the single exception and is
assembled from wording already present elsewhere in the prompt.

WHY `legacy` IS NOT IN THE REGISTRY
───────────────────────────────────
It cannot be expressed as a join of sections. The five templates interleave
their blocks with DIFFERENT separators — `"{notes_block}"` with no newline
here, `"{notes_block}\\n"` there, `"{task_focus}QUESTION: ..."` glued with no
separator at all — so any uniform join would differ from today's bytes in
dozens of places.

Rather than reproduce that by hand and hope, `legacy` keeps running the
EXISTING template code path untouched. Byte-identity is then true by
construction instead of by a fixture that might be wrong. The registry governs
only the v2 layouts. This describes the 2026-10-19 order experiment.
On 2026-10-24, explicit dialect/core-rule corrections intentionally changed
legacy content too; the historical fixtures are retained without regeneration.
`context_v3` is the current default: stable system instructions are a separate
chat message and datasource guidance is assembled under one umbrella. It is
a content-and-order repair, not an order-only experimental arm.

A SECOND RULES BLOCK EXISTS
───────────────────────────
`CORE_RULES` (the numbered "RULES — follow these exactly" list, engine-level)
and `DATASOURCE_RULES` (the curated per-datasource dialect, Alembic 0025) are
DIFFERENT blocks that happen to sit next to each other. Collapsing them would
silently drop one.
"""
from __future__ import annotations

from typing import Mapping

# ── Canonical section names ──────────────────────────────────────────────────
ROLE_TASK        = "role_task"          # who the model is + what to produce
DIALECT          = "dialect"            # engine syntax notes (+ datasource addendum)
SCHEMA           = "schema"             # selected tables' DDL
JOINS            = "joins"              # join relationships
CORE_RULES       = "core_rules"         # the numbered engine-level RULES list
DATASOURCE_RULES = "datasource_rules"   # curated per-datasource business rules
GROUNDING        = "grounding"          # code-domain value grounding
GLOSSARY         = "glossary"           # user-attached business terms
EXAMPLES         = "examples"           # verified question -> SQL demonstrations
MISTAKES         = "known_mistakes"     # negative demonstrations
HISTORY          = "history"            # conversation history
TASK_FOCUS       = "task_focus"         # question-triggered measure hint
QUESTION         = "question"           # the current question + output contract
RETRY            = "retry"              # syntax / empty-result / exec / critic feedback
REMINDER         = "final_reminder"     # short recap, v2b only

# Every section a layout may place. Used to reject typos loudly.
ALL_SECTIONS = frozenset({
    ROLE_TASK, DIALECT, SCHEMA, JOINS, CORE_RULES, DATASOURCE_RULES,
    GROUNDING, GLOSSARY, EXAMPLES, MISTAKES, HISTORY, TASK_FOCUS,
    QUESTION, RETRY, REMINDER,
})

LEGACY = "legacy"

LAYOUTS: Mapping[str, tuple[str, ...]] = {
    "context_v3": (ROLE_TASK, DIALECT, CORE_RULES, DATASOURCE_RULES,
                   SCHEMA, JOINS, GROUNDING, GLOSSARY, EXAMPLES, MISTAKES,
                   HISTORY, TASK_FOCUS, QUESTION, RETRY),
    # v2a — instructions first, bulk reference data in the middle, the things
    # that must be obeyed nearest the question, retry last.
    #
    # Rationale, in order of confidence:
    #   * ROLE_TASK/DIALECT/CORE_RULES first: static across every request for a
    #     datasource, so they form a stable PREFIX. OpenRouter bills cached
    #     input at a discount and today's layout starts with the four most
    #     question-specific blocks, which truncates the cacheable prefix to
    #     almost nothing. This is a cost and latency win independent of
    #     accuracy.
    #   * EXAMPLES/MISTAKES after SCHEMA: a demonstration is interpretable only
    #     once the tables it names are known. Today they are read first, before
    #     the model has seen the role, the task or the schema.
    #   * DATASOURCE_RULES immediately before HISTORY/QUESTION: the recency end
    #     of the U-curve, and the measured v7 -> v8 result says proximity to the
    #     end is what made that block obeyed.
    "v2a": (ROLE_TASK, DIALECT, CORE_RULES, SCHEMA, JOINS, GROUNDING, GLOSSARY,
            EXAMPLES, MISTAKES, DATASOURCE_RULES, HISTORY, TASK_FOCUS,
            QUESTION, RETRY),

    # v2b — v2a plus a short closing reminder AFTER the question and retry
    # text, so the key instructions occupy BOTH ends of the context rather
    # than one ("sandwich" placement).
    "v2b": (ROLE_TASK, DIALECT, CORE_RULES, SCHEMA, JOINS, GROUNDING, GLOSSARY,
            EXAMPLES, MISTAKES, DATASOURCE_RULES, HISTORY, TASK_FOCUS,
            QUESTION, RETRY, REMINDER),

    # v2c — examples BEFORE the schema, everything else as v2a. Isolates one
    # variable against v2a: demonstrations early (nearer the instructions) vs
    # late (nearer the question). Without this pair, a v2a win cannot be
    # attributed to example placement rather than to the other moves.
    "v2c": (ROLE_TASK, DIALECT, CORE_RULES, EXAMPLES, SCHEMA, JOINS, GROUNDING,
            GLOSSARY, MISTAKES, DATASOURCE_RULES, HISTORY, TASK_FOCUS,
            QUESTION, RETRY),
}

# Layouts this module can assemble. `legacy` is handled by the old code path
# and is deliberately absent from LAYOUTS.
KNOWN_LAYOUTS = frozenset({LEGACY}) | frozenset(LAYOUTS)


def assemble(sections: Mapping[str, str], layout: str) -> str:
    """
    Join the non-empty sections in the order `layout` defines.

    Empty sections are skipped, so a datasource with no curated rules and no
    examples produces no stray headings.

    Fails LOUD on an unknown layout, and on any section the layout does not
    place. Silently dropping a section would mean losing content from the
    prompt with no error and no log line — the single worst failure mode
    available to this module, because the result is a plausible answer built
    from less context than intended.
    """
    if layout == LEGACY:
        raise ValueError(
            "assemble() cannot render the 'legacy' layout — it is produced by "
            "the original template path in build_sql_prompt. See this module's "
            "docstring."
        )
    try:
        order = LAYOUTS[layout]
    except KeyError:
        raise ValueError(
            f"Unknown prompt layout {layout!r}. Known: {sorted(KNOWN_LAYOUTS)}"
        ) from None

    # Order matters: an unknown NAME is reported first. A typo'd section would
    # otherwise surface as "the layout does not place it", sending the reader
    # to edit the layout rather than fix the spelling.
    unknown = set(sections) - ALL_SECTIONS
    if unknown:
        raise ValueError(f"Unknown section name(s): {sorted(unknown)}")
    unplaced = {k for k, v in sections.items() if v} - set(order)
    if unplaced:
        raise ValueError(
            f"Layout {layout!r} does not place non-empty section(s): "
            f"{sorted(unplaced)}. Add them to the layout or stop rendering them."
        )

    return "\n\n".join(sections[name].strip("\n")
                       for name in order if sections.get(name, "").strip())


def build_reminder(db_flavor: str) -> str:
    """
    The v2b closing reminder.

    Deliberately short (the recency slot is valuable and a long block wastes
    it) and built only from instructions already stated above — a new rule
    here would change CONTENT, confounding an experiment that is supposed to
    vary only ORDER.
    """
    return (
        "### BEFORE YOU ANSWER\n"
        "- Answer exactly the QUESTION above; return only the columns it asks for.\n"
        "- Apply every DATASOURCE RULE that bears on the question.\n"
        "- Use only the tables and columns listed in the schema above.\n"
        f"- Output: one {db_flavor} SQL statement, nothing else."
    )
