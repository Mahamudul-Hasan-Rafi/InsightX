# E1 Scorecard — InsightX NL→SQL (BIRD_DEBIT_CARD_SPECIALIZING)

- Generated: `2026-11-29T11:47:59.616267+00:00`
- SQL model: `z-ai/glm-5.3-flash` via `_ReasoningAwareChatOpenAI`, temperature sent: `0.0` (providers may ignore it — see repeat stats)
- SQL prompt layout: `context_v3`
- Pipeline: `sql_only`
- Datasource: **Benchmark BIRD debit_card_specializing (bench_bird_debit_card_specializing)**
- **Accuracy (strict): 66.67%** (6/9 scored; 9 run)
- Lenient (strict + near-miss — right rows & numbers, labels/codes differ): **66.67%** (0 near-miss)
- Value-graded: 66.67% of 9 · Caveat-graded (traps): 0.0% of 0
- Latency: p50 8.51s · p95 21.92s · max 21.92s
- **Noise floor** over 3 trials: mean 62.97% · min 55.56% · max 66.67% · spread **11.11pp**. Any change smaller than this spread is NOT MEASURABLE.
- Unstable cases (≥1 flip): B1479
- ⚠ Reference results drifted since verification: B1473, B1476

## Retrieval (vs gold footprint)

| Metric | Mean | Cases |
| --- | --- | --- |
| table_recall@5 | 1.000 | 9 |
| table_recall@8 | 1.000 | 9 |
| table_recall@12 | 1.000 | 9 |
| table_mrr | 0.638 | 9 |
| selected_recall | 1.000 | 9 |
| column_recall | 1.000 | 9 |
| bridge_recall | 1.000 | 7 |
| candidate_precision | 0.356 | 9 |
| prompt_chars | 33175.889 | 9 |
| column_retrieval_recall@5 | — | 0 |
| column_retrieval_recall@10 | — | 0 |
| column_retrieval_recall@20 | — | 0 |
| column_mrr | — | 0 |

## By category

| Category | Passed | Total | Accuracy |
| --- | --- | --- | --- |
| simple | 3 | 4 | 75.0% |
| moderate | 3 | 4 | 75.0% |
| challenging | 0 | 1 | 0.0% |

## Grades

| Grade | Count |
| --- | --- |
| `PASS` | 6 |
| `EXEC_OK_VALUES_WRONG` | 3 |

## Failure layers

| Layer | Count |
| --- | --- |
| `generation_reasoning` | 1 |
| `critic_miss` | 1 |
| `unrequested_filter` | 1 |

## Per-case

| Case | Cat | Human | Harness | Grade | Layer | Rows g/a | R@12 | Stability | Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B1470 | simple | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 8.511s |
| B1471 | simple | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 6.905s |
| B1472 | moderate | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 7.509s |
| B1473 | moderate | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 6.197s |
| B1475 | moderate | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1/1123 | 1.000 | 100% | 10.796s |
| B1476 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | critic_miss | 1/1 | 1.000 | 100% | 8.931s |
| B1477 | simple | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/0 | 1.000 | 100% | 21.921s |
| B1478 | simple | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 5.71s |
| B1479 | moderate | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 11.083s |
