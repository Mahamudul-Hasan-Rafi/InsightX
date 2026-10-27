# Manual adjudications (2026-10-22)

The harness produced a **strict automatic verdict** for every example. Deciding
which columns a question actually asks for is a judgement, and automating it
further would mean tuning the scorer until the score improved. So the automatic
verdicts stand as recorded, and each case below is adjudicated by hand against
the question, the two SQL texts and the per-column digests.

Both numbers are reported in `report.md`: the strict automatic rate and the
adjudicated rate. Every change from one to the other is listed here with its
evidence, so a reader can disagree with any individual call.

Two columns are equal iff their recorded value-multiset digests are equal. No
HR values are stored, matching `eval/verify_golden.py`'s rule; where a value is
quoted below it was read live for this adjudication and is a schedule time or a
count, not personal data.

---

## H06 — automatic `MISSING_KEY` → adjudicated **EQUIVALENT**

Question: *"What is the late-arrival cutoff time for the SC001 schedule as of
March 2024?"*

| side | output |
| --- | --- |
| reference | `pysdlcde='SC001', pystrtim='0900', pyendtim='1600', pylattim='0911'` |
| generated | `late_cutoff_time='09:11'` |

The question asks for one thing: the late-arrival cutoff. The reference
over-selects the whole schedule row; the generated query returns exactly the
requested field, formatted `HH24:MI` via `TO_CHAR(TO_DATE(PYLATTIM,'HH24MI'))`.
`'0911'` and `'09:11'` are the same time. The comparison contract excuses
formatting differences explicitly, and the harness only missed it because
normalization does not strip separators inside short time strings.

Verified live for this adjudication (both statements re-executed against ERA HR
DB). Counted CORRECT.

---

## H17 — automatic `MISSING_KEY` → adjudicated **EQUIVALENT**

Question: *"For every employee absent at least once in 2023, show their
designation and division."*

| reference column | generated column | digest |
| --- | --- | --- |
| `pyempcde` | `employee_code` | `4e77b331…` match |
| `designation` | `designation` | `0215f84f…` match |
| `division` | `division` | `195b6ec4…` match |
| `pyempnam` | — | omitted |
| `absent_days` | — | omitted |

Row set identical (85 = 85). Every column the question asks for —
designation and division, per absent employee — matches exactly, and the
employees are identified by `employee_code`. `pyempnam` is a name the question
did not request, and `absent_days` is an artifact of the filter ("absent at
least once" is a condition, not a requested measure). Counted CORRECT.

---

## H46 — automatic `MISSING_KEY` → adjudicated **EQUIVALENT**

Question: *"Who was late the most in 2024? Give me the top 10."*

`employee_code`, `employee_name` and `late_days` all match the reference
digests over an identical 10-row set. Omitted: `late_rank` and `late_hours`.

`late_rank` is a presentation column — the row ordering already conveys the
ranking the question asks for. `late_hours` was not requested; "late the most"
is answered by the late-day count, and that count agrees with the reference
exactly, which also confirms the two queries ranked on the same measure.
Counted CORRECT.

---

## H47 — automatic `MISSING_KEY` → adjudicated **EQUIVALENT**

Question: *"Which employees had at least one absence in 2024?"*

`employee_code` and `employee_name` both match over an identical 52-row set.
Omitted: `absent_days` — again a filter artifact, not a requested measure. The
question asks *which* employees, and the identical row set is the answer.
Counted CORRECT.

---

## H56 — automatic `MISSING_KEY` → adjudicated **EQUIVALENT**

Question: *"How many employees got a promotion in July 2024, and who were
they?"*

`employee_code`, `employee_name` and `promotion_date` (↔ `effective_date`) all
match over an identical 24-row set. Omitted: `old_designation`,
`new_designation`, `total_promoted`.

The question has two parts and both are answered: "how many" by the 24-row
result, "who were they" by the matching names. `total_promoted` is a count
column restating the row count. The old and new designations were not asked
for. Counted CORRECT.

---

## H68 — automatic `MISSING_KEY` → adjudicated **EQUIVALENT**

Question: *"What leave types is Mohammad Nazim Ullah even eligible to apply
for, under their assigned leave rule?"*

The reference returns five columns (`employee_name`, `leave_rule_code`,
`permitted_leave_code`, `blocks_negative_balance`,
`falls_back_to_leave_code`); the generated query returns `leave_type_code`
(matching `permitted_leave_code` exactly) plus `leave_type_name`, over an
identical 4-row set.

The question asks which leave types the employee may apply for. That is the
permitted-code list, which matches exactly — and the generated query
additionally decodes each code to its label, which the dialect asks for. The
omitted columns are leave-rule attributes (negative-balance behaviour, fallback
code) that the question does not mention. Counted CORRECT.

---

## H41 — automatic `MISSING_KEY` → **UPHELD as a failure** (borderline)

Question: *"For employee 000030 in 2024, how many overtime days were there —
split by days they stayed past 6:30 pm and past 9 pm?"*

Both requested splits match the reference exactly
(`overtime_days_past_6_30_pm` ↔ `days_after_7pm`,
`overtime_days_past_9_pm` ↔ `days_after_9pm`). Omitted: `overtime_days`, the
total.

This one is genuinely arguable. The sentence does literally ask "how many
overtime days were there", and the total is **not** recoverable by adding the
two splits, because days past 9 pm are a subset of days past 6:30 pm. A reader
given only the splits cannot answer the first clause. Upheld as a failure.
Where a case is ambiguous, the stricter reading is taken, so the headline rate
is not flattered by judgement calls.

(Noted in passing: the reference column is named `days_after_7pm` while the
question says "past 6:30 pm". The values agree, so the reference's own label is
imprecise — worth fixing in the golden set.)

---

## H38 — EXCLUDED from the rate: the golden reference encodes a superseded
business definition

Question: *"Break down ERA's current employees by gender — how many are male
and how many are female?"*

| side | result |
| --- | --- |
| reference | `M` 130, `F` 36 — total **166** |
| generated | `MALE` 128, `FEMALE` 36 — total **164** |

Two differences, and neither is a pipeline defect:

1. The reference counts "current employees" as every status whose `PYCODMAS`
   ST row carries `PYDOPPRO = 'Y'` — the 166 definition. The pipeline applies
   `PYSTATUS = 'ST001'` (164), which is the owner's ruling of 2026-10-22 and is
   now encoded in the "Current employees" query rule. The pipeline is right by
   the current definition; the golden item predates it.
2. The reference returns raw `M`/`F` codes; the generated query decodes them to
   `MALE`/`FEMALE`, which the dialect explicitly requires ("RETURN LABELS, NOT
   RAW CODES").

Scoring this against the reference would measure the stale reference. It is
excluded from the numerator and the denominator, reported separately, and the
golden item needs updating to the ST001 definition.

---

## Retraction

An earlier interim note in this session called **H13** a genuine failure. That
was wrong, and it was my measurement at fault: the generated rows were taken
from the pipeline's serialised state while the reference came straight from the
executor, so the two sides represented the same values differently. Re-executing
both statements through one code path (`eval/era_hr_rescore.py`) scores H13
**EXACT**. H45 and H36 moved from `MISSING_KEY` to `EQUIVALENT` for the same
reason. The harness defect is recorded in `changelog.md`.
