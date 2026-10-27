# Live follow-up verification — 2026-10-11

Tested ORBHRM using real tenant models, PostgreSQL metadata and read-only Oracle
queries. The compiled graph was called directly: no chat/query-history rows
were inserted. SQL safety and strict default column clearance remained enabled.
See [README.md](README.md#live-follow-up-regression-replay) for commands.

## Repairs

| Observed failure | Implemented repair |
| --- | --- |
| Blood-group correction diverted to conversation before classification | Defer `OUTSIDE` for unresolved current-topic record references/corrections; log `unresolved_data_reference`. Old topics cannot enable this deferral. |
| Correction demanded an employee code despite a supplied name | Resolver accepts current names, discards the old person's ID and leaves lookup cardinality to the database. |
| Two-person pronoun treated as out of domain | Reference deferral lets classification/resolution ask which person is meant. |
| Percentage question refused as arithmetic | Domain prompt distinguishes calculations over stored records from unrelated arithmetic. |
| Complete population questions labeled dependent | A validated unchanged rewrite with no history-only facts/reference markers reconciles `follow_up` to `new_topic` and drops previous filters. Corrections retain their relation. |
| Optional semantic reviewer held a query for minutes | `SEMANTIC_CRITIC_TIMEOUT_SECONDS=60` bounds model resolution and invocation together; timeout preserves fail-open review policy and cancellation propagates. |
| Whole AGE rebuild aborted | Reject/log invalid identifiers per relationship, preserving the source annotation while rebuilding valid edges. |

The index refresh re-embedded **62 indexable tables**. Profile coverage and the
non-stale annotation allowlist contain **118 tables**, a different eligibility
measure. AGE rebuilt **79 edges**, excluding one malformed relationship whose
`to_table` contains `PYSUMATN_LOG\tPYEMPCDE`. Its source was not guessed or
changed. Join-path health now passes.

## Live evidence

| Coverage | Outcome |
| --- | --- |
| Fourteen core routing/context cases | Final replay: 14 passed |
| Department, status, personal attributes for two employees, person correction, all-employee status distribution | Six isolated generated results matched independent Oracle queries |
| Lookup → department → status → dates/age/blood group → blood group → joining date | Six-turn chain matched golden queries using actual preceding answers and chat's short recap projection |
| Complete persisted employee result | DuckDB count succeeded; absent blood-group field clarified without fresh SQL |
| Limited persisted employee result | Count, active count and absent field all clarified without fresh SQL |
| After AGE/index repair | Department, Sayeed Anwar attributes and all-employee distribution again matched golden results |
| Broad division percentages and late/early employee counts | Final standalone requests chose `new_topic` and matched independent Oracle values |

The initial saved-result expectations overlooked `FETCH FIRST` in the source
SQL. `limited_query` was the existing completeness refusal, not a classifier
failure. The harness now records this property and checks that refusal. A
separate complete source verified positive DuckDB computation through the
normal authorized loader, without mocking saved rows.

H19's old golden SQL also projects an unrequested count. The follow-up replay
scores the requested name/percentage at the golden query's two-decimal precision.
The existing matcher and raw-retrieval threshold were not weakened.

Ignored local artifacts contain questions, node decisions, resolved questions,
selected tables, SQL, comparisons and diagnostic IDs; raw rows stay in memory:

- `results/followup-resolve-final-20261011.json`
- `results/followup-data-20261011T101559Z.json` and `followup-data-20261011T101918Z.json`
- `results/followup-chain-20261011.json`
- `results/saved-followup-20261011T102433Z.json` and `saved-followup-20261011T102606Z.json`
- `results/followup-after-index-20261011.json`
- `results/followup-broad-scope-final-20261011.json` (percentage pass; earlier count-label failure retained)
- `results/followup-broad-count-final-20261011.json` (final count pass)
- `results/followup-gate-final-20261011.json` (correction, ambiguity, weather and unrelated arithmetic)

## Remaining limits

The final full suite reported **1,705 passed, 5 skipped, 1 failed**. The remaining
failure is the raw-retrieval recall gate below. The focused resolver/inspector
check also passed 46 tests.

Raw retrieval recall@12 remains **32/34 (94.1%)**, below its **97%** floor:
H20 misses the employee master and H19 the code master before runtime reranking.
Raw recall and complete graph execution are separate measurements.

Date-reply probes verified person, status measure, 2025 and October-November/
December context; they did not establish historical-status data availability.
Narrative generation ran, but wording accuracy was not scored. Short recaps
sometimes used the existing 150-character fallback after invalid JSON; the
measured chain retained its entity. Model latency and output vary. Finite live
coverage does not prove every phrasing or permission configuration correct.

## Compact domain-context follow-up verification — 2026-10-11

At the user's request, the domain gate now receives a separate filtered
current-topic projection (up to three turns) instead of only the latest reply.
Successful paired data turns supply the anchor; ambiguous subjects, unrelated
conversation, failed/marked-incorrect replies and unfinished lookups cannot
provide one. A narrow record/period clarification chain remains explicitly
unresolved. The reaction gate's latest-reply context and the graph topology
remain unchanged. See `NL_QUERY_PIPELINE.md` for the projection policy and limits.

Initial exclusion probes correctly supplied empty domain context but exposed
false `OUTSIDE` judgments for standalone employee blood-group requests. The
domain prompt now distinguishes a broad subject description from exhaustive
field coverage and stored attributes from general medical knowledge. Generic
wording alone did not fix the live refusals; the record/general-knowledge
examples did. This is finite prompt evidence, not guaranteed field coverage.

The same probes exposed two adjacent issues, now fixed without weakening their
test expectations: an older provenance sentence wrongly established dependency
when its literal fact was already in the complete current question, and numeric
date replies such as "for 2025" could match the acknowledgment detector after
digits were discarded. Literal-fact reconciliation preserves provenance checks,
reference guards and correction handling; numeric messages now fall through for
context-aware judgment. Earlier failed artifacts remain available.

| Final coverage | Outcome |
| --- | --- |
| F01/F05/F07: department, person correction, month-range reply | SQL, relation and standalone-question checks passed |
| F11/F17/F23: weather, unrelated arithmetic, medical knowledge | Conversational domain refusals passed |
| F14: two-person reference | Clarified without choosing a person |
| F18: independent division percentage | SQL/new-topic passed |
| F20/F21/F22: independent questions after ambiguous, unrelated or incorrect turns | SQL/new-topic passed with no unwanted employee ID |
| F24: numeric year reply | SQL/follow-up restored Rafi, status and 2025 |
| Full data runs F20/F21 | Both generated Oracle results matched independent reference queries |
| Focused context/gate/diagnostic/resolver/deterministic tests | 231 passed |
| Final full backend suite | **1,738 passed, 5 skipped, 1 failed** |

The remaining failure is unchanged: raw recall@12 is 32/34 (94.1%) against the
97% floor. The data replay also reproduced the existing short-recap JSON
fallback; its SQL result comparison passed. Stored outcome/feedback signals
cannot identify every semantically wrong prior answer, and the clarification
recognizer uses conservative English patterns. Full HTTP/UI permissions and
narrative wording are not covered by this replay. No chat/query-history rows
were inserted, and target execution remained read-only.

Ignored local artifacts:

- `results/domain-context-final-20261011.json` (11 final route/resolution cases)
- `results/domain-context-year-reply-20261011.json` (F24)
- `results/domain-context-data-20261011.json` (two independent Oracle comparisons)
- `results/domain-context-exclusions-20261011.json` and `results/domain-context-exclusions-replay-20261011.json` (initial failures)
- `results/domain-context-record-attributes-20261011.json` (attribute routing fixed; earlier relation failure retained)

## Requested full replay — 2026-10-11

Reran the current code without changing implementation or test expectations.
The complete routing/resolution dataset passed **22/22** with real tenant
models. This includes record follow-ups, person correction, October-November/
December and numeric-year clarification replies, independent population
questions, acknowledgments, domain refusals, ambiguous/no-history references,
explicit saved-result unavailability and domain-context exclusion cases.

Diagnostic auditing confirmed that F20/F21 contained no confirmed/pending domain
turns after ambiguous/unrelated history, and F22 excluded the marked-incorrect
answer. F07 retained one confirmed record and two unresolved period turns;
F24 retained one record and one pending period question. The valid two-person
result in F14 was retained without selecting either person; the request clarified.

Two isolated full data runs (F20/F21) matched independent Oracle reference
values. A fresh **six-turn chain** also matched all six reference queries using
actual preceding model answers and chat's recap projection: lookup → department
→ employment status → joining/birth dates, age and blood group → blood group
→ joining date. The employee remained resolved after the opener left the
classifier's three-turn window. These are **eight executed result comparisons**,
not eight additional independent conversation datasets.

The chain opener initially generated the invalid column `PYDES CDE` and received
ORA-00904. The existing execution-error retry regenerated `PYDESCDE`, and the
final result matched. This is a recovered SQL-generation error, not a clean
first-attempt execution or a new repair made in this rerun. Several short recaps
again used their existing fallback after invalid JSON. Neither issue caused a
final mismatch in this sample; both remain observable reliability concerns.
Chain turns took approximately **26–69 seconds**, including all model stages
and any retry. The isolated data runs took approximately **20–24 seconds**.

The fresh full backend run reported **1,738 passed, 5 skipped, 1 failed** in
31.34 seconds. The sole failure remains raw-retrieval recall@12 at 32/34 (94.1%)
against its unchanged 97% floor, missing H20:PYEMPMAS and H19:PYCODMAS.
Testing ran through the compiled graph, not authenticated HTTP/WebSocket/browser
flows. Narrative wording and historical-status availability were not scored;
finite sample success does not establish universal model accuracy. No test
chat/query-history rows were inserted, and Oracle execution remained read-only.

Fresh ignored artifacts (timestamped filenames use UTC):

- `results/followup-resolve-20261011T120703Z.json` (22 routing/resolution cases)
- `results/followup-data-20261011T121038Z.json` (two isolated Oracle comparisons)
- `results/followup-data-20261011T121221Z.json` (six actual-answer chain comparisons)

Each report contains correlated diagnostic IDs, original/effective questions,
node decisions and comparison results. Data reports retain intermediate errors
and corrected SQL so the recovered failure can be inspected; raw rows remain
in memory.

## Repeat test request — 2026-10-11, 12:21 UTC

A fresh replay of the unchanged implementation again passed **22/22** live
routing/resolution cases. Correlated domain-context events confirmed zero
confirmed/pending turns after ambiguous or unrelated history (F20/F21), and
exclusion of the marked-incorrect answer (F22). F07 retained one confirmed
record and two unresolved period turns; F24 restored the employee/status/year
question rather than treating "for 2025" as an acknowledgment.

Both fresh full Oracle comparisons passed: Sayeed Anwar's blood group (F20)
and Rafi's joining date (F21), taking approximately 28 and 40 seconds.
Neither recorded an intermediate SQL execution error. F21 again logged an
invalid short-summary JSON response and used the existing recap fallback;
narrative wording was not scored. The six-turn chain above was not rerun
in this repeat pass.

The recorded backend rerun reported **1,738 passed, 5 skipped, 1 failed** in
34.11 seconds. The remaining failure is unchanged: recall@12 = 32/34 (94.1%)
against the 97% floor, missing H20:PYEMPMAS and H19:PYCODMAS. No implementation
or assertion changes were made during this test request. The compiled-graph,
permission-scope and historical-data limitations above still apply.

Fresh ignored evidence:

- `results/followup-resolve-20261011T122104Z.json`
- `results/followup-data-20261011T122410Z.json`
- `results/backend-repeat-20261011.log`

## Screenshot incident repair — 2026-10-12

This pass addresses population questions inheriting earlier scope, a false zero
for resigned employees, and an annual-leave clarification refused before SQL.
The date is local Asia/Dhaka; the artifacts below use October 11 UTC timestamps.
This is implemented and selectively live-validated behavior, not an all-27-case
scorecard or a guarantee for every phrasing.

### Original evidence and separate causes

The actual incident is recorded in `logs/intent-diagnostics-1332.jsonl`:

| Diagnostic ID | Request | Failure |
| --- | --- | --- |
| `80ce59fc-9453-4b25-82c1-5679542b5729` | Distribution of active and resigned employees | Lightweight model chose `follow_up / keep`; resolver added department grouping despite a complete current request. |
| `795a2bcb-566d-4c53-ba4f-7a6289e21fe9` | how many are resigned? | Dependent employee population was reasonable, but SQL guessed `ST03`, producing an executable zero. The live lookup maps RESIGNED to `ST004`. |
| `3850d3d5-1ce5-419a-ab58-21efaca753fa` | Who took most leave in 2024? | Model invented dependence on the resignation topic; resolver requested optional type/count details rather than using a clear duration default. |
| `c008d9ea-b5de-43af-a381-69422dafbce0` | annual | Domain context excluded the pending leave request under its older record/period-only policy. The domain model saw the fragment alone and refused before classification/retrieval. |

Thus `follow_up` was wrong for the two complete population requests, but was
appropriate for the implicit count and the answer to a pending clarification.
The 336-to-zero discrepancy was a SQL meaning error, not evidence that every
dependent relation should become `new_topic`. Neither syntactic validity nor
successful Oracle execution proved that ST03 meant resigned.

### Implemented behavior

- **Intent v10 and resolver:** unproven dependency gets existing-verifier review;
  shared HR vocabulary or old grouping is insufficient evidence. The resolver
  can validate a standalone request, retain it exactly, reset to `new_topic` and
  drop old filters. Explicit/implicit references and pending detail answers
  cannot use this bypass. A failed verifier used solely for dependency review
  retains the valid lightweight contract with honest unverified attribution;
  reference resolution remains mandatory. Other verifier-failure policies remain.
- **Pending detail:** the domain projection retains a narrow unresolved
  period/type/measure request and exact offered options without treating them as
  facts. Standalone pending requests clear older record anchors. The resolver
  focuses `annual` on the pending leave request even if an older chat stored that
  request with an incorrect `follow_up` relation. Stored messages are not edited;
  ambiguous people, unrelated replies and failed/incorrect answers remain excluded.
- **Code-filter validation:** metadata-backed checks reject invented equality,
  IN, LIKE and conditional code filters, documented enumeration substitutions,
  and bare-suffix joins where annotations require a composite lookup code.
  An explicit code in original user history remains usable; model rewrites and
  prior model SQL cannot supply authorization for a guessed code. The normal
  bounded syntax retry supplies repair feedback and fails closed if exhausted.
  This is separate from the optional semantic critic's unchanged fail-open policy.
- **Schema dependencies:** the ranked twelve tables can receive at most two
  authorized, non-stale relationship hubs linked to distinct selected neighbors.
  Rejected filters can add a missing explicitly documented, registered lookup,
  replacing an unused automatic hub if necessary. Total DDL context is at most
  fourteen; table grants, column masking and execution guards still apply.
  Hubs are context, not forced joins. No global grounding feature was enabled.
- **Leave semantics:** most leave defaults to approved/effective duration across
  all types unless specified. Where no curated day-count field exists, use
  inclusive calendar overlap clipped to the requested period and clamped at zero.
  Annual uses the catalog's ANNUAL LEAVE policy mapping, not an unapproved
  Annual-to-Earned alias. Application counts and payroll working-day measures are
  distinct requests. Provider selection, invocation budgets, graph topology,
  ordinary fresh-SQL follow-ups and explicit displayed-row DuckDB scope are unchanged.

Affected components are `intent/{prompts,classifier,history,domain_context}.py`,
the deterministic gate and question resolver, `code_filter_guard.py`, syntax
validation, table selection/state initialization, SQL generation/review guidance,
the replay runner and regression tests. The detailed rationale is in
`NL_QUERY_PIPELINE.md` under Population topic switches and lookup-code repair.

### Live results and recovered failures

| Case | Latest retained successful evidence | Result |
| --- | --- | --- |
| F25 status distribution after department counts | `followup-resolve-20261011T180806Z.json`; earlier data `followup-data-20261011T174040Z.json` | `sql_query / new_topic`; full distribution matched the reference, without inherited department grouping. |
| F26 resigned count after status distribution | `followup-data-20261011T180414Z.json` | `sql_query / follow_up`; catalog-resolved count matched independent Oracle SQL, about 97 seconds. |
| F27 most leave in 2024 after resignation topic | `followup-data-20261011T180414Z.json` | `sql_query / new_topic`; approved duration with positive year clipping matched Oracle, about 135 seconds. |
| F28 annual clarification, including legacy wrong pending relation | `followup-data-20261011T181434Z.json` | `sql_query / follow_up`; restored annual/2024/ranking, discarded older status scope, used PYCODMAS composite policy lookup, matched Oracle, about 160 seconds. |
| F29 complete status question abandons pending leave clarification | `followup-resolve-20261011T180806Z.json` | `sql_query / new_topic`; old year/leave scope dropped. |

The eleven-case routing replay in `followup-resolve-20261011T180806Z.json` passed
ten cases and failed F20: a valid lightweight SQL decision was lost when the
dependency verifier returned empty content after approximately 46 seconds.
The narrow dependency-only fallback above was added and unit-tested. A fresh F20
replay in `followup-resolve-20261011T181542Z.json` passed in 10.7 seconds. That fresh
model response does not itself exercise the empty-output fallback; unit coverage
establishes that branch. No fresh all-27 replay or actual-answer chain was run in
this incident pass. Final small changes clarified period wording, accepted a
valid literal-prefix composite join, and initialized the added context list;
the full backend rerun below covers those changes. Live SQL evidence is from the
specified revisions, not a claim that all provider outputs were deterministic.

Intermediate failures are retained, not hidden behind the latest passing cases:

- F26 sometimes became a false standalone request; the implicit population
  reference guard now rejects that rewrite. Missing lookup DDL and guessed
  `ST03`, `RS%` and bare suffix joins exposed distinct executable-zero paths.
- F27 initially counted applications instead of duration. A later duration query
  lacked the nonnegative overlap clamp; both failed independent comparisons.
  Missing employee-master context also produced an expensive attendance-table
  name lookup that exceeded the datasource execution budget. The bounded hub
  context and duration guidance address those observed failures.
- An earlier F28 result matched the winning employee using `EL001` (Earned),
  while the requested policy was ANNUAL LEAVE. That coincidental comparison pass
  in `followup-data-20261011T180414Z.json` was rejected as semantic approval.
  Enumeration guarding and an additional required catalog-path assertion were
  added; the later F28 evidence uses the approved policy lookup. A test requiring
  the literal word "employee" in a valid "Who took..." rewrite was corrected;
  the business measure/type/year and catalog requirements were retained.
- Earlier invalid-column SQL and optional-review timeouts also occurred. One
  obsolete in-progress data pass was stopped after its completed case results
  because it preceded the latest fixes; its partial artifact is not a completed
  scorecard. Earlier traces include `followup-resolve-20261011T173848Z.json`,
  `followup-data-20261011T174255Z.json` and
  `followup-data-20261011T174743Z.json`.

### Final checks and remaining limits

The final full backend run reported **1,774 passed, 5 skipped, 2 failed** in
50.98 seconds (`results/backend-population-final-20261012.log`). The failures are
live metadata/index checks: AGE has no join path between PYCRSINS and PYCRSSCH,
and raw retrieval recall@12 remains 32/34 (94.1%) against the unchanged 97% floor,
missing H20:PYEMPMAS and H19:PYCODMAS. The bounded context additions do not change
that metric or repair the graph. These failures remain open; the suite is not green.

Latency is still unsuitable for a consistently quick chat: full successful probes
took approximately 97–160 seconds, and the optional semantic critic timed out in
the final F28 run under its existing local 120-second budget. Provider empty/length
responses and recap fallbacks remain possible. A timeout means that reviewer did
not approve the SQL; the reference comparisons and structural checks are separate
evidence. Increasing every budget would not fix topic or code-mapping errors.

Coverage is finite. English context recognizers, incomplete curated annotations,
derived/unhandled SQL shapes, incomplete relationships and ambiguous mappings can
still cause errors. Approved calendar-day references do not establish payroll
holiday rules, deduplication policy or historical employment-status availability.
These probes call the compiled graph with live tenant models, metadata and
read-only Oracle execution over the 118-table annotation allowlist. They do not
test authenticated HTTP/WebSocket/browser flows or every permission configuration,
and do not score narrative wording. Test rows remained in memory; no test chat or
query-history records were inserted. Table-grant/masking regressions are covered
separately by backend tests. No datasource schema/data mutation or graph reindex
was performed as part of this repair.
