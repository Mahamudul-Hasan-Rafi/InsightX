# E1 Scorecard — InsightX NL→SQL (BIRD_FORMULA_1)

- Generated: `2026-11-29T13:02:56.892434+00:00`
- SQL model: `z-ai/glm-5.3-flash` via `_ReasoningAwareChatOpenAI`, temperature sent: `0.0` (providers may ignore it — see repeat stats)
- SQL prompt layout: `context_v3`
- Pipeline: `sql_only`
- Datasource: **Benchmark BIRD formula_1 (bench_bird_formula_1)**
- **Accuracy (strict): 33.33%** (4/12 scored; 12 run)
- Lenient (strict + near-miss — right rows & numbers, labels/codes differ): **33.33%** (0 near-miss)
- Value-graded: 33.33% of 12 · Caveat-graded (traps): 0.0% of 0
- Latency: p50 8.46s · p95 19.54s · max 19.54s
- **Noise floor** over 3 trials: mean 25.0% · min 16.67% · max 33.33% · spread **16.66pp**. Any change smaller than this spread is NOT MEASURABLE.
- Unstable cases (≥1 flip): B0846, B0852, B0954

## Retrieval (vs gold footprint)

| Metric | Mean | Cases |
| --- | --- | --- |
| table_recall@5 | 0.708 | 12 |
| table_recall@8 | 0.875 | 12 |
| table_recall@12 | 0.958 | 12 |
| table_mrr | 0.378 | 12 |
| selected_recall | 1.000 | 12 |
| column_recall | 1.000 | 12 |
| bridge_recall | 1.000 | 12 |
| candidate_precision | 0.167 | 12 |
| prompt_chars | 54675.250 | 12 |
| column_retrieval_recall@5 | — | 0 |
| column_retrieval_recall@10 | — | 0 |
| column_retrieval_recall@20 | — | 0 |
| column_mrr | — | 0 |

## By category

| Category | Passed | Total | Accuracy |
| --- | --- | --- | --- |
| simple | 1 | 4 | 25.0% |
| moderate | 2 | 4 | 50.0% |
| challenging | 1 | 4 | 25.0% |

## Grades

| Grade | Count |
| --- | --- |
| `EXEC_OK_VALUES_WRONG` | 8 |
| `PASS` | 4 |

## Failure layers

| Layer | Count |
| --- | --- |
| `unrequested_filter` | 4 |
| `generation_reasoning` | 4 |

## Per-case

| Case | Cat | Human | Harness | Grade | Layer | Rows g/a | R@12 | Stability | Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B0846 | moderate | NA | `PASS` | PASS |  | 5/5 | 1.000 | 67% | 4.143s |
| B0847 | simple | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 2.835s |
| B0848 | simple | NA | `PASS` | PASS |  | 14/14 | 1.000 | 100% | 8.463s |
| B0849 | simple | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1/27 | 1.000 | 100% | 3.85s |
| B0850 | simple | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 3/76 | 1.000 | 100% | 3.412s |
| B0852 | moderate | NA | `PASS` | PASS |  | 1/1 | 0.500 | 67% | 19.539s |
| B0865 | moderate | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1/1 | 1.000 | 100% | 5.927s |
| B0866 | moderate | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 9/1 | 1.000 | 100% | 4.376s |
| B0896 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 9.125s |
| B0944 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 13.596s |
| B0954 | challenging | NA | `PASS` | PASS |  | 1/1 | 1.000 | 67% | 14.058s |
| B0955 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 25/25 | 1.000 | 100% | 15.109s |
