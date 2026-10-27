# Retrieval comparison — 30 examples with a non-empty proxy gold set

Gold set = tables used by the reference SQL, restricted to the 62 real annotated tables. **A proxy, not a curated label** — see the module docstring. Compare the arms against each other; do not quote the absolute levels as recall against a true gold standard.

## Channels, before the LLM re-ranker

| Arm | R@3 | R@5 | R@10 | P@3 | P@5 | P@10 | nDCG@3 | nDCG@5 | nDCG@10 | MRR |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| dense: whole-table document vector | 0.333 | 0.467 | 0.666 | 0.278 | 0.253 | 0.203 | 0.406 | 0.452 | 0.519 | 0.559 |
| dense: identity/heading vector | 0.389 | 0.482 | 0.613 | 0.367 | 0.300 | 0.213 | 0.514 | 0.536 | 0.569 | 0.735 |
| lexical: ts_rank_cd (the BM25 analogue) | 0.351 | 0.467 | 0.592 | 0.278 | 0.240 | 0.167 | 0.465 | 0.489 | 0.516 | 0.763 |
| hybrid: RRF over all three channels | 0.467 | 0.524 | 0.632 | 0.400 | 0.293 | 0.197 | 0.532 | 0.532 | 0.555 | 0.670 |

## Hybrid fusion versus the single best dense channel

| Metric | dense document | hybrid RRF | absolute delta | % delta |
| --- | --- | --- | --- | --- |
| recall@3 | 0.333 | 0.467 | +0.135 | +40.4% |
| recall@5 | 0.467 | 0.524 | +0.057 | +12.3% |
| recall@10 | 0.666 | 0.632 | -0.034 | -5.1% |
| ndcg@3 | 0.406 | 0.532 | +0.126 | +31.1% |
| ndcg@5 | 0.452 | 0.532 | +0.080 | +17.6% |
| ndcg@10 | 0.519 | 0.555 | +0.036 | +7.0% |
| mrr | 0.559 | 0.670 | +0.111 | +19.9% |

## Before the re-ranker versus what the pipeline actually sent

The 'sent' arm is the final `selected_tables` for each example — after the LLM re-ranker, the join-hub bridges, value grounding and rule `required_tables`. It is a SET of ~15 tables, not a ranking, so only recall over that set is meaningful; rank metrics are omitted rather than faked.

| Arm | mean recall over the tables the model received |
| --- | --- |
| hybrid RRF, top 10 before re-rank | 0.632 |
| what the pipeline actually sent | 0.613 |

## Per example (recall@10 by arm; 'sent' = final table set)

| id | gold | cand | dense doc | dense ident | lexical | hybrid | sent | #sent |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| H43 | 9 | 37 | 0.33 | 0.44 | 0.33 | 0.44 | 0.44 | 16 |
| H45 | 8 | 38 | 0.50 | 0.50 | 0.25 | 0.50 | 0.25 | 17 |
| H47 | 8 | 42 | 0.25 | 0.50 | 0.25 | 0.38 | 0.50 | 15 |
| H17 | 6 | 39 | 0.67 | 0.50 | 0.33 | 0.50 | 0.50 | 17 |
| H31 | 2 | 35 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 14 |
| H13 | 7 | 38 | 0.43 | 0.57 | 0.43 | 0.43 | 0.43 | 17 |
| H44 | 8 | 38 | 0.50 | 0.62 | 0.25 | 0.50 | 0.25 | 16 |
| H46 | 8 | 40 | 0.38 | 0.50 | 0.25 | 0.38 | 0.38 | 15 |
| H06 | 1 | 38 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 15 |
| H29 | 7 | 36 | 0.43 | 0.43 | 0.29 | 0.43 | 0.43 | 16 |
| H73 | 6 | 40 | 0.33 | 0.67 | 0.50 | 0.67 | 0.67 | 16 |
| H08 | 6 | 37 | 0.50 | 0.50 | 0.33 | 0.33 | 0.33 | 16 |
| H37 | 3 | 36 | 1.00 | 1.00 | 1.00 | 1.00 | 0.67 | 14 |
| H41 | 1 | 38 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 18 |
| H62 | 2 | 43 | 1.00 | 0.50 | 0.50 | 0.50 | 0.00 | 16 |
| H64 | 2 | 38 | 1.00 | 0.50 | 1.00 | 1.00 | 0.50 | 13 |
| H55 | 2 | 45 | 0.50 | 0.50 | 0.50 | 0.50 | 0.50 | 13 |
| H56 | 3 | 39 | 0.67 | 0.67 | 0.67 | 0.67 | 0.67 | 13 |
| H03 | 1 | 41 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 18 |
| H72 | 2 | 37 | 0.50 | 0.50 | 0.50 | 1.00 | 1.00 | 16 |
| H14 | 1 | 42 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 13 |
| H38 | 2 | 42 | 0.50 | 0.50 | 0.50 | 0.50 | 0.50 | 13 |
| H68 | 2 | 36 | 1.00 | 0.50 | 0.50 | 0.50 | 1.00 | 16 |
| H51 | 8 | 36 | 0.25 | 0.25 | 0.25 | 0.12 | 0.12 | 12 |
| H52 | 8 | 37 | 0.25 | 0.25 | 0.12 | 0.12 | 0.25 | 12 |
| H04 | 1 | 41 | 1.00 | 0.00 | 1.00 | 1.00 | 1.00 | 12 |
| H76 | 2 | 38 | 1.00 | 1.00 | 0.50 | 0.50 | 0.50 | 12 |
| H09 | 1 | 36 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 16 |
| H36 | 2 | 34 | 0.50 | 0.50 | 0.50 | 0.50 | 1.00 | 12 |
| H40 | 2 | 36 | 0.50 | 0.50 | 1.00 | 0.50 | 0.50 | 16 |