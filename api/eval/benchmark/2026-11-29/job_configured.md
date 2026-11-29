# E1 Scorecard — InsightX NL→SQL (JOB)

- Generated: `2026-11-29T11:02:48.182467+00:00`
- SQL model: `z-ai/glm-5.3-flash` via `_ReasoningAwareChatOpenAI`, temperature sent: `0.0` (providers may ignore it — see repeat stats)
- SQL prompt layout: `context_v3`
- Pipeline: `sql_only`
- Datasource: **Benchmark JOB IMDB (bench_imdb)**
- **Accuracy (strict): 75.0%** (12/16 scored; 16 run)
- Lenient (strict + near-miss — right rows & numbers, labels/codes differ): **87.5%** (2 near-miss)
- Value-graded: 75.0% of 16 · Caveat-graded (traps): 0.0% of 0
- Latency: p50 18.08s · p95 96.95s · max 96.95s
- **Noise floor** over 3 trials: mean 68.75% · min 62.5% · max 75.0% · spread **12.5pp**. Any change smaller than this spread is NOT MEASURABLE.
- Unstable cases (≥1 flip): J01, J02, J04, J07, J11, J12, J13

## Retrieval (vs gold footprint)

| Metric | Mean | Cases |
| --- | --- | --- |
| table_recall@5 | 0.320 | 16 |
| table_recall@8 | 0.657 | 16 |
| table_recall@12 | 0.937 | 16 |
| table_mrr | 0.178 | 16 |
| selected_recall | 0.991 | 16 |
| column_recall | 0.996 | 16 |
| bridge_recall | — | 0 |
| candidate_precision | 0.396 | 16 |
| prompt_chars | 56973.062 | 16 |
| column_retrieval_recall@5 | — | 0 |
| column_retrieval_recall@10 | — | 0 |
| column_retrieval_recall@20 | — | 0 |
| column_mrr | — | 0 |

## By category

| Category | Passed | Total | Accuracy |
| --- | --- | --- | --- |
| join | 9 | 10 | 90.0% |
| nested | 3 | 6 | 50.0% |

## Grades

| Grade | Count |
| --- | --- |
| `PASS` | 12 |
| `PARTIAL_MATCH` | 2 |
| `EXEC_OK_VALUES_WRONG` | 2 |

## Failure layers

| Layer | Count |
| --- | --- |
| `generation_reasoning` | 3 |
| `critic_miss` | 1 |

## Per-case

| Case | Cat | Human | Harness | Grade | Layer | Rows g/a | R@12 | Stability | Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| J01 | join | NA | `FAIL_ROWS` | PARTIAL_MATCH | generation_reasoning | 1/1 | 1.000 | 67% | 14.356s |
| J02 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 8.128s |
| J03 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 13.519s |
| J04 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 8.923s |
| J05 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 10.138s |
| J06 | join | NA | `PASS` | PASS |  | 1/1 | 0.857 | 100% | 24.834s |
| J07 | nested | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1/1 | 0.500 | 67% | 15.571s |
| J08 | nested | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | critic_miss | 1/1 | 1.000 | 100% | 20.265s |
| J09 | join | NA | `PASS_COLUMN_SUBSET` | PASS |  | 1/1 | 1.000 | 100% | 34.964s |
| J10 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 9.42s |
| J11 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 16.909s |
| J12 | nested | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 21.141s |
| J13 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 18.133s |
| J14 | nested | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 19.0s |
| J15 | nested | NA | `PASS` | PASS |  | 1/1 | 0.889 | 100% | 18.076s |
| J16 | nested | NA | `FAIL_ROWS` | PARTIAL_MATCH | generation_reasoning | 1/1 | 0.750 | 100% | 96.947s |
