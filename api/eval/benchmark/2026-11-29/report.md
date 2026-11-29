# Public benchmarks — TPC-DS + JOB + BIRD, SQL-only (2026-11-29)

| Suite | Cases | Strict |
| --- | --- | --- |
| TPC-DS (configured) | 20 | 70.0% |
| JOB (configured) | 16 | 75.0% |
| BIRD dev, 3 databases | 33 | 45.5% |
| **All** | **69** | **59.4%** (41/69) |

Branch `spark-lakehouse-integration` (from `release/3.1.0` @ 3405fc8). Procedure
and design decisions: [`eval/BENCHMARKS.md`](../../BENCHMARKS.md).

## Setup

| | |
| --- | --- |
| SQL model | `z-ai/glm-5.3-flash` (OpenRouter, tenant InsightX), temperature 0 |
| Critic | `openai/gpt-oss-120b` (`SEMANTIC_CRITIC_MODEL_OVERRIDE`) |
| Pipeline | `--sql-only`: production retrieval → pruning → context build → generator → safety / syntax / requirements / semantic-critic gates → executor, all retry loops; no intent routing, no narrative |
| Off for the run | Langfuse, Elasticsearch prompt archive, OpenTelemetry, requirements LLM planner, result judge (as in `.env`), critic known-mistake persistence |
| Trials | 3 per case, majority outcome scored; noise floor = spread across trials |
| Data | TPC-DS SF1 (24 tables, ~19.5M rows) and JOB's IMDB (21 tables, ~74M rows), Postgres 16 |
| Datasource knowledge | AI annotations (100% structured), official FK relationships, dialect, 7 / 6 query rules, 55 / 158 annotated lookup rows |
| Cold start | no few-shot examples, no known mistakes on either datasource |

## Results

| Suite | Cases | Strict | Lenient | Trial mean (min–max) | Noise spread |
| --- | --- | --- | --- | --- | --- |
| **TPC-DS, configured** | 20 | **70.0%** (14/20) | 70.0% | 68.3% (65.0–75.0%) | 10.0 pp |
| **JOB, configured** | 16 | **75.0%** (12/16) | 87.5% (14/16) | 68.8% (62.5–75.0%) | 12.5 pp |
| **Combined** | **36** | **72.2%** (26/36) | 77.8% (28/36) | | |
| TPC-DS, cold (annotations + relationships only) | 16 | 68.75% (11/16) | 68.75% | 70.8% (62.5–81.3%) | 18.75 pp |

Retrieval was not the problem anywhere: **selected_recall = 1.000** on TPC-DS
and **0.991** on JOB. Every table a correct answer needs reached the prompt in
35 of 36 cases, and column recall is ≥ 0.996.

By category:

| Suite | simple | join | nested | analytical |
| --- | --- | --- | --- | --- |
| TPC-DS | 3/3 | 5/6 | 5/8 | 1/3 |
| JOB | — | 9/10 | 3/6 | — |

### Effect of the datasource knowledge (TPC-DS, same 16 cases)

| | cold | configured |
| --- | --- | --- |
| passed | 11/16 (68.75%) | 13/16 (81.25%) |
| fixed | — | T05, T07, T16 |
| regressed | — | T08 |

+12.5 pp, but the cold run's own trial spread is 18.75 pp, so by the harness
rule this is **not a measurable improvement** on 16 cases. It is direction only.
The three fixes are the cases the cold run failed on unrequested filters.

## Failures (configured)

| Case | What went wrong | Layer |
| --- | --- | --- |
| T08 | summed `cs_ext_sales_price` (line total) for "total sales price"; the reference sums `cs_sales_price`. Passed 3/3 cold, so **possibly a regression caused by the new dialect wording about ext_ vs unit amounts** | critic_miss |
| T12 | `UPPER(web_company_name) LIKE '%PRI%'` instead of `= 'pri'`, which broadens the filter | unrequested_filter |
| T15, T17 | percentage `ROUND(…, 2)` — correct calculation, but the reference is unrounded and the matcher compares at 1e-6. The SQL prompt does not ask for rounding; the model adds it | generation_reasoning |
| T18 | "shipped from more than one warehouse" checked only among the filtered lines (`HAVING COUNT(DISTINCT warehouse) > 1`); the reference checks every line of the order | generation_reasoning |
| T20 | used `ss_ext_sales_price` although the question says "sum of sales price" (253 vs 121 rows) | unrequested_filter |
| J01 | dropped the "production companies" company-type filter (2 of 3 trials) | generation_reasoning |
| J07 | added `kind = 'movie'` and case-insensitive LIKE. **Partly the question's fault**: it says "movies" where JOB means any title. Left as written; changing a question after seeing results would tune the test | generation_reasoning |
| J08 | read "rating" from `movie_info` instead of `movie_info_idx`; the critic did not catch it | critic_miss |
| J16 | added an unrequested `role_type.role = 'writer'` filter | generation_reasoning |

Two recurring patterns: **measure choice** (`ext_*` line totals vs unit
`sales_price`: T08, T20) and **unrequested broadening or narrowing** (fuzzy
`UPPER … LIKE`, an extra kind/role filter: T12, J07, J16). Both are the same
failure families the ORBHRM/EKYC work tracks as `unrequested_filter`.

## Caveats

- Small suites: one case moves TPC-DS by 5 pp and JOB by 6.25 pp, and seven
  JOB cases flipped across trials. Treat the numbers as ±10 pp.
- Questions were written for these suites, since TPC-DS business questions
  needed their parameters filled in and JOB has none. They are not an external
  NL benchmark. BIRD would be the externally authored comparison.
- The TPC-DS presentation `LIMIT 100` was removed from 9 references (see
  BENCHMARKS.md §5).
- Strict matching is unforgiving of rounding (T15, T17 would pass under a
  2-decimal tolerance).
- One model only (`glm-5.3-flash`). Scorecards are comparable only under the
  same SQL model.

## BIRD dev (with evidence + official descriptions)

33 BIRD dev questions over three databases: question and evidence verbatim,
BIRD's gold SQL translated to Postgres, and each question kept only if the
translation reproduces the gold result exactly. Same pipeline, model and
settings as above. Annotations: BIRD's official `database_description` text
first, AI-generated fields second. Plus official FK relationships, dialect,
query rules and lookup rows (`status`: 134; `products`: 500 of 591).

| Database | Cases | Strict | Trial mean (min–max) | simple | moderate | challenging |
| --- | --- | --- | --- | --- | --- | --- |
| financial | 12 | 50.0% (6/12) | 47.2% (41.7–50.0%) | 3/4 | 3/4 | 0/4 |
| formula_1 | 12 | 25.0% (3/12) | 22.2% (16.7–25.0%) | 1/4 | 2/4 | 0/4 |
| debit_card_specializing | 9 | 66.7% (6/9) | 63.0% (55.6–66.7%) | 3/4 | 3/4 | 0/1 |
| **BIRD total** | **33** | **45.5%** (15/33) | | 7/12 | 8/12 | 0/9 |

selected_recall = 1.000 on all three: retrieval reached every needed table.

### Why BIRD scores lower — the 18 failures

| Group | Cases | What happened |
| --- | --- | --- |
| **Unrequested `ROUND(…, 2)`** | B0169, B0944, B0954 | Correct calculation, rounded. **Each passes when the ROUND is removed** (re-executed and re-scored). BIRD's exact-match scoring counts this wrong, as ours does |
| **Arguably correct, scored wrong** | B1476, B0847, B0149 | B1476: right answer (402,524,570.17 vs …16999483), failed by an **eval-matcher bug** (below). B0847: **BIRD gold bug** — SQLite sorts the NULL `q2` first, so the gold names a driver with no q2 time; ours excludes NULLs. B0149: gold lists 461 duplicate rows of one value; ours returns it once (DISTINCT) |
| Projection / shape | B0849, B0850, B0865, B0866, B1475 | Missing DISTINCT (76 race rows instead of 3 names), races.url instead of circuits.url, ids/codes instead of names, a spurious LIMIT 1, and GROUP BY without the outer COUNT (1,123 rows instead of one count) |
| Wrong source | B1477 | Answered "gas use" from `transactions_1k` with product IDs taken from the grounded lookup rows, instead of `yearmonth` consumption. **The lookup-row grounding misled it here** |
| Rule-induced | B0090 | Added `disp.type = 'OWNER'` for "eligible for loans", following the official documentation's "only owners can apply for loans" that the financial query rule repeats; BIRD's gold counts accounts that *have* a loan |
| Hard / ambiguous | B0094, B0095, B0116, B0896, B0955 | Multi-step questions whose gold encodes one specific reading (e.g. B0955 parses time strings where ours uses the milliseconds column) |

If the six cases in the first two groups are counted as correct, the result
is **21/33 (63.6%)**. That figure is a diagnostic, not the score.

**Eval-matcher bug (found here, not fixed on this branch).**
`eval/matcher._col_key` buckets floats with `round(v, 6)`, i.e. six *decimal
places*, while the documented tolerance is *relative* 1e-6. For large sums, two
float-summation orders differing at 1e-11 relative land in different buckets
and a correct answer scores `FAIL_ROWS`. Re-scoring every failure of all five
runs with relative bucketing flips only B1476. Fixing it changes scoring for
every suite, including the EKYC/ORBHRM baselines, so it is left for a
separate, reviewed change.

### Context

Published BIRD dev numbers (with evidence) range from about 55% for
GPT-4-class prompting to about 75–80% for the best agentic systems, on all
1,534 questions in SQLite. These 33 questions are a small, Postgres-translated
sample answered by `glm-5.3-flash`, so they are not directly comparable and
are only a check on how this pipeline behaves on externally written questions.
The clearest lesson is the gap to TPC-DS/JOB (70–75%): BIRD grades the exact
projection and literal reading of terse questions, and this pipeline's habits
— rounding, adding DISTINCT/LIMIT or not, choosing names over ids — cost points
there that the other suites forgive.

## Files

- `tpcds_configured.{json,md}`, `job_configured.{json,md}` — the scored runs
- `tpcds_cold.{json,md}` — the 16-case run before dialect/rules/lookup rows
- `bird_financial.{json,md}`, `bird_formula_1.{json,md}`, `bird_debit_card_specializing.{json,md}` — BIRD runs
