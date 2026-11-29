# E1 Scorecard — InsightX NL→SQL (TPCDS)

- Generated: `2026-11-29T10:30:02.058852+00:00`
- SQL model: `z-ai/glm-5.3-flash` via `_ReasoningAwareChatOpenAI`, temperature sent: `0.0` (providers may ignore it — see repeat stats)
- SQL prompt layout: `context_v3`
- Pipeline: `sql_only`
- Datasource: **Benchmark TPC-DS SF1 (bench_tpcds)**
- **Accuracy (strict): 68.75%** (11/16 scored; 16 run)
- Lenient (strict + near-miss — right rows & numbers, labels/codes differ): **68.75%** (0 near-miss)
- Value-graded: 68.75% of 16 · Caveat-graded (traps): 0.0% of 0
- Latency: p50 21.59s · p95 35.34s · max 35.34s
- **Noise floor** over 3 trials: mean 70.83% · min 62.5% · max 81.25% · spread **18.75pp**. Any change smaller than this spread is NOT MEASURABLE.
- Unstable cases (≥1 flip): T04, T06, T07, T16

## Retrieval (vs gold footprint)

| Metric | Mean | Cases |
| --- | --- | --- |
| table_recall@5 | 0.925 | 16 |
| table_recall@8 | 0.991 | 16 |
| table_recall@12 | 1.000 | 16 |
| table_mrr | 0.440 | 16 |
| selected_recall | 1.000 | 16 |
| column_recall | 0.972 | 6 |
| bridge_recall | — | 0 |
| candidate_precision | 0.295 | 16 |
| prompt_chars | 96881.875 | 16 |
| column_retrieval_recall@5 | — | 0 |
| column_retrieval_recall@10 | — | 0 |
| column_retrieval_recall@20 | — | 0 |
| column_mrr | — | 0 |

## By category

| Category | Passed | Total | Accuracy |
| --- | --- | --- | --- |
| simple | 3 | 3 | 100.0% |
| join | 4 | 6 | 66.67% |
| nested | 4 | 5 | 80.0% |
| analytical | 0 | 2 | 0.0% |

## Grades

| Grade | Count |
| --- | --- |
| `PASS` | 11 |
| `EXEC_OK_VALUES_WRONG` | 5 |

## Failure layers

| Layer | Count |
| --- | --- |
| `unrequested_filter` | 4 |
| `critic_miss` | 1 |

## Per-case

| Case | Cat | Human | Harness | Grade | Layer | Rows g/a | R@12 | Stability | Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T01 | simple | NA | `PASS` | PASS |  | 89/89 | 1.000 | 100% | 14.539s |
| T02 | simple | NA | `PASS` | PASS |  | 10/10 | 1.000 | 100% | 11.547s |
| T03 | simple | NA | `PASS` | PASS |  | 104/104 | 1.000 | 100% | 15.642s |
| T04 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 12.988s |
| T05 | join | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | critic_miss | 5159/5172 | 1.000 | 100% | 24.196s |
| T06 | join | NA | `PASS` | PASS |  | 160/160 | 1.000 | 67% | 19.591s |
| T07 | join | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 3201/3201 | 1.000 | 67% | 22.013s |
| T08 | join | NA | `PASS` | PASS |  | 202/202 | 1.000 | 100% | 15.963s |
| T09 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 35.336s |
| T10 | nested | NA | `PASS` | PASS |  | 7169/7169 | 1.000 | 100% | 15.082s |
| T11 | nested | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 25.938s |
| T12 | nested | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 27.414s |
| T13 | nested | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 17.433s |
| T14 | nested | NA | `PASS_COLUMN_SUBSET` | PASS |  | 6/6 | 1.000 | 100% | 34.538s |
| T15 | analytical | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 2521/2521 | 1.000 | 100% | 21.593s |
| T16 | analytical | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 2735/2747 | 1.000 | 67% | 33.946s |
