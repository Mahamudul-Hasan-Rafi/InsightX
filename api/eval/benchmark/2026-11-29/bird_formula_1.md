# E1 Scorecard — InsightX NL→SQL (BIRD_FORMULA_1)

- Generated: `2026-11-29T11:46:52.205675+00:00`
- SQL model: `z-ai/glm-5.3-flash` via `_ReasoningAwareChatOpenAI`, temperature sent: `0.0` (providers may ignore it — see repeat stats)
- SQL prompt layout: `context_v3`
- Pipeline: `sql_only`
- Datasource: **Benchmark BIRD formula_1 (bench_bird_formula_1)**
- **Accuracy (strict): 25.0%** (3/12 scored; 12 run)
- Lenient (strict + near-miss — right rows & numbers, labels/codes differ): **25.0%** (0 near-miss)
- Value-graded: 25.0% of 12 · Caveat-graded (traps): 0.0% of 0
- Latency: p50 6.26s · p95 77.28s · max 77.28s
- **Noise floor** over 3 trials: mean 22.22% · min 16.67% · max 25.0% · spread **8.33pp**. Any change smaller than this spread is NOT MEASURABLE.
- Unstable cases (≥1 flip): B0852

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
| prompt_chars | 54417.250 | 12 |
| column_retrieval_recall@5 | — | 0 |
| column_retrieval_recall@10 | — | 0 |
| column_retrieval_recall@20 | — | 0 |
| column_mrr | — | 0 |

## By category

| Category | Passed | Total | Accuracy |
| --- | --- | --- | --- |
| simple | 1 | 4 | 25.0% |
| moderate | 2 | 4 | 50.0% |
| challenging | 0 | 4 | 0.0% |

## Grades

| Grade | Count |
| --- | --- |
| `EXEC_OK_VALUES_WRONG` | 9 |
| `PASS` | 3 |

## Failure layers

| Layer | Count |
| --- | --- |
| `generation_reasoning` | 4 |
| `unrequested_filter` | 3 |
| `critic_miss` | 2 |

## Per-case

| Case | Cat | Human | Harness | Grade | Layer | Rows g/a | R@12 | Stability | Time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B0846 | moderate | NA | `PASS` | PASS |  | 5/5 | 1.000 | 100% | 6.261s |
| B0847 | simple | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 3.781s |
| B0848 | simple | NA | `PASS` | PASS |  | 14/14 | 1.000 | 100% | 3.695s |
| B0849 | simple | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1/27 | 1.000 | 100% | 3.179s |
| B0850 | simple | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 3/76 | 1.000 | 100% | 3.436s |
| B0852 | moderate | NA | `PASS` | PASS |  | 1/1 | 0.500 | 67% | 15.389s |
| B0865 | moderate | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 1/1 | 1.000 | 100% | 5.84s |
| B0866 | moderate | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | generation_reasoning | 9/1 | 1.000 | 100% | 5.139s |
| B0896 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | critic_miss | 1/1 | 1.000 | 100% | 9.138s |
| B0944 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 1/1 | 1.000 | 100% | 77.284s |
| B0954 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | critic_miss | 1/1 | 1.000 | 100% | 7.995s |
| B0955 | challenging | NA | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | unrequested_filter | 25/25 | 1.000 | 100% | 9.637s |
