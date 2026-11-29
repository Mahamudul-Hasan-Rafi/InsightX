# E1 Scorecard — InsightX NL→SQL (JOB)

- Generated: `2026-11-29T13:30:54.642006+00:00`
- SQL model: `z-ai/glm-5.3-flash` via `_ReasoningAwareChatOpenAI`, temperature sent: `0.0` (providers may ignore it — see repeat stats)
- SQL prompt layout: `context_v3`
- Pipeline: `sql_only`
- Datasource: **Benchmark JOB IMDB (bench_imdb)**
- **Accuracy (strict): 75.0%** (12/16 scored; 16 run)
- Lenient (strict + near-miss — right rows & numbers, labels/codes differ): **87.5%** (2 near-miss)
- Value-graded: 75.0% of 16 · Caveat-graded (traps): 0.0% of 0
- Latency: p50 22.27s · p95 120.37s · max 120.37s
- **Noise floor** over 3 trials: mean 75.0% · min 75.0% · max 75.0% · spread **0.0pp**. Any change smaller than this spread is NOT MEASURABLE.
- Unstable cases (≥1 flip): J01, J10, J11, J12, J14, J16

## Retrieval (vs gold footprint)

| Metric | Mean | Cases |
| --- | --- | --- |
| table_recall@5 | 0.320 | 16 |
| table_recall@8 | 0.673 | 16 |
| table_recall@12 | 0.929 | 16 |
| table_mrr | 0.178 | 16 |
| selected_recall | 0.991 | 16 |
| column_recall | 0.996 | 16 |
| bridge_recall | — | 0 |
| candidate_precision | 0.393 | 16 |
| prompt_chars | 57611.125 | 16 |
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
| `EXEC_OK_VALUES_WRONG` | 2 |
| `PARTIAL_MATCH` | 2 |

## Failure layers

| Layer | Count |
| --- | --- |
| `critic_miss` | 2 |
| `generation_reasoning` | 1 |
| `unrequested_filter` | 1 |

## Per-case

| Case | Cat | Human | Harness | Grade | Layer | Rows g/a | R@12 | Stability | Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| J01 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 30.306s |
| J02 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 8.546s |
| J03 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 20.66s |
| J04 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 11.983s |
| J05 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 9.337s |
| J06 | join | NA | `PASS` | PASS |  | 1/1 | 0.857 | 100% | 24.899s |
| J07 | nested | NA | `PASS` | PASS |  | 1/1 | 0.500 | 100% | 120.366s |
| J08 | nested | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1/1 | 1.000 | 100% | 106.397s |
| J09 | join | NA | `PASS_COLUMN_SUBSET` | PASS |  | 1/1 | 1.000 | 100% | 35.303s |
| J10 | join | NA | `FAIL_ROWS` | PARTIAL_MATCH | critic_miss | 1/1 | 1.000 | 67% | 15.191s |
| J11 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 20.6s |
| J12 | nested | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | critic_miss | 1/1 | 1.000 | 67% | 18.973s |
| J13 | join | NA | `PASS` | PASS |  | 1/1 | 0.875 | 100% | 22.922s |
| J14 | nested | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 22.042s |
| J15 | nested | NA | `PASS` | PASS |  | 1/1 | 0.889 | 100% | 22.269s |
| J16 | nested | NA | `FAIL_ROWS` | PARTIAL_MATCH | unrequested_filter | 1/1 | 0.750 | 67% | 32.551s |
