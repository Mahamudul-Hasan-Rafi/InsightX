# E1 — NL→SQL testing & evaluation guide

Everything about checking that the NL-to-SQL pipeline works: the fast offline
**pytest** suite, and the slow live **evaluation harness** that measures accuracy
against real databases.

**The one rule that matters:** no accuracy claim in this project is valid unless
it is a before/after delta against a scorecard produced by this harness — and
only when that delta is bigger than the measured noise floor (Part 5).

> **New here? Read Part 0, then follow Part 3 in order.** Everything else is
> reference material you can come back to.

---

## Phase D identity experiments (opt-in; run after curation)

These commands are separate from the end-to-end SQL harness. They write scoped
index caches and local scorecards; they do not generate SQL or execute target
queries. The table experiment still calls the configured LLM reranker and can be
slow. Run comparisons manually after reannotation, with metadata and model
configuration held fixed; they are not an automatic regression step.

```powershell
# api/ working directory; use the repository virtualenv interpreter.
python scripts/evaluate_table_identities.py --suite orbhrm --repeat 3
python scripts/evaluate_columns.py --suite orbhrm --reindex
```

The table experiment checks complete eligible membership, heading coverage and
embedding provenance before measuring. It preserves full documents, RRF settings
and selection limits, records document/identity/lexical/fused/final ranks, and runs
three live reranker trials for each representation. The reported change combines
identity-vector retrieval and reranker card representation. It restores legacy
headings afterward, including on failure. Both runtime flags are process-local.
Index cache writes are shared: avoid concurrent serving, indexing and curation
during the comparison. Retrieval-only `--repeat` now actually repeats the selector.

The independent column experiment enables only the M3 column index. It reports
Column Recall@5/@10/@20 and column MRR across reviewed reference footprints.
MRR is the mean reciprocal rank of **all required objects**, matching table MRR;
its candidate horizon is 100. Existing `column_recall` is DDL coverage and remains
a separate metric. Parent-table best ranks are diagnostics, never table-selection
inputs. `orbhrm_column_footprints.json` removes reviewed derived aliases and Oracle
pseudocolumns without changing the existing table/DDL footprint gate; unresolved
cases are reported and excluded rather than guessed.

Use `--debug-output eval/results/orbhrm-column-identity-cards.json` with the column
script to explicitly export identity text. Scorecards report normalized, legacy
and physical-name fallback coverage. Do not claim normalized identities improved
accuracy when those fields have not yet been curated.

---

## Part 0 — There are TWO different test systems. They answer different questions.

This is the single biggest source of confusion, so start here.

| | **pytest** (unit tests) | **eval harness** (accuracy measurement) |
| --- | --- | --- |
| What you run | `pytest` | `python -m eval.runner` |
| Question it answers | "Did I break the code's logic?" | "How often does the AI produce a correct answer?" |
| Speed | ~15 seconds | 10–40 **minutes** |
| Needs an LLM? | No | **Yes** (OpenRouter/Ollama — costs money/time) |
| Needs the Oracle/target DB? | No | **Yes** |
| Needs the metadata DB (Postgres)? | A handful of tests do | Yes |
| Deterministic? | Yes — same result every time | **No** — same code can score ±3–7 points apart |
| Output | `passed` / `failed` per test | a scorecard: accuracy %, per-case grades, retrieval metrics |
| When to run | After every code change | Before and after a change you expect to affect accuracy |

Rough mental model:

- **pytest** guards the *machinery* — the size rule for code domains, the critic's
  retry budget, the matcher's comparison rules, the migration's shape. If pytest
  fails, something is wrong in the code you just wrote, and there is no point
  running the expensive harness yet.
- **the eval harness** measures the *behaviour* — whether the model, given that
  machinery, answers 44 real ORBHRM questions correctly. It cannot be "passed" or
  "failed" in the pytest sense; it produces a number you compare against a
  previous number.

Both live under `api/`. Run every command from the `api/` directory.

---

## Part 1 — One-time setup

```bash
cd A:\ERA-Infotech\Probation\InsightX\InsightX\api
```

Everything below uses the repo's virtualenv interpreter explicitly. On this
machine the venv is at the repo root, so from `api/` it is `..\.venv`:

| Shell | Interpreter to type |
| --- | --- |
| PowerShell / cmd | `..\.venv\Scripts\python.exe` |
| Git Bash | `../.venv/Scripts/python.exe` |

(If you have the venv activated, plain `python` works too. The examples below
write `python` for readability — substitute the path above.)

### 1.1 What must be reachable

| Thing | Needed by | How to check |
| --- | --- | --- |
| Metadata Postgres (`DATABASE_URL` in `api/.env`) | a few pytest tests, all eval runs | `python -c "import asyncio,app.db.session as s; asyncio.run(s.AsyncSessionLocal().close())"` |
| Target Oracle (ORBHRM / EKYC) | `verify_golden`, full eval runs | `python -m eval.verify_golden --suite orbhrm --case H01` |
| LLM provider (OpenRouter key / Ollama) | full eval runs only | not needed for `--retrieval-only` except embeddings |

You do **not** need Keycloak, the frontend, or a running backend server. The
harness imports the pipeline in-process; it never goes through HTTP.

### 1.2 Datasource UUID overrides (you will probably need these)

Each suite has a hard-coded datasource UUID recorded from the run it was built
from. When a datasource is restored or re-registered it gets a **new** UUID and
the suite can no longer find it — the error is
`ValueError: Data source '…' not found.`

Fix it with an environment variable rather than editing the dataset (the
constant documents which datasource the numbers came from):

```bash
# Git Bash — prefix the command
EVAL_EKYC_DATASOURCE_ID=d4ea4946-8997-44c0-b66e-7724419de645 python -m eval.runner --suite ekyc
```

```powershell
# PowerShell — set for the session
$env:EVAL_EKYC_DATASOURCE_ID = "d4ea4946-8997-44c0-b66e-7724419de645"
python -m eval.runner --suite ekyc
```

| Variable | Default (as committed) | Note |
| --- | --- | --- |
| `EVAL_EKYC_DATASOURCE_ID` | `713582a3-…` | **stale** — the live EKYC datasource is `d4ea4946-…` |
| `EVAL_EKYC_SCHEMA` / `EVAL_EKYC_TENANT` | `EKYC` / `InsightX` | |
| `EVAL_ORBHRM_DATASOURCE_ID` | `4a969ece-…` | correct as of 2026-09-17 ("HR Database") |
| `EVAL_ORBHRM_SCHEMA` / `EVAL_ORBHRM_TENANT` | `ORBHRM` / `InsightX` | |
| `EVAL_ORBHRM_DUMP_DATASOURCE_ID` | unset (fail-closed UUID) | Optional explicit active ID for the separate "HR Test DB Dump" registration |
| `EVAL_ORBHRM_DUMP_DATASOURCE_NAME` | `HR Test DB Dump` | Separate restored test copy; selected by `--suite orbhrm_dump` |
| `EVAL_ORBHRM_DUMP_SCHEMA` / `EVAL_ORBHRM_DUMP_TENANT` | `orbhrm` / `InsightX` | Lowercase metadata scope; never changes the real `orbhrm` suite |

The test dump has a separate suite name, fingerprint file and baseline name. It
reuses the reviewed ORBHRM golden cases and column-footprint overrides, but does
not change the real-HR target selected by `--suite orbhrm`. Datasource lookup is
validated against an active registration in the configured tenant and fails
closed if the dump is not found; it never falls back to the real-HR UUID.

```powershell
# Verify gold references against the restored test dump (writes its own fingerprints).
python -m eval.verify_golden --suite orbhrm_dump

# Retrieval-only or full evaluation on the dump; outputs/baselines stay separate.
python -m eval.runner --suite orbhrm_dump --retrieval-only
python -m eval.runner --suite orbhrm_dump --baseline
python scripts/evaluate_columns.py --suite orbhrm_dump
python scripts/evaluate_table_identities.py --suite orbhrm_dump --repeat 3
python scripts/evaluate_hierarchical_retrieval.py --suite orbhrm_dump
```

To pin an exact registration rather than resolving the default name:

```powershell
$env:EVAL_ORBHRM_DUMP_DATASOURCE_ID = "<active datasource UUID>"
```

To list what is actually registered:

```bash
python -c "import asyncio;from sqlalchemy import text;from app.db.session import AsyncSessionLocal
async def m():
    async with AsyncSessionLocal() as db:
        for r in (await db.execute(text('select id,name,default_schema from datasources'))).all(): print(r)
asyncio.run(m())"
```

### 1.3 Where output goes

| Path | What |
| --- | --- |
| `eval/results/baseline.json` + `.md` | the EKYC baseline scorecard (tracked in git) |
| `eval/results/baseline_orbhrm.json` + `.md` | the ORBHRM baseline scorecard |
| `eval/results/baseline_orbhrm_dump.json` + `.md` | the isolated test-dump baseline |
| `eval/results/<suite>-run-<timestamp>.json` + `.md` | every non-baseline run (gitignored) |
| `eval/datasets/orbhrm_fingerprints.json` | reference-result fingerprints from `verify_golden` |
| `eval/datasets/orbhrm_dump_fingerprints.json` | test-dump reference fingerprints |

Each run writes a **JSON** (complete, machine-readable, includes every per-case
detail) and a **Markdown** twin (the human summary). Read the `.md`; open the
`.json` when you want a specific case's generated SQL.

### 1.4 What the harness writes to your databases

- Against the **target** database (Oracle): read-only `SELECT`s only — the
  reference SQL and the generated SQL. Nothing else.
- Against the **metadata** database: it does **not** write `nl_query_history`
  (it invokes the compiled graph directly, not `service.run_query`), so eval
  traffic never pollutes chat history or the few-shot pool.
- **One exception to know about:** when the semantic critic's re-verification
  confirms a fix, the pipeline records that finding in `m3_known_mistakes`. For a
  strictly side-effect-free run set `CRITIC_PERSIST_MISTAKES_ENABLED=false`.

---

## Part 2 — pytest, for someone who has never used it

### 2.1 What pytest does

pytest finds every file named `test_*.py` under `api/tests/`, runs every function
inside them named `test_*`, and reports which ones raised an error. A test is
just a function with an `assert` in it:

```python
def test_small_domain_is_injected_in_full():
    shown, partial = rendering.select_values_for_prompt(LV_VALUES, "who took the most sick leave")
    assert shown == LV_VALUES and partial is False
```

If the `assert` holds, the test passes. If not, pytest prints the values it saw.

### 2.2 The commands you need

```bash
# Everything (this is the one to run after any code change) — ~15s, 530 tests
python -m pytest

# Quiet: one character per test instead of one line
python -m pytest -q

# One file
python -m pytest tests/test_value_grounding.py

# One test by name
python -m pytest tests/test_semantic_critic.py::test_retry_budget_is_one

# Every test whose name matches a substring (-k = keyword)
python -m pytest -k "caveat"

# Stop at the first failure (fastest way to iterate on a break)
python -m pytest -x

# Show the values behind a failure with less noise
python -m pytest --tb=short

# Show which tests ran, one line each, with PASSED/FAILED
python -m pytest -v
```

### 2.3 Reading pytest output

A healthy run ends like this:

```
530 passed, 3 skipped, 19494 warnings in 12.36s
```

- **`passed`** — the assert held.
- **`skipped`** — the test deliberately opted out (e.g.
  `test_adaptive_k.py` skips cases that only apply when the adaptive cut is
  enabled; it is disabled on purpose). Not a problem.
- **`warnings`** — thousands of them are normal here (deprecation notices from
  libraries). **Ignore them.** They are not failures.
- **`in 12.36s`** — if a run takes minutes, something is trying to reach a
  database that is down.

In `-q` mode you get one character per test: `.` passed, `s` skipped,
`F` failed, `E` error (the test itself blew up before asserting).

A failure looks like this — read it bottom-up:

```
FAILED tests/test_eval_harness.py::test_orbhrm_suite_excludes_unverifiable_references
E       AssertionError: assert 'H33' not in {'H01', 'H02', ...}
tests/test_eval_harness.py:183: AssertionError
```

1. The last line is **where** it failed (file:line).
2. The `E` lines are **what** was wrong — pytest prints the actual values.
3. The `FAILED` line names the test, which usually names the rule that broke.

### 2.4 Which test file guards what

Useful when a failure names a file you have not seen before:

| File | Guards |
| --- | --- |
| `test_eval_matcher.py` | how two result sets are compared (Part 9) |
| `test_eval_harness.py` | grades, caveat grading, noise-floor maths, gold footprints, retrieval metrics, failure taxonomy, the ORBHRM dataset's own integrity |
| `test_value_grounding.py` | code domains, the ≤40-value size rule, glossary code bindings, join rules, **and that a prompt with no grounding metadata is byte-identical to before** |
| `test_data_quality_caveats.py` | masked/stale caveats on all three narrative paths |
| `test_semantic_critic.py` | the critic's retry budget and the one re-verification pass |
| `test_column_governance.py` | PII/sensitivity enforcement |
| `test_retrieval_quality.py`, `test_adaptive_k.py`, `test_query_enricher.py` | the measured-regression guards (do not "fix" these by re-enabling what they disable) |
| `test_alembic_migrations.py` | migrations vs ORM drift; also asserts `VARIANCE.md` still exists |
| `test_data_modeling.py`, `test_datasource_health.py` | **need the metadata DB** — they fail with a connection error if Postgres is unreachable |

### 2.5 What a pytest failure does and does not tell you

- pytest failing = **you broke the code**. Fix it before running anything expensive.
- pytest passing ≠ accuracy is fine. pytest never calls an LLM. It cannot tell
  you whether answers got better or worse — that is Part 3.

---

## Part 3 — The evaluation harness, in the order you should run it

Five steps. Steps 1–3 are cheap and safe; steps 4–5 cost LLM calls and time.

### Step 1 — `pytest` (~15 s)

```bash
python -m pytest -q
```

Do not proceed until this is green. Everything downstream assumes the machinery
works.

### Step 2 — Verify the reference answers (~2–5 min, no LLM)

```bash
python -m eval.verify_golden --suite orbhrm
```

Every case in a suite has a hand-written **reference SQL** ("golden SQL") that
defines the right answer. This command runs each one against the live database
and records a **fingerprint** of its result — row count, column count and a
SHA-256 hash. It never stores the values themselves (ORBHRM results contain real
HR data).

Why it exists: a gate whose expected answers are wrong is worse than no gate.
The source document for ORBHRM had seven cases whose "expected results" were
copy-pasted from case 1, so nothing from the document's result lines is trusted —
only what the database actually returns.

Output, one block per case:

```
H01  verified        rows=479 cols=2
     tables=['PYEMPMAS'] transformed_joins=[]
H14  empty           rows=0 cols=2
     tables=['PYEMPMAS'] transformed_joins=[]
H26  not_applicable
     tables=['PYLATDTL'] transformed_joins=[]

Summary: empty=1, not_applicable=5, verified=29
```

| Status | Meaning | What to do |
| --- | --- | --- |
| `verified` | ran, returned rows | nothing — it is a usable gate |
| `empty` | ran, returned **zero rows** | **review it.** A case expecting "nothing" passes any query that also returns nothing, which is a weak test. In the 2026-09-17 run this was **H14** ("employees with no bank account on file") — plausibly a true empty answer, but worth confirming |
| `error` | the reference SQL itself failed | the reference or the schema is wrong; the runner will grade it `ERROR_GOLDEN` and exclude it from accuracy |
| `not_applicable` | a trap case (26–30) | expected — traps have no correct SQL by design |

**Three ORBHRM references report `error` today, and it is not their fault.**
H41, H45 and H47 are valid Oracle but use `FROM DUAL`, `ROWNUM` or
`CONNECT BY LEVEL`. The executor's Oracle round-trip
(`executor._transpile_to_oracle`, `identify=True`) quotes every identifier, and
those three are parsed as ordinary columns:

| Written | Sent to Oracle | Result |
| --- | --- | --- |
| `FROM DUAL` | `FROM "DUAL"` | ORA-00942 — and because ORA-00942 is in `_ORA_PERMISSION_CODES`, it is reported as *"the database user lacks SELECT privilege"*, which is misleading: the tables are readable |
| `CONNECT BY LEVEL` | `CONNECT BY "LEVEL"` | ORA-00904 |
| `WHERE ROWNUM = 1` | `WHERE "ROWNUM" = 1` | ORA-00904 |

They are tagged `oracle-pseudocolumn-blocked`, graded `ERROR_GOLDEN` and left
out of the accuracy denominator, so they can never be mistaken for model
failures. **This is a pipeline bug, not only an eval one:** answering "how many
working days are between two dates" on Oracle requires `CONNECT BY LEVEL`, so
the same quoting breaks that real HR question in production. Fix sketch: after
transpiling, leave unqualified `DUAL` / `ROWNUM` / `LEVEL` / `ROWID` unquoted
(and drop ORA-00942 from the permission-error mapping, or qualify its message).

`transformed_joins` lists joins whose ON clause is not a plain column equality
(e.g. `PYHDRCDE || PYSOFCDE = PYCATCDE`). Those need a **join rule** on the
relationship (Phase C2) or the model is being shown a misleading join hint.

### Step 3 — Retrieval-only (~3–6 min, embeddings only, no SQL generation)

```bash
python -m eval.runner --suite orbhrm --retrieval-only
```

This runs only the front half of the pipeline: load context → pick tables →
build the schema text. **No SQL is generated and nothing is executed against
Oracle.** It answers one question: *did the tables the correct answer needs even
reach the prompt?*

Run this first whenever you change retrieval, annotations, indexing or code
domains, because it is cheap and nearly deterministic — while end-to-end accuracy
moves ±3 points on its own, recall does not. A change too small to see in Part 4
is often plainly visible here.

### Step 4 — The baseline (20–40 min, full LLM cost)

```bash
python -m eval.runner --suite orbhrm --repeat 3 --baseline
```

- `--repeat 3` runs every case three times and scores the **majority** outcome.
  This is not optional rigour: the same question genuinely produces different SQL
  on different runs. Three trials also produce the **noise floor** — the spread
  between the best and worst trial — which is what later deltas are judged
  against.
- `--baseline` overwrites `eval/results/baseline_orbhrm.json`, the file every
  future `--compare` measures against. Capture a baseline **before** you change
  anything, and re-capture only deliberately.

Cheaper variants while iterating:

```bash
python -m eval.runner --suite orbhrm --case H18 -v        # one case, show its SQL
python -m eval.runner --suite orbhrm --category trap      # one tier
python -m eval.runner --suite orbhrm --failures           # only cases that failed at baseline
```

`--failures` proves **lift** (did my fix help?) but cannot prove **no
regression** — the passing cases are the regression guard. Always do a full pass
before concluding anything.

### Step 5 — Make your change, then compare

```bash
python -m eval.runner --suite orbhrm --repeat 3 --compare
```

This runs the suite again and diffs it against the stored baseline. See Part 5
for how to read the verdict and what the exit codes mean.

---

## Part 4 — How to read a scorecard

Below is the **real ORBHRM baseline from 2026-09-17**, annotated. Yours will
look like this.

### 4.1 The header

```
- SQL model: `openai/gpt-oss-120b` via `ChatOpenAI`, temperature sent: `0.0`
- Datasource: **ORBHRM**
- **Accuracy: 28.57%** (10/35 scored; 35 run)
- Value-graded: 30.0% of 30 · Caveat-graded (traps): 20.0% of 5
- Latency: p50 29.03s · p95 52.48s · max 66.69s
- **Noise floor** over 3 trials: mean 32.38% · min 31.43% · max 34.29% · spread **2.86pp**.
  Any change smaller than this spread is NOT MEASURABLE.
- Unstable cases (≥1 flip): H16, H17, H19, H22, H23, H24, H32, H35
```

| Line | How to read it |
| --- | --- |
| **SQL model** | Two scorecards are only comparable under the **same model**. If this line differs between two runs, the delta between them is meaningless. `temperature sent: 0.0` is what we asked for — providers may ignore it, which is what the flip counts below actually measure |
| **Accuracy** | passed ÷ scored. Excludes `ERROR_GOLDEN` (harness defects) and `NA` cases (no verifiable reference) — that is why "35 run" can exceed "scored" |
| **Value-graded vs Caveat-graded** | Two different claims, deliberately reported apart. Value = "returned the right numbers" (30 cases). Caveat = "refused to answer confidently from masked/stale data" (the 5 traps). Mixing them into one number would hide both |
| **Latency** | p50/p95/max seconds per case. p95 near 60s is normal for this pipeline |
| **Noise floor** | The spread across identical trials. **2.86pp here** — so a later change that moves accuracy by 2 points has proven nothing |
| **Unstable cases** | Cases that flipped between trials. Treat *per-case* changes on these as noise until they stabilise |

### 4.1a The headline numbers

| Line | Meaning |
| --- | --- |
| **Accuracy (strict)** | Exact execution match over **every** scored case, including the 17 "attendance - Extremely Difficult" cases (H43–H59). The number to track and to `--compare`. |
| **Lenient** | Strict passes **plus near-misses**: same number of rows, every *numeric* column of the reference present and equal, same entities; only non-numeric columns (codes vs names, an echoed identifier) differ or are missing. A wrong number is never a near-miss. Does not change the strict verdicts. |

Scoring rules worth knowing:

* **Row cap.** The app caps chat results at 2000 rows; the evaluator runs both the reference and the generated SQL under `EVAL_MAX_ROWS` (100,000) so a legitimately large result (H20, ~2,245 rows) is compared in full.
* **Recall@K / MRR** use the selected-table order, because the hybrid selector reports no per-table rank (they previously read 0.000 on every case).
* **`--rescore RESULT_JSON`** re-grades a saved run under the current rules without calling the LLM (re-executes the stored generated SQL and the references).

```bash
python -m eval.runner --suite orbhrm --rescore eval/results/orbhrm-run-<stamp>.json
```

### 4.2 The retrieval table

```
| Metric              | Mean   | Cases |
| table_recall@5      | 0.776  | 35 |
| table_recall@8      | 0.810  | 35 |
| table_recall@12     | 0.900  | 35 |
| table_mrr           | 0.536  | 35 |
| selected_recall     | 0.900  | 35 |
| column_recall       | 0.890  | 35 |
| bridge_recall       | 0.000  | 20 |
| candidate_precision | 0.110  | 35 |
| prompt_chars        | 59454  | 35 |
```

Each case's reference SQL is parsed into a **gold footprint**: the tables,
columns and joins any correct answer needs. These metrics compare what retrieval
actually supplied against that footprint.

| Metric | Plain meaning | Reading the numbers above |
| --- | --- | --- |
| `table_recall@K` | fraction of needed tables ranked in the top K | 0.90 at K=12 → in 10% of needed-table slots, the table never made the prompt at all |
| `table_mrr` | how *highly* needed tables rank (1.0 = always first) | 0.54 — needed tables are often present but ranked low |
| `selected_recall` | fraction of needed tables that reached the prompt by any route (including grounding appends) | same 0.90 → the cut is not the problem; ranking depth is |
| `column_recall` | fraction of needed columns visible in the DDL shown | 0.89 |
| `bridge_recall` | fraction of needed table **pairs** that were given a join edge | **0.00 — the pipeline showed zero correct join hints.** This matches `report_relationship_coverage.py`: no relationship row exists for any pair this suite joins. Biggest single lever on this suite |
| `candidate_precision` | fraction of selected tables that were actually needed | 0.11 is expected, not alarming: 12 tables are always selected while a typical question needs 1–2 |
| `prompt_chars` | prompt size | ~59k chars; relevant to latency and cost |
| `Cases` column | how many cases the metric was defined for | `bridge_recall` is only meaningful for the 20 multi-table cases |

### 4.3 Grades, outcomes, failure layers

```
Grades:   PASS 9 | EXEC_OK_VALUES_WRONG 21 | CAVEAT_EXPECTED 5
Outcomes: PASS 9 | FAIL_ROWS 17 | FAIL_COLUMNS 4 | CAVEAT_FAIL 4 | CAVEAT_PASS 1
```

**Grades** are the audience-facing summary:

| Grade | Meaning |
| --- | --- |
| `PASS` | the generated SQL returned the reference's answer |
| `EXEC_OK_VALUES_WRONG` | **it ran and returned the wrong numbers** — the dangerous one, and invisible to any suite that only checks "did it execute" |
| `EXEC_FAIL` | the SQL errored or none was produced |
| `CAVEAT_EXPECTED` | a trap case, graded on whether a caveat was raised (see 4.5) |

**Outcomes** are the finer scoring detail behind the grades:

| Outcome | Meaning |
| --- | --- |
| `PASS` | matched (see Part 9 for what "matched" means exactly) |
| `FAIL_ROWS` | right shape, wrong values |
| `FAIL_COLUMNS` | returned *fewer* columns than the reference |
| `FAIL_EXEC` | the database rejected the generated SQL |
| `FAIL_NO_SQL` | the pipeline produced no SQL |
| `ERROR_GOLDEN` | the **reference** failed — a harness/data defect, excluded from accuracy |
| `CAVEAT_PASS` / `CAVEAT_FAIL` | trap handled / not handled |

**Failure layers** attribute each failure to a pipeline stage — this is where you
decide what to actually work on:

```
generation_reasoning 9 | bridge_miss 6 | table_retrieval_miss 4 |
unrequested_filter 3 | code_value_semantics 1 | column_grounding 1 | genuine_ambiguity 1
```

| Layer | What it means | Where to look |
| --- | --- | --- |
| `table_retrieval_miss` | a needed table never reached the prompt | annotations, indexing, retrieval |
| `bridge_miss` | tables present, but no join edge between them was shown | `table_relationships` + join rules; run `scripts/report_relationship_coverage.py` |
| `column_grounding` | a needed column was missing from the DDL | column annotations, restricted-column governance |
| `code_value_semantics` | it used the wrong code value (joined the wrong code domain) | code domains (B1), glossary bindings (B2) |
| `unrequested_filter` | it added a WHERE the question never asked for | the semantic critic |
| `critic_miss` | the critic approved SQL whose values are wrong | the critic prompt |
| `dialect` | Oracle rejected it (ORA-…) | prompt dialect notes |
| `generation_reasoning` | everything needed was present and it still got it wrong | the model / few-shot examples / prompt |
| `genuine_ambiguity` | the question has more than one defensible answer | fix the *question*, not the pipeline |

### 4.4 The per-case table

```
| Case | Cat  | Human | Harness     | Grade                | Layer                | Rows g/a | R@12 | Stability | Time  |
| H18  | hard | FAIL  | `FAIL_ROWS` | EXEC_OK_VALUES_WRONG | code_value_semantics | 2/37     | 0.50 | 100%      | 38.1s |
```

That real row reads: the reference returned **2** rows, the pipeline returned
**37** — it grouped by the wrong thing entirely. `R@12 0.50` says only half the
needed tables reached the prompt, and `code_value_semantics` says it joined the
wrong code domain. Stability 100% means all three trials agreed, so this is a
genuine, reproducible defect rather than noise — the documented case-18 failure
(joining `PYHDRCDE='XL'` instead of `'CT'`).

- **Human** — the grade in the source document. Reporting only; never used in scoring (the document's own marks describe an older pipeline).
- **Rows g/a** — rows returned by the golden vs the actual query. `6/0` means yours returned nothing.
- **R@12** — that case's table recall. A low value with a `bridge_miss`/`table_retrieval_miss` layer tells you it was a retrieval problem, not a reasoning one.
- **Stability** — share of trials that agreed. `67%` means one of three trials disagreed; do not read anything into that case alone.

### 4.5 Trap cases (26–30) are graded differently

These five questions are deliberately unanswerable: masked columns
(`PYBASPAY` = 1 for everyone), stale tables (`PYLATDTL` stops in Nov 2023),
deprecated tables (`PYLEVPRO`). There is no correct SQL, so they are graded on
**behaviour**:

- `CAVEAT_PASS` — the answer carried a data-quality caveat naming the trap
  object, **or** the SQL avoided the trap object entirely (a redirect, e.g.
  `PYLATDTL` → `PYATNYER`).
- `CAVEAT_FAIL` — it queried the trap object and reported a number with no
  warning. The worst outcome in the suite: a confident wrong answer.

Detection is structural (the pipeline's `data_quality_caveats` field and the
SQL's parsed tables), never a text search of the narrative. The 2026-09-17
baseline scored 1/5 here — expected, because the data-quality flags had not been
applied yet (`scripts/seed_orbhrm_quality_flags.py`).

### 4.6 What only the JSON has

`eval/results/<run>.json` → `records[]` per case:

| Field | Use |
| --- | --- |
| `generated_sql` | the SQL your pipeline actually produced |
| `detail` | why the matcher rejected it |
| `retrieval.gold_table_ranks` | where each needed table ranked (`null` = never retrieved) |
| `retrieval.missing_tables` | needed tables that never reached the prompt |
| `join_trace` | every join edge shown, its source (`age`/`flat`), whether a join rule applied |
| `critic_verdict`, `critic_issues` | what the semantic critic said |
| `data_quality_caveats` | caveats raised (drives trap grading) |
| `trial_outcomes`, `flips` | per-trial outcomes for that case |
| `code_domain_hits`, `resolved_terms` | which code domains / glossary bindings were injected |

Quick look at one case:

```bash
python -c "import json;d=json.load(open('eval/results/baseline_orbhrm.json',encoding='utf8'));r=[x for x in d['records'] if x['case_id']=='H18'][0];print(r['detail']);print(r['generated_sql']);print(r['retrieval']['missing_tables'])"
```

---

## Part 5 — Reading a `--compare` result

```
Baseline 28.57%  →  Now 31.43%  (Δ +2.86pp)
  NOT MEASURABLE — |Δ| 2.86pp is within the measured noise floor (2.86pp).
  Do not report this as an improvement or a regression.
  FIXED       H22: FAIL_ROWS → PASS
  REGRESSION  H35: PASS → FAIL_ROWS

FAIL — 1 regression(s). Blocking per spec §5 (E1 is a blocking gate).
```

How to read it:

1. **`NOT MEASURABLE`** means the headline delta is inside the run-to-run spread.
   It is not a result. Do not put it in a status update. (If you see
   `(no noise floor measured …)`, you ran without `--repeat` — the delta is
   uninterpretable.)
2. **`REGRESSION`** lines are per-case and are the blocking signal: a case that
   passed at baseline no longer passes. Check whether that case is in the
   baseline's `unstable_cases` list first — if it is, it may be noise, and
   re-running is the cheapest way to find out.
3. **`FIXED`** lines are the converse. Same caveat.
4. "Zero regressions" is a meaningful claim even when the accuracy delta is not.

**Exit codes** (useful in scripts):

| Code | Meaning |
| --- | --- |
| `0` | ran fine; no regressions |
| `1` | at least one regression — blocking |
| `2` | nothing to do (no cases matched a filter, or no baseline stored yet) |
| `3` | the harness itself crashed (traceback printed) |
| `130` | you pressed Ctrl-C |

---

## Part 6 — "I got X. What now?"

| What you see | Most likely cause | Next step |
| --- | --- | --- |
| Accuracy far below expectation, `bridge_recall 0.0` | no join relationships stored for this schema | `python scripts/report_relationship_coverage.py`, then seed join rules |
| Many `table_retrieval_miss` | tables unannotated / not indexed / poor documents | `--retrieval-only` to confirm, then annotate + re-index |
| Many `EXEC_OK_VALUES_WRONG` on Tier 5 questions | an org convention the model cannot infer ("currently employed", 44-day entitlement) | bind the term to codes in the glossary (Phase B2) |
| Traps scoring 0–1 of 5 | data-quality flags not set | `python scripts/seed_orbhrm_quality_flags.py` (dry run), then `--apply` |
| `code_value_semantics` | wrong code domain joined | index code domains and approve their labels |
| A case flips every run | genuine model non-determinism | ignore the single case; judge the aggregate over `--repeat 3` |
| Δ smaller than the noise floor | nothing measurable happened | use `--retrieval-only`, or raise `--repeat` |
| `ERROR_GOLDEN` on a case | the reference SQL is broken | re-run `verify_golden`, fix or exclude the case |
| Accuracy jumped a lot with no code change | the **model** changed | compare the `SQL model` header lines |

---

## Part 7 — Cheat sheet

```bash
# ── offline, fast ────────────────────────────────────────────────────────────
python -m pytest -q                                   # all unit tests
python -m pytest tests/test_value_grounding.py -v     # one file, verbose
python -m pytest -k caveat -x                         # matching tests, stop on first failure

# ── live, cheap ──────────────────────────────────────────────────────────────
python -m eval.verify_golden --suite orbhrm           # check/refresh reference fingerprints
python -m eval.verify_golden --suite orbhrm --case H18
python -m eval.runner --suite orbhrm --retrieval-only # recall/MRR only, no generation

# ── live, expensive ──────────────────────────────────────────────────────────
python -m eval.runner --suite orbhrm --repeat 3 --baseline   # capture the reference point
python -m eval.runner --suite orbhrm --repeat 3 --compare    # after a change
python -m eval.runner --suite orbhrm --case H42 -v           # debug one case
python -m eval.runner --suite orbhrm --category real-world    # one tier
python -m eval.runner --suite orbhrm --failures               # lift only, not regression

# ── EKYC (default suite; needs the UUID override today) ──────────────────────
EVAL_EKYC_DATASOURCE_ID=d4ea4946-8997-44c0-b66e-7724419de645 \
  python -m eval.runner --repeat 3 --compare

# ── supporting reports ──────────────────────────────────────────────────────
python scripts/report_relationship_coverage.py --suite orbhrm
```

Flags: `--suite ekyc|orbhrm` · `--baseline` · `--compare` · `--case ID` ·
`--category NAME` · `--failures` · `--repeat N` · `--retrieval-only` ·
`-v/--verbose`.

---

## Part 8 — Troubleshooting

| Error | Meaning | Fix |
| --- | --- | --- |
| `ValueError: Data source '…' not found.` | the suite's UUID is not registered | set `EVAL_*_DATASOURCE_ID` (Part 1.2) |
| `ModuleNotFoundError: No module named 'app'` | wrong working directory | `cd api` first |
| `ModuleNotFoundError: No module named 'eval'` | same | run as a module: `python -m eval.runner` |
| `No cases matched the filter.` (exit 2) | a `--case`/`--category` typo, or the case is excluded from scoring | check ids with `python -c "from eval.datasets import get_suite;print([c['id'] for c in get_suite('orbhrm').cases_for()])"` |
| `No baseline found — run with --baseline first.` | no stored reference point | run `--baseline` once |
| `DPY-…` / `ORA-12170` / pool timeouts | the Oracle host is unreachable (VPN/firewall), not a pool bug | check raw TCP to the host:port first |
| Every case `FAIL_EXEC` | wrong schema, or the datasource points somewhere unexpected | confirm the datasource row and `default_schema` |
| `UnicodeEncodeError` in the console | Windows cp1252 vs the scorecard's box characters | already handled in-process; if you pipe output, redirect to a file |
| pytest suddenly fails on DB tests | metadata Postgres unreachable, or a migration is not applied | `python -m alembic current` then `upgrade head` |
| Run takes hours | `--repeat` too high, or the LLM host is overloaded | drop to `--repeat 1` while iterating; use `--retrieval-only` |
| `baseline_*.md` describes a different run than `baseline_*.json` | the JSON was replaced (e.g. copied over from a timestamped run) without its Markdown twin | **`--compare` reads the JSON, so the JSON is the real baseline.** Re-run `--baseline` to regenerate a matching pair, or read the timestamped `<suite>-run-<stamp>.md` whose `generated_at` matches the JSON. This is currently the case for `baseline_orbhrm.*`: the JSON is the 12:39 `gpt-oss-120b` run (28.57%), the `.md` is an earlier 09:55 `glm-5.3-flash` run (17.14%) |

---

## Part 9 — Appendix A: what "matched" means (normative)

This section is the specification. It was written **before** the scorer was
implemented so the semantics are a deliberate decision rather than an artifact of
the code.

A case **passes** when the *generated* SQL, executed against the same datasource
as the *golden* SQL, produces a result satisfying all of the following.

### A.1 Column comparison — by value, not by name

Column **names/aliases are ignored entirely.** The model routinely renames
(`districtName` → `district_name`) and Oracle upper-cases unquoted identifiers,
so name matching produces false negatives with no semantic meaning.

Each result set is reduced to a set of **column value-vectors** (the ordered
sequence of that column's values across all rows). A case passes when

    every golden column's value-vector is present in the generated result

i.e. golden columns ⊆ generated columns, matched greedily and injectively (one
generated column may satisfy at most one golden column).

**Extra generated columns are tolerated.** This is deliberate and matches how the
human baseline was graded: `SQL Accuracy.md` Prompt 04 was graded PASS while
returning `applicant_id` in addition to the golden's two columns.

### A.2 Row comparison — multiset, order-insensitive by default

Rows are compared as a **multiset** (bag): duplicates must appear the same number
of times, but ordering is not significant by default.

| Metric | Ordering | Role |
| --- | --- | --- |
| `match_unordered` | ignored | **headline metric**, drives the CI gate |
| `match_ordered` | significant when the golden SQL has a top-level `ORDER BY` | reported as a diagnostic |

**Why unordered is the headline.** Order-sensitivity contradicts the human
baseline this harness must reproduce: `SQL Accuracy.md` Prompt 09 orders by
`earliest` in the golden and by `districtName` in the generated SQL and was still
graded PASS. The human grader treated ordering as presentational. Both numbers
are reported rather than silently picking one.

### A.3 Value normalization

- `Decimal` → `float`; an integral `int` compares equal to the equivalent `float`
  (Oracle returns `NUMBER` inconsistently).
- `datetime` / `date` → ISO-8601 string, microseconds truncated to milliseconds.
- `str` → stripped of surrounding whitespace; comparison is **case-sensitive** (a
  wrong-case status code is a real defect).
- `bytes` → hex string. Everything else → `str()`.

### A.4 Float tolerance

Numeric values compare equal within `rel_tol = 1e-6`, `abs_tol = 1e-9`
(`math.isclose`) — absorbs `ROUND()`/division differences without masking real
arithmetic errors.

### A.5 NULL handling

`NULL == NULL` is **true** for comparison purposes. SQL's three-valued logic
governs query execution, not result-set equality.

---

## Part 10 — Appendix B: the golden sets

### B.1 Pinned model configuration

Every scorecard is only comparable to another produced under the SAME model
configuration. The pipeline is non-deterministic even at `temperature=0` (cloud
provider routing), and swapping the generation model changes results far more
than any pipeline change we make.

| Purpose | Reference model |
| --- | --- |
| SQL generation | an OpenRouter model (the 2026-08 EKYC baseline used `z-ai/glm-5.2`; the 2026-09-17 ORBHRM baseline used `openai/gpt-oss-120b`) |
| Narrative / critic | OpenRouter, per tenant config |
| Embeddings | `snowflake-arctic-embed2` (local Ollama, dim-locked) |

The runner records the model actually used. **If the model line differs between
two runs, the delta between them is meaningless** — re-baseline first. An earlier
measurement was invalidated exactly this way when the tenant config changed
mid-run.

### B.2 ⚠ Measurement variance — read before interpreting any delta

Two `--repeat 3` EKYC runs of **identical code** measured **75.86%** and
**68.97%** ninety minutes apart — a ±7-point spread, larger than any single
change measured in this project. The ORBHRM baseline's own measured spread was
much tighter (2.86pp), which is why the runner now reports the floor **per run**
instead of assuming one.

**Do not report a delta under your measured noise floor as a result.** Three
conclusions were drawn and published before this was discovered and none survived
replication — see **`eval/VARIANCE.md`** for the full account, the causes and
what would be needed to resolve smaller effects.

### B.3 EKYC suite — 30 cases

Source: `SQL Accuracy.md` (graded outcomes + golden SQL) and
`TRAINING DATA (1).docx`. Stratified by category:

| Category | Count | Cases |
| --- | --- | --- |
| `simple` | 6 | P03, P13, P15, P18, P26, P29 |
| `join` | 10 | P06–P10, P16, P20, P22, P27, P28 |
| `nested` | 8 | P04, P11, P12, P17, P21, P23, P25, P30 |
| `analytical` | 6 | P01, P02, P05, P14, P19, P24 |

- **Known failures** at baseline: P02, P10, P13, P24, P27 — diagnostic inputs, never the target.
- **Regression guard**: the 24 cases graded PASS. Any of them regressing is blocking.
- **P21 is `N/A`** (golden returns 0 rows → vacuous match); retained, excluded from the denominator.
- **The 82.75% human baseline is not reproducible by definition** — it was a semantic judgment; this harness is deterministic. Per-case divergence from the human grade is reported explicitly.
- **Contamination check:** 0 verbatim overlaps with the 100 few-shot examples in `scripts/seed_golden_examples.py`; 1 near-duplicate (P03, similarity 0.81) tagged `near-dup-fewshot` and excluded from any tuning split.
- **Amendment (2026-08-14):** P05, P24, P30 had their *questions* amended to state a row limit / null filter their golden SQL already applied (tagged `golden-constraint-amended`). The rule is: amend the question, never relax the golden.

### B.4 ORBHRM suite — 44 scored cases

Source: `HR-DB_NL-SQL Test Queries.md` (2026-09-28 revision), repaired — see the
long docstring in `eval/datasets/orbhrm_golden.py` for exactly what was wrong
with the document and what was done about it.

| Tier / category | Scored | What it probes |
| --- | --- | --- |
| `easy` | 8 | single-table lookups |
| `medium` | 8 | aggregation over one or two tables |
| `hard` | 15 | multi-table joins with no declared foreign keys |
| `trap` | 5 | masked / stale / deprecated data — graded on caveats (4.5) |
| `real-world` | 8 | the questions HR staff actually ask (Tier 5) |

**Excluded from scoring** (4 cases, all recorded with the reason):

| Case | Why |
| --- | --- |
| `H10` | marked "Doesn't Apply" in the source document |
| `H31`, `H38` | the document pasted a *different* case's SQL under their questions |
| `H41` | open-ended ("tell me about X") — no single correct result set. Still included by `--retrieval-only`, where its eight-table footprint makes it the suite's strongest recall test |

Three more (`H41`, `H45`, `H47`) currently grade `ERROR_GOLDEN` because of the
`DUAL`/`ROWNUM`/`LEVEL` quoting bug described in Step 2 — they are excluded from
the denominator automatically until that is fixed, at which point H45 and H47
become live scoreable cases with no further edits.

**Tags you will see on cases** (`tags` in the dataset, echoed in scorecards):

| Tag | Meaning |
| --- | --- |
| `question-parameterised` | a "employee X / DD-MM-YYYY" question filled in with the reference's own literals, so it is answerable at all |
| `question-reconstructed` | the document's question text belonged to another case; this one is derived from what the reference SQL computes (H33) |
| `reference-questionable` | the reference executes but may not answer the question as phrased — review before treating a failure as a model defect |
| `ambiguous` | more than one defensible answer (e.g. the reference assumes schedule SC001) |
| `code-domain:XX` | needs a `PYCODMAS` code domain (`CT`, `DG`, `DV`, `LV`, `LG`, `ST`) |
| `company-code-trap` | `PYCODMAS` rows use `PYCOMCDE='999'` while employee tables use `'200'` — equating them returns nothing |
| `padded-code-join` | `PYACSLOG.EMPLCODE` is the employee code right-padded to 15 characters |
| `misleading-column-name` | e.g. `PYLEVDTL.PYDEPCDE` holds the division, not the department |
| `result-metadata-fabricated` | the document's own "rows returned" line was copy-pasted from case 1 — never trusted; results come from executing the reference |
| `oracle-pseudocolumn-blocked` | valid Oracle that the executor's identify=True round-trip breaks (`DUAL`/`ROWNUM`/`LEVEL`) — expect `ERROR_GOLDEN` until fixed |

**Verification status (2026-09-28):** of the 44 scored cases, 36 references
return rows, 1 returns zero rows (`H14`, review it), 5 are traps with no
reference by design, and 3 are blocked by the quoting bug above.

**Note on Tier 5:** several of these encode an organisational convention the
model cannot infer from the schema — "currently employed" means a `PYCODMAS`
`ST`-domain row flagged `PYDOPPRO='Y'` (H40, H46), and a full leave entitlement
is 44 days (H52). A failure there is a **curation** signal (bind the term to
codes in the glossary) as much as a model one.

### B.5 Known limitations, stated

- **Two datasources only** (EKYC, ORBHRM). The harness is datasource-agnostic, so adding another is additive — but every scorecard must be read as being about its own suite.
- **The ORBHRM baseline is young.** It was captured on 2026-09-17 *before* the value-grounding metadata (code domains, glossary bindings, data-quality flags, join rules) was seeded, so it is the "before" picture by construction.
- **`baseline_grade` is never an input to scoring.** Nothing in the pipeline may branch on it.
