# Retrieval comparison — 30 examples with a non-empty proxy gold set

Gold set = tables used by the reference SQL, restricted to the 62 real annotated tables. **A proxy, not a curated label** — see the module docstring. Compare the arms against each other; do not quote the absolute levels as recall against a true gold standard.

## Channels, before the LLM re-ranker

| Arm | R@3 | R@5 | R@10 | P@3 | P@5 | P@10 | nDCG@3 | nDCG@5 | nDCG@10 | MRR |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| dense: whole-table document vector | 0.306 | 0.472 | 0.671 | 0.244 | 0.247 | 0.197 | 0.340 | 0.412 | 0.480 | 0.518 |
| dense: identity/heading vector | 0.367 | 0.452 | 0.497 | 0.356 | 0.300 | 0.183 | 0.480 | 0.491 | 0.480 | 0.701 |
| lexical: ts_rank_cd (the BM25 analogue) | 0.356 | 0.467 | 0.591 | 0.289 | 0.240 | 0.167 | 0.477 | 0.495 | 0.522 | 0.770 |
| hybrid: RRF over all three channels | 0.460 | 0.520 | 0.589 | 0.378 | 0.287 | 0.177 | 0.505 | 0.510 | 0.517 | 0.661 |

## Hybrid fusion versus the single best dense channel

| Metric | dense document | hybrid RRF | absolute delta | % delta |
| --- | --- | --- | --- | --- |
| recall@3 | 0.306 | 0.460 | +0.154 | +50.5% |
| recall@5 | 0.472 | 0.520 | +0.048 | +10.1% |
| recall@10 | 0.671 | 0.589 | -0.082 | -12.2% |
| ndcg@3 | 0.340 | 0.505 | +0.165 | +48.5% |
| ndcg@5 | 0.412 | 0.510 | +0.099 | +24.0% |
| ndcg@10 | 0.480 | 0.517 | +0.037 | +7.6% |
| mrr | 0.518 | 0.661 | +0.143 | +27.5% |

## Before the re-ranker versus what the pipeline actually sent

The 'sent' arm is the final `selected_tables` for each example — after the LLM re-ranker, the join-hub bridges, value grounding and rule `required_tables`. It is a SET of ~15 tables, not a ranking, so only recall over that set is meaningful; rank metrics are omitted rather than faked.

| Arm | mean recall over the tables the model received |
| --- | --- |
| hybrid RRF, top 10 before re-rank | 0.589 |
| what the pipeline actually sent | 0.613 |

## Per example (recall@10 by arm; 'sent' = final table set)

| id | gold | cand | dense doc | dense ident | lexical | hybrid | sent | #sent |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| H43 | 9 | 32 | 0.33 | 0.44 | 0.33 | 0.33 | 0.44 | 16 |
| H45 | 8 | 34 | 0.50 | 0.50 | 0.25 | 0.38 | 0.25 | 17 |
| H47 | 8 | 37 | 0.38 | 0.38 | 0.25 | 0.25 | 0.50 | 15 |
| H17 | 6 | 37 | 0.67 | 0.50 | 0.33 | 0.33 | 0.50 | 17 |
| H31 | 2 | 36 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 14 |
| H13 | 7 | 36 | 0.43 | 0.57 | 0.43 | 0.29 | 0.43 | 17 |
| H44 | 8 | 37 | 0.38 | 0.50 | 0.25 | 0.25 | 0.25 | 16 |
| H46 | 8 | 38 | 0.12 | 0.25 | 0.25 | 0.38 | 0.38 | 15 |
| H06 | 1 | 37 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 15 |
| H29 | 7 | 36 | 0.57 | 0.57 | 0.43 | 0.43 | 0.43 | 16 |
| H73 | 6 | 38 | 0.50 | 0.33 | 0.50 | 0.50 | 0.67 | 16 |
| H08 | 6 | 35 | 0.33 | 0.67 | 0.17 | 0.50 | 0.33 | 16 |
| H37 | 3 | 37 | 1.00 | 1.00 | 1.00 | 1.00 | 0.67 | 14 |
| H41 | 1 | 36 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 18 |
| H62 | 2 | 37 | 1.00 | 0.50 | 0.50 | 0.50 | 0.00 | 16 |
| H64 | 2 | 39 | 1.00 | 0.50 | 1.00 | 1.00 | 0.50 | 13 |
| H55 | 2 | 40 | 1.00 | 0.50 | 0.50 | 0.50 | 0.50 | 13 |
| H56 | 3 | 42 | 0.67 | 0.33 | 0.67 | 0.67 | 0.67 | 13 |
| H03 | 1 | 38 | 1.00 | 0.00 | 1.00 | 1.00 | 1.00 | 18 |
| H72 | 2 | 36 | 1.00 | 0.50 | 0.50 | 1.00 | 1.00 | 16 |
| H14 | 1 | 39 | 1.00 | 0.00 | 1.00 | 1.00 | 1.00 | 13 |
| H38 | 2 | 36 | 0.50 | 0.50 | 0.50 | 0.50 | 0.50 | 13 |
| H68 | 2 | 37 | 0.50 | 0.50 | 0.50 | 1.00 | 1.00 | 16 |
| H51 | 8 | 37 | 0.12 | 0.12 | 0.25 | 0.25 | 0.12 | 12 |
| H52 | 8 | 34 | 0.12 | 0.25 | 0.12 | 0.12 | 0.25 | 12 |
| H04 | 1 | 34 | 1.00 | 0.00 | 1.00 | 0.00 | 1.00 | 12 |
| H76 | 2 | 37 | 0.50 | 0.50 | 0.50 | 0.50 | 0.50 | 12 |
| H09 | 1 | 34 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 16 |
| H36 | 2 | 36 | 1.00 | 0.50 | 0.50 | 0.50 | 1.00 | 12 |
| H40 | 2 | 38 | 0.50 | 0.50 | 1.00 | 0.50 | 0.50 | 16 |