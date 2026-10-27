# Measured results — 29 examples

**Correct (EXACT + EQUIVALENT): 16/29 = 55.2%**
- EXACT 4, EQUIVALENT 12

## Verdict counts

| Verdict | n | share |
| --- | --- | --- |
| EXACT | 4 | 13.8% |
| EQUIVALENT | 12 | 41.4% |
| WRONG_ROWS | 5 | 17.2% |
| MISSING_KEY | 6 | 20.7% |
| EXEC_ERROR | 1 | 3.4% |
| EMPTY_MISMATCH | 1 | 3.4% |

## By domain

| Domain | n | correct | rate | verdicts |
| --- | --- | --- | --- | --- |
| absent | 6 | 4 | 66.7% | EQUIVALENT 3, EXACT 1, EXEC_ERROR 1, WRONG_ROWS 1 |
| attendance | 8 | 4 | 50.0% | EQUIVALENT 3, EXACT 1, MISSING_KEY 3, WRONG_ROWS 1 |
| employee | 7 | 5 | 71.4% | EMPTY_MISMATCH 1, EQUIVALENT 3, EXACT 2, WRONG_ROWS 1 |
| leave | 8 | 3 | 37.5% | EQUIVALENT 3, MISSING_KEY 3, WRONG_ROWS 2 |

## By difficulty (golden `category`)

| Category | n | correct | rate |
| --- | --- | --- | --- |
| adhoc | 3 | 2 | 66.7% |
| attendance - Extremely Difficult | 9 | 4 | 44.4% |
| easy | 3 | 2 | 66.7% |
| hard | 6 | 2 | 33.3% |
| medium | 4 | 4 | 100.0% |
| real-world | 4 | 2 | 50.0% |

## By SQL feature (a case counts under every feature it uses)

| Feature | n | correct | rate |
| --- | --- | --- | --- |
| date_filter | 24 | 14 | 58.3% |
| subquery | 24 | 12 | 50.0% |
| aggregate | 23 | 12 | 52.2% |
| join | 23 | 12 | 52.2% |
| cte | 21 | 11 | 52.4% |
| group_by | 18 | 9 | 50.0% |
| order_by | 17 | 9 | 52.9% |
| null_handling | 16 | 8 | 50.0% |
| case | 14 | 6 | 42.9% |
| multi_join | 12 | 6 | 50.0% |
| top_n | 11 | 5 | 45.5% |
| distinct | 11 | 5 | 45.5% |
| having | 2 | 2 | 100.0% |

## Retry gate

- Trigger rate: **13/29 = 44.8%**
- Triggers by kind: {'semantic critic': 11, 'execution error or empty join': 4, 'syntax/validation': 4}
- Recovery (first attempt wrong/failed -> final correct): **4/13** ['H13', 'H36', 'H45', 'H47']
- Regression (first attempt correct -> final wrong): **0/13** []
- Note: the first recorded attempt only carries its own verdict when the harness re-ran the whole example. In-pipeline retries (syntax/critic/exec) are counted above but are not independently graded, because the pipeline returns one final SQL per invocation — so in-pipeline recovery is visible as a retry count on a passing case, not as a separate verdict.

## Semantic critic

| Critic verdict | n |
| --- | --- |
| skipped_error | 17 |
| skipped_simple | 5 |
| fail_final | 2 |
| pass | 2 |
| verified_fix | 1 |
| skipped_budget | 1 |
| fail | 1 |

- Reviews that produced no usable verdict: 17/29 ['H08', 'H09', 'H17', 'H31', 'H37', 'H40', 'H41', 'H44', 'H45', 'H46', 'H47', 'H51', 'H52', 'H62', 'H72', 'H73', 'H76']

## Latency and context

- End-to-end per example: p50 **138.7s**, p95 **294.0s**, max **372.5s**
- Final prompt size: avg **125,199 chars** (~31,299 tokens), max **175,516 chars** (~43,879 tokens)
- Examples whose prompt exceeded 100k chars: 19/29
- Tables sent to the model: avg **14.9**, max **18**
- Context truncation: no example was truncated by a token budget; the pipeline has no prompt-level truncation step. The budgets that DID bind are the query-rules character budget and the critic's schema cap, both reported below.

## Query rules and retrieval

- Rules dropped over the 8,000-char budget, by rule and how often: {'Evening and overtime days': 20, 'Leave days and leave categories': 20}
- Most-applied rules: {'Current employees': 29, 'Employed during a period / on a day': 29, 'Division, department, designation': 29, 'Averages per group': 29, 'Oracle date patterns and speed': 29, 'Attendance Population': 20}
- LLM reranker: fired on 29/29 examples; it named avg **2.4** table(s) as needed, against avg **14.9** actually sent.

## Every non-correct example

| id | domain | category | verdict | reason |
| --- | --- | --- | --- | --- |
| H04 | leave | easy | MISSING_KEY | reference column(s) the question asks for were not reproduced: annual_entitlement_days; also omitted non-essential leave_code |
| H29 | attendance | hard | WRONG_ROWS | row count differs: reference 36, generated 37 |
| H31 | absent | hard | WRONG_ROWS | row count differs: reference 151, generated 100 |
| H40 | leave | real-world | MISSING_KEY | reference column(s) the question asks for were not reproduced: distinct_leave_types |
| H41 | attendance | real-world | MISSING_KEY | reference column(s) the question asks for were not reproduced: overtime_days |
| H43 | absent | attendance - Extremely Difficult | EXEC_ERROR | Execution error: Oracle SQL execution error: ORA-00904: "e"."PYEMPCDE": invalid identifier
Help: https://docs.oracle.com/error-help/db/ora-00904/
SQL  |
| H44 | attendance | attendance - Extremely Difficult | MISSING_KEY | reference column(s) the question asks for were not reproduced: late_days, late_hours, avg_minutes_late_when_late; also omitted non-essential employee_ |
| H51 | leave | attendance - Extremely Difficult | WRONG_ROWS | row count differs: reference 1, generated 20 |
| H52 | leave | attendance - Extremely Difficult | WRONG_ROWS | row count differs: reference 6, generated 8 |
| H55 | employee | attendance - Extremely Difficult | WRONG_ROWS | row count differs: reference 3, generated 1 |
| H62 | employee | adhoc | EMPTY_MISMATCH | reference returned 0 row(s), generated returned 8 |
| H73 | attendance | hard | MISSING_KEY | reference column(s) the question asks for were not reproduced: pyempcde, pyempnam, late_days |
| H76 | leave | hard | MISSING_KEY | reference column(s) the question asks for were not reproduced: annual_leave, special_leave, total_leave, leave_utilization_pct |

## Re-runs and timeouts

- `H31` attempt 1 at statement_timeout=120s: I wasn't able to build a valid query for that after a few tries — the fields involved may not all live on the same table, or may be named differently than expec
- `H31` attempt 2 at statement_timeout=240s: I wasn't able to build a valid query for that after a few tries — the fields involved may not all live on the same table, or may be named differently than expec
- `H43` attempt 1 at statement_timeout=120s: Execution error: Oracle SQL execution error: ORA-00904: "s"."PYENDTIM": invalid identifier
Help: https://docs.oracle.com/error-help/db/ora-00904/
SQL that faile
- `H43` attempt 2 at statement_timeout=240s: Execution error: Oracle SQL execution error: ORA-00905: missing keyword
Help: https://docs.oracle.com/error-help/db/ora-00905/
SQL that failed:
WITH "emp" AS (S
- `H43` attempt 3 at statement_timeout=480s: Execution error: Oracle SQL execution error: ORA-00904: "e"."PYSTDATE": invalid identifier
Help: https://docs.oracle.com/error-help/db/ora-00904/
SQL that faile
- `H43` attempt 4 at statement_timeout=600s: Execution error: Oracle SQL execution error: ORA-00904: "e"."PYEMPCDE": invalid identifier
Help: https://docs.oracle.com/error-help/db/ora-00904/
SQL that faile

## Metrics the brief asks for that are NOT MEASURABLE here

- **Recall@k / Precision@k / MRR / nDCG@k, before vs after rerank, and lexical-only vs dense-only vs hybrid.** MEASURED after all — see `retrieval_comparison.md` and report section 4b. The caveat below is why they are reported there as a labelled proxy rather than as true recall: they need per-question gold TABLE sets. The golden cases carry reference SQL, and `footprint` is `{}` for every selected case, so there is no curated relevant-table label to score against. Tables could be parsed out of the reference SQL as a proxy gold set, but that would score retrieval against one particular way of writing the query rather than against the information the question needs; it is reported separately below as a proxy, clearly labelled.
- **Reranker lift in MRR/nDCG.** Measured against the same proxy in section 4b: the final table set scores 0.613 mean recall against 0.632 for the fused top-10, i.e. no lift. Rank metrics after re-rank are still omitted, because the pipeline emits a SET of tables rather than a ranking, so MRR/nDCG over it would be an artifact of list order.
- **Faithfulness / % of answer claims supported by context, and % of answers citing a retrieved chunk id.** This pipeline is NL-to-SQL: the answer is a SQL result set plus a narrative derived from it, and there are no retrieved text chunks with ids to cite. Grounding here is enforced structurally instead — hallucinated-column rejection, unauthorized-table rejection, and the code-literal guard — and those fire counts are reportable, which is the honest analogue.
- **Per-stage p50/p95 for retrieve / rerank / ground / generate.** The harness records end-to-end latency and the graph emits per-node spans, but OTEL export is disabled (`otel_enabled=False`), so per-node timings were not collected for this run.

## Proxy retrieval recall (labelled: derived from the reference SQL)

Across 29 examples, **98/119 = 82.4%** of the tables the reference SQL uses were present in the tables sent to the model.

Examples missing at least one reference table: 11/29
- `H29` missing ['PYCODMAS']
- `H43` missing ['PYWKNMAS']
- `H44` missing ['PYWKNMAS']
- `H46` missing ['PYWKNMAS']
- `H47` missing ['PYWKNMAS']
- `H51` missing ['ABSENT_APPROVAL_APPLICATION', 'PYACSLOG', 'PYATTSDL', 'PYHOLTAB', 'PYMOVDTL', 'PYWKNMAS']
- `H52` missing ['ABSENT_APPROVAL_APPLICATION', 'PYACSLOG', 'PYATTSDL', 'PYHOLTAB', 'PYMOVDTL', 'PYWKNMAS']
- `H55` missing ['PYCODMAS']
- `H56` missing ['PYCODMAS']
- `H62` missing ['PYTRNBAK']
- `H76` missing ['PYHOLTAB']
