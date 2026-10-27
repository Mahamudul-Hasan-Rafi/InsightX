# Change log — ERA HR DB benchmark remediation (2026-10-22)

Branch `dev/context-management`, from `6f8f5b0`. Every change below is a
root-cause correction; none adds a fallback that hides a failure.

## Code changes

| # | File | Change | Reason |
| --- | --- | --- | --- |
| 1 | `app/modules/nl_query/intent/classifier.py:241` | `timeout_seconds=budget` → `timeout=budget` | `resolve_model()` forwards `**kwargs` into `get_chat()`, which declares the parameter as `timeout`. The lightweight intent model raised `TypeError` on every call, so classification reported "unavailable" and every data question fell through to `clarification_required`. The pipeline reached neither retrieval nor generation. |
| 2 | `app/modules/nl_query/intent/classifier.py:877` | same | Same defect in the intent **verifier**, so the fallback path was dead too and could not rescue the lightweight failure. |
| 3 | `app/modules/nl_query/agent/nodes/question_resolver.py:378` | same | Same defect in the follow-up question rewriter; would have broken every dependent-turn rewrite. |
| 4 | `app/modules/nl_query/context_builder.py:3137` | `rules_block = (` → `dialect_block = (` | **Variable collision.** Line 3317 also assigned `rules_block` (the query-rules block). Python keeps the last binding, so the per-datasource dialect was built, measured, and then silently discarded before any template could interpolate it. |
| 5 | `app/modules/nl_query/context_builder.py` — 5 templates (sqlcoder, codellama, llama3/mistral, qwen, generic fallback) | first slot now `{dialect_block}`, query rules keep the slot before `{history_block}`; the two single-slot templates gained a `{dialect_block}` line | Restores the documented placement: the dialect sits after the join block and before the numbered RULES; the query rules sit closest to the question. Both blocks must be present — `prompt_layout.py`'s own docstring warns that collapsing them "would silently drop one". |
| 6 | `app/modules/nl_query/context_builder.py:3365` | `prompt_layout.DATASOURCE_RULES: rules_block` → `dialect_block + rules_block` | The v2a/v2b/v2c layouts expose one `DATASOURCE_RULES` section; it mapped to the clobbered name, so those layouts lost the dialect too. |
| 7 | `app/modules/nl_query/agent/nodes/semantic_critic.py:1102` | dropped the `[:6000]` slice on `dialect_rules` | The generator receives the whole dialect, so truncating the reviewer's copy recreated exactly the different-brief failure that block exists to prevent: the critic judged SQL against rules whose last 4,848 characters it had never seen. |
| 8 | `app/core/config.py:444` | `nl_query_statement_timeout_seconds` 30 → 150 | Regression. `origin/main` and the merged PR `24fdb8b` both set 150; commit `7b83884` reverted it to 30 and the conflict resolution kept that. CLAUDE.md documents 150 and records that a correct attendance reference takes ~73 s. |

| 12 | `app/modules/nl_query/code_filter_guard.py:20` | `_LOOKUP_REFERENCE` now requires the annotation to **name** the lookup it points at (`JOIN <table>`, `cross-references <table>`, `refers to <table>`) instead of merely containing the bare word `lookup` | **The guard rejected the documented join pattern itself.** `PYCODMAS.PYHDRCDE` ("Discriminator identifying which business code domain this lookup row belongs to") and `PYCODMAS.PYCOMCDE` ("Lookup-master namespace or company code") both matched on the word "lookup", so a literal on either was reported as an ungrounded guessed code — yet `PYHDRCDE = 'ST'` is the domain selector that makes the lookup work and `PYCOMCDE = '999'` is **required by the dialect on every lookup join**. There is no grounding-based exemption in this guard (`lookup_filter_issues` consults only the annotations and the question text), so configuring value grounding could not have helped. Measured consequence on H43: three syntax retries then the turn died with "Could not reliably resolve the requested code values." 22 of the 30 benchmark cases need one of these literals. |

Scope of #12, measured on ERA HR DB's own 1,055 annotations: guarded columns go
from **21 to 19**, losing exactly `PYCODMAS.PYCOMCDE` and `PYCODMAS.PYHDRCDE`.
Every genuinely *referencing* column keeps its guard, because those annotations
state their target — `PYATNYER.PYDESCDE` ("DG + PYCODMAS.PYSOFCDE"),
`PYLONADV.PYADVCDE` ("AD-prefixed → PYCODMAS"), `PYLEVBAL.PYLEVCDE`,
`PYFXTRNS.PYERDDCD` and 15 others. `PYCODMAS.PYCOSTCN` and `PYCODMAS.PYIATACD`
also stay guarded via the example-code branch, which is correct — those do
enumerate category values. `tests/test_code_filter_guard.py` (22 tests),
`test_code_grounding.py` and `test_value_grounding.py` all pass: **88 passed**.

This defect is pre-existing, but fix #4 **aggravated it**: with the dialect
absent from the prompt the model wrote `PYCOMCDE = '999'` only sometimes, and
with the dialect present it writes it as instructed — straight into the guard.
Stating that plainly matters more than the fix looking clean.

Verified: H04 went from `EXEC_ERROR` after 188 s to executing and returning 16
rows (matching the reference's 16) in 33.8 s.

### Harness correction (not product code)

| # | File | Change | Reason |
| --- | --- | --- | --- |
| 13 | `eval/era_hr_benchmark.py` | Added `_essential_column()`; an unmatched reference column now fails the case only when the QUESTION asks for it | The first comparator required every reference column to be reproduced, which contradicts the stated contract that a missing id/helper column not needed to answer the question is **not** a failure. H04's reference carries `leave_code` beside the label it decodes; omitting it still answers "list all leave types and their yearly day entitlement". Without this, correct answers would have been scored wrong. H04 remains `MISSING_KEY` on its real defect — the model used `PYYRLATN` (an annual cap: 18/999/365 sentinels) where the question asks for `PYYRLORG` (entitlement days: 1/0/14/120) — which is a genuine wrong-column answer, not a cosmetic difference. |

| 14 | `eval/era_hr_rescore.py` (new) | Re-executes the recorded `final_sql` and the reference through **one** code path and recomputes the verdict | The benchmark compared the reference straight from `execute_sql` against the generated rows **as they appear in agent state**, and those two paths do not serialise values identically. The same date could therefore compare unequal to itself. Measured: re-executing both statements for H45 yields byte-identical `absent_date` and `total_absent_days` while the recorded digests disagreed. Correcting the asymmetry moved **H13 to `EXACT`** and H45/H36 to `EQUIVALENT` — three verdicts the instrument, not the pipeline, had got wrong. The LLM pipeline is not re-run, so nothing about the generated SQL changes. |
| 15 | `eval/era_hr_benchmark.py` | Records per-column value-multiset **digests** and essentiality **flags** for both sides | Without them a change to the comparison rules forces a full two-hour re-run, which is what happened twice. Digests make a verdict re-derivable offline; no HR values are stored, matching `eval/verify_golden.py`'s rule. |
| 16 | `eval/era_hr_summarize.py` | Proxy retrieval recall restricted to the 62 real table names | The `FROM|JOIN` regex also matched CTE aliases and column names (`PYJOINDT`, `ABSENT_DAYS`, `PYDATFRM`), reporting retrieval misses that were not misses. Corrected recall 79.7% -> **82.4%**, and misses from 15 examples to 11. |

### Provenance of #1–#3 and #8

`origin/main` and the merged PR declare `get_chat(..., timeout=...)` and a 150 s
statement timeout. Commit `7b83884` renamed the kwarg to `timeout_seconds` and
lowered the timeout. The merge-resolution commit `6f8f5b0` took `llm_factory`
and `config` from one side and the call sites from the other, leaving the
signature and its callers disagreeing. These are merge artifacts, not design
choices.

## Data change (metadata DB)

| # | Target | Change | Reason |
| --- | --- | --- | --- |
| 9 | `m3_query_rules` row `03966728-…` — "Current employees", ERA HR DB / ORBHRM | `rule_text` now defines current headcount as `PYCOMCDE='200' AND PYSTATUS='ST001'` (164) and explicitly forbids widening to `PYCODMAS.PYDOPPRO='Y'` (166) | The rule and the seeded dialect gave two different definitions of "active employee" **in the same prompt**, and the critic was forcing a revision to the rule's version on every headcount question. Owner decision 2026-10-22: ST001/164 is authoritative. Caches invalidated via `get_cache().invalidate_datasource()` + `bump_context_version()`, exactly as the query-rules API does on write. |

The identically-worded rule on the separate **HR Test DB Dump** datasource was
deliberately left unchanged — it is outside this benchmark's scope. It will
disagree with ERA HR DB until someone applies the same decision there.

## Environment changes

| # | Change | Reason |
| --- | --- | --- |
| 10 | Installed the pinned test tooling into `api/.venv`: `pytest==8.3.4` (down from an installed 9.1.1), `pytest-asyncio==0.24.0`, `pytest-benchmark==5.2.3`, `pytest-recording==0.13.4`, `pytest-socket==0.8.0`, `pytest-codspeed==5.0.3` | All five plugins were missing and pytest was two majors ahead of the pin, so 4 modules failed collection and 241 async tests reported "async def functions are not natively supported". This restores what `requirements.txt` declares; nothing runtime was touched. |
| 11 | Ran `alembic upgrade head` on `10.11.200.99:5432/insightx_meta` | The DB was stamped `0025_datasource_dialect` while the on-disk head was `0026_merge_dialect_query_rules`. Applied `0023_error_kind_companions`, `0024_query_rules`, `0025_rule_required_tables`, `0026_merge_dialect_query_rules`. All four were idempotent as documented — the DDL already existed and the upgrade completed without error. Post-upgrade integrity verified: 14 query rules, 1 dialect row, 62 table annotations, 1,055 column annotations, 62 table embeddings, all intact. |

## Verification

**Targeted unit tests** (`test_datasource_dialect`, `test_query_rules`,
`test_value_grounding`, `test_prompt_layout`, `test_oracle_dialect_notes`,
`test_prompt_corrections`, `test_knowledge_block_hygiene`), measured in a clean
`git worktree` at `6f8f5b0` versus the working tree:

| | HEAD `6f8f5b0` | After these changes |
| --- | --- | --- |
| passed | 173 | **196** |
| failed | 55 | **32** |

**23 tests fixed, 0 newly broken** (set difference computed, not inferred). The
repaired tests are exactly the ones that assert the broken contract, which is
the strongest available evidence that #4–#6 restored intended behaviour rather
than changed it:

- `test_datasource_dialect.py::test_business_rules_reach_every_model_branch`
  — all five model branches (`sqlcoder:15b`, `codellama:13b`, `llama3.1:8b`,
  `qwen3-coder:30b`, `openai/gpt-oss-120b`)
- `test_datasource_dialect.py::test_syntax_and_rules_are_not_merged_into_one_section`
- `test_datasource_dialect.py::test_rules_section_names_the_schema`
- `test_query_rules.py::test_rules_are_not_in_the_dialect_rules_or_before_the_schema`
  (3 models) — this one explicitly distinguishes the two blocks
- `test_query_rules.py::test_generator_prompts_all_carry_the_rules_block`
  (6 retry-state variants)
- `test_query_rules.py::test_rules_follow_schema_and_joins_and_precede_history_and_question`
  (3 models)
- `test_prompt_layout.py::test_v2_contains_every_supplied_block` (v2a/v2b/v2c)
  and `test_datasource_rules_sit_near_the_question_in_v2`

The 32 remaining failures are **pre-existing at `6f8f5b0`** and untouched by this
work. They are stale expectations from the merged hierarchical-retrieval PR, not
product defects: `test_legacy_is_byte_identical` compares against
`tests/fixtures/legacy_prompts.json`, whose recorded bytes predate that PR's
`-- JOIN RULE …` rendering, and `test_composition_records_every_block` asserts a
key set that excludes `base` and `dialect`, both of which the current
composition legitimately reports. Refreshing those fixtures is a separate commit
with its own measurement, as `test_prompt_layout.py`'s own assertion message
instructs.

**Live end-to-end verification**, same datasource, before → after:

| Question | Before | After |
| --- | --- | --- |
| "How many employees are currently active?" | `clarification_required`, no SQL (D1) | `sql_query`, `PYSTATUS='ST001'`, **164**, critic pass, 0 retries, 36.3 s |
| "How many approved leave applications were there in 2022?" | dialect absent from prompt | dialect present at char 85,195; model used `PYLEVSTS IN ('APR','CLO')` and `PYAPPDTE`, returning **1,585** — the figure the dialect documents. Critic pass, 0 retries, 43.5 s |

The second case is the dialect fix earning its keep: without it the model had no
instruction against `PYLEVSTS = 'APR'`, the single documented mistake on this
table that returns 0 rows where the answer is 1,585.

The headcount case also got **3.4× faster** (122.4 s → 36.3 s) because the
dialect/rule contradiction had been forcing a critic revision on every run.
