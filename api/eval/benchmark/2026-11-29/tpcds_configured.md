# E1 Scorecard — InsightX NL→SQL (TPCDS)

- Generated: `2026-11-29T11:13:26.735328+00:00`
- SQL model: `z-ai/glm-5.3-flash` via `_ReasoningAwareChatOpenAI`, temperature sent: `0.0` (providers may ignore it — see repeat stats)
- SQL prompt layout: `context_v3`
- Pipeline: `sql_only`
- Datasource: **Benchmark TPC-DS SF1 (bench_tpcds)**
- **Accuracy (strict): 70.0%** (14/20 scored; 20 run)
- Lenient (strict + near-miss — right rows & numbers, labels/codes differ): **70.0%** (0 near-miss)
- Value-graded: 70.0% of 20 · Caveat-graded (traps): 0.0% of 0
- Latency: p50 17.01s · p95 84.68s · max 84.68s
- **Noise floor** over 3 trials: mean 68.33% · min 65.0% · max 75.0% · spread **10.0pp**. Any change smaller than this spread is NOT MEASURABLE.
- Unstable cases (≥1 flip): T08, T10, T13, T16, T20

## Retrieval (vs gold footprint)

| Metric | Mean | Cases |
| --- | --- | --- |
| table_recall@5 | 0.930 | 20 |
| table_recall@8 | 0.993 | 20 |
| table_recall@12 | 1.000 | 20 |
| table_mrr | 0.452 | 20 |
| selected_recall | 1.000 | 20 |
| column_recall | 1.000 | 7 |
| bridge_recall | — | 0 |
| candidate_precision | 0.289 | 20 |
| prompt_chars | 84359.650 | 20 |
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
| analytical | 1 | 3 | 33.33% |

## Grades

| Grade | Count |
| --- | --- |
| `PASS` | 14 |
| `EXEC_OK_VALUES_WRONG` | 6 |

## Failure layers

| Layer | Count |
| --- | --- |
| `generation_reasoning` | 3 |
| `unrequested_filter` | 2 |
| `critic_miss` | 1 |

## Per-case

| Case | Cat | Human | Harness | Grade | Layer | Rows g/a | R@12 | Stability | Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T01 | simple | NA | `PASS` | PASS |  | 89/89 | 1.000 | 100% | 13.823s |
| T02 | simple | NA | `PASS` | PASS |  | 10/10 | 1.000 | 100% | 11.168s |
| T03 | simple | NA | `PASS` | PASS |  | 104/104 | 1.000 | 100% | 12.514s |
| T04 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 11.077s |
| T05 | join | NA | `PASS` | PASS |  | 5159/5159 | 1.000 | 100% | 18.552s |
| T06 | join | NA | `PASS` | PASS |  | 160/160 | 1.000 | 100% | 16.666s |
| T07 | join | NA | `PASS` | PASS |  | 3201/3201 | 1.000 | 100% | 23.739s |
| T08 | join | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | critic_miss | 202/202 | 1.000 | 67% | 14.86s |
| T09 | join | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 26.301s |
| T10 | nested | NA | `PASS` | PASS |  | 7169/7169 | 1.000 | 67% | 13.153s |
| T11 | nested | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 13.353s |
| T12 | nested | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 77.021s |
| T13 | nested | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 16.908s |
| T14 | nested | NA | `PASS_COLUMN_SUBSET` | PASS |  | 6/6 | 1.000 | 100% | 44.072s |
| T15 | analytical | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 2521/2521 | 1.000 | 100% | 78.17s |
| T16 | analytical | NA | `PASS` | PASS |  | 2735/2735 | 1.000 | 67% | 26.13s |
| T17 | analytical | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1407/1407 | 1.000 | 100% | 17.01s |
| T18 | nested | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1/1 | 1.000 | 100% | 84.683s |
| T19 | nested | NA | `PASS` | PASS |  | 1/1 | 1.000 | 100% | 15.326s |
| T20 | nested | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 121/253 | 1.000 | 67% | 31.565s |
