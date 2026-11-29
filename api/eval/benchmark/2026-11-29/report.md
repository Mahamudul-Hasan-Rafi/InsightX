# Public benchmarks — TPC-DS + JOB, SQL-only (2026-11-29)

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

## Files

- `tpcds_configured.{json,md}`, `job_configured.{json,md}` — the scored runs
- `tpcds_cold.{json,md}` — the 16-case run before dialect/rules/lookup rows
