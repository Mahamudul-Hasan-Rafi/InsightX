# E1 Scorecard — InsightX NL→SQL (BIRD_FINANCIAL)

- Generated: `2026-11-29T13:10:20.244655+00:00`
- SQL model: `z-ai/glm-5.3-flash` via `_ReasoningAwareChatOpenAI`, temperature sent: `0.0` (providers may ignore it — see repeat stats)
- SQL prompt layout: `context_v3`
- Pipeline: `sql_only`
- Datasource: **Benchmark BIRD financial (bench_bird_financial)**
- **Accuracy (strict): 58.33%** (7/12 scored; 12 run)
- Lenient (strict + near-miss — right rows & numbers, labels/codes differ): **58.33%** (0 near-miss)
- Value-graded: 58.33% of 12 · Caveat-graded (traps): 0.0% of 0
- Latency: p50 14.13s · p95 98.04s · max 98.04s
- **Noise floor** over 3 trials: mean 63.89% · min 50.0% · max 75.0% · spread **25.0pp**. Any change smaller than this spread is NOT MEASURABLE.
- Unstable cases (≥1 flip): B0090, B0093, B0116, B0149

## Retrieval (vs gold footprint)

| Metric | Mean | Cases |
| --- | --- | --- |
| table_recall@5 | 0.938 | 12 |
| table_recall@8 | 1.000 | 12 |
| table_recall@12 | 1.000 | 12 |
| table_mrr | 0.641 | 12 |
| selected_recall | 1.000 | 12 |
| column_recall | 1.000 | 12 |
| bridge_recall | 1.000 | 11 |
| candidate_precision | 0.333 | 12 |
| prompt_chars | 43502.417 | 12 |
| column_retrieval_recall@5 | — | 0 |
| column_retrieval_recall@10 | — | 0 |
| column_retrieval_recall@20 | — | 0 |
| column_mrr | — | 0 |

## By category

| Category | Passed | Total | Accuracy |
| --- | --- | --- | --- |
| simple | 3 | 4 | 75.0% |
| moderate | 3 | 4 | 75.0% |
| challenging | 1 | 4 | 25.0% |

## Grades

| Grade | Count |
| --- | --- |
| `PASS` | 7 |
| `EXEC_OK_VALUES_WRONG` | 5 |

## Failure layers

| Layer | Count |
| --- | --- |
| `unrequested_filter` | 3 |
| `generation_reasoning` | 2 |

## Per-case

| Case | Cat | Human | Harness | Grade | Layer | Rows g/a | R@12 | Stability | Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B0089 | moderate | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 14.59s |
| B0090 | simple | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1/1 | 1.000 | 67% | 15.613s |
| B0091 | simple | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 8.245s |
| B0092 | simple | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 18.95s |
| B0093 | moderate | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 7.989s |
| B0094 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 98.043s |
| B0095 | moderate | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/0 | 1.000 | 100% | 17.079s |
| B0096 | simple | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 6.17s |
| B0098 | moderate | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 13.152s |
| B0116 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 67% | 11.326s |
| B0149 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 461/1 | 1.000 | 67% | 12.881s |
| B0169 | challenging | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 14.131s |
