# NL→SQL curation — changes applied, measurement pending

**Date** 2026-10-22 · **Branch** `feat/nlsql-curation-2026-10-22` (from `6f8f5b0`)
**Target** ERA HR DB, Oracle `10.11.200.37:1521/ORCLPDB1`, schema `ORBHRM`,
datasource `162fe678-d864-4e4e-bf65-ce8fdf885782`, tenant `InsightX`

Every change below is applied and verified structurally. **None of it has been
measured for accuracy.** The spend needed to measure it is costed at the end for
your decision.

---

## 1. The baseline this has to beat, and its noise band

From four runs on the dev 30 earlier today:

| run | configuration | adjudicated |
| --- | --- | --- |
| 1 | gpt-oss-120b, snowflake, gpt-oss critic | 16/29 — 55.2% |
| 2 | kimi-k2-0905, text-embedding-3-small, sonnet-5.5 critic | 18/29 — 62.1% |
| 3 | kimi-k2-0905, snowflake, sonnet-5.5 critic | **19/29 — 65.5%** |
| 4 | kimi-k2-0905, snowflake, critic off | 16/29 — 55.2% |

**Noise band ≈ ±3 cases (±10 points) on 29.** Established in run 4: two cases
flipped among the 19 the critic never touched, i.e. identical configuration for
those cases. Every configuration delta measured across the four runs sat inside
that band, so none of them is a demonstrated accuracy effect. Run 3 is the
current best configuration and the baseline for what follows.

Any claim about the curation below must clear ±3 cases to mean anything.

---

## 2. Splits — built first, before any tuning

`eval/splits.jsonl`, 107 cases, **0 role conflicts** (checked programmatically
in `eval/build_splits.py`, which fails the build on any case holding two roles).

| role | n | source |
| --- | --- | --- |
| `dev` | 30 | the already-benchmarked 30, kept intact so runs 1–4 stay comparable |
| `few_shot` | 30 | golden cases curated as prompt examples |
| `test` | 35 | **new** questions, `eval/datasets/orbhrm_heldout_test.py` |
| `spare` | 12 | deliberately unused reserve |

### The held-out test set

35 questions (T01–T35) written in real-user register — "How many people work
here right now?" rather than analyst phrasing — covering employee, leave,
attendance, absent and movement, across easy/medium/hard.

- **All 35 reference SQLs execute** against the live database. One returns zero
  rows legitimately (T13, no maternity-leave applications in 2023).
- File is **read-only** (`attrib +R`) and its **sha256** is recorded on every
  test row in `splits.jsonl`:
  `ae04c2db9ab09a4e6416aebffeb6a7cdf5fec2adf7a32b36a1b58fa8d11d0905`
- `used_in: []` on all 35. Every future run that reads them must append its run
  id; a case with two entries has been measured twice and its second number is
  suspect.
- **4 cases are flagged `ambiguous`** (T03, T07, T19, T29) with a note saying
  what the reference chose. An ambiguous case that fails is reported as
  ambiguous, never silently regraded.

### A data discovery that changed the test set

While verifying the references I found **`PYATNYER` is effectively abandoned
after 2022**:

| year | distinct days |
| --- | --- |
| 2015–2022 | 353–366 (complete) |
| 2023 | **171** |
| 2024 | **60** |
| 2025 | 47 rows |

Seven test cases originally asked about 2023/2024 attendance — valid SQL over a
60-day sliver. They were moved to **2022**, where coverage is complete, before
any measurement. This also explains why the golden suite's hardest tier
reconstructs attendance from `PYACSLOG` punches rather than reading `PYATNYER`.
`PYLEVDTL`, `ABSENT_APPROVAL_APPLICATION`, `PYMOVDTL`, `PYACSLOG`, `PYHOLTAB`
and `PYEMPMAS.PYJOINDT` were all checked and are healthy through 2025.

A first attempt at that edit collapsed both date bounds to `2022-01-01`,
producing empty ranges — caught by re-execution, which is why references are
verified by running them rather than by reading them.

---

## 3. Changes applied

| # | Step | Change | Before → After |
| --- | --- | --- | --- |
| 1 | 6 | `query_rules_max_chars` | 8,000 → **12,000** |
| 2 | 2 | curated few-shot examples in `nl_query_examples` | 0 → **30** |
| 3 | 4 | `m3_code_lookup_sources` (PYCODMAS) | 0 → **1** |
| 4 | 4 | `m3_code_domains` indexed | 0 → **76** |
| 5 | 5 | relationships with `join_condition` | 10 → **26** |
| 6 | 5 | relationships with `join_rule` | 0 → **16** |
| 7 | 5 | `display_label_column` declared | 0 → **6** |
| 8 | 5 | tab-corrupted relationship rows | 1 → **0** |
| 9 | 3 | known-failure records | 0 → **20** (as curation artifacts) |

### Step 6 — the context budget, verified

Rendering the 14 enabled rules against a 12-table selection:

| budget | rules applied | dropped | rendered |
| --- | --- | --- | --- |
| 8,000 | 11 | **2** — "Evening and overtime days", "Leave days and leave categories" | 7,595 ch |
| **12,000** | **13** | **0** | 9,253 ch |

Cost: **1,658 extra characters** in a prompt measured at 100,000–190,000. Seven
of the ten failures in run 3 ran with those two rules missing, and they are
exactly the guidance the two weakest domains need (leave 3/8, attendance 4/8).

### Step 2 — few-shot examples

30 examples, each carrying its question, verified SQL, the executed result shape
and the curated reasoning as a **SQL comment header** (`nl_query_examples` has
no prose column, so a comment is the only channel that reaches the model).

- **8 carry explicit day-level ledger reasoning** — a numbered 10-step block
  covering calendar → weekend/holiday → working day → employment window →
  period-correct shift row → punches → exceptions/movements/leave → present →
  absent → late. Those are H24, H39, H53, H69, H70, H71, H74, H75.
- Total 45,270 chars across all 30; mean 1,509; **max 13,926 (H53)**.
- Domain coverage: attendance, leave, present/absent, late, out-of-station,
  approval/cancel, employee, designation, division, medical and casual leave.
- **Every case tagged `reference-questionable` or `question-parameterised` was
  excluded.** The build check enforces it and rejected four of my first picks
  (H48, H50, H54, H58); H07, H20, H24, H28 replaced them. An example whose own
  reference is disputed teaches a disputed pattern and the model cannot tell.

**Selection at runtime is already similarity-based** — `few_shot.py` pulls a
pool of 60, embeds the question, ranks by cosine and keeps `_TOP_K_EXAMPLES = 6`,
falling back to topic-term overlap without an embedding. So the brief's
"similarity or intent category" question is answered by the code, not by a
choice I need to make; whether an intent-category rule would beat it is an
ablation candidate, not a change made on a hunch.

**Known token risk:** with K=6 and a mean of 1,509 chars, few-shot normally adds
~9k characters. If H53 (13,926) is selected it adds ~23k instead. That is the
first thing the few-shot ablation should separate.

### Step 4 — code bindings

One lookup source declares PYCODMAS: `discriminator_column=PYHDRCDE`,
`code_column=PYSOFCDE`, `label_column=PYCODDES`, filtered `PYCOMCDE='999'`,
`reference_format=concatenated`. Indexing produced **76 domains**, matching the
dialect's documented count.

**Selective inclusion already exists by design**, and the trigger is not a
keyword list:

| mechanism | value |
| --- | --- |
| trigger | cosine similarity between the question vector and the domain's embedded text |
| threshold | `CODE_DOMAIN_MIN_SIMILARITY = 0.30` |
| cap per question | `CODE_DOMAIN_TOP_K = 5` domains |
| small domain (≤40 values) | rendered in full |
| large domain (>40 values) | only label-matched values, capped at 25 |

12 domains exceed 40 values (IN 5,881 · CM 1,647 · DG 792 · DV 376 · SD 229 ·
BN 111 · DB 103 · TS 63 · XX 56 · LG 50 · SB 50 · GR 48); the other 64 render in
full. All 76 are `label_status=unlabelled` — the LLM label proposal is a paid
call and only an *approved* label is ever embedded or shown, so that step is in
the menu rather than done.

**`code_domain_grounding_enabled` is still `False`.** The data is curated and
indexed; the switch is a prompt change and is not flipped without a measurement.

### Step 5 — join rules and label columns

All 16 join rules were validated against the live Oracle schema (115 tables)
before writing; **0 were rejected**. Three idioms, deliberately distinct:

| idiom | edges | why |
| --- | --- | --- |
| concatenated lookup | 8 | `PYHDRCDE \|\| PYSOFCDE = <child col>` with the domain pinned and `PYCOMCDE='999'`. A plain equality matches nothing, because the child stores `DV0310` and the lookup stores `0310`. |
| bare code | 1 | `PYEMPMAS.PYEMPSEX` only — `PYSOFCDE = PYEMPSEX` with `PYHDRCDE='SX'`. The concatenated idiom matches zero rows here. |
| period-scoped | 1 | `PYATTSDL` — date must fall `BETWEEN PYSTRDTE AND PYENDDTE`, company-scoped, ties broken by `ROW_NUMBER() OVER (ORDER BY TIMSTAMP DESC, PYSTRDTE DESC)`. |
| employee-key scoping | 6 | adds `PYCOMCDE` equality plus a *when not to join at employee level* caveat. |

New edges that **did not exist at all** before: `PYLEVDTL.PYLEVCDE` (LV),
`PYLEVDTL.PYDEPCDE` (DV — the division on the leave row), `PYLEVDTL.PYDGSCDE`
(DG), `PYLEVAPR.PYLEVCDE`, `PYLEVBAL.PYLEVCDE`, `PYEMPMAS.PYSTATUS` (ST),
`PYEMPMAS.PYEMPTYP` (TY), `PYATNYER.PYDIVCDE`, `PYEMPMAS.PYEMPSEX` (SX).

The period-scoped rule is the direct fix for the measured H06 failure, where the
model returned `'0941'` — a later validity window's cutoff — when the answer was
`'0911'`. `PYATTSDL` has dozens of overlapping windows for SC001 alone and
`PYVLDFLG='Y'` is true for all of them, so the flag does not disambiguate.

**Also fixed:** one relationship row held a tab character in its table name
(`PYSUMATN_LOG\tPYEMPCDE`), which was failing the AGE graph build on every
re-index with "invalid table/column identifier". Deleted.

**Label columns are currently inert, stated plainly.**
`display_label_column` has exactly one reader — `column_pruner.py`, which is
disabled (`ddl_column_pruning_enabled=False`). The six declarations are correct
and will matter the moment pruning is enabled; today the live mechanism for
"labels, not raw codes" is the dialect rule of that name. Nobody should later
credit a label column with an effect it cannot have had.

### Step 3 — known-failure records

20 records in `eval/curation/known_failures.jsonl`, written from the four runs
on disk. Each carries the question, the actual wrong SQL (pulled from the run
that produced it), the correct SQL, the failure type and a **general** fix.

| failure type | n |
| --- | --- |
| wrong_aggregation | 7 |
| missing_code_binding | 2 |
| answer_shape | 2 |
| wrong_tie_handling | 2 |
| wrong_column · missing_clause · wrong_row_scope · wrong_table · invalid_identifier · fabricated_row · truncation | 1 each |

Fix kinds: `query_rule` 9, `context_budget` 3, `code_binding` 2, `few_shot` 2,
`join_rule` 1, `code_change` 1, **`none` 2**.

The two `none` entries are deliberate. KF14 (H73 tie ordering) is a grading
artifact, not a model error — Oracle does not define order among ties. KF19
(H37) failed in exactly one run on a case the critic never touched, which is
inside the noise band; writing a rule for it would be fitting noise.

`m3_known_mistakes` is deliberately **left empty**. The *fixes* are the rules
and join rules already applied; loading the records themselves into the prompt
is a further change and is in the menu.

---

## 4. What is NOT done, and why

| item | status | reason |
| --- | --- | --- |
| Step 2 few-shot ablation | not measured | needs spend |
| Step 3 per-fix retention test | not measured | needs spend; the brief requires keeping a fix only if it clears the noise band |
| Step 4 per-binding ablation table | not measured | needs spend; `code_domain_grounding_enabled` stays `False` until then |
| Step 7 re-ranker / append ablations | not measured | needs spend |
| Step 8 final test-set run | not run | **must be last**; a re-run after any config change spends the set |
| code-domain label proposal | not run | paid LLM call per domain; only approved labels are ever shown |
| `m3_known_mistakes` load | not done | prompt change, unmeasured |

---

## 5. Costed measurement menu

Basis: **$1.80** per 29-case dev run, measured from $7.49 of actual spend across
four runs today. Repeat-3 ⇒ **~$5.40 per configuration**. Current month-to-date
spend is **$27.33 against a $20.00 budget**, so everything below needs a budget
decision first.

| # | measurement | configs | cost | what it answers |
| --- | --- | --- | --- | --- |
| A | dev baseline, repeat-3 | 1 | $5 | the post-curation number with its own noise band |
| B | few-shot on/off | 1 | $5 | did 30 examples help, and is H53's 14k worth it |
| C | code bindings on/off (bundle) | 1 | $5 | is grounding worth its tokens at all |
| D | per-binding ablation (top-5 domains) | 5 | $27 | the selective-inclusion table the brief asks for |
| E | join rules + label columns on/off | 1 | $5 | did Step 5 move anything |
| F | rules budget 8,000 vs 12,000 | 1 | $5 | isolates Step 6 |
| G | re-ranker on/off + 3 appends | 4 | $22 | Step 7 |
| H | **final test run, 35 cases, repeat-3** | 1 | $7 | the held-out number |

Three ways to scope it:

- **Minimum defensible — A + B + F + H ≈ $22.** Gives a post-curation dev
  number with a noise band, isolates the two changes with the clearest causal
  story, and spends the test set once.
- **Recommended — A + B + C + E + F + G + H ≈ $54.** Everything except the
  per-binding breakdown, which is the most expensive item for the least
  actionable answer.
- **Full brief — A through H ≈ $81.** Includes the per-binding table.

My recommendation is the middle option, and to drop item D: the binding trigger
is a similarity threshold rather than a per-binding switch, so "which binding
earns its tokens" is less actionable than "does grounding earn its tokens",
which C answers for a fifth of the cost.

One sequencing rule regardless of choice: **H runs last and once.** If anything
changes after it, the test set is spent and the 12 spare cases plus new
authoring would be needed to replace it.

---

## 6. Honest risks in what was applied

1. **Six changes landed together.** If A shows movement, it will not attribute
   itself. B, C, E and F exist to decompose it; without them the curation is a
   bundle.
2. **The few-shot examples are golden-set SQL.** They are drawn from `few_shot`
   role cases, never from `dev` or `test`, so there is no leak into either
   measurement — but they are analyst-phrased, while the test set is
   user-phrased. Examples may transfer less well than the dev number suggests.
3. **H53 at 13,926 characters** can nearly triple the few-shot block when
   selected. Watch prompt size in B.
4. **Known-failure records reference dev cases** by explicit authorisation. The
   fixes derived from them are general, but they were derived from dev
   observations, so dev is no longer a clean read on those ten cases. The test
   set is the honest check.
5. **Label columns cannot help yet** (see §3) and should not be credited.
6. **Nothing here addresses the two reproducible kimi-k2 errors** — H06's
   `'0941'` is now targeted by the PYATTSDL join rule, but H17's 86-vs-85 row
   count has no fix beyond a DISTINCT rule whose effect is unmeasured.
