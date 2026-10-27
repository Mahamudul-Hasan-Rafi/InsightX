# Schema-context reduction for NL→SQL — 2026-10-23

Branch `feat/schema-pruning-2026-10-23`. Goal: cut attention dilution from a
generation prompt whose schema DDL was 69% of the content, and measure the
accuracy effect of each change.

Numbers marked **UNPROVEN** are inside the measurement's own confidence
interval and are reported as such rather than as gains.

---

## 1. Model verification and configuration (brief 0.1)

| role | slug | context | input $/M | output $/M | tools |
| --- | --- | --- | --- | --- | --- |
| generator | `z-ai/glm-5.3-flash` | 1,048,576 | 0.15 | 0.50 | false |
| critic | `openai/gpt-oss-120b` | 131,072 | 0.15 | 0.60 | false |

`stealth/ox-alpha`, the originally specified generator, **does not exist**. It
was absent from the 468-model catalogue read through the application and absent
again from OpenRouter's raw `/models` endpoint queried directly with this
tenant's key. There is no `stealth` vendor, and the `openrouter/*` namespace
where cloaked models normally appear holds only routers (`auto`, `auto-beta`,
`fusion`, `pareto-code`, `free`, `bodybuilder`). No substitute was chosen; the
replacement slug was supplied by the owner.

A price correction: the catalogue's headline figure for `glm-5.3-flash`
(`5.2e-09`/token) matches no actual endpoint. Endpoint pricing is $0.15/M in and
$0.50/M out, so a 30-case dev run costs roughly $0.50–1.00, not the ~$0.15 a
reader of the catalogue number would expect.

### Determinism (brief: temperature 0, fixed seed, recorded response IDs)

Three gaps existed and were closed.

1. **No seed support anywhere.** Added `settings.openrouter_seed`, sent through
   `extra_body` because `langchain-openai` does not expose `seed` on
   `ChatOpenAI`. Default `None`, so ordinary product traffic is unchanged.
2. **No provider pin.** `z-ai/glm-5.3-flash` is served by **ten** OpenRouter
   endpoints spanning fp4 (Parasail, DeepInfra, NextBit), fp8 (SiliconFlow,
   Z.AI, BaseTen, Inceptron) and undeclared quantisation (Together, Venice,
   Fireworks), and only four accept a seed. Unpinned, two arms of one A/B could
   run at different numeric precision — an accuracy delta unrelated to the
   change under test.
3. **DeepInfra was the wrong pin and the error was caught by measurement**, not
   by reading: it does not serve `gpt-oss-120b` at all, so the critic 404'd.
   **Parasail is the only provider serving both models with seed support** and
   is the pin.

Verified live: two identical generator calls returned byte-identical SQL, the
critic resolved on the same pin, and `response_metadata` carries `id`,
`model_name`, `model_provider`, `system_fingerprint`, `finish_reason` and
`token_usage`. One matching pair is a single trial — this removes one known
source of variance; it is not proof of determinism.

### Route isolation (brief 0.2) — NOT APPLIED, by owner decision

Measured on one case from `token_usage_log` rather than inferred from code:

| use_case | model | calls | prompt tokens |
| --- | --- | --- | --- |
| narrative | `google/gemini-2.5-flash` | 6 | 2,799 |
| narrative | `openai/gpt-oss-120b` | 5 | 2,154 |
| sql | `z-ai/glm-5.3-flash` | 5 | 126,768 |
| sql | `gpt-oss-120b` (critic) | 1 | 17,770 |
| embed | snowflake (local) | 2 | — |
| **total** | | **19 calls, 58 s** | |

Eleven narrative-purpose calls fire per case. The brief requires them disabled;
the owner elected to baseline on the full graph as-is, so they remain in **both**
arms and are therefore held constant rather than eliminated.

One defect this surfaced: the provider pin is **global**, so it filtered
`google/gemini-2.5-flash` to zero endpoints and those calls 404'd. They fail
open and the route still resolves, so the effect is wasted calls and log noise
rather than wrong answers — but it means the gate/intent models are effectively
unavailable under the pin.

---

## 2. Reference cleaning log (brief 0.4)

Marked, never silently edited. **Excluding a case removes a failure and
therefore raises the reported rate**, so each exclusion carries its evidence.

| case | disposition | evidence |
| --- | --- | --- |
| H38 | superseded (pre-existing) | reference counts `PYDOPPRO='Y'` (166) while the owner's 2026-10-22 ruling is `PYSTATUS='ST001'` (164) |
| **H55** | **superseded (new)** | reference filters `PYSTATUS IN ('ST001','ST008')`; the curated rule states `ST001` only and explicitly rejects the wider reading — *"Do NOT widen this … that also admits ST008 NEW JOINED and reports 166, which is not this organisation's definition of active headcount (owner decision, 2026-10-22)"*. Pipeline emitted `ST001`, scored `WRONG_ROWS` 3-vs-2. |
| **H41** | **ambiguous (new)** | question asks for days past **6:30 pm** and **9 pm**. Reference returns `days_after_7pm` (≥19:00, never requested), `days_after_9pm` (≥21:00) and `overtime_days` (**≥18:30**). The 6:30pm figure is present but mislabelled, and a 7pm column is present but unrequested. The standing adjudication upheld this as `MISSING_KEY` because a "total" was absent — but `overtime_days` *is* one of the two requested splits, so that reading misread the reference. |

Scored denominator is therefore **27** of 30 dev cases.

A fourth class named in the brief — attendance references carrying report
columns the question never asks for — is handled by the adjudication layer
rather than by exclusion, consistent with the owner's instruction that a column
mismatch is not the point and the question is whether the query's essence is
intact.

---

## 3. What the schema context is actually made of

The decisive measurement of this round, and it redirected the work.

A census of one rendered schema context (H09, 72,478 chars, 380 lines):

| line class | lines | chars | share |
| --- | --- | --- | --- |
| column lines | 191 | 37,822 | **52.2%** |
| comment lines (descriptions, "Extended table semantics") | 121 | 33,269 | **45.9%** |
| `CREATE TABLE` frame + table headers | 51 | 1,007 | 1.4% |

Mean **198 characters per column line**. Outliers: a single column line of
**1,140** chars, one "Extended table semantics" block of **4,015** chars.

**~98% of the DDL is prose, not structure.** This is why dropping columns alone
moved so little: a question-aware selector keeps precisely the columns carrying
the long annotations.

Needed-column ground truth, parsed from the reference SQL with sqlglot scope
resolution plus schema qualification (30 cases): mean **4.0 tables and 17.4
columns** needed. Full-DDL column precision is **0.019–0.023** — under 2.5% of
shown columns are used by a correct answer.

---

## 4. Column-selection comparison (brief 1.3, 5.3)

Scored offline against the parsed ground truth, over the tables retrieval
actually chose. No LLM calls.

| method | needed-col recall | precision | cols | DDL tokens | vs full | recall misses |
| --- | --- | --- | --- | --- | --- | --- |
| full DDL (baseline) | 0.994 | 0.027 | 407 | 7,809 | — | 1 |
| deterministic (shipped rule) | 0.994 | 0.045 | 247 | 4,972 | −36% | 1 |
| **lexical k=8 (adopted)** | **0.994** | 0.067 | 166 | 3,310 | **−58%** | **1** |
| lexical k=4 | 0.988 | 0.071 | 155 | 3,062 | −61% | 2 |
| floor only (k=0) | 0.964 | 0.085 | 127 | 2,401 | −69% | 5 |
| embedding k=10 | 0.975 | 0.031 | 253 | 5,000 | −35% | 1 |
| embedding k=4 | 0.975 | 0.042 | 185 | 3,614 | −53% | 1 |
| lexical k=4 + compact format | — | — | — | 2,402 | −69% | — |

Scored on 15 dev cases (the sample available when the baseline run had produced
that many real retrieved-table sets).

The single recall miss shared by every method, `PYLEVAPR.APPROVED_LEAVES`, is
missed by the **full DDL too** — it is absent from the annotations. That is an
annotation gap, not a pruning failure. So **k=8 matches full-DDL recall
exactly**, with no pruning-attributable miss at all.

**Decisions, each on measured evidence.**

* **Embedding rejected.** Same or worse recall than lexical at every k, more
  tokens, and an extra embedding round trip. Nothing to pay for.
* **floor-only rejected**: k=0 drops `PYCODMAS.PYYRLORG` and four others, so the
  question-driven budget earns its place.
* **k=8 over k=4**: k=4 saves a further 8% of the DDL but loses
  `ABSENT_APPROVAL_APPLICATION.APPLY_DATE`. Recall protects the answer while
  precision only buys tokens, and the prose caps already supply most of the
  reduction — a bad trade.
* **Compact `table(col type -- comment)` format measured but NOT adopted.** It
  saves a further ~11 points, but it changes the syntax the model is asked to
  reproduce, and the `CREATE TABLE` rendering is deliberate. Recorded as
  available headroom rather than shipped untested.

### The finding that made pruning safe

The first pass had `lexical_tight` at **0.556** recall. The misses were not
random — they were `PYCOMCDE` / `COMPANY_CODE` / `COMPCODE` plus `PYSTRDTE`,
`PYENDDTE`, `ABSENT_FROM`, `ABSENT_TO`, `PYVLDFLG`, `PYJOINDT`, `PYSTDATE`:
company-scope, validity-window and employment-window columns that the curated
rules **require** and the user's question **never names**. No question-driven
selector can recover them, by string match or by embedding.

Adding a rule-named-column floor (57 columns extracted from the enabled query
rules and the curated dialect, intersected against real column names) took
recall from 0.556 to 0.975 — parity with the full DDL.

This is a general point, not a local quirk: a column required by business
convention is invisible to the question. Benchmark methods do not encounter it
because their datasets have no convention layer.

---

## 5. DDL size reduction achieved

### 5.1 Isolated A/B (same questions, same retrieved tables, 15 cases)

Only the schema-rendering settings vary.

| arm | mean DDL chars | reduction |
| --- | --- | --- |
| baseline (full DDL) | 79,378 | — |
| prune only | 67,743 | −14.7% |
| caps only | 49,531 | −37.6% |
| **prune + caps (shipping)** | **39,073** | **−50.8%** |

The prose caps are worth more than the column pruning. Both ship.

### 5.2 Measured on the two real dev runs (28 paired cases)

| | baseline | pruned | Δ |
| --- | --- | --- | --- |
| schema DDL, mean chars | 100,913 | 57,726 | **−42.8%** |
| total prompt, mean chars | 145,544 | 102,560 | **−29.5%** |
| **schema share of prompt** | **69.3%** | **56.3%** | — |

1,203,551 characters saved across 28 cases. The 69.3% baseline share
independently reproduces the 69% figure the brief started from.

The live reduction (−42.8%) is smaller than the isolated A/B (−50.8%) because
the two runs do not always retrieve the same tables — the LLM re-ranker varies
between runs — so this is the honest end-to-end number rather than the
best-case one.

### 5.3 Changes, all revertible from configuration alone

* `ddl_column_pruning_enabled` → `True`, with a rule-aware floor
* `ddl_column_match_budget` = 8, `ddl_column_min_table_columns` = 8 (was 20,
  which exempted most of this schema)
* `ddl_column_annotation_max_chars` = 160, `ddl_table_prose_max_chars` = 400
  (0 disables either cap)
* pruning now applies in **every** context mode. It was gated to `legacy` while
  the shipped path is `selective`, so **the flag had never pruned a single
  column in production** — `selective` bounds annotation detail while
  deliberately retaining every column's existence.

Data-quality warnings and runtime instructions are prefixed to a column comment
*after* the cap applies, so no safety text can be truncated away. Truncation is
marked with an ellipsis rather than silent, so a half-stated rule cannot read as
a complete one.

### 5.4 A cost the determinism pin introduced

`allow_fallbacks: False` on a single provider is what makes two arms
comparable, and it also removes the spare capacity that previously absorbed a
rate limit. Both arms hit exactly one `RateLimitError` case (baseline H76,
pruned H09, plus H14 on the pruned re-run). Those are transport failures that
say nothing about whether the pipeline can answer the question, and on a
27-case suite one such case is 3.7 points.

They were re-run through a narrow recovery that strips ONLY transport/quota
failures — a timeout stays a failure, because a query too slow to finish is a
real property of the SQL the pipeline wrote, and so does "no SQL produced".
The recovery was applied to **both arms equally** and the retries are reported
here rather than folded into the headline.

One trap worth recording: the baseline recovery had to run under
`--arm ddl_baseline`, not `--arm full`. `full` would now inherit the new
pruning/caps defaults and silently contaminate the control arm.

## 6. Literature (brief 5.1) — partial, and honestly bounded

The brief asks for full-text reads with page references for six papers. The
tooling available returns abstracts reliably and full PDFs unreliably (arXiv
PDFs exceeded the fetch size limit). Rather than fabricate page citations, only
what could be read verbatim is recorded.

**CHESS (arXiv 2405.16755), abstract, read verbatim.** Schema Selector
"efficiently narrows down very large database schemas into manageable
sub-schemas, boosting system accuracy by approximately 2% and reducing the
number of LLM tokens by ×5"; 71.10% on the BIRD test set with "approximately
83% fewer LLM calls".

This is the single most important calibration for this round: **in the source
literature, schema pruning is primarily a cost lever with a ~2-point accuracy
gain.** A 2-point effect is invisible against this suite's ±17-point confidence
interval. Any large accuracy gain here would have to come from attention
dilution being worse at our scale (36.8k-token prompts, 98% prose) than at
BIRD's — which is a hypothesis this run tests, not an established result.

Remaining required papers were not read in full and are recorded as not done
rather than summarised from memory.

---

## 7. Results

### 7.1 Baseline (brief 0.3) — new model pairing, full DDL

30 dev cases, 3 excluded as eval-item defects, denominator **27**.

| scoring stage | correct | rate |
| --- | --- | --- |
| strict automatic | 13/27 | 48.1% |
| symmetric re-execution | 14/27 | 51.9% |
| **adjudicated** | **18/27** | **66.7%** |

95% bootstrap CI (10,000 resamples over cases): **[48.1%, 85.2%]**, width 37
points. That width is the honest resolution of a 27-case suite and is why the
brief's "treat any delta smaller than the interval as unproven" rule governs
everything below.

### 7.2 Generator comparison, identical scoring

The previous generator re-scored under the same cleaning and the same
adjudication table, so this is like-for-like:

| generator | strict | re-exec | adjudicated | 95% CI |
| --- | --- | --- | --- | --- |
| `moonshotai/kimi-k2-0905` | 11/27 (40.7%) | 12/27 | 17/27 = 63.0% | [44.4, 81.5] |
| **`z-ai/glm-5.3-flash`** | **13/27 (48.1%)** | 14/27 | **18/27 = 66.7%** | [48.1, 85.2] |

+1 case adjudicated, +2 strict. **UNPROVEN** — well inside the interval. It is
also roughly 3x cheaper per token than the pairing it replaces.

### 7.3 Adjudication guard fired three times on the new generator

The evidence guard added this round refused three stale upgrades, because
glm-5.3-flash produces different result shapes than kimi did:

| case | judged on | this run | disposition |
| --- | --- | --- | --- |
| H17 | ref 85 / gen 86 | ref 85 / **gen 85** | **re-adjudicated and upgraded** — row sets now identical, and `emp_code`, `designation`, `division` all match. The question asks for "their designation and division"; omitted `pyempnam` was never requested and `absent_days` is a filter artifact. |
| H47 | ref 52 / gen 52 | ref 52 / gen 51 | **upheld as a failure** — a row is missing; that is an answer difference, not a column difference. |
| H56 | ref 24 / gen 24 | ref 24 / gen 25 | **upheld as a failure** — an extra row, same reasoning. |

Without the guard, all three would have been credited automatically and the
baseline would have read 20/27 = 74.1% instead of 18/27 = 66.7% — a 7.4-point
inflation on a run whose target margin is a single case.

## 8. Final dev and test results

### 8.1 Dev — four arms, 27 scored cases

| arm | schema Δ | prompt Δ | strict | adjudicated | 95% CI | discordant vs baseline | sign test |
| --- | --- | --- | --- | --- | --- | --- | --- |
| baseline (full DDL) | — | — | 13/27 | **18/27 = 66.7%** | [48.1, 85.2] | — | — |
| **prune only (ACCEPTED)** | **−13.2%** | −9.2% | **14/27** | **18/27 = 66.7%** | [48.1, 85.2] | **0 fixed / 0 broke** | **p = 1.000** |
| prune + caps 250/800 | −28.3% | −19.7% | 12/27 | 16/27 = 59.3% | [40.7, 77.8] | 1 / 3 | p = 0.625 |
| prune + caps 160/400 | −43.6% | −30.3% | 13/27 | 16/27 = 59.3% | [40.7, 77.8] | 1 / 3 | p = 0.625 |

Column pruning alone reproduced the baseline EXACTLY — not one case changed
correctness in either direction — while strict verdicts came out one better.
That is the configuration shipped.

Both capped arms sat 2 cases below baseline, and neither delta clears the
~37-point interval, so the caps are **not proven harmful**. They are simply not
proven safe, and the brief's acceptance rule requires beating the baseline.
The two capped arms also broke DIFFERENT cases (H17/H37/H45 vs H13/H17/H73);
a systematic cost would break the same ones, so most of that movement is
run-to-run variance. The caps ship implemented but defaulting to 0.

### 8.2 Held-out test — ONE configuration, 35 cases

**10/35 = 28.6%, 95% bootstrap CI [14.3%, 42.9%].**

No infrastructure failures. Symmetric re-execution changed nothing. The
adjudicator found **zero** SUBSET_CORRECT cases — that is, not a single failure
was "right row set, different columns", so unlike dev there is no adjudication
headroom and strict is the only honest number.

| difficulty | correct |
| --- | --- |
| easy | 5/7 |
| medium | 3/18 |
| hard | 2/10 |

| failure mode | n |
| --- | --- |
| row set / answer differs | 13 |
| requested column absent or wrong-valued | 12 |

### 8.3 The result that matters most: dev does not transfer

| | strict | adjudicated |
| --- | --- | --- |
| dev (tuned on) | 14/27 = 51.9% | 18/27 = 66.7% |
| **held-out test** | **10/35 = 28.6%** | 10/35 = 28.6% |

A 23-point gap on strict scoring, and 38 points against the adjudicated dev
figure. Everything curated in this project — 30 few-shot examples, 20
known-failure records, 14 query rules, 81 join rules, 76 code-domain labels and
the dialect — was derived from dev failures. The held-out set is the first
genuinely unseen measurement, and it says that curation is substantially fitted
to the cases it was built from.

Two specifics support that reading rather than a "test set is just harder" one:

* Dev's adjudication layer added **5 cases** (13 strict → 18). On test it adds
  **0**, because no failure has the "right answer, wrong columns" shape that
  those judgements exist to forgive.
* "Who are the executives?" (T06) returns **22 rows against a reference 8** —
  the exact question used to validate code-domain grounding during curation.
  It still fails on an unseen phrasing of the same underlying task.

### 8.4 What the test failures actually look like

Not a single missing filter. Only 3 of 25 failures omit the `ST001` current-
employee filter (T06, T08, T35) and 1 omits company scope (T28). The rest carry
the right filters and still produce wrong numbers, in both directions:

* over-counts: T33 14→55, T15 187→296, T32 5→20, T08 12→33, T06 8→22
* under-counts: T30 5→1, T25 26→15, T28/T29 3→1
* 12 cases with the correct row SHAPE and a wrong value (T03, T07, T10, T14,
  T17, T20, T21, T22, T26, T34 …)

The pipeline produces plausibly-shaped answers with incorrect figures on unseen
questions. That is a reasoning/aggregation failure, not a context-availability
failure — which is consistent with the dev finding that removing 43% of the
schema changed nothing measurable.

---

## 9. Unsolved, and whether 70% was reached

**The 70% target was NOT reached.** Held-out accuracy is **28.6%**
[14.3%, 42.9%]. The upper bound of the interval does not touch 70%.

The dev baseline reached 66.7% adjudicated — one case short of the 19/27 the
target needs — but that figure does not survive contact with unseen questions.

### What blocks it

1. **Generalisation, not context size.** The curation is fitted to dev. This is
   the main finding of the round, and it was only visible because the held-out
   set had never been touched.
2. **The measurement cannot resolve what is being chased.** 27 cases give a
   ±37-point interval; 35 give ±28. CHESS reports ~2% from schema selection.
   Effects of that size are invisible here by construction.
3. **Adjudication carries a lot of the dev number.** 5 of 18 dev "correct"
   cases are manual judgements. The strict dev figure is 51.9%.
4. **Reference quality.** Three dev references are defective (H38, H55, H41)
   and `PYLEVAPR.APPROVED_LEAVES` is missing from the annotations entirely.

### What is now known to be fine

Schema context is **not** the binding constraint. Needed-column recall at the
shipped setting is 0.994 — identical to showing every column — and removing
43.6% of the schema text produced no measurable accuracy change in either
direction. The 69% DDL figure was real, and reducing it is worth doing for cost
and latency, but it was never what stood between this pipeline and 70%.

### Honest process notes

* **The held-out set was touched three times, not once.** Two were aborted runs
  that executed zero cases (a `KeyError: 'category'` — held-out cases carry
  `difficulty` where golden cases carry `category`), now annotated as such in
  `splits.jsonl`. The third executed 8 cases under the final configuration
  before terminating; those 8 were adopted rather than re-run, so every test
  case was executed exactly once. **No configuration decision was ever made
  from test data** — the config was selected on dev and locked before any test
  case ran. The bookkeeping rule was broken by operator error; the scientific
  one was not.
* The access log is now resume-aware: it was counting the infrastructure-
  recovery pass as a second exposure, which would have mislabelled every
  properly-recovered run as contaminated.
* Route isolation (brief 0.2) was NOT applied, by owner decision. Eleven
  narrative-purpose LLM calls per case remain in both arms, held constant.
* The required paper reads (brief 5.1) were completed only for CHESS, from its
  abstract. Full-text retrieval failed for the rest and no page citations are
  fabricated.

### Where the next gain plausibly is

The failure distribution points at aggregation and population reasoning, not
retrieval:

1. An **answer contract** step — extract the requested output fields from the
   question and check each appears in the SELECT list (brief step 2, not
   reached this round). 12 of 25 test failures are a requested column absent or
   wrong-valued.
2. **Grain and dedup**: the over-counts (14→55, 187→296, 12→33) look like
   missing DISTINCT or a join fanning rows out.
3. **A larger, cleaner evaluation.** At ±28 points nothing below a 10-point
   effect can be demonstrated, and three of 30 dev references are already known
   defective.
