"""
eval/curation/few_shot_logic.py
───────────────────────────────
The curated reasoning for the 30 few-shot examples. `build_few_shot.py` joins
this to each case's question, verified SQL and executed result summary.

WHAT GOES IN THE PROMPT, AND WHAT DOES NOT
──────────────────────────────────────────
`nl_query_examples` stores only (question, example_sql). There is no field for
prose, so the reasoning here reaches the model exactly one way: as SQL comments
prepended to the example by the builder. That is deliberate rather than a
workaround — a comment sits beside the clause it explains, so a model copying
the pattern copies the reason with it.

The `logic` text therefore serves two audiences: the model (as a comment
header) and the next engineer (as the record of why this example was chosen).

DAY-LEVEL LEDGER REASONING
──────────────────────────
Six examples teach the attendance ledger, which is the pipeline's weakest area
(attendance 4/8, leave 3/8 in the best-scoring run) and the one place rules
alone measurably failed — the rules describe the clauses and the model still
drops one. Those carry an explicit `ledger` field listing the steps in order,
which the builder renders as a numbered comment block. The steps mirror the
standalone attendance reconstruction the golden references use, so an example
and a reference never disagree about what a "present day" is.

SELECTION AT RUNTIME
────────────────────
Not decided here, because it is already implemented:
`knowledge_base/few_shot.py` pulls a pool of 60 candidates, embeds the
question, ranks by cosine similarity and keeps the top K, falling back to
topic-term overlap when no embedding is available. So selection is
SIMILARITY-based, not intent-category-based. Whether that beats an
intent-category rule is an open question that needs a dev measurement; it is
recorded as an ablation candidate rather than changed on a hunch.
"""
from __future__ import annotations

LEDGER_STEPS = [
    "Build the calendar for the period (one row per date).",
    "Mark each date weekend (PYWKNMAS) or holiday (PYHOLTAB, scoped by company).",
    "A WORKING DAY is a date that is neither.",
    # ST006 was MISSING here and that was a real defect, not a simplification.
    # The curated query rule "Employed during a period / on a day" defines the
    # exit set as ST004 resigned / ST005 terminated / ST006 suspended / ST010
    # on hold, and the rule block sits closer to the question in the prompt than
    # the few-shot block does — so the model followed the rule and these
    # examples taught the opposite. Measured 2026-10-22: the pipeline emitted
    # ST004/005/006/010 while the golden references for H43, H44, H45 and H52
    # use only ST004/005/010, and all four were scored as failures. Whether the
    # REFERENCES or the rule carry the right set is an owner question; what is
    # not in doubt is that an example must not contradict the rule it sits
    # beside.
    "Restrict to each employee's employment window: PYJOINDT to the exit date, "
    "where exit statuses are ST004/ST005/ST006/ST010 dated by PYSTDATE.",
    "Attach the period-correct shift row from PYATTSDL (date BETWEEN "
    "PYSTRDTE AND PYENDDTE, company-scoped, ties broken deterministically).",
    "Reduce PYACSLOG punches to first and last punch per employee per day.",
    "Attach exceptions (ABSENT_APPROVAL_APPLICATION), movements (PYMOVDTL) and "
    "leave coverage (PYLEVAPR / PYLEVDTL) for the same employee-day.",
    "PRESENT = working day AND (a punch exists OR an exception exists).",
    "ABSENT  = working day AND no punch AND no exception AND not on leave.",
    "LATE    = working day AND punched AND no exception AND no movement AND "
    "first punch later than the shift's late-after time.",
]

# case_id -> {logic, ledger?}
LOGIC: dict[str, dict] = {
    # ── employee / organisation ─────────────────────────────────────────────
    "H01": dict(logic=(
        "A filtered LIST, not a current total — so the ST001 current-headcount "
        "default does NOT apply and is deliberately absent. Category is a "
        "concatenated CT code on PYEMPMAS.PYCATCDE. Teaches the boundary of the "
        "headcount rule, which the dialect restricts to 'a current total and "
        "nothing else'.")),
    "H02": dict(logic=(
        "Two lookups on one row. Each dimension needs its OWN PYCODMAS join with "
        "its own domain pinned (DG for designation, DV for division) and "
        "PYCOMCDE='999'; reusing one alias for both silently returns one "
        "dimension's label twice.")),
    "H22": dict(logic=(
        "An anti-join expressed as NOT EXISTS over the provident-fund table "
        "rather than a LEFT JOIN with an IS NULL filter. Teaches that 'has X but "
        "not Y' is an existence question, and that the absence of a row is a "
        "valid answer rather than something to synthesise a value for.")),
    "H25": dict(logic=(
        "Compares a CURRENT value on the master against a HISTORICAL value on a "
        "transaction row. The two must not be conflated: the master always holds "
        "today's designation, so the comparison needs both sides explicitly.")),
    "H27": dict(logic=(
        "Same shape as H25 for grade. Shows the GR domain and, importantly, that "
        "a mismatch query returns few rows — a near-empty result here is the "
        "answer, not a sign the filter is wrong.")),
    "H33": dict(logic=(
        "A straightforward per-employee transaction listing. Included as an easy "
        "anchor so the example set is not exclusively hard multi-CTE SQL; a pool "
        "of only hard examples biases the model toward over-complex answers.")),
    "H34": dict(logic=(
        "THE current-headcount question. Applies PYSTATUS='ST001' with "
        "PYCOMCDE='200' and returns a single scalar. Pairs with H01 to delimit "
        "when the status filter does and does not belong.")),
    "H57": dict(logic=(
        "Opening and closing headcount for a year — a point-in-time reconstruction "
        "from join and exit dates, not a count of current rows. Teaches that "
        "'as at a date' means reconstructing membership, since the master carries "
        "no history.")),
    "H59": dict(logic=(
        "Attrition rate: leavers over average headcount. Shows the denominator "
        "being derived rather than assumed, and the ratio returned alongside its "
        "inputs so a wrong denominator is visible.")),
    "H65": dict(logic=(
        "A company-wide count over a hold table. Teaches scoping a status "
        "question by company without reaching for the employee master.")),

    # ── leave ───────────────────────────────────────────────────────────────
    "H11": dict(logic=(
        "An aggregate over a balance table with no date filter, because a balance "
        "is already a current-state figure. Teaches NOT adding a period filter to "
        "a stock quantity.")),
    "H15": dict(logic=(
        "A percentage computed in one pass with conditional aggregation, and the "
        "cancelled state is CAN. The dialect's warning applies: CAN is "
        "cancellation and is NOT rejection; this schema records no rejected state.")),
    "H16": dict(logic=(
        "Three dimensions decoded on one employee row plus the assigned leave "
        "rule. Shows several domain-pinned PYCODMAS joins coexisting.")),
    "H21": dict(logic=(
        "Approved leave applications per division. Two rules combine: approved is "
        "PYLEVSTS IN ('APR','CLO'), and the division is PYLEVDTL.PYDEPCDE — the "
        "division recorded ON THE LEAVE ROW, a DV code despite the column name. "
        "Joining through the employee master substitutes today's division and "
        "changed a measured answer from 25 groups to 44.")),
    "H32": dict(logic=(
        "Per-leave-type counts split by outcome in one pass with conditional "
        "aggregation, instead of one query per status. Teaches the APR/CLO vs CAN "
        "split and the LV domain decode together.")),
    "H75": dict(logic=(
        "Days on leave for one employee across any leave type, expanding each "
        "application's date range to days. Teaches that a leave row is a RANGE, "
        "so counting rows is not counting days, and that overlapping rows can "
        "double-count a date."), ledger=True),
    "H53": dict(logic=(
        "Most medical leave in a year, via the full day-level ledger. Medical is "
        "LV003 (LV004/LV005 exist but hold no rows). Included despite its length "
        "because it is the only example showing leave categories resolved inside "
        "the ledger rather than counted from application rows."), ledger=True),
    "H28": dict(logic=(
        "Compares a policy's required approval stages against the stages actually "
        "recorded. Teaches aggregating a detail table and comparing it to a "
        "header value, rather than assuming the header is correct.")),

    # ── present / absent ────────────────────────────────────────────────────
    "H18": dict(logic=(
        "Absence applications grouped by employee category. Shows a CT decode on "
        "top of an application count, and that the grouping dimension comes from "
        "the employee master while the measure comes from the application table.")),
    "H74": dict(logic=(
        "How many employees had at least one absence. ABSENT is a DERIVED state, "
        "not a stored flag for recent periods: working day, no punch, no "
        "exception, not on leave. Counting DISTINCT employees, not absence days."),
        ledger=True),

    # ── late / punctuality ──────────────────────────────────────────────────
    "H70": dict(logic=(
        "Late days and total late hours for one employee. LATE needs the "
        "period-correct shift row from PYATTSDL — the same table whose overlapping "
        "validity windows caused a measured wrong answer when the date filter was "
        "omitted. Late hours are first punch minus shift start, only on days that "
        "qualify as late."), ledger=True),
    "H20": dict(logic=(
        "A late-arrival waiver coinciding with approved out-of-station duty. "
        "Teaches the PADDED-CODE join: the two sides store the employee code at "
        "different widths, so SUBSTR alignment is required and a plain equality "
        "matches nothing. Note the result hits the 2,000-row cap — the pattern is "
        "what this example teaches, not the row count.")),
    "H24": dict(logic=(
        "Two unrelated conditions intersected per employee: an LG-domain language "
        "proficiency and a late-arrival count. Each side is aggregated in its own "
        "subquery before being joined, which is the general fix for 'employees who "
        "did both X and Y'."), ledger=True),

    # ── out-of-station duty ─────────────────────────────────────────────────
    "H05": dict(logic=(
        "Approved out-of-station duty applications for one employee. Simple "
        "pattern, included so the movement/duty domain has an easy anchor "
        "alongside H30's aggregate.")),
    "H30": dict(logic=(
        "More than 30 TOTAL days of approved out-of-station duty — a HAVING over "
        "summed date ranges, not a count of applications. Teaches that a "
        "threshold on days requires expanding or differencing ranges first.")),

    # ── attendance calendar / scheduled days / overtime ─────────────────────
    "H39": dict(logic=(
        "Working days between two dates: a generated calendar minus weekends and "
        "company holidays. The foundational step every attendance answer builds "
        "on, isolated here so the model can learn it without the rest of the "
        "ledger."), ledger=True),
    "H69": dict(logic=(
        "Scheduled working days for one employee — working days intersected with "
        "that person's employment window. Teaches that somebody who joined or left "
        "mid-period is not scheduled for the whole period."), ledger=True),
    "H71": dict(logic=(
        "Days staying past 7 PM and past 9 PM. The thresholds NEST — every 9 PM "
        "day is also a 7 PM day — so the two counts must not be added to get a "
        "total. This is the pattern a measured failure got wrong by returning the "
        "splits without the total."), ledger=True),

    # ── data-quality shaped questions ───────────────────────────────────────
    "H07": dict(logic=(
        "Counting payroll error-log rows matching text. Teaches that a LIKE on a "
        "free-text message column is the right tool, and that UPPER() belongs on "
        "free text but never on a code or status comparison.")),
    "H12": dict(logic=(
        "Counting rows with an invalid company code — a data-quality question "
        "answered by an anti-join against the valid set rather than a hardcoded "
        "list of good values.")),
}

assert len(LOGIC) == 30, f"expected 30 curated examples, found {len(LOGIC)}"
LEDGER_IDS = sorted(k for k, v in LOGIC.items() if v.get("ledger"))
assert len(LEDGER_IDS) >= 6, f"need at least 6 day-level ledger examples, got {LEDGER_IDS}"
