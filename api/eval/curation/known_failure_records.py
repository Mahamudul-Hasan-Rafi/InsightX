"""
eval/curation/known_failure_records.py
──────────────────────────────────────
Twenty curated known-failure records, written from the FOUR benchmark runs on
disk (gpt-oss baseline, kimi+cloud-embed, kimi+snowflake, critic-off).

Each record carries: the question, the failure type, what the wrong SQL did,
what the correct SQL does, and a GENERAL fix — a rule, binding or join rule
that would prevent the whole class, never a patch for the single case.

`bad_sql` and `correct_sql` are filled in by `build_known_failures.py` from the
run artifacts and `orbhrm_golden.py`, so this module holds only the diagnosis.

WHY THESE REFERENCE dev CASES
─────────────────────────────
The only cases this pipeline has been observed failing are the dev 30. Rather
than give those cases a second role in `splits.jsonl` — which would defeat the
no-two-roles check — the records live here and reference dev case ids. The
owner authorised this overlap on 2026-10-22. Nothing here is derived from the
held-out test set.

A NOTE ON WHICH FAILURES ARE WORTH A FIX
────────────────────────────────────────
`runs_failed` records how many of the four runs each case failed. A case that
failed in ALL FOUR is a pipeline or curation gap. A case that failed in ONE is
probably run-to-run variance — measured at roughly 2 flips per 19 unchanged
cases — and a rule written for it would be fitting noise. The `confidence`
field reflects that, and `general_fix` is left empty where the evidence does
not support a change.
"""
from __future__ import annotations

# failure_type vocabulary, chosen to match the brief:
#   wrong_table | missing_clause | wrong_aggregation | wrong_tie_handling
#   missing_code_binding | truncation | wrong_column | wrong_row_scope
#   invalid_identifier | fabricated_row | answer_shape
RECORDS: list[dict] = [

    dict(id="KF01", case_id="H04", runs_failed=1, confidence="high",
         failure_type="wrong_column",
         what_went_wrong=(
             "Asked for each leave type's yearly entitlement, the model selected "
             "PYYRLATN (an annual cap holding 18/365/999 sentinel values) instead "
             "of PYYRLORG (the entitlement: 1/0/14/120). Row count and shape were "
             "right; every number was wrong."),
         why_it_is_hard=(
             "Both columns sit on PYCODMAS, both are numeric, both are annotated, "
             "and both plausibly match the phrase 'yearly entitlement'."),
         general_fix=(
             "Query rule naming the entitlement column explicitly and forbidding "
             "PYYRLATN for entitlement questions, plus a value_semantics note on "
             "PYYRLATN recording the 365/999 sentinels. Generalises to every "
             "confusable numeric pair on a lookup table."),
         fix_kind="query_rule"),

    dict(id="KF02", case_id="H06", runs_failed=3, confidence="high",
         failure_type="missing_clause",
         what_went_wrong=(
             "Asked for the SC001 late-arrival cutoff as of March 2024, the model "
             "returned '0941'. The March-2024 row gives '0911'; '0941' belongs to a "
             "later validity period. It also omitted PYCOMCDE scoping and used "
             "FETCH FIRST 1 ROW over an unordered set."),
         why_it_is_hard=(
             "PYATTSDL is period-scoped and SC001 alone has dozens of overlapping "
             "rows spanning 2009 onward, each with different times. PYVLDFLG='Y' is "
             "true for all of them, so the validity flag does not disambiguate."),
         general_fix=(
             "Join rule on PYATTSDL: scope by PYCOMCDE, require the date to fall "
             "BETWEEN PYSTRDTE AND PYENDDTE, and when rows still overlap pick "
             "deterministically with ROW_NUMBER() OVER (ORDER BY TIMSTAMP DESC, "
             "PYSTRDTE DESC). Generalises to every period-scoped dimension table."),
         fix_kind="join_rule"),

    dict(id="KF03", case_id="H17", runs_failed=3, confidence="high",
         failure_type="wrong_row_scope",
         what_went_wrong=(
             "Asked for every employee absent at least once in 2023 with their "
             "designation and division, the model returned 86 rows where the "
             "reference returns 85. Designation and division values matched "
             "exactly, so the defect is purely which employees qualify."),
         why_it_is_hard=(
             "An employee can appear in the absence source more than once, and the "
             "employment window matters: somebody who left mid-2023 should not be "
             "counted from a later master row."),
         general_fix=(
             "Query rule requiring DISTINCT on the employee key for "
             "'employees who ...' questions, and requiring the employment-window "
             "predicate when the period is historical."),
         fix_kind="query_rule"),

    dict(id="KF04", case_id="H29", runs_failed=4, confidence="high",
         failure_type="missing_code_binding",
         what_went_wrong=(
             "Average late arrivals broken down by employee home district. Row "
             "counts varied run to run (37, 52, 36 expected), i.e. the grouping "
             "dimension itself was unstable."),
         why_it_is_hard=(
             "'Home district' is not a column. It must be resolved through a "
             "PYCODMAS domain, and PYCODMAS was absent from the retrieved tables "
             "in this case."),
         general_fix=(
             "Declare the PYCODMAS lookup source (B1) so code domains are indexed "
             "and retrievable, and add PYCODMAS to the required_tables of the "
             "division/department/designation rule so a grouping question always "
             "receives the lookup master."),
         fix_kind="code_binding"),

    dict(id="KF05", case_id="H31", runs_failed=4, confidence="high",
         failure_type="wrong_aggregation",
         what_went_wrong=(
             "'Compare full-day out-of-station duty applications against "
             "partial-day absence approvals per employee for 2022 — which "
             "employees used both?' produced 100 rows against a reference 151, and "
             "in one run the right row count with a wrong measure."),
         why_it_is_hard=(
             "Two independent application sources must each be aggregated per "
             "employee and then intersected. Joining them directly multiplies rows."),
         general_fix=(
             "Query rule: when a question compares two application sources per "
             "employee, aggregate each source in its own subquery first and join "
             "the aggregates on the employee key — never join the detail rows."),
         fix_kind="query_rule"),

    dict(id="KF06", case_id="H41", runs_failed=4, confidence="high",
         failure_type="answer_shape",
         what_went_wrong=(
             "'How many overtime days were there — split by days past 6:30 pm and "
             "past 9 pm?' The model returned the two splits but omitted the total "
             "in some runs and omitted one split in others."),
         why_it_is_hard=(
             "The two splits overlap (9 pm is a subset of 6:30 pm), so the total is "
             "not the sum and must be computed separately. The question asks for "
             "three numbers in one sentence."),
         general_fix=(
             "Query rule for the overtime definition stating that the thresholds "
             "nest, that the total is a separate COUNT, and that a question asking "
             "'how many ... split by ...' wants the total AND each split. This is "
             "also one of the two rules currently dropped by the 8,000-char budget."),
         fix_kind="query_rule"),

    dict(id="KF07", case_id="H43", runs_failed=4, confidence="high",
         failure_type="invalid_identifier",
         what_went_wrong=(
             "The full yearly attendance report. In the gpt-oss run the model "
             "aliased a CTE that projects emp_code/emp_name and then referenced "
             "e.PYEMPCDE, e.PYSTATUS and e.PYSTDATE on it, so Oracle rejected it "
             "with ORA-00904 on all four escalations and no SQL ever ran."),
         why_it_is_hard=(
             "With nine CTEs the model loses track of which names each one "
             "projects, and find_hallucinated_columns deliberately SKIPS "
             "CTE-qualified columns because their outputs are not in the DDL."),
         general_fix=(
             "Extend sql_validator.find_hallucinated_columns to resolve CTE output "
             "columns from the parse tree (sqlglot traverse_scope already exposes "
             "them) and flag a reference to a column its CTE does not project. "
             "Statically detectable, deterministic, no LLM."),
         fix_kind="code_change"),

    dict(id="KF08", case_id="H43", runs_failed=3, confidence="high",
         failure_type="wrong_aggregation",
         what_went_wrong=(
             "On the kimi runs the same report executed and returned the correct "
             "189 rows, but only 2 of 35 reference columns matched by value: the "
             "per-day present/absent/late/worked-hours arithmetic disagreed."),
         why_it_is_hard=(
             "Every measure depends on the same day-level ledger — working day, "
             "holiday, weekend, punch, exception, movement, leave — and one wrong "
             "flag propagates to a dozen columns."),
         general_fix=(
             "Few-shot examples that show the ledger construction step by step "
             "(H69/H70/H71 cover scheduled days, late days and overtime). Rules "
             "describe the logic; the model still drops clauses, so a worked "
             "example is the lever."),
         fix_kind="few_shot"),

    dict(id="KF09", case_id="H52", runs_failed=4, confidence="high",
         failure_type="wrong_tie_handling",
         what_went_wrong=(
             "'Who took the most leave in 2023, and who took the least?' returned "
             "8, 9 and 17 rows across runs against a reference 6. The reference "
             "uses RANK() and returns every employee tied at the extremes."),
         why_it_is_hard=(
             "Nothing in the prompt states a tie policy, so ROW_NUMBER, RANK, "
             "DENSE_RANK and a bare ORDER BY ... FETCH FIRST are all defensible "
             "and give different row counts."),
         general_fix=(
             "Query rule stating the organisation's tie policy: superlative "
             "questions ('most', 'least', 'top') return ALL rows tied at the "
             "cut-off, implemented with RANK(), not ROW_NUMBER(). Applies to every "
             "superlative question, not just leave."),
         fix_kind="query_rule"),

    dict(id="KF10", case_id="H55", runs_failed=4, confidence="high",
         failure_type="missing_code_binding",
         what_went_wrong=(
             "'How many employees are there in the HR department?' returned 1 row "
             "against a reference 3. PYCODMAS was not among the retrieved tables, "
             "so 'HR' could not be resolved to a code."),
         why_it_is_hard=(
             "The label-to-code step is invisible in the question. Without the "
             "lookup master the model either guesses a literal or filters on a "
             "name column that does not hold the label."),
         general_fix=(
             "Same as KF04: declare the PYCODMAS lookup source and make it a "
             "required_table for division/department/designation questions. Also "
             "note PYEMPMAS.PYDEPCDE is the constant '201' and is NOT a department."),
         fix_kind="code_binding"),

    dict(id="KF11", case_id="H62", runs_failed=4, confidence="high",
         failure_type="wrong_table",
         what_went_wrong=(
             "'What training has X done, and has he been sent abroad for anything?' "
             "The reference returns NO rows; the model returned 6-8 rows every run."),
         why_it_is_hard=(
             "PYTRNBAK (the training record) was never retrieved, so the model "
             "answered from whatever related table it did receive and produced a "
             "confident non-empty answer where the truth is 'no records'."),
         general_fix=(
             "Add PYTRNBAK identity text so it is retrievable, and a rule stating "
             "that training history lives in PYTRNBAK and an absence of rows is a "
             "valid answer. The general principle — an empty result is an answer, "
             "not a failure to be worked around — belongs in the dialect."),
         fix_kind="query_rule"),

    dict(id="KF12", case_id="H64", runs_failed=1, confidence="medium",
         failure_type="fabricated_row",
         what_went_wrong=(
             "'Is X's salary currently on hold, and since when?' The reference "
             "returns no rows (not on hold). With the cloud embedding model the "
             "pipeline returned one row asserting 'Yes - currently on hold' with "
             "null start and end dates."),
         why_it_is_hard=(
             "A LEFT JOIN plus a CASE default turns 'no hold record' into an "
             "affirmative string. Nothing downstream can tell that apart from a "
             "real hold."),
         general_fix=(
             "Query rule: never synthesise a yes/no status from the ABSENCE of a "
             "row; a question about whether a condition holds is answered by the "
             "rows that evidence it, and no rows means no. Only one run failed, so "
             "this is kept as a rule candidate pending measurement."),
         fix_kind="query_rule"),

    dict(id="KF13", case_id="H73", runs_failed=1, confidence="high",
         failure_type="wrong_aggregation",
         what_went_wrong=(
             "'Who were the 10 employees most often late in 2023?' The gpt-oss run "
             "returned ten employees none of whose code, name or late-day count "
             "matched the reference — a different top ten entirely."),
         why_it_is_hard=(
             "Late days can be counted from the stored PYATNYER flag or "
             "reconstructed from PYACSLOG punches against the shift schedule, and "
             "the two give different answers."),
         general_fix=(
             "Query rule fixing the authoritative late-day source per period: "
             "PYATNYER.PYLATEFL where the attendance year is populated (through "
             "2022) and the PYACSLOG reconstruction thereafter, since PYATNYER "
             "holds only 171 days of 2023 and 60 of 2024."),
         fix_kind="query_rule"),

    dict(id="KF14", case_id="H73", runs_failed=1, confidence="low",
         failure_type="wrong_tie_handling",
         what_went_wrong=(
             "On the kimi runs the same question returned the IDENTICAL ten "
             "employees with identical counts, differing only in the order of "
             "three employees tied at 111 days."),
         why_it_is_hard=(
             "Oracle does not define an order among ties, so this is not a model "
             "error at all — it is a grading artifact."),
         general_fix=(
             "None in the pipeline. The comparison contract should treat a "
             "reordering within equal sort keys as equivalent; the harness was "
             "adjudicated accordingly rather than a rule being written."),
         fix_kind="none"),

    dict(id="KF15", case_id="H76", runs_failed=4, confidence="high",
         failure_type="wrong_aggregation",
         what_went_wrong=(
             "'How many days of annual, medical, casual and special leave did "
             "employee 000161 take in 2023, and what is her leave utilisation?' "
             "Medical and casual matched; annual, special and the utilisation "
             "percentage did not."),
         why_it_is_hard=(
             "Four category totals plus a derived ratio, where overlapping leave "
             "rows can double-count a day and the utilisation denominator is the "
             "entitlement, not the period length."),
         general_fix=(
             "The 'Leave days and leave categories' rule already states the "
             "per-category counting and the utilisation denominator — and it is "
             "one of the two rules DROPPED by the 8,000-char budget on 20 of 29 "
             "runs. Raising query_rules_max_chars is the fix; no new rule needed."),
         fix_kind="context_budget"),

    dict(id="KF16", case_id="H44", runs_failed=1, confidence="high",
         failure_type="wrong_aggregation",
         what_went_wrong=(
             "'How many times was X late in 2024, and his total late hours?' The "
             "gpt-oss run produced late_days and late_hours that both disagreed "
             "with the reference (84 / 83.76). The kimi runs reproduced both exactly."),
         why_it_is_hard=(
             "Late hours need the shift start from the period-correct PYATTSDL row "
             "and the first punch of the day, which is the same ledger H43 needs."),
         general_fix=(
             "Covered by KF02's PYATTSDL join rule plus the H70 few-shot example, "
             "which demonstrates exactly this computation."),
         fix_kind="few_shot"),

    dict(id="KF17", case_id="H51", runs_failed=2, confidence="medium",
         failure_type="answer_shape",
         what_went_wrong=(
             "'How many employees took more than 15 days of leave in 2024?' "
             "returned 20 rows — the LIST of employees — where the reference "
             "returns a single count."),
         why_it_is_hard=(
             "'How many employees ...' asks for a scalar, but the natural way to "
             "compute it is to build the list and the model stops there."),
         general_fix=(
             "Query rule on answer shape: 'how many X' returns one row with a "
             "count; 'which X' returns the rows. Applies across every domain."),
         fix_kind="query_rule"),

    dict(id="KF18", case_id="H40", runs_failed=2, confidence="medium",
         failure_type="wrong_aggregation",
         what_went_wrong=(
             "'How many distinct types of leave did X take between two dates?' The "
             "count disagreed with the reference in two of four runs."),
         why_it_is_hard=(
             "PYLEVCDE is NULL on 1,300 of 16,817 rows, so COUNT(DISTINCT) over it "
             "silently excludes the unclassified tail, and whether to count "
             "cancelled applications is unstated."),
         general_fix=(
             "Extend the leave-category rule to state that PYLEVCDE NULLs are "
             "excluded from a type count and that only APR/CLO rows count as "
             "'taken'. Same dropped rule as KF15."),
         fix_kind="context_budget"),

    dict(id="KF19", case_id="H37", runs_failed=1, confidence="low",
         failure_type="wrong_aggregation",
         what_went_wrong=(
             "Scheduled working hours for a period. Correct in three runs, wrong "
             "in the critic-off run, with the same column name both sides."),
         why_it_is_hard=(
             "The critic never touched this case in the run where it passed, so "
             "the difference is run-to-run nondeterminism, not the critic."),
         general_fix=(
             "None. This is inside the measured noise floor (about 2 flips per 19 "
             "unchanged cases) and writing a rule for it would be fitting noise."),
         fix_kind="none"),

    dict(id="KF20", case_id="H18", runs_failed=0, confidence="high",
         failure_type="truncation",
         what_went_wrong=(
             "Not a verdict failure — a context failure observed on every run. The "
             "critic's schema context exceeded its 24,000-character cap by 7,743 to "
             "18,919 characters and was 'included anyway', and two query rules were "
             "dropped over the 8,000-character budget on 20 of 29 examples."),
         why_it_is_hard=(
             "Both budgets fail silently: the overrun is logged but nothing is "
             "dropped, and the dropped rules are logged but the prompt still looks "
             "complete. prompt_composition reports what was ASKED for, not what "
             "was emitted — which is how an inert dialect went unnoticed for weeks."),
         general_fix=(
             "Raise query_rules_max_chars to 12,000 (all 14 rules render in about "
             "9,500) and make prompt_composition measure the emitted prompt rather "
             "than the arguments."),
         fix_kind="context_budget"),
]

assert len({r["id"] for r in RECORDS}) == len(RECORDS) == 20, "need 20 unique records"
VALID_FIX_KINDS = {"query_rule", "join_rule", "code_binding", "few_shot",
                   "code_change", "context_budget", "none"}
assert all(r["fix_kind"] in VALID_FIX_KINDS for r in RECORDS)
