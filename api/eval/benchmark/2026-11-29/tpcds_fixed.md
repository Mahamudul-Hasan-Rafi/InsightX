# E1 Scorecard — InsightX NL→SQL (TPCDS)

- Generated: `2026-11-29T13:36:04.819641+00:00`
- SQL model: `z-ai/glm-5.3-flash` via `_ReasoningAwareChatOpenAI`, temperature sent: `0.0` (providers may ignore it — see repeat stats)
- SQL prompt layout: `context_v3`
- Pipeline: `sql_only`
- Datasource: **Benchmark TPC-DS SF1 (bench_tpcds)**
- **Accuracy (strict): 75.0%** (15/20 scored; 20 run)
- Lenient (strict + near-miss — right rows & numbers, labels/codes differ): **75.0%** (0 near-miss)
- Value-graded: 75.0% of 20 · Caveat-graded (traps): 0.0% of 0
- Latency: p50 19.75s · p95 238.98s · max 238.98s
- **Noise floor** over 3 trials: mean 70.0% · min 60.0% · max 80.0% · spread **20.0pp**. Any change smaller than this spread is NOT MEASURABLE.
- Unstable cases (≥1 flip): T04, T05, T07, T08, T10

## Retrieval (vs gold footprint)

| Metric | Mean | Cases |
| --- | --- | --- |
| table_recall@5 | 0.930 | 20 |
| table_recall@8 | 0.993 | 20 |
| table_recall@12 | 0.993 | 20 |
| table_mrr | 0.453 | 20 |
| selected_recall | 1.000 | 20 |
| column_recall | 1.000 | 7 |
| bridge_recall | — | 0 |
| candidate_precision | 0.289 | 20 |
| prompt_chars | 82517.950 | 20 |
| column_retrieval_recall@5 | — | 0 |
| column_retrieval_recall@10 | — | 0 |
| column_retrieval_recall@20 | — | 0 |
| column_mrr | — | 0 |

## By category

| Category | Passed | Total | Accuracy |
| --- | --- | --- | --- |
| simple | 3 | 3 | 100.0% |
| join | 5 | 6 | 83.33% |
| nested | 5 | 8 | 62.5% |
| analytical | 2 | 3 | 66.67% |

## Grades

| Grade | Count |
| --- | --- |
| `PASS` | 15 |
| `EXEC_OK_VALUES_WRONG` | 5 |

## Failure layers

| Layer | Count |
| --- | --- |
| `unrequested_filter` | 3 |
| `generation_reasoning` | 2 |

## Per-case

| Case | Cat | Human | Harness | Grade | Layer | Rows g/a | R@12 | Stability | Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T01 | simple | NA | `PASS` | PASS |  | 89/89 | 1.000 | 100% | 22.624s |
| T02 | simple | NA | `PASS` | PASS |  | 10/10 | 1.000 | 100% | 14.029s |
| T03 | simple | NA | `PASS` | PASS |  | 104/104 | 1.000 | 100% | 15.119s |
| T04 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 13.301s |
| T05 | join | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 5159/5172 | 1.000 | 67% | 22.506s |
| T06 | join | NA | `PASS` | PASS |  | 160/160 | 1.000 | 100% | 15.454s |
| T07 | join | NA | `PASS` | PASS |  | 3201/3201 | 1.000 | 67% | 24.507s |
| T08 | join | NA | `PASS` | PASS |  | 202/202 | 1.000 | 67% | 16.065s |
| T09 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 20.577s |
| T10 | nested | NA | `PASS` | PASS |  | 7169/7169 | 1.000 | 67% | 17.973s |
| T11 | nested | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 93.8s |
| T12 | nested | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1/1 | 1.000 | 100% | 238.984s |
| T13 | nested | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 20.842s |
| T14 | nested | NA | `PASS_COLUMN_SUBSET` | PASS |  | 6/6 | 0.857 | 100% | 47.978s |
| T15 | analytical | NA | `PASS` | PASS |  | 2521/2521 | 1.000 | 100% | 19.752s |
| T16 | analytical | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 2735/2747 | 1.000 | 100% | 41.134s |
| T17 | analytical | NA | `PASS` | PASS |  | 1407/1407 | 1.000 | 100% | 19.26s |
| T18 | nested | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 15.059s |
| T19 | nested | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 16.168s |
| T20 | nested | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 121/253 | 1.000 | 100% | 17.672s |
