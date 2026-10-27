# ERA HR DB — NL-to-SQL pipeline benchmark and remediation

**Date** 2026-10-22 · **Branch** `dev/context-management` · **Baseline commit**
`6f8f5b0` ("fix: merge conflicts resolved")

Artifacts in this folder: `examples.jsonl` (raw per-example traces),
`examples_rescored.jsonl`, `examples_final.jsonl`, `summary.csv`, `metrics.md`,
`adjudications.md`, `changelog.md`, `phase0_module_map.md`,
`phase1_findings.md`, `ref_validation.json`, `adjudication.json`.

---

## 1. Setup

| | |
| --- | --- |
| Target database | Oracle `10.11.200.37:1521/ORCLPDB1`, schema `ORBHRM` ("ERA HR DB") |
| Datasource id | `162fe678-d864-4e4e-bf65-ce8fdf885782`, tenant `InsightX` |
| Metadata DB | PostgreSQL `10.11.200.99:5432/insightx_meta`, stamped `0026_merge_dialect_query_rules` after the upgrade run below |
| SQL model | OpenRouter `openai/gpt-oss-120b` (temperature 0) |
| Narrative model | OpenRouter `openai/gpt-oss-120b` |
| Intent model | `google/gemini-2.5-flash` (cloud; `intent_prefer_local=False`) |
| Embeddings | Ollama `snowflake-arctic-embed2:latest`, 1024-dim, `10.11.200.99:11434` |
| Prompt layout | `legacy` · context mode `selective`, escalating to `full` on any retry |
| Statement timeout | 150 s (restored from a regressed 30 s — see §3) |
| Per-example escalation | 120 → 240 → 480 → 600 s, that example only |
| Retry limits | syntax ≤ 3, semantic critic ≤ 1, execution ≤ 2 (unchanged) |
| Gap between examples | 15 s |
| Live row counts | 62/62 annotated tables non-empty, **3,321,869 rows**. `PYACSLOG` 955,788 · `PYDLYATN` 630,938 · `PYATNYER` 352,868 · `PYCSTALL` 334,256 · `PYSUMATN_LOG` 332,473 · `ABSENT_APPROVAL_APPLICATION` 21,780 · `PYLEVDTL` 16,817 · `PYEMPMAS` 511 |
| Curated metadata | 62 table descriptions, 1,055 annotated columns, 64 relationships (10 with `join_condition`), 62 table embeddings, 14 enabled query rules, dialect v10 (377 syntax + 10,848 business-rule chars) |

**Reference-SQL validation.** All **72/72** non-excluded golden references
execute successfully on this database (p50 48 ms, p95 9.3 s, max 16.3 s). Three
return zero rows by data (H14, H62, H64). There are no `REF_ERROR` cases, so
every failure below is attributable to the pipeline or to the comparison, not to
a broken reference.

---

## 2. Pipeline map

Full stage table in `phase0_module_map.md`. In brief, the compiled LangGraph has
16 nodes: `deterministic_gate` → `intent_classifier` → `export_detector` →
(`previous_result` | `question_resolver` | `chat_node` | `context_loader`) →
`table_selector` → `sql_generator` → `safety_validator` → `syntax_validator` →
`semantic_critic` → `sql_executor` → `visualization` → `result_analyzer` → END.

**One correction to the brief's framing.** There is no `EnsembleRetriever` and
no BM25 in this codebase, and no ensemble weights to tune. Retrieval is three
channels fused by **Reciprocal Rank Fusion** (`_RRF_K = 60`): a dense pgvector
channel over the whole-table document, a second dense channel over the
identity/heading text, and a PostgreSQL full-text `ts_rank_cd` lexical channel
over `embedded_text`. RRF deliberately combines *ranks* rather than scores,
because cosine distance and `ts_rank_cd` are not comparable quantities. An LLM
re-ranker then promotes (never invents) candidates.

---

## 3. Bugs found and fixed

Full detail, provenance and verification in `changelog.md`. Four were product
defects; two were defects in the measuring harness I built, and are listed
separately because conflating the two would overstate the product's problems.

### Product defects

| # | File | Root cause | Impact |
| --- | --- | --- | --- |
| D1 | `intent/classifier.py:241`, `:877`; `agent/nodes/question_resolver.py:378` | `resolve_model()` forwards `**kwargs` to `get_chat()`; callers passed `timeout_seconds=` where the signature declares `timeout` | **Total outage.** Both the lightweight classifier and the verifier raised `TypeError`, so every data question routed to `clarification_required` with no retrieval and no SQL |
| D2 | `context_builder.py:3137` vs `:3317` | `rules_block` assigned twice — dialect, then query rules; Python keeps the last binding | The entire curated dialect (10,848 chars) was discarded from every prompt, while `prompt_composition` kept reporting it as 11,223 chars present |
| D3 | `agent/nodes/semantic_critic.py:1102` | `dialect_rules[:6000]` of a 10,848-char dialect | Reviewer judged SQL against rules the author had never seen — and after D2, the generator saw 0 chars while the critic saw 6,000 |
| D11 | `code_filter_guard.py:20` | `_categorical_code()` fired on any annotation containing "lookup" + "code", catching the lookup master's own key columns | Rejected `PYCODMAS.PYHDRCDE='ST'` and `PYCOMCDE='999'` — the filters the dialect **mandates** — so a code lookup could never be written. 22 of 30 cases exposed |
| D9 | `app/core/config.py:444` | `nl_query_statement_timeout_seconds` reverted 150 → 30 by `7b83884`, kept by the merge resolution | Attendance queries at risk; `origin/main` and the merged PR both set 150 |

D1, D3 and D9 are merge artifacts: `origin/main` and the merged PR `24fdb8b`
agree with the fixed state, commit `7b83884` diverged, and `6f8f5b0` combined
the two sides inconsistently.

**Scope of the D11 fix, measured on this schema's 1,055 annotations:** guarded
columns go from **21 to 19**, losing exactly `PYCODMAS.PYCOMCDE` and
`PYCODMAS.PYHDRCDE`. All 19 genuinely *referencing* columns keep their guard.
`tests/test_code_filter_guard.py` (22), `test_code_grounding.py` and
`test_value_grounding.py` all pass: 88 passed.

**D2 aggravated D11, and that should be stated plainly.** With the dialect inert
the model wrote `PYCOMCDE = '999'` only occasionally; with the dialect working
it writes it as instructed, straight into the guard. Fixing D2 is what made D11
bite.

### Harness defects (mine)

| # | Root cause | Impact |
| --- | --- | --- |
| H-a | The comparator required **every** reference column to be reproduced | Contradicted the stated contract that a missing id/helper/name column not needed to answer the question is not a failure. Would have scored correct answers wrong |
| H-b | Generated rows were read from the pipeline's serialised state while reference rows came from the executor | The same value could compare unequal through differing representation. Re-executing both sides through one path moved H13 to `EXACT`, H45 and H36 to `EQUIVALENT` |

H-b is why `eval/era_hr_rescore.py` exists: it re-executes the already-recorded
`final_sql` and the reference through one code path and recomputes the verdict.
The LLM pipeline is not re-run, so nothing about what was generated changes.

### Other changes

- **Business-rule conflict resolved (owner decision).** The dialect said current
  headcount = `PYSTATUS='ST001'` (164); the "Current employees" query rule said
  any status with `PYCODMAS.PYDOPPRO='Y'` (166 = 164 ACTIVE + 2 NEW JOINED).
  Both were in the same prompt, and the critic forced a revision to the rule's
  version on every headcount question. Per the owner's ruling, the rule now
  states ST001/164 and explicitly forecloses the `PYDOPPRO` widening. Side
  effect: that question went from 122.4 s to 36.3 s, because the forced critic
  revision disappeared.
- **Alembic** upgraded `0025_datasource_dialect` → `0026_merge_dialect_query_rules`
  (four revisions, all idempotent as documented; data verified intact after).
- **Test tooling** restored to `requirements.txt` pins (`pytest` 9.1.1 → 8.3.4
  plus the five missing plugins), which unblocked 241 async tests.

### Regression check on the fixes

Measured in a clean `git worktree` at `6f8f5b0` versus the working tree, on the
seven test files covering the changed areas:

| | HEAD `6f8f5b0` | After |
| --- | --- | --- |
| passed | 173 | **196** |
| failed | 55 | **32** |

**23 tests fixed, 0 newly broken** (set difference computed, not inferred). The
repaired tests are precisely those asserting the broken contract — including
`test_business_rules_reach_every_model_branch` for all five model branches and
`test_rules_are_not_in_the_dialect_rules_or_before_the_schema`, which explicitly
distinguishes the dialect block from the query-rules block. The suite already
encoded the correct behaviour; the merge had broken it.

The 32 remaining failures are **pre-existing and identical at HEAD**: stale
`tests/fixtures/legacy_prompts.json` byte-identity fixtures recorded before the
merged PR's `-- JOIN RULE` rendering, and `test_composition_records_every_block`
asserting a key set that excludes `base` and `dialect`. Refreshing them belongs
in its own commit, as that test's own assertion message instructs.

---

## 4. Results on the 30 selected examples

### Selection

30 of the 72 usable golden cases, chosen deterministically to balance the four
domains present in this database and to cover every SQL feature:

- **Domains:** employee 8, attendance 8, leave 8, absent 6.
- **Difficulty:** `attendance - Extremely Difficult` 9, `hard` 6, `real-world` 5,
  `medium` 4, `easy` 3, `adhoc` 3.
- **SQL features (all 13 covered):** aggregate 24, date_filter 24, join 24,
  subquery 24, cte 21, group_by 19, order_by 17, null_handling 16, case 14,
  multi_join 12, distinct 11, top_n 11, having 2.
- **Negative/unanswerable:** H14, H62, H64 (zero-row-by-data).

One case, **H38**, is excluded from the rate as an eval-item defect: its golden
reference encodes the superseded 166/`PYDOPPRO` headcount definition while the
pipeline correctly applies the owner's ST001/164 ruling. Scoring it would
measure the stale reference. See `adjudications.md`. Denominator is therefore 29.

### Headline

| Measurement | Correct | Rate |
| --- | --- | --- |
| Strict automatic | 7/29 | 24.1% |
| After symmetric re-execution (harness defect H-b fixed) | 10/29 | 34.5% |
| **After manual adjudication** | **16/29** | **55.2%** |
| Same, counting the defective golden item H38 as a failure | 16/30 | 53.3% |

EXACT 4 · EQUIVALENT 12. Both denominators are given so the exclusion cannot
flatter the result: the conservative reading is **53.3%**. `metrics.md` is
computed on 29; `metrics_including_H38.md` on all 30; `summary.csv` lists all 30
rows.

The three figures are reported together on purpose. The gap between the first
and the last is **not** pipeline improvement — nothing about the generated SQL
changed between them. It is the difference between a strict mechanical scorer
and the stated comparison contract, and every one of the seven adjudications is
written down with its evidence in `adjudications.md` so any single call can be
overturned. One adjudication (H41) was **upheld as a failure** where the reading
was ambiguous, so the adjudicated number is not simply the most generous one.

### Verdict counts

| Verdict | n | share |
| --- | --- | --- |
| EXACT | 4 | 13.8% |
| EQUIVALENT | 12 | 41.4% |
| MISSING_KEY | 6 | 20.7% |
| WRONG_ROWS | 5 | 17.2% |
| EXEC_ERROR | 1 | 3.4% |
| EMPTY_MISMATCH | 1 | 3.4% |
| REF_ERROR | 0 | — |

### Baseline versus current — what can and cannot be claimed

The brief requires that no gain be claimed unless measured on the same 30 items
under identical settings. That bar can be met for **one** comparison and not
for the others, so the others are labelled as mechanism, not measurement.

| Comparison | Status |
| --- | --- |
| Before D1 (the `timeout` kwarg) | **Not measurable as a rate, and the rate is not in doubt.** Intent classification raised `TypeError` on every call, so the turn routed to `clarification_required` and produced no SQL at all. Verified live on one question; the mechanism is deterministic and datasource-independent, so the pre-fix rate on these 29 is 0. Stated as mechanism, not as a measured scorecard. |
| Before D11 (the code guard) | **Partially measured.** Of the two cases reached before the run was stopped, both failed on it (H43, H04). 22 of 30 cases require a `PYCODMAS`/`PYHDRCDE`/`PYCOMCDE` literal. H04 after the fix: `EXEC_ERROR` at 188 s → executes, 16 rows matching the reference, 33.8 s. H43: `EXEC_ERROR` → 189 rows matching the reference's 189. Not a full 30-case before/after. |
| Strict → re-executed → adjudicated | **Fully measured on the same 29 items, identical settings** (7 → 10 → 16). This is a scoring correction, not a pipeline gain, and is presented as such. |

No prior scorecard for this datasource exists in `eval/results/`, so there is no
historical 30-case baseline to diff against. Anyone wanting one should run
`eval.era_hr_benchmark` on `6f8f5b0` with the fixes reverted; it was not done
here because the pre-D1 pipeline cannot produce SQL at all and the run would
cost two hours to record 29 identical no-SQL failures.

### By domain

| Domain | n | correct | rate | verdicts |
| --- | --- | --- | --- | --- |
| employee | 7 | 5 | **71.4%** | EXACT 2, EQUIVALENT 3, WRONG_ROWS 1, EMPTY_MISMATCH 1 |
| absent | 6 | 4 | **66.7%** | EXACT 1, EQUIVALENT 3, WRONG_ROWS 1, EXEC_ERROR 1 |
| attendance | 8 | 4 | **50.0%** | EXACT 1, EQUIVALENT 3, MISSING_KEY 3, WRONG_ROWS 1 |
| leave | 8 | 3 | **37.5%** | EQUIVALENT 3, MISSING_KEY 3, WRONG_ROWS 2 |

### By difficulty

| Category | n | correct | rate |
| --- | --- | --- | --- |
| medium | 4 | 4 | **100.0%** |
| adhoc | 3 | 2 | 66.7% |
| easy | 3 | 2 | 66.7% |
| real-world | 4 | 2 | 50.0% |
| attendance - Extremely Difficult | 9 | 4 | 44.4% |
| hard | 6 | 2 | **33.3%** |

The ordering is not monotonic in difficulty: `easy` scores below `medium`
because two of the three easy cases are the ones hurt by representation and
column-selection issues (H04's wrong entitlement column, H06's time formatting),
not by query complexity.

### By SQL feature

| Feature | n | correct | rate |
| --- | --- | --- | --- |
| having | 2 | 2 | 100.0% |
| date_filter | 24 | 14 | 58.3% |
| order_by | 17 | 9 | 52.9% |
| cte | 21 | 11 | 52.4% |
| aggregate | 23 | 12 | 52.2% |
| join | 23 | 12 | 52.2% |
| subquery | 24 | 12 | 50.0% |
| group_by | 18 | 9 | 50.0% |
| null_handling | 16 | 8 | 50.0% |
| multi_join | 12 | 6 | 50.0% |
| top_n | 11 | 5 | 45.5% |
| distinct | 11 | 5 | 45.5% |
| case | 14 | 6 | 42.9% |

Feature rates sit in a narrow 43–58% band and track overall difficulty rather
than any single SQL construct. No construct is individually broken; `having`
(n=2) is too small to read.

---

## 4b. Retrieval comparison — channels, fusion and the re-ranker

Full tables in `retrieval_comparison.md` / `.json`. Gold set is a **proxy**: the
tables the reference SQL uses, intersected with the 62 real annotated tables.
It scores retrieval against one particular way of writing each query, so the
absolute levels are pessimistic lower bounds. Every arm is scored against the
same proxy, so the **comparison between arms** is the meaningful part.

All four rankings come from a single retrieval call per question —
`select_relevant_tables` records each candidate's per-channel and fused rank —
so no arm is a re-implementation of another.

### Channels, before the LLM re-ranker (mean over 30 questions)

| Arm | R@3 | R@5 | R@10 | nDCG@3 | nDCG@10 | MRR |
| --- | --- | --- | --- | --- | --- | --- |
| dense — whole-table document vector | 0.333 | 0.467 | **0.666** | 0.406 | 0.519 | 0.559 |
| dense — identity/heading vector | 0.389 | 0.482 | 0.613 | 0.514 | **0.569** | 0.735 |
| lexical — `ts_rank_cd` (the BM25 analogue) | 0.351 | 0.467 | 0.592 | 0.465 | 0.516 | **0.763** |
| **hybrid — RRF over all three** | **0.467** | **0.524** | 0.632 | **0.532** | 0.555 | 0.670 |

### Hybrid versus the strongest single dense channel

| Metric | dense document | hybrid RRF | delta | % delta |
| --- | --- | --- | --- | --- |
| recall@3 | 0.333 | 0.467 | +0.135 | **+40.4%** |
| recall@5 | 0.467 | 0.524 | +0.057 | +12.3% |
| recall@10 | 0.666 | 0.632 | −0.034 | **−5.1%** |
| nDCG@3 | 0.406 | 0.532 | +0.126 | **+31.1%** |
| nDCG@10 | 0.519 | 0.555 | +0.036 | +7.0% |
| MRR | 0.559 | 0.670 | +0.111 | +19.9% |

**Hybrid fusion is justified, but only at the top of the ranking.** It is worth
+40% recall@3 and +31% nDCG@3, and it loses 5% of recall@10. Since the prompt
receives ~15 tables, not 3, the deep-recall loss is the figure that actually
bears on answers — so fusion's benefit is smaller in practice than the headline
+40% suggests. Two incidental findings: the **lexical channel has the best MRR
of any arm** (0.763 — when it fires, it fires precisely), and the **identity
vector, not the document vector, has the best nDCG@10**, which is consistent with
the earlier `PYEMPMAS` 24th-vs-1st observation that motivated migration 026.

### Split by how many tables the reference joins

| Question shape | n | dense doc | identity | lexical | hybrid | what was sent | tables sent |
| --- | --- | --- | --- | --- | --- | --- | --- |
| focused (gold 1–2 tables) | 16 | **0.844** | 0.688 | 0.781 | 0.781 | 0.781 | 14.6 |
| mid (gold 3–5) | 2 | 0.834 | 0.834 | 0.834 | 0.834 | 0.667 | 13.5 |
| wide (gold 6–9) | 12 | 0.401 | **0.478** | 0.299 | 0.400 | 0.379 | 15.4 |

This is the most useful cut in the whole comparison. Retrieval is adequate for
focused questions (~0.78–0.84) and **collapses on the wide attendance-engine
questions (~0.30–0.48)** — the same questions where answer accuracy is worst
(leave 37.5%, attendance 50%). On that wide subset the ordering **inverts**:
identity-only (0.478) beats hybrid (0.400), and lexical collapses to 0.299. RRF
weights ranks equally, so on long multi-clause questions the weakest channel
drags the fused ranking below the best single channel. Fusion is helping the
easy half and hurting the hard half.

### The LLM re-ranker and the post-retrieval appends do not pay off

| Arm | mean recall over the tables the model received |
| --- | --- |
| hybrid RRF, top 10, before re-rank | 0.632 |
| what the pipeline actually sent (~15 tables) | **0.613** |

Recall should rise monotonically as more tables are added, so a **lower** figure
over a **larger** set means the re-ranker and appends are displacing tables the
fusion had already found. Per example: recall **fell** on 5 (H37, H44, H45, H62,
H64), **rose** on 4 (H36, H47, H52, H68) and was unchanged on 21.

So the stage costs ~5 extra tables of prompt (and the LLM call that chooses them)
for no net recall gain. Combined with §9's observation that the re-ranker names
2.4 tables while 14.9 are sent, the re-ranking/append stage is the clearest
candidate for removal-or-rework in the retrieval path — but it needs its own
A/B on answer accuracy, not just on this proxy, before being switched off.

## 5. Retry gate

| | |
| --- | --- |
| Trigger rate | **13/29 = 44.8%** |
| Triggers by kind | semantic critic 11, execution error / empty join 4, syntax or validation 4 |
| Recovery (first attempt failed → final correct) | **4/13** — H13, H36, H45, H47 |
| Regression (first attempt correct → final wrong) | **0/13** |

**No regressions**: the gate never turned a correct first answer into a wrong
one on this set, which is the property that matters most for a retry loop.

A limitation to be explicit about: the pipeline returns one final SQL per
invocation, so in-pipeline retries (syntax, critic, execution) are counted but
not independently graded. A separate per-attempt verdict exists only where the
harness re-ran a whole example. The four recoveries above are therefore
harness-level re-runs; in-pipeline recovery shows up as a retry count on a case
that ultimately passed.

**Error classes the gate handled well:** transient empty/zero-row joins and
single invalid identifiers on base tables — these were repaired within the
syntax budget.

**Error classes it handled badly:** repeated `ORA-00904` on CTE-qualified
columns. H43 consumed all four escalations on `ORA-00904`/`ORA-00905` and never
produced runnable SQL (§7).

---

## 6. Semantic critic

| Critic verdict | n |
| --- | --- |
| `skipped_error` | 17 |
| `skipped_simple` | 5 |
| `fail_final` | 2 |
| `pass` | 2 |
| `verified_fix` | 1 |
| `skipped_budget` | 1 |
| `fail` | 1 |

**The critic produced no usable verdict on 17 of 29 examples (59%).** The cause
is pre-existing and not introduced here: `semantic_critic` requests
`num_predict=500` with `reasoning_effort="high"`, and on a reasoning model the
hidden chain-of-thought can consume the entire output budget, returning a
zero-length reply with `finish_reason='length'`. That is correctly classified
`skipped_error` and fails open, so it is an availability-preserving design — but
the capability is absent in the majority of hard cases. `num_predict=500` is
identical in `origin/main`, `24fdb8b`, `7b83884` and `6f8f5b0`, and
`NL_QUERY_PIPELINE.md` already records a `finish_reason=length` trace.

It was deliberately **not** tuned mid-benchmark: changing it would have been an
unmeasured adjustment made while watching the score. Raising the critic's output
budget is the first recommendation in §10.

---

## 7. Stage-level failure analysis

Which stage produced the first wrong SQL, across the 13 non-correct examples:

| Stage | n | examples |
| --- | --- | --- |
| Generation — wrong column or measure chosen | 5 | H04, H40, H44, H73, H76 |
| Generation — wrong row scope (filter/grain) | 4 | H29, H31, H51, H52 |
| Retrieval — a required table was never sent | 2 | H55, H62 |
| Generation — invalid identifier, unrecoverable | 1 | H43 |
| Judgement upheld against the pipeline | 1 | H41 |

**Retrieval is not the dominant cause.** Proxy recall (labelled: derived from the
reference SQL, restricted to the 62 real tables) is **98/119 = 82.4%**, with 11
of 29 examples missing at least one reference table. But only H55 and H62 fail
*because* of it:

- `PYWKNMAS` missing in 5 cases (H43, H44, H46, H47, H51, H52). It is the
  weekday/working-day calendar with **2 rows** and almost no descriptive text, so
  it cannot compete on any retrieval channel. Three of those five still scored
  correct, so the model worked around it — but it is a systematic blind spot.
- `PYCODMAS` missing in 3 cases (H29, H55, H56). For **H55** ("How many employees
  are there in the HR department?", reference 3 rows, generated 1) the lookup
  master's absence means "HR department" could not be resolved to a code.
- H51 and H52 were each missing six attendance-engine tables, and both returned
  the wrong row set.

**Generation is the dominant cause (10 of 13).** The characteristic failure is a
*plausible but wrong column*, not malformed SQL. The clearest instance is H04:

| | reference `PYYRLORG` | generated `PYYRLATN` |
| --- | --- | --- |
| ANNUAL LEAVE | 1 | 18 |
| MEDICAL LEAVE | 14 | 365 |
| SICK LEAVE (half pay) | 0 | 999 |

`PYYRLORG` is annotated "Yearly leave entitlement per type"; `PYYRLATN` is
annotated as an annual cap with 999/365 sentinels. The annotations *do*
distinguish them, and both were in the prompt, so this is a comprehension
failure rather than a metadata gap.

**H43 — the only unrecoverable failure, and a real validator gap.** Its SQL
aliases `e` to a CTE (`emp_2024`) which projects `emp_code`/`emp_name`, then
also references `e.PYEMPCDE`, `e.PYSTATUS`, `e.PYSTDATE` — the physical names
the CTE renamed away. Oracle rejects these with `ORA-00904`.
`sql_validator.find_hallucinated_columns` **skips CTE/derived-table qualifiers
by design** (their outputs are not in the DDL), so it caught only the base-table
mistakes (`l.PYSTRDTE`, `l.PYCLSDTE`) and let every CTE-qualified invention
reach the database. With 9 CTEs in the query, that is where the model's errors
land, and all four escalations were spent on statically-detectable errors.

---

## 8. Failures, re-runs and timeouts

Every non-correct example, with reason, is tabulated in `metrics.md` and
`summary.csv`. Re-runs:

| Example | Attempts | Outcome |
| --- | --- | --- |
| H31 | 2 of 4 escalations used | "could not build a valid query" at 120 s and 240 s, then produced SQL; final `WRONG_ROWS` (151 → 100) |
| H43 | 4 of 4 used (120 → 240 → 480 → 600 s) | `ORA-00904` / `ORA-00905` every time; final `EXEC_ERROR` |

**No example hit a statement timeout, and none was dropped.** Every one of the
30 ended with a recorded outcome. No fallback answer was substituted anywhere;
the one case that produced no SQL is reported as `EXEC_ERROR`, which is a
failure.

**Latency and context:**

| | |
| --- | --- |
| End-to-end per example | p50 **138.7 s**, p95 **294.0 s**, max **372.5 s** |
| Final prompt size | avg **125,199 chars** (~31,300 tokens), max **175,516** (~43,900) |
| Prompts over 100k chars | 19/29 |
| Tables sent to the model | avg **14.9**, max 18 |
| Reranker's own verdict | fired 29/29; named avg **2.4** tables as needed |

---

## 9. Negative findings, stated plainly

1. **The curated dialect delivered no measured accuracy gain on this set**, and
   cannot be credited with one. It was inert before this work (D2), so no
   before/after on the same 30 items exists. The one clean demonstration is a
   single question: with the dialect present the model wrote
   `PYLEVSTS IN ('APR','CLO')` with `PYAPPDTE` and returned 1,585, the figure the
   dialect documents, where the inert prompt left it free to write `= 'APR'` and
   return 0. That is a mechanism, not a rate.
2. **Prompt section reordering is not revisited here** and remains a measured
   null result from earlier work (`legacy` 13/15 vs `v2a` 11/15, p=1.000).
   `sql_prompt_layout` stays `legacy`.
3. **The LLM re-ranker is not reducing context.** It named 2.4 tables on average
   while 14.9 were sent — the baseline window is protected and further tables are
   appended by join hubs and rule `required_tables`. A single-table question
   carried 17 tables and 164k characters. Nothing was truncated, but the model is
   reading ~31k tokens per question and p50 latency is 139 s.
4. **The semantic critic is absent in the majority of hard cases** (59% no usable
   verdict) and so cannot be credited with the 0 retry regressions.
5. **Two query rules are dropped on 20 of 29 examples** — "Evening and overtime
   days" and "Leave days and leave categories" — over the 8,000-char
   `query_rules_max_chars` budget. Both are leave/overtime definitions, i.e.
   exactly the guidance the weakest domain needs. **Leave is the worst domain at
   37.5%.** That co-occurrence is suggestive, not demonstrated.
6. **The critic's schema cap does not hold.** "Mandatory sections exceed the
   24000-char cap by 7,743 / 10,710 chars — included anyway" recurred throughout.
   Intended behaviour, but the configured number is not the operative one.
7. **Value grounding is unconfigured for this datasource** — `m3_code_lookup_sources`
   and `m3_code_domains` are both empty, and `code_domain_grounding_enabled` is
   `False`. The B1/B2 machinery contributed nothing to this run.
8. **Enriched semantic grounding never ran.** `grounded_semantic_contract` is
   `{bindings: [], unresolved: []}` on every example because
   `retrieval_plan_mode="off"` with `plan_critic` and `sufficiency` both false.
   Gated off by configuration, not broken.
9. **Few-shot and known-mistakes blocks were empty on all 29** — correctly, since
   this datasource has no feedback corpus (`nl_query_examples` 0,
   `nl_query_history` 9 rows with 0 thumbs-up and 0 failures, `m3_known_mistakes`
   0, `glossary_terms` 0). The retrieval-remediation work on those blocks is
   therefore untested here.
10. **Async unit coverage was unverifiable at the start** — the venv was missing
    all five pinned pytest plugins and ran pytest two majors ahead of the pin.
    Restored, but 32 pre-existing failures in the targeted files remain (stale
    fixtures, §3).
11. **One golden item is wrong** (H38, superseded headcount definition) and one
    has a mislabelled column (H41's `days_after_7pm` for a 6:30 pm threshold).
    Attendance-engine references also carry full-report columns the questions do
    not ask for, which is what made the strict scorer so harsh.

---

## 10. Remaining risks and next steps

Ordered by expected value, with the evidence each rests on.

1. **Raise the semantic critic's output budget.** `num_predict=500` with
   `reasoning_effort="high"` yields no verdict on 59% of cases. This is the
   cheapest change with the clearest diagnosis; it needs its own before/after on
   these 29 items, because today the critic cannot be credited or blamed.
2. **Teach `find_hallucinated_columns` about CTE projections.** sqlglot's
   `traverse_scope` already exposes each scope's output columns, so a reference
   to a column a CTE does not project is statically detectable. This is the one
   unrecoverable failure (H43) and it wasted all four escalations.
3. **Fix the two golden items** (H38's headcount definition, H41's column label),
   and consider splitting the attendance-engine references so the answer columns
   are distinguishable from report-garnish columns. That would remove most of the
   strict/adjudicated gap and make future runs scoreable without human judgement.
4. **Give the tiny dimension tables a retrieval path.** `PYWKNMAS` (2 rows) is
   structurally unretrievable. Either declare it as a rule `required_tables`
   dependency on the working-day rules, or add identity text. It was missing in 5
   of 29 cases.
5. **Raise `query_rules_max_chars` or split the two oversized rules.** They are
   dropped on 20 of 29 examples and both concern leave/overtime, the weakest
   domain. Measure the change; do not assume the correlation is causal.
6. **Revisit context size.** 14.9 tables and ~31k tokens per question at p50
   139 s, when the re-ranker itself names 2.4 tables. The earlier adaptive-k
   attempts regressed and are documented dead ends, so this needs a fresh
   measurement rather than re-enabling them.
7. **Configure value grounding (B1/B2) for this datasource**, then re-check
   whether the D11 guard relaxation is still load-bearing. Note that
   `lookup_filter_issues` does not currently consult grounded codes at all, so
   grounding alone would not have fixed D11 — that gap is worth closing too.
8. **Re-run the full unit suite** now that the plugins are installed, and
   refresh the 32 stale fixtures in a dedicated commit with its own measurement.
9. **Repoint a suite at ERA HR DB.** No entry in `eval/datasets/__init__.py`
   targets this datasource; this run used explicit ids. A fourth suite (or an
   `EVAL_ORBHRM_DATASOURCE_ID` convention) would make it a standing gate.
10. **Treat 55.2% as a floor, not a verdict.** It is one 29-case sample on the
    hardest tier of a legacy schema, with the critic mostly absent, two rule
    blocks dropped, and no feedback corpus. The honest summary is that the
    pipeline now works end-to-end, is correct on most medium-difficulty
    questions, and fails predominantly by choosing a plausible-but-wrong column
    or row scope on the hardest attendance and leave questions.
