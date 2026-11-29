# E1 Scorecard — InsightX NL→SQL (BIRD_FINANCIAL)

- Generated: `2026-11-29T11:50:09.330412+00:00`
- SQL model: `z-ai/glm-5.3-flash` via `_ReasoningAwareChatOpenAI`, temperature sent: `0.0` (providers may ignore it — see repeat stats)
- SQL prompt layout: `context_v3`
- Pipeline: `sql_only`
- Datasource: **Benchmark BIRD financial (bench_bird_financial)**
- **Accuracy (strict): 50.0%** (6/12 scored; 12 run)
- Lenient (strict + near-miss — right rows & numbers, labels/codes differ): **50.0%** (0 near-miss)
- Value-graded: 50.0% of 12 · Caveat-graded (traps): 0.0% of 0
- Latency: p50 8.13s · p95 28.26s · max 28.26s
- **Noise floor** over 3 trials: mean 47.22% · min 41.67% · max 50.0% · spread **8.33pp**. Any change smaller than this spread is NOT MEASURABLE.
- Unstable cases (≥1 flip): B0089, B0093, B0169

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
| prompt_chars | 43272.250 | 12 |
| column_retrieval_recall@5 | — | 0 |
| column_retrieval_recall@10 | — | 0 |
| column_retrieval_recall@20 | — | 0 |
| column_mrr | — | 0 |

## By category

| Category | Passed | Total | Accuracy |
| --- | --- | --- | --- |
| simple | 3 | 4 | 75.0% |
| moderate | 3 | 4 | 75.0% |
| challenging | 0 | 4 | 0.0% |

## Grades

| Grade | Count |
| --- | --- |
| `PASS` | 6 |
| `EXEC_OK_VALUES_WRONG` | 6 |

## Failure layers

| Layer | Count |
| --- | --- |
| `unrequested_filter` | 4 |
| `generation_reasoning` | 2 |

## Per-case

| Case | Cat | Human | Harness | Grade | Layer | Rows g/a | R@12 | Stability | Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B0089 | moderate | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 8.039s |
| B0090 | simple | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 6.472s |
| B0091 | simple | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 7.729s |
| B0092 | simple | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 10.12s |
| B0093 | moderate | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 5.751s |
| B0094 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 28.258s |
| B0095 | moderate | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1/1 | 1.000 | 100% | 16.801s |
| B0096 | simple | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 6.582s |
| B0098 | moderate | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 2.723s |
| B0116 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 12.707s |
| B0149 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 461/1 | 1.000 | 100% | 8.127s |
| B0169 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 67% | 8.745s |
