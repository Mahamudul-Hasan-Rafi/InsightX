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

### Retrieval remediation comparison (2026-10-21)

After these frozen comparisons, the reviewed v10 dialect and four matching
employee/code lookup conditions were installed on the `10.11.200.37`
registration at the user's request. Its context version changed from 7 to 8.
See `artifacts/dialect-registration-2026-10-21/verification.json` and
`verified-prompt.txt` for fresh ordinary-loader/rendering checks and read-only
511/511 coverage per lookup. No new model benchmark accompanied installation;
historical registration snapshots and results below remain unchanged. That
registration has no curated or positively rated examples yet.

`python -m eval.retrieval_validation` compares frozen pre-fix retrieval source
with the current functions through the full compiled graph. Both arms use the
same reviewed datasource instructions, tenant models, relationships and flags.
This replaces the earlier notes-on/off treatment for this experiment only.
Source hashes, retrieval metadata, reference executions, target registration,
all chat-model messages (including system messages when present), exact final
SQL, retries and independent result comparisons are saved. An absent system-role
message must be reported as absent; never manufacture one in a trace.

Run from `api/`. The user-selected execution registration is
`162fe678-d864-4e4e-bf65-ce8fdf885782` (10.11.200.37); metadata/rules remain the
reviewed ORBHRM registration. Binding is process-only, not a shared connection
update. References must be refreshed on this target. No query history inserts
or correctness feedback edits are performed; normal model usage attribution may
still be recorded. This bypasses HTTP/auth/UI and measures the compiled pipeline.

```powershell
.venv/Scripts/python.exe -m eval.retrieval_validation audit --out ../artifacts/retrieval-remediation-2026-10-21/final-e2e-20037
.venv/Scripts/python.exe -m eval.retrieval_validation prepare --out ../artifacts/retrieval-remediation-2026-10-21/e2e-20037 --target-datasource 162fe678-d864-4e4e-bf65-ce8fdf885782 --cases Q01,Q02,Q03,Q04,Q05,Q06,Q07,Q08,Q09,Q11,Q14,Q16,Q18,Q21,Q23,Q26,Q29,Q31,Q32,Q34
.venv/Scripts/python.exe -m eval.retrieval_validation run --out ../artifacts/retrieval-remediation-2026-10-21/e2e-20037 --target-datasource 162fe678-d864-4e4e-bf65-ce8fdf885782 --cases Q01,Q02,Q03,Q04,Q05,Q06,Q07,Q08,Q09,Q11,Q14,Q16,Q18,Q21,Q23,Q26,Q29,Q31,Q32,Q34 --pause 15
```

For a new experiment, first create a new output directory containing
`document-cases.json` and pre-fix `baseline/few_shot.py` and
`baseline/known_mistakes.py`. Never prepare over completed trial evidence. Run
uses the frozen source/metadata checks, records a final metadata stability check,
and refuses an unavailable target before spending generation calls. Pause is
at least 15 seconds. Partial runs resume by trial ID; keep the same case list,
target and prepared sources. `audit` is live metadata retrieval against 28
historical manifests, not fresh table selection or an end-to-end accuracy score.

The initial automatic age hold suppressed all 11 older positive rows. Its
20-pair experiment completed with full-value matching 7/20 baseline versus
5/20 treatment, or 8/20 versus 6/20 with declared current-rule alternatives
(exact paired p=0.5). All 40 trials executed SQL; source and metadata stayed
stable. This was not an accuracy gain. That policy was revised: older records
carry historical provenance and current-rule precedence, not automatic
exclusion. Bare negative feedback still supplies no diagnosis and is omitted.

Final-policy confirmation uses `final-e2e-20037/`, `--arms fixed` on both prepare
and run, and the same 20 case IDs above. Its 20 fresh fixed trials reuse the
20 same-day baseline controls from `e2e-20037/`, with explicit provenance in
`baseline-reuse-verification.json`. All 35 newly executed references, models,
rules, relationships, settings, retrieval metadata and baseline source hashes
were equal before reuse; only the positive provenance policy and runner CLI
changed. This is sequential confirmation, not a newly randomized paired run;
timing differences are descriptive. Controls are not copied into fresh raw
trials or counted as new calls. Render the final comparison with:

```powershell
.venv/Scripts/python.exe ../artifacts/retrieval-remediation-2026-10-21/build_report.py --out ../artifacts/retrieval-remediation-2026-10-21/final-e2e-20037 --baseline-out ../artifacts/retrieval-remediation-2026-10-21/e2e-20037
```

Keep initial and final-policy evidence separate. No production accuracy claim
should be inferred from candidate counts, mocked models, or the initial scores
after changing the policy. There are still zero curated replacement examples;
the warnings do not establish compatibility with every business definition.

The frozen provenance-policy comparison finished 7/20 versus 7/20 for full
document values and 8/20 versus 8/20 for declared current-rule alternatives
(one gain Q16, one loss Q01, exact paired p=1). Observed medians were 79.11s
baseline and 71.66s treatment; sequential reuse makes these descriptive timings.
Generic approved/approval/application words were then removed as topic signals.
Live reconstruction found 15 unchanged blocks and five changed cases; the five
were independently rerun in `specificity-confirmation/` (Q05,Q09,Q18,Q31,Q32).
Two matches stayed passing and three stayed mismatched. Keep these selected
confirmation trials separate from the headline experiment. Across stages there
were 65 actual graph runs and 570 unique chat-request IDs, with all 65 queries
executable. This is not a combined pre-Claude/post-Claude accuracy experiment.

Post-benchmark hardening preserves exact generic question precedents and marks
empty reviewer content as unavailable instead of pass, with execution unchanged.
Current regressions: 269 passed, two existing async grounding tests deselected
because pytest-asyncio is absent. The status repair was checked by node tests
and replay of ten captured empty replies with a mocked model, not new live model
calls. `post-benchmark-hardening.json` records the source delta; raw live verdicts
remain intact. The reviewer still requested high reasoning and reached an actual
8,692-token limit on ten empty replies; ten other reviewer requests timed out.
Use `review-availability.json` and `callback-coverage.json` for the capture limits.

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

Scorecards are written to `eval/results/` as timestamped JSON plus a Markdown
summary broken out by category and by datasource.

**The harness only ever issues read-only SELECTs** against the target
datasource — it executes the golden SQL and the generated SQL, nothing else. It
does **not** write `nl_query_history` rows (it invokes the compiled graph
directly rather than `service.run_query`), so evaluating does not pollute
production history or the few-shot feedback loop.

## Paired live intent prompt-format probe

`intent_prompt_ab.py` replays the same reviewed cases sequentially through the
current prompt (`baseline`), Markdown section headings with the existing tagged
context (`markdown_xml`), and the same clipped context serialized as JSON or
YAML (`markdown_json`, `markdown_yaml`). It keeps the production JSON output
contract and classifier orchestration, rotates format order by case, and writes
per-case predictions, lightweight/verifier status and scores to ignored
`eval/results/`. It calls live models but neither executes SQL nor writes chat
history. It bypasses the upper reaction/domain gates, so it measures the intent
classifier's reachable behavior rather than end-to-end gate recall.

This description records the original `intent-v11` comparison. Production
`intent-v12` adopted Markdown headings and tagged context; `intent-v13` also
narrows model-facing fields, so this script's
dynamic `baseline` import and `markdown_xml` transformation no longer recreate
the original before/after comparison. Use the saved experiment report for that
result; pin historical prompts before attempting a new format comparison.

From `api/`:

```powershell
.venv/Scripts/python.exe -m eval.intent_prompt_ab --case C001 --case C004
.venv/Scripts/python.exe -m eval.intent_prompt_ab --cloud-intent --intent-model ibm-granite/granite-4.2-8b --dataset eval/datasets/intent_format_challenges.jsonl
```

The optional cloud override changes the intent model **only in the evaluation
process**; the verifier still uses the tenant narrative model. The default
classifier is now OpenRouter `ibm-granite/granite-4.2-8b`, but results from an
explicit override must still be labeled with the model and configuration used.

For the field-level resolver change, use `contract_runner.py --case X05` as an
author-written live probe and inspect `effective_question`, resolver diagnostics,
SQL and rows. Its route/relation expectation is useful, but X05 is not reviewed
gold and the harness does not score semantic SQL correctness. Review additional
cases before treating this as an accuracy measurement.
`intent_format_challenges.jsonl` contains designed challenge labels, not reviewed
production gold. Score route and relation separately, inspect lightweight and
final predictions, and repeat any small format delta before adopting a prompt.

## Diagnose one intent decision

Detailed diagnostics are enabled by default. The API writes JSONL files to
`api/logs/intent-diagnostics-<process-id>.jsonl`; each process rotates its file at
10 MiB and retains five backups. Files are local runtime records, ignored by Git.
Archive older process files externally if longer retention is needed.

Use the `query_id` from chat/NL query history, or the `id=` in an `Intent diagnostic`
console line, to inspect a complete decision. From `api/`:

```powershell
.venv/Scripts/python.exe -X utf8 scripts/inspect_intent_diagnostics.py --query-id YOUR_QUERY_ID
.venv/Scripts/python.exe -X utf8 scripts/inspect_intent_diagnostics.py --conversation-id YOUR_CONVERSATION_ID
```

The default output explains route/relation meanings, model evidence and
validation, rule overrides, previous-result availability, context limits,
selected tables, SQL context components, routing steps and recorded errors.
Add `--full` to print all JSON records, including complete prompts and assembled
context.

From the repository root, use `api/.venv/Scripts/python.exe -X utf8
api/scripts/inspect_intent_diagnostics.py --query-id YOUR_QUERY_ID`.
The reader does not initialize API settings or require credentials. It reads the
log directory from `INTENT_DIAGNOSTICS_DIR` (environment, then `.env` in the
working directory or `api/.env`), defaulting to `api/logs`. Relative configured
paths are resolved against `api/`; `--directory` explicitly selects another path.

Events record the original question/history, the actual clipped classifier input,
model/provider resolution, request prompts, response content, validation and retry
errors, normalization before/after and rule precedence, escalation reasons and
verifier candidates/rejections, final contracts, and actual graph edge choices.
Retrieval events include the topic question and selected tables. SQL context events
include the scoped history, correction flags, assembled prompt and retry information.
Gate decisions and deterministic shortcuts are recorded even when the classifier
is skipped. Cancellation and node failures retain the same correlation ID.

The transcript captures prompts and returned decisions, not a model's hidden
reasoning. `INTENT_DIAGNOSTICS_CAPTURE_TEXT=false` keeps text lengths/hashes only.
Text above `INTENT_DIAGNOSTICS_MAX_TEXT_CHARS` (default 65536) has an explicit
truncation marker, original length and SHA-256. Database connection configuration,
credentials and result-row payloads are excluded. File-write failures do not fail
the query. Change `INTENT_DIAGNOSTICS_DIR`, `INTENT_DIAGNOSTICS_MAX_BYTES` and
`INTENT_DIAGNOSTICS_BACKUPS` for the deployment; restart the API to load settings.

## Rewrite ordinary follow-ups and query fresh data

**Resolver-v3 hardening (2026-10-27).** Execution-question guards are separate
from optional audit metadata; morphology/quote differences no longer consume a
turn. A redundant clarification gets one reconsideration within the same
two-invocation/deadline budget. Default provider degradation remains off. See
`NL_QUERY_PIPELINE.md` — Robust follow-up rewriting for safety limits.

For a reproducible before/after resolver check, save the pre-change resolver
source as `baseline_question_resolver.py` in a new output folder BEFORE editing.
From `api/`:

```powershell
.venv/Scripts/python.exe -m eval.resolver_replay --out ../artifacts/followup-hardening-2026-10-27 --harvest
.venv/Scripts/python.exe -m eval.resolver_replay --out ../artifacts/followup-hardening-2026-10-27 --live --deduplicate --pause 1.5
```

Harvest reads diagnostic JSONL locally and preserves every context, including
reused diagnostic IDs. Offline mode revalidates every recorded response against
both validators. Live mode uses the tenant factory, captured bounded history,
unchanged provider settings, randomized arm order, per-trial checkpoints and a
pause before each test. `--deduplicate` replays each distinct input/relation once
and retains its mapping; it does NOT create independent trials for duplicate
historical requests. Original message metadata unavailable in log XML is restored
only for harness routing; the exact captured reference supplied to the model is
replayed. No generated SQL, Oracle execution or correctness-feedback writes occur.
Ordinary model usage/tracing still applies. Passing guards or resolving more
questions is not a semantic accuracy result; inspect changed rewrites, including
regressions. `eval.leak_runner` remains the separate full-pipeline check and is
not implied by resolver replay or `tests/test_leak_runner.py`.

October 27 evidence: 263 focused tests passed; 89 live old/new resolver pairs
resolved 62 versus 85, with failures 24 versus 1. A final plural-antecedent fix
passed a separate live regression after that comparison; do not silently adjust
the 89-pair totals or describe them as testing the final helper. The comparison,
all 28 changed-output review notes, remaining semantic concerns and final source
hashes are under `artifacts/followup-hardening-2026-10-27/`. No live full-pipeline
SQL/filter-leak accuracy claim follows from these resolver-only results.

October 27 incident follow-up: `artifacts/followup-reviewer-incident-2026-10-27/`
retains the exact stale-v2 responses, v3 revalidation/fresh resolver result,
frozen-input reviewer comparisons and a scoped compiled-graph smoke test. Read
`assessment.txt` for the final smoke outcome. Qwen still produced unsupported
objections with extra prompt instructions; the tenant SQL model also misread an
inactive enum binding. Do not interpret either as successful reviewer validation.
The judge payload now follows the checker's conditional base-table applicability;
the local zero-revision configuration contains remaining reviewer risk. The
focused suite ultimately passed 414, including company-scope/employee-identity
regressions; the broader retrieval suite passed 90 with two fixture
failures reproduced against the HEAD retrieval-semantics implementation.
Those two failures were subsequently repaired in the test result mock (`.scalars()`
first-column projection); `test_retrieval_plan.py` plus
`test_retrieval_operational_failures.py` now pass **92 tests**. Original fault and
transaction-preservation assertions remain. See `tests-fixture-repair.txt`; this
test-only repair does not establish a production retrieval accuracy change.
The final scoped live follow-up executed and returned nine rows with the requested
division column. The judge still warned (0.6) without rewriting; do not report
this as a successful judge verdict or an authenticated UI regression test.

Ordinary data follow-ups use the main SQL pipeline. After relation classification,
`question_resolver` converts the latest request and relevant topic context into
one standalone `effective_question`. It uses the configured gate
model through the tenant factory, with `QUESTION_REWRITE_TIMEOUT_SECONDS=30`
including model resolution and at most one repair, and a 650-token output cap.
New topics skip model rewriting. Older requests/SQL are omitted from generation
once the request is resolved; the original chat question is preserved.

Diagnostics add `question_rewrite_context`, model validation attempts and
`question_rewrite_decision`. The compact inspector shows the standalone question,
reused details with source quotations, and failed validation/clarification reasons.
The model is not allowed to invent IDs or drop numeric details in the current
message. Failed rewrites stop before retrieval and SQL execution.

Domain refusal diagnosis: the original 0021/0022 migrations have been restored,
0023/0024 form a single chain, and the shared metadata database is at 0024.
Profiles now fingerprint every non-stale annotated table. An early `OUTSIDE`
verdict requires a profile matching the current inventory and the assessed text;
missing/partial/stale context proceeds to classification. The compact inspector
shows `domain_rejection_deferred` and its reason. If this appears, check migration
deployment and the profile produced by schema indexing; the twelve-description
fallback is informational, not evidence that a requested business area is absent.
The live repair checks included an Oracle employee SELECT returning one row;
the full 1,691-pass suite retains the two documented join-path/recall failures.

## Live follow-up regression replay

Run from `api/` with the existing `.env`, live models and the ORBHRM datasource:

```powershell
.venv/Scripts/python.exe -X utf8 -m eval.followup_live --stage resolve
.venv/Scripts/python.exe -X utf8 -m eval.followup_live --stage data
.venv/Scripts/python.exe -X utf8 -m eval.followup_live --stage data --chain
.venv/Scripts/python.exe -X utf8 -m eval.saved_followup_live --conversation <conversation-uuid>
```

`followup_live` is an ORBHRM-specific replay with controlled employee histories;
`--chain` starts with a live lookup and consumes actual preceding model answers
using chat's short recap projection. `--case F05` isolates a case. The resolve
stage checks routing, relations, retained entity/date/measure and dropped scope;
the data stage also compares governed results with independent Oracle queries.
It calls the compiled graph directly and writes no chat/query-history rows.
The allowlist consists of the tenant's non-stale annotated tables; this is an
evaluation scope, not an authenticated HTTP permission benchmark.

Domain-context exclusion regressions are `F20` (ambiguous prior person), `F21`
(unrelated prior reply), and `F22` (marked-incorrect prior result). Their complete
current questions must use fresh SQL with `new_topic`; `F23` checks unrelated
medical knowledge and `F24` checks a numeric year clarification reply:

```powershell
.venv/Scripts/python.exe -X utf8 -m eval.followup_live --stage resolve --case F20 --case F21 --case F22 --case F23 --case F24
```

Inspect `domain_context_selection` and the domain `gate_context` in the
correlated diagnostics to see included/pending counts, exclusion reasons and
actual model input. Missing context is not a license to guess an entity. Earlier
failed scorecards are retained; route, relation and SQL comparison failures are
separate assertions.

Population/leave regressions added for the screenshot incident are F25 (status
distribution after a department query), F26 (implicit resigned-count follow-up),
F27 (independent 2024 leave ranking), F28 ("annual" answers a pending leave-type
question, including its legacy incorrect relation), and F29 (a complete status
question abandons a pending leave clarification):

```powershell
.venv/Scripts/python.exe -X utf8 -m eval.followup_live --stage resolve --case F25 --case F26 --case F27 --case F28 --case F29
.venv/Scripts/python.exe -X utf8 -m eval.followup_live --stage data --case F26 --case F27 --case F28
```

The runner now contains 27 cases; the screenshot repair replay selected cases,
not a fresh all-27 scorecard. F28 additionally requires the approved catalog SQL
path: coincidentally matching a winner using an unapproved Annual-to-Earned code
is not semantic success. Leave reference totals are inclusive approved calendar
days clipped to 2024, not application counts or payroll working days. Retained
intermediate failures and optional-review timeout/latency evidence are in the
tracked report. Historical intent-v9 scorecards do not measure intent-v10.

`saved_followup_live` uses actual persisted employee results through the normal
authorized loader, with strict default clearance and only PYEMPMAS/PYCODMAS
permitted. It requires the selected conversation to belong to InsightX and the
registered ORBHRM datasource. Complete results must record successful DuckDB
computation; limited/truncated sources and absent fields must clarify without
fresh datasource SQL. Diagnostics must be enabled for its computation checks.

Timestamped JSON reports go to ignored `eval/results/`; raw rows are not written
there. Questions, SQL and correlated diagnostic IDs are included. Narrative
generation runs in the data stage, but wording accuracy is not scored. Date
fragments in the resolve stage do not verify historical status data. The tracked
run record and remaining limitations are in [FOLLOWUP_LIVE_2026_10_11.md](FOLLOWUP_LIVE_2026_10_11.md).

## Compute explicitly within displayed rows using DuckDB

The intent gold dataset now expects fresh SQL for ordinary answer follow-ups
C007/C020/C024/C048/C064. C047 retains saved-result metadata scope; chart/export
cases retain their previous routes. Earlier scorecards used the older labels:
rerun the benchmark before claiming overall accuracy for intent-v9.

`PREVIOUS_RESULT_INMEMORY_ENABLED=true` remains the default. Only questions
explicitly scoped to displayed rows ("among these rows", "from that result") route to
`previous_result_action` with `result_operation=answer`: an ephemeral DuckDB
table computes totals, percentages, rankings and supported filters/groupings.
The narrative model phrases the computed values; invalid numbers or missing
labels use a deterministic answer instead. Table grants and masking are
rechecked before reuse, and masked columns are omitted from DuckDB.

Ordinary questions needing another period, absent columns or excluded rows use
the main database. A refused explicit subset must not broaden to that database:
the question resolver stops its SQL fallback with clarification. Exports/chart
changes continue to reuse results. Computation has a 5-second budget; each model resolution/invocation
has a 30-second budget. Configure these using `PREVIOUS_RESULT_INMEMORY_*`.

Diagnostics record `previous_result_context`, `previous_result_schema`,
`previous_result_execution`, `previous_result_phrasing`,
`previous_result_outcome` and `previous_result_fallback`. The compact inspector
shows the engine, SQL, computed row count and refusal/fallback reason. Original
saved rows remain the source for subsequent follow-up questions.

## Read-only ORBHRM datasource-context audit

From `api/`:

```powershell
.venv/Scripts/python.exe -m eval.orbhrm_dialect_audit --output ../artifacts/dialect-review-2026-10-18/orbhrm-audit.json
```

Uses the existing HR registration by default (`--datasource-id` and `--tenant-id`
can select another authorised ORBHRM registration). Credentials remain in memory.
Records exact SQL, aggregate/catalog results, metadata relationships and UTC
timestamps. Oracle runs in a read-only transaction with bounded connection/call
timeouts. No model calls, seed updates or target writes occur. Inspect the
reported `errors` list: an incomplete probe is not verification of its claim.
The output deliberately excludes employee-level records but contains business
metadata and aggregate distributions. Counts establish current storage patterns,
not approval/status definitions or reporting defaults. See the 2026-10-18 Oracle
context section in `NL_QUERY_PIPELINE.md` for the verified findings and limits.

## Full live prompt trace (SQL and follow-ups)

### Frozen before/after context benchmark (2026-10-24)

**Latest-code remeasurement, completed 2026-10-25:**
`artifacts/post-requirements-benchmark-2026-10-25/` freezes the newly modified
application against the previous benchmark's verified **current** application
and settings, using `--baseline-from`. This is not a replay of the original
HEAD/v10 baseline. Both fresh arms use common live v11 metadata. The Gemini
override, independent requirements, result judge and complete-review contract
are part of the new package; Qwen is not the default judge. Thirty existing
development questions have three repeats per arm (180 scheduled pipelines).
`artifacts/post-requirements-test-2026-10-25/` separately freezes one pass over
all 35 previously exposed test cases, with unchanged references and joint-verified
question-essence grading. No application or model tuning accompanies measurement.
The first two benchmark pairs completed with one isolated worker pair; a third
pair finished in its original workers during a recorded handover. Remaining
dispatch uses three isolated worker pairs, with a separate concurrent test worker.
Latency is therefore operational evidence under shared load, not a throughput
claim. Broken pipelines retain attempts and may restart; completed answers are
checkpointed before evaluator reads, which cannot reroll generation.
Combined results and evidence are under
[`artifacts/post-requirements-2026-10-25/index.html`](../../artifacts/post-requirements-2026-10-25/index.html).
Earlier reports and grades remain immutable. All 180 benchmark pipelines and
all 35 test pipelines completed; final reference/identity checks passed.

| Same-contract comparison | Previous application | Latest application |
| --- | ---: | ---: |
| Fresh paired benchmark, strict full-reference agreement | 38/90 (42.22%) | 42/90 (46.67%) |
| Previously exposed test cohort, joint-verified question-essence agreement | 10/35 (28.57%) | 12/35 (34.29%) |

The benchmark observed +4.44 percentage points, with case-clustered 95% interval
[-2.22, 11.11] and case-majority exact paired p=0.5. First-attempt strict matches
were 38/90 versus 41/90. Two current first attempts (H38-r2, H64-r3) were blocked
by requirements, then restarted under the declared recovery policy; one recovery
matched and one did not. All 182 attempts remain, with no completed mismatches
rerolled and no postprocessing failures after SQL completion. These are fresh
baseline results, so 38/90 does not replace the earlier saved 35/90 measurement.

Against the immediately previous test run, gains are T06/T22/T27 and the loss
is T31. The net +5.71-point difference has case-bootstrap 95% interval
[-5.71, 17.14] and exact paired p=0.625. The older historical SQL comparison
remains separate (four gains/two losses, p=0.6875). Neither comparison establishes
a reliable broad accuracy gain. All 35 new test terminals executed SQL, with no
full-pipeline restarts. All 134 historical value digests matched; the 35 new
references and previous-current reference values also match unchanged.

Gemini handled all 35 test intent requests with zero captured chat errors.
Definitions loaded, but 31/35 cases had zero verified requirement bindings and
four had one. No-proven-violation therefore does not mean full semantic coverage.
The judge accepted 34/35 final outputs, of which only 12 match frozen references;
one review was unavailable. Reference conflicts remain, so this is disagreement
evidence rather than proof every rejected reference match is a business error.
H38's blocked decoded-label grouping also exposes a potential physical-dimension
equivalence gap requiring separate review; no runtime tuning accompanied testing.

Resource use increased: under matched configured-six-worker load, median SQL
pipeline time was 26.45s versus 36.99s; reported tokens across all benchmark
attempts were 4,456,419 versus 7,584,469. Concurrent test/provider/database load
precludes isolated latency attribution or throughput claims. Benchmark verification
checked 182 attempts, 243 generation calls, 486 exact generation messages and
3,196 links; test verification checked 610 exact messages and 797 links before
packaging adds provenance links. All-model message validation and ZIP/private
configuration checks are retained in the combined bundle's final checks.

```powershell
# From api/. New folders are required for preparation.
.venv/Scripts/python.exe -X utf8 -m eval.context_benchmark prepare --out ../artifacts/post-requirements-benchmark-new --baseline-from ../artifacts/context-benchmark-2026-10-24/paired --repeats 3
.venv/Scripts/python.exe -X utf8 -m eval.context_benchmark run --out ../artifacts/post-requirements-benchmark-new --concurrency 6 --gap 3
.venv/Scripts/python.exe -X utf8 -m eval.context_test prepare --out ../artifacts/post-requirements-test-new
.venv/Scripts/python.exe -X utf8 -m eval.context_test run --out ../artifacts/post-requirements-test-new
```

The **same 27-case continuity adjudication** is now also updated in
[`post-requirements-adjudication-2026-10-25/index.html`](../../artifacts/post-requirements-adjudication-2026-10-25/index.html).
It retains the original H38/H41/H55 exclusions and question contracts, using
the actual saved live outputs from both new benchmark arms. No additional
generation, reference edits or pipeline tuning accompanied adjudication.

| Same 27-question continuity contract | Matches | Rate |
| --- | ---: | ---: |
| Historical accepted measurement | 18/27 | 66.67% |
| Earlier published current measurement | 56/81 | 69.14% |
| Fresh rerun of that previous application | 63/81 | 77.78% |
| Latest application | 61/81 | 75.31% |

Latest repeat counts are 20/27, 21/27 and 20/27. The latest-versus-fresh-control
difference is -2.47 percentage points, with case-clustered 95% interval
[-7.41, 2.47]. Its +8.64-point difference from historical has interval
[-2.47, 22.22]. Neither establishes improvement. The earlier 56/81 measurement
must not substitute for the fresh 63/81 control when assessing this change.
This continuity metric differs from the 30-case strict benchmark and the
35-case test contract. Optional representation scores remain separate.

Historical replay evidence is reused unchanged from the earlier adjudication;
historical SQL was not executed again for this update. All 27 reused references
equal the new benchmark's final live-rechecked references. Verification checks
189 hash-bound decisions, 209 historical value digests, source hashes and local
report links. Agent review is not independent blinded business-owner approval.
Two supplementary matcher aliases (`currently_on_hold`, `eligible_leave_type`)
recognize existing negative-answer/code-label proofs without changing continuity
rules. Focused tests cover both aliases and reject different identities/values.

```powershell
# From api/. Rebuild the saved-output adjudication; no model or datasource calls.
.venv/Scripts/python.exe -X utf8 -m eval.context_adjudication_report --out ../artifacts/post-requirements-adjudication-2026-10-25
.venv/Scripts/python.exe -m pytest tests/test_context_adjudication.py tests/test_context_benchmark.py -q
```

`eval.context_benchmark` evaluates the existing 30-case ERA benchmark cohort,
with three repeated trials per arm (180 scheduled pipelines). It freezes the
working application and HEAD into separate import trees and checks the actual
loaded application path/hash before a worker can run. Both arms share the same
tenant models, metadata, indexes, code domains, examples and query rules. The
baseline replays archived v10 dialect/freshness in process; the shared live
datasource remains v11. This is a combined code/configuration/curation comparison,
not an attribution to prompt order alone. These are previously measured
development cases, not an unseen held-out set; exact example overlap and
reference ambiguity/quality flags are reported. No application tuning is allowed
in response to these measurements.

```powershell
# From api/. Use a fresh folder; prepare refuses to overwrite a plan.
.venv/Scripts/python.exe -X utf8 -m eval.context_benchmark prepare --out ../artifacts/new-context-benchmark --repeats 3
.venv/Scripts/python.exe -X utf8 -m eval.context_benchmark run --out ../artifacts/new-context-benchmark --concurrency 2 --gap 3
# Re-running run resumes incomplete trials; completed mismatches are skipped.
.venv/Scripts/python.exe -X utf8 -m eval.context_benchmark_report --out ../artifacts/new-context-benchmark --full
.venv/Scripts/python.exe -X utf8 -m eval.context_benchmark_verify --out ../artifacts/new-context-benchmark --recheck-live-references
```

References execute before model calls. Oracle identifiers are normalized and
nonexecutable comments removed through the SQL parser; all predicates remain.
H76's reference comment containing the word "Delete" triggered the production
regex guard during the initial preflight. The rejected preflight is retained;
the evaluator removes comments rather than weakening the runtime safety guard.
Multiple statements and real writes still fail reference preparation.

The primary metric uses the existing strict matcher and complete row association
on symmetrically re-executed raw SQL results. Governed user-visible results are
scored separately; column subsets and partial numeric agreement are diagnostics,
not strict passes. Empty references are labelled and a nonempty-reference
breakdown is retained. Pipeline errors receive bounded fresh-session retries;
all attempts and first-attempt availability remain visible. An accepted result
mismatch is never rerun to seek a preferred outcome. Source, model, metadata,
connection and index identities are checked around each run; references are
executed again after the benchmark to detect target-data drift.

`artifacts/context-benchmark-2026-10-24/paired/` records a scheduling amendment:
the first four pairs were serial; remaining matched pairs use two isolated
workers concurrently. Accuracy comparisons remain paired by case/repeat, and
latencies are separated by load group. No production-throughput claim follows.
Reports include per-repeat score spans, case-majority gains/regressions, an exact
paired test on case-majority outcomes and a bootstrap interval clustered by case
(not 90 independent questions). A delta inside the observed repeat span or an
interval spanning zero is reported as unresolved. Captured callbacks preserve
actual model messages and available token usage; no provider-cost estimate is
invented. Local environment values/credentials never enter source snapshots.

The completed 24 October run recorded 180 completed trials, including 177 SQL
terminal paths and three clarification responses. Four failed attempts remain
alongside their fresh retries (184 attempts total); first-attempt completion
was 88/90 in each arm. Strict results by repeat were baseline 8/6/8 and current
12/10/13. No completed mismatch or clarification was regenerated for a preferred
answer, and no reference was rewritten.

| Measurement | Baseline | Repaired |
| --- | ---: | ---: |
| Strict full-reference matches | 22/90 (24.44%) | 35/90 (38.89%) |
| Matches on nonempty references | 13/81 | 29/81 |
| Column-subset outcomes, excluded from primary passes | 4 | 10 |
| Median initial generation payload, characters | 94,939 | 57,812 |
| Median selected tables | 15 | 3 |
| Median matched concurrent-load SQL pipeline, seconds | 34.25 | 40.83 |
| Reported model tokens, all attempts | 3,952,788 | 4,872,882 |
| Mean reference-column coverage | 89.73% | 84.10% |

The observed gain is 14.44 percentage points, with five case-majority gains and
one reference-agreement regression. The case-clustered 95% interval is
0.00–28.89 points, including zero; the exact majority-pair p-value is 0.21875.
This remains an uncertain development-cohort result. H64's regression is an
output-shape disagreement: an inner-join reference returns no hold, whereas a
left-join generated answer explicitly says the employee is not currently on
hold. The score remains unchanged; this observation is recorded separately
after measurement. Fifteen cases carry predeclared reference cautions and
seventeen overlap exact stored negative-example questions; none overlap an
exact positive-example question. Prior development exposure still applies.

Prompt size fell 39.1%, but matched median latency rose 19.2% and reported token
usage rose 23.3%, including failed attempts. Active critic reviews and retries
matter to resource use. Critic pass/verified-fix verdicts preceded some Oracle
CTE-field errors; H43 needed fresh attempts in repeats one and two and did not
strictly match in any repeat. Do not interpret the critic verdict as execution
or business proof, or the lower column coverage as semantic neutrality.

Final live verification re-executed all thirty references unchanged and passed
scope/model/metadata/index identity checks. Offline verification passed for
184 attempts, 229 generation requests, 348 exact messages and 816 local report
links, with no postprocessing failure that rerolled already completed SQL.
`paired/index.html` links thirty question reports, `trials.csv`, actual initial
prompt/example diagnostics, all events, references and frozen source trees.
`verification.json` and `reference-recheck.json` retain final checks; browser
visual QA is not claimed. Focused benchmark-contract tests passed 21/21.

### Comparable 27-case adjudication (2026-10-24)

The earlier 66.7% was **adjudicated question-essence agreement on 27 cases**,
not full-reference-column agreement on thirty. The subsequent impact run's
strict primary metric does not replace that historical accuracy contract.
`artifacts/context-adjudication-2026-10-24/` restores the same H38/H41/H55
exclusions and reviews all three saved live repeats in both fresh arms, with
189 explicit decisions: 162 fresh outputs and 27 historical accepted queries.
No models are asked to regenerate a preferred answer. The historical 27 SQL
statements and all 27 references were also re-executed live: references remain
unchanged, canonical reference SQL agrees, and 209 archived reference/generated
column-value digests match after integral numeric serialization normalization.
Column digests establish value provenance, not joint-row correctness.

The main **continuity** view requires the requested values and joint row sets,
while allowing omitted unasked fields, established clock/date presentation and
a count conveyed by a complete matching list. Identity/value associations and
rank ordering are checked; a case ID or unchanged row count is insufficient.
Each judgement is bound to the exact question, reference, generated rows, SQL
and requested-field contract. There are no new exclusions or golden edits.

| Continuity adjudication | Matches | Rate | Counts by repeat / 27 |
| --- | ---: | ---: | --- |
| Historical accepted pruning, published | 18/27 | 66.67% | 18 |
| Historical accepted pruning, re-audited | 18/27 | 66.67% | 18 |
| Reconstructed contemporaneous legacy control | 34/81 | 41.98% | 12, 10, 12 |
| Current repaired application | 56/81 | 69.14% | 19, 18, 19 |

Against the historical accepted configuration, the observed difference is
**+2.47 percentage points**, with case-clustered 95% interval **[-13.58, 19.75]**
and exact case-majority paired p=0.6875. Improvement over the earlier 66.7% is
not established. The larger +27.16-point difference against the reconstructed
contemporaneous legacy control (interval [8.64, 44.44], p=0.0215) is a different
comparison; that control is not the historical accepted pruning configuration.
Historic/current settings are not held identical: the prior report records a
GPT-OSS critic and provider pin, while actual current critic requests use GLM
and the fresh experiment did not pin upstream routing. This is comparable
cohort/scoring evidence, not a context-only causal ablation or production rate.

The historical total conceals two offsetting corrections. H06's saved digest
and replay both show **09:41**, against reference **09:11**; its old formatting
upgrade was stale even though both outputs had one row. H44 returns exactly
the requested **84 late days and 83.76 late hours**; requiring an unasked average
incorrectly rejected it. The historical files remain unchanged and both old
decisions are visible alongside their re-audits.

A separate optional representation view accepts an explicit no-active-hold
answer instead of an empty result (H64), a verified LV suffix with matching
decoded leave labels (H68), and historical H56's complete count-plus-LISTAGG of
names instead of separate employee rows. These decisions apply to every version
where relevant. That view gives **19/27 = 70.37% historical** versus **60/81 =
74.07% current** (20/27 in each repeat), difference +3.70 points, interval
[-8.64, 17.28]. It remains supplementary rather than silently changing the
continuity headline. A count-only promotion answer still fails the requested
"who" part, and a different cutoff or wrong late-hours value is never excused
as formatting.

`eval.context_adjudication` prepares immutable result copies and evidence
proposals; it does not invent approvals. `--historical-live` executes missing
historical SQL/reference pairs, checking the original scope identity. Explicit
agent-reviewed decisions live in `review-decisions.json`; they are not
independent blinded human review or database-owner approval. Reproduce checks
and reports over the prepared, reviewed evidence with:

```powershell
# From api/; preserves all original benchmark outcomes.
.venv/Scripts/python.exe -X utf8 -m eval.context_adjudication_report --out ../artifacts/context-adjudication-2026-10-24
.venv/Scripts/python.exe -m pytest tests/test_context_adjudication.py tests/test_context_benchmark.py -q
```

The report links all twenty-seven case pages, original/reference SQL, actual
raw rows, every decision and its proof, historical replay, source manifest and
verification. Checks passed for 351 source files, 189 judgements, 209 archived
value-column digests and 276 local report links; 28 targeted evaluator tests
passed. The working application still matches its frozen benchmark source.
Earlier strict reports/bundles remain unchanged as a distinct
measurement. The new contract tests include the same-row-count/wrong-cutoff
counterexample and swapped employee/value associations. No browser visual QA
is claimed.

### Frozen 35-case test remeasurement (2026-10-24)

`eval.context_test` runs one current-system pass on the existing T01–T35
cohort, with frozen application imports/settings, real tenant models and Oracle,
exact request/response captures, node/component traces and raw/visible results.
This cohort was already measured on 23 October; it is **not pristine held-out
data**. Preparation verifies the recorded dataset hash and exclusive test roles,
and appends this access to `eval/splits.jsonl`. Resuming `run` continues the same
access and never regenerates a completed response. Test outcomes must not be
used to tune prompts, examples, rules or application code.

The primary comparison uses the historical automatic question-essence rules
plus joint-row verification of accepted answers. Full-reference and governed
visible-output agreement remain separate. A completed clarification counts as
a non-match, not an infrastructure retry. Broken pipelines retain every attempt
and restart; completed graphs are checkpointed before evaluator reads so a
grading/read failure cannot trigger a new model answer. All 35 cases, including
ambiguous cases, remain in the denominator. There are no presentation exceptions
or reference edits in this test measurement.

```powershell
# From api/. Use a NEW output folder for a new, explicitly requested exposure.
.venv/Scripts/python.exe -X utf8 -m eval.context_test prepare --out ../artifacts/context-test-2026-10-24
.venv/Scripts/python.exe -X utf8 -m eval.context_test run --out ../artifacts/context-test-2026-10-24
# Replays saved historical SQL, not historical model generation.
.venv/Scripts/python.exe -X utf8 -m eval.context_test history --out ../artifacts/context-test-2026-10-24
.venv/Scripts/python.exe -X utf8 -m eval.context_test report --out ../artifacts/context-test-2026-10-24
```

`scoring-amendment.json` records an evaluator correction discovered while
checking the historical replay: the helper-name regex interpreted `no` inside
`staff_with_no_absence` as an identifier marker and selected no requested fields.
For a nonempty reference with zero selected fields, joint verification now
requires **all** reference columns. This cannot broaden full-reference agreement.
It restores the identical scalar answer in historical T24, is applied to both
versions, and preserves original worker grades in `graded-results.json`.
No completed model output was regenerated for this evaluator correction.
The historical replay reproduces all 134 archived reference/generated
column-value digests and the published 10/35 under joint verification.
The same guard prevents a false positive on current T24: its count is **87**
against the unchanged reference/historical count **49**, despite the historical
automatic helper-name heuristic labelling it `EQUIVALENT`. Wrong counts are not
presentation differences and receive no headline credit.

**Completed live result:** historical **10/35 (28.57%)**, current **10/35
(28.57%)**, with two gains (T05, T13) and two losses (T24, T27). The paired
difference is 0.00 percentage points, case-bootstrap 95% interval [-11.43, 11.43],
exact paired p=1.0. There is no measured net improvement on this cohort.
Current full-reference and governed-visible agreement are also 10/35. All 35
terminal responses completed in 35 attempts: 34 executed SQL and one unrelated
clarification on T22. No pipeline restart or completed-output reroll occurred.
One match, T13, is a both-empty result; nonempty-reference agreement is 9/34.
All 35 final reference rechecks and context/model/index identity checks passed.
Application source, settings and identity also match the earlier paired run's
current arm; no test-driven application or configuration change was made.

| Domain | Current reference matches |
| --- | ---: |
| Employee | 4/11 |
| Leave | 4/9 |
| Attendance | 1/9 |
| Absence applications | 0/4 |
| Movement | 1/2 |

The actual calls include 44 GLM generator requests and 36 GLM critic requests.
Thirty-five lightweight Granite requests were rejected as an invalid OpenRouter
model ID and the existing intent verifier fallback proceeded. Critic terminal
verdicts were 22 pass, 4 verified-fix, 6 skipped-simple, 1 fail-final,
1 skipped-budget and 1 uncalled clarification. Nineteen pass/verified-fix cases
still disagree with references; critic approval is not semantic proof.
Median pipeline time is 33.20 seconds; median first-generation payload is
46,987.5 characters and median selected tables is two. Reported usage totals
1,468,462 tokens across 252 responses with usage; these are not an isolated
latency/cost comparison with the historical run. There are no exact-question
positive-example or known-mistake overlaps in the captured metadata snapshot.

`artifacts/context-test-2026-10-24/index.html` links all 35 reports, actual
reference/generated SQL, organized complete messages, raw/visible rows,
chronologies, component traces, original/final grades, CSV, source/scope checks
and the test access log. Offline verification checked 288 frozen source files,
560 exact captured message downloads and 750 local links; 33 evaluator tests
passed. Browser visual QA and independent business adjudication are not claimed.

Reports preserve current datasource/reference convention disagreements instead
of silently fixing the goldens. In particular, current v11 division/department
and rank definitions differ from some older references, and current attendance
rules use raw punches rather than automatically trusting PYATNYER summaries.
These numbers therefore measure agreement with frozen references, not independent
business-owner approval. Historical/current model routing and critic settings
differ, and one pass cannot measure run-to-run variance.

#### Post-test diagnostic review (2026-10-24; proposals at the time of review)

Read-only inspection of the saved evidence found issues beyond a low aggregate
score. No additional model/datasource runs, application changes or historical
report/grade edits accompanied this review.

- The optional planner-backed critic contract was **off**, with zero bound
  requirements in all 35 states. `plan_mode=off`, `plan_critic=false` and
  `sufficiency=false` do not describe an active verified answer contract.
  The existing checker is narrow even when enabled; it is not a full HR
  measure/population/grain compiler. Merely enabling the sufficiency flag
  cannot register its currently unregistered graph node.
- The `code_domain_grounding_enabled=false` setting disables an additional
  legacy generator block, **not all grounding**. The separate structured
  `ground_question` path still supplied code-domain text in 13 cases. However,
  none of the saved states had resolved business-term bindings. Available
  vocabulary and enforceable column-specific meaning are different properties.
- Thirteen of the 25 mismatches had every reference table in selected context.
  Table presence does not prove column sufficiency, but table pruning alone
  cannot explain these cases. Twelve lacked a reference source, including
  deliberate summary-to-punch policy differences and T22's early clarification;
  those cannot all be labelled retrieval failures either.
- T15 asks for employees awaiting approval, but generated application-level
  rows with `PYLEVSTS IN ('RAS','APR')`; approved applications are not pending.
  Its critic was skipped-simple. T13 used `PYLEVTYP='MT001'` despite a prohibition
  on that fallback in the actual transmitted prompt, yet passed because both
  result sets were empty. Execution agreement is not semantic verification.
- Some references need independent review: T28 asks for approved applications
  but returns every status; T29's pending question also references all statuses.
  T23 silently fixes the shift's effective date to 2024-06-30; T12 freezes
  "last year" to 2024. Ranking questions also introduce unasked reference limits.
  These are evaluation-contract concerns, not automatic approval of generated SQL
  or grounds to silently increase the historical/current score.

Proposed order: validate provider/model compatibility and capture resolved
per-stage model settings; obtain approved, versioned business definitions and
explicit evaluation clocks; strengthen column-specific value bindings and
verified measure/grain/population/date requirements; validate these in shadow
before enforcing proven violations; reuse tested datasource-specific SQL
fragments for complex attendance/leave definitions. Preserve advisory LLM-critic
failure handling rather than blocking on every model opinion. Then ablate
retrieval budgets, example selection and critic/model alternatives separately
on development data. Preserve this exposed cohort as diagnostic evidence and
use independently prepared fresh held-out cases for the next frozen evaluation.
No accuracy gain is established for these proposals.

#### Definitions, enforceable requirements and result judge implementation (2026-10-24)

The follow-up implementation is described in
[`NL_QUERY_PIPELINE.md`](../../NL_QUERY_PIPELINE.md#approved-definitions-and-answer-verification-2026-10-24).
It fixes the private environment's stale Ollama intent-model override; actual
live requests now use `google/gemini-2.5-flash` through OpenRouter. Tenant SQL
generation and result judging both use the configured SQL model, observed here
as `z-ai/glm-5.3-flash`. Model selection still passes through the tenant factory.

Current scoped annotations supply business descriptions, grain, synonyms and
column semantics with provenance. Their presence is not business-owner approval.
Pending-review and unverified meanings cannot become mandatory bindings.
The independent requirements stage resolves supported question claims against
visible metadata; proved SQL violations receive one revision and then block
execution. This is a narrow verifier, not a complete HR grain/population compiler
or a resolution of conflicting leave/attendance definitions. The old optional
planner-backed critic contract remains separate from the LLM semantic critic.

The new judge receives governed result rows (at most 20), SQL, question,
annotations, code grounding and current guidance. Default threshold is 0.8,
with one generation revision for a low score with concrete issues. Every retry
passes the existing guards again. Invalid/unavailable reviews never trigger a
blind reroll; exhausted or unavailable reviews produce explicit warnings.
Prior reviews accompany revisions to expose contradictory reviewer claims.
Scores are model opinions, not calibrated correctness probabilities.

Evidence is retained in
[`artifacts/requirements-live-2026-10-24/index.html`](../../artifacts/requirements-live-2026-10-24/index.html):

- Twelve completed production-graph development probes across four successive
  versions of H01/H04/H13, using actual tenant metadata/models and Oracle.
  Latest history-aware reviews scored 0.85/0.95/0.90; H04 exercised one judge
  revision. Earlier unavailable reviews and an H01 status-filter reversal remain
  visible. These selected iterative probes establish no accuracy gain.
- The first prototype captured real node outputs but bound some model imports
  before instrumentation; its missing generator/judge messages are disclosed,
  not reconstructed. Subsequent rounds capture actual messages and responses.
  Each round's manifest records its source hashes; later preview/scope repairs
  mean the iterations are not one frozen-code benchmark.
- A real SQL-preview failure exposed an obsolete scaffold's uninitialized
  `selected` variable. The repaired preview succeeded, with shared definitions
  and requirements, without executing generated SQL or running the result judge.
  Both attempts remain in `preview-H04/`.
- A final metadata-only scope probe permitted only PYEMPMAS despite two selected
  tables: 86 columns loaded, including 73 enriched business descriptions. Unit
  checks also cover empty grants and case-distinct identifier grants.
- The combined relevant suite passed **548 tests**, with two explicitly
  deselected failures independently reproduced against the frozen pre-change
  application: an expectation that the legacy retrieval-sufficiency node is
  registered, and a default-setting assertion overridden by the local legacy
  code-grounding flag. Sanitized logs retain those failures. Mocked graph tests
  verify regeneration, repeated guards, and publication of only the final rows.

No new held-out accuracy result is claimed. The previous 35-case test, paired
benchmark, adjudication reports, reference SQL and historical grades are unchanged.
Business-definition conflicts and reviewer consistency remain limitations.

From `api/`, new live development evidence requires a new output folder:

```powershell
.venv/Scripts/python.exe -X utf8 -m eval.requirements_live --out ../artifacts/requirements-live-new --ids H01,H04,H13
# Offline report generation; no model or datasource requests.
.venv/Scripts/python.exe -X utf8 -m eval.requirements_live_report --out ../artifacts/requirements-live-new
.venv/Scripts/python.exe -m pytest tests/test_answer_requirements_and_judge.py tests/test_reasoning_steps.py -q
```

These probes invoke the production graph/service directly, not authenticated
HTTP/UI, every permission combination, exports or previous-result reuse.
They do not write feedback or query-history records. Local evidence contains
the business data explicitly requested for review.

#### Separate Qwen judge comparison (2026-10-24)

The requested Qwen model resolves in the live OpenRouter catalog as
`qwen/qwen3-coder-30b-a3b-instruct`, with structured-output support. The existing
`RESULT_JUDGE_MODEL_OVERRIDE` routes it through the tenant factory's SQL provider
without changing the generator. The setting is provider-specific, not a provider
switch. Unit coverage exercises both the empty override and Qwen override.

[`artifacts/qwen-judge-2026-10-24/index.html`](../../artifacts/qwen-judge-2026-10-24/index.html)
retains two phases of four frozen-input reviews and two three-case live graph
phases using H01/H04/H13. The first review schema allowed omitted arrays and
Qwen emitted only scores. The corrected schema requires explicit `issues` and
at least one evidence limitation. Score-only/incomplete reviews become unavailable;
they do not trigger blind rerolls. Both schema versions and all outcomes remain.

The replay runner sends the exact saved system/user content and governed samples
from `requirements-live-2026-10-24/history-aware`, records actual Qwen responses,
and does not generate or execute SQL. The second phase changes the output schema,
not the captured message content; the full live phase also uses the clarified
system contract. These are disclosed iterative probes, not a frozen accuracy
comparison. Second-review inputs retain prior-review context, so they are not
blind independent adjudications.

Qwen's complete reviews contained concrete SQL-text errors: H04's lookup company
and LV predicates were claimed missing despite being in JOIN ON; the revised
H04 query was criticized for a PYLEVDEF join it no longer contained; H13 was
criticized for a missing exclusive year-end bound that was present. The offline
`review-assessment.json` preserves the reviewed SQL and checks those facts.
Different model weights do not prove reduced bias or correctness. The local
override is restored after experimentation; Qwen remains selectable for further
comparison rather than replacing the default judge on this evidence.

All six live graph probes completed without a final pipeline error. With the
complete-review contract, H01 ended `low_score_final` at 0.4 (151 returned rows),
H04 ended `unchanged` at 0.75 (16 rows), and H13 ended `low_score_final` at 0.4
(one row), each after one judge revision. H13 also exercised recovery from an
Oracle execution error. These final warnings are not counted as approvals or
evidence that the returned SQL is wrong. The new report verifies 128 exact
messages, 16 judge samples capped at 20 rows, and 172 local links across 14
retained outcomes. Full live runs regenerate SQL and retrieve context anew, so
only the saved-input replay holds the reviewed SQL/context/sample fixed.

The post-change focused suite passed **71 tests**, including both override paths,
incomplete-review rejection, bounded retries and final-only result publication.
The original benchmark/test/adjudication grades and artifacts remain unchanged.

```powershell
# From api/. A process-local judge selection; generator configuration is unchanged.
$env:RESULT_JUDGE_MODEL_OVERRIDE = 'qwen/qwen3-coder-30b-a3b-instruct'
.venv/Scripts/python.exe -X utf8 -m eval.judge_comparison --source ../artifacts/requirements-live-2026-10-24/history-aware --out ../artifacts/qwen-replay-new
.venv/Scripts/python.exe -X utf8 -m eval.requirements_live --out ../artifacts/qwen-live-new --ids H01,H04,H13
Remove-Item Env:RESULT_JUDGE_MODEL_OVERRIDE
# Offline rendering of the retained comparison folder:
.venv/Scripts/python.exe -X utf8 -m eval.judge_comparison_report --out ../artifacts/qwen-judge-2026-10-24
```

### Context-management repair replay (2026-10-24)

`artifacts/context-fixes-2026-10-24/` retains successive live iterations,
including unsuccessful attempts, with original reference SQL beside actual
generated SQL. `compact-v3` contains the twelve-case repaired cohort; `wide-v3`
is a three-case table-budget comparison under the same v11 dialect; `live-6`
and `compact-v2` retain the defects found during iteration. `runtime-final`
is a separate three-case smoke run using the actual local environment, without
settings overrides. These selected/repeated diagnostics are not a production
accuracy estimate. Examples overlap several questions; candidate provenance
and actual selection are visible in every report.

The local environment and example profile enable pruning, hierarchical fusion,
graph completion, selective context, `SQL_PROMPT_LAYOUT=context_v3`, a soft
six-table ranking budget and the 12,000-character whole-query-rule budget.
Source `retrieval_table_top_k` remains 12 for deployments without an explicit
profile: compact behavior is an opt-in setting, validated here for ERA HR DB,
not a claim about every registered datasource. Existing API processes must
reload configuration to use changed environment values. Retry DDL/validation
restores full column detail. Necessary authorized dependencies can exceed six.

```powershell
# From api/. Dry-run scoped dialect candidate (v11 is already installed here).
.venv/Scripts/python.exe -m eval.apply_orbhrm_context
# Apply only after reviewing the tracked candidate and previous version;
# backs up the previous dialect and bumps the datasource cache context version.
.venv/Scripts/python.exe -m eval.apply_orbhrm_context --apply --out ../artifacts/new-dialect-installation
# New evidence folder; this command calls real tenant models and Oracle.
.venv/Scripts/python.exe -X utf8 -m eval.context_audit_live --out ../artifacts/new-context-audit --cases E01,E04,E11 --attempts 3 --pause 5
# Optional --settings-json supplies only whitelisted process-local experiment flags.
.venv/Scripts/python.exe -X utf8 -m eval.context_audit_report --out ../artifacts/new-context-audit
.venv/Scripts/python.exe -X utf8 -m eval.verify_context_audit --out ../artifacts/new-context-audit
# Overview for the retained named iterations (requires their rendered summaries).
.venv/Scripts/python.exe -X utf8 -m eval.context_fix_summary --out ../artifacts/context-fixes-2026-10-24
```

Resume an incomplete case with the same output folder and `--cases`; completed
cases are skipped unless `--rerun-completed` is explicit. A fresh attempt gets
its own directory; failures after transaction cleanup also restart the entire
graph. The manifest hashes capture-start source; newer attempts additionally
record application-file hashes. Changes made after capture are listed by
offline source verification, rather than claiming the current tree is identical.

The reader preserves real system/user roles, decoded section order and exact
UTF-8 message downloads. Verification checks those bytes against model events
and all local report links; it is not browser visual QA. Missing final state on
an aborted attempt is labelled, not replaced with a fabricated state. Generated
rows undergo normal masking while evaluator references are raw reads; strict
mismatches involving masked cells remain mismatches, with the comparison
boundary explained. Several goldens use older designation/division/status
definitions; they were not rewritten to improve the score.

Verification evidence distinguishes focused contract tests, broader tests and
live runs. The baseline broader run uses an extracted HEAD snapshot with the
same local configuration and excludes the same three live PostgreSQL/HTTP
integration modules. Existing baseline failures remain visible; a failed broad
suite is never described as passing. See `NL_QUERY_PIPELINE.md`'s 2026-10-24
repair rationale and the artifact overview for measured results and limitations.

### Opt-in model-first table budget smoke (2026-10-29)

`RETRIEVAL_MODEL_FIRST_ENABLED=true` and `RETRIEVAL_TABLE_TOP_K=14` are an
opt-in policy, with the source defaults still off/12. The soft target is
configurable up to 32; 14 was used for this smoke run. Four ORBHRM development
cases were exercised through the compiled graph on the **ERA HR DB**
registration at `10.11.200.37`, with real tenant models and read-only Oracle
references. Calls were paced 15 seconds apart; the result judge was disabled
in the loaded local configuration. The experiment was process-local and made
no metadata or source-data edits. A focused unit test verifies model choices,
rule and graph dependencies, then RRF fill, including a required table beyond
the soft fourteen-table budget.

| Case | Current 12 | Model-first 14 | Interpretation |
| --- | --- | --- | --- |
| H04 leave entitlement | 16 rows | 16 rows | Both return the same names/entitlements; both output full leave codes while the reference uses short codes. |
| H16 current designation and leave balance | 4 rows | 4 rows | Both differ from the reference's designation and leave-code columns; this is not a retrieval win. |
| H21 approved leave per division | 16 groups | 25 groups on one run, 16 on a repeat | The reference has 25; the model alternated between the leave table's DV division and employee master's GR dimension. Improvement is unstable. |
| H08 late arrivals in 2023 | reference match | reference match | The new arm retained three model choices, four rule-required tables, two graph additions and five RRF fillers: fourteen final tables. |

Strict golden matching still fails H04 and H16 in both arms; H21's 25-group
run also fails because it returns division **names** where the reference
returns **codes**. Report these separately from changed group counts. The
sample is selected and too small to estimate an accuracy rate. A broader,
paired and repeated run must precede any default change; long contexts may
also exceed the critic's schema-context target. `eval.context_audit_live`
includes the new setting in its manifest when used for a later reproducible
trace; choose the ERA HR DB registration explicitly because the older
`HR Database` registration points to another listener.

The subsequent **15-case paired live check** used the first fifteen IDs in
the existing `selected_30.json` list after the user reduced the run size.
The control had already completed twenty cases when stopped; only the fixed
fifteen enter this comparison. Both arms returned SQL/results for 15/15.
Both used `openai/gpt-oss-120b` for generation, with the result judge off.
`eval.era_hr_benchmark` now provides `table_control_12` and
`table_model_first_14` arms; only the selection switch and soft target differ.
Calls were sequential, paced by fifteen seconds, with the harness's existing
operational retry policy. There was one full retry in the control (H29) and
two in the new arm (H43). Accepted mismatches were not regenerated for grading.

| Result on the same fifteen questions | Control 12 | Model-first 14 |
| --- | --- | --- |
| Existing automatic displayed-result comparator | 4/15 | 3/15 |
| Agent-reviewed core SQL result agreement | 8/15 | 10/15 |
| Core agreement after actual output masking | 7/15 | 8/15 |
| Core SQL agreement excluding the common empty reference H62 | 7/14 | 9/14 |
| Visible core agreement excluding H62 | 6/14 | 7/14 |

Core review projects onto the values actually requested, preserves associated
rows, accepts an equivalent complete date list, normalizes HHMM presentation,
and allows ranking ties when descending counts remain correct. It does not
change the reference SQL. Accepted SQL/reference re-execution establishes the
values for fourteen cases; the independent replay of the new H43 SQL times
out at the ordinary 150-second budget. Its completed benchmark output remains
a nonmatch, with no verified raw-match upgrade. Recorded visible-result
digests establish masking differences. H06
remains ambiguous: March contains two schedule versions, and both arms select
09:41 for March 1 while the reference chooses 09:11. Retaining that common
nonmatch makes these reference-agreement counts conservative, rather than an
absolute production-accuracy estimate. Review was not blinded or independent.

There were three SQL gains (H17, H47, H44) and one loss (H37), net two. H17/H47
correctly keep movement-without-punch days in absence counts, as the current
"Absent day" rule explicitly requires. H44 joins the schedule by each punch
day; the control incorrectly first restricts it to the January 1 schedule.
H37 introduces a direct effective-period join to weekend definitions: a live
cardinality probe finds 490 rows for 245 working dates, doubling 2028 hours to
4056. The critic passes this candidate. H29 still counts raw punches instead
of first punches per employee/day; its critic identifies this but stays
advisory. All fifteen datasource rules are applied even for the cutoff-only
question, because the final filler selection activates attendance rules.

Masking explains the extra gap between raw SQL and visible answers: H13's
requested numbers are masked in both arms; the new H41 also masks both
requested aggregates despite correct raw SQL. No authorization or masking
policy was bypassed in the application. The raw SQL comparison uses the
benchmark's independent read-only executor. Median final-attempt pipeline
time rises from 43.0s to 47.7s and median final table count falls from 17 to 14;
these medians exclude earlier full-run attempts. H43 takes 884s overall in the
new arm versus 134s in the control and still has wrong report measures.

This is a small directional gain, with exact paired p=0.625 for raw core
agreement (three gains, one loss). It is one sequential pass on exposed,
attendance-heavy development cases, with no statistical evidence of a broad
accuracy increase. Keep the opt-in default off while addressing join grain,
rule applicability and masking attribution. Minimal per-case records and
read-only comparison evidence are in
`artifacts/table-selection-pair-2026-10-29/`; no new presentation report was
generated.

### Targeted remediation validation (2026-10-29)

After the fifteen-case comparison, code changes add precise output lineage,
definition-aware rule selection in the existing reranker call, and a bounded
read-only Oracle calendar-duplication probe. No golden SQL or shared datasource
metadata was edited. The generation contract also preserves explicitly
requested times instead of substituting a datasource default.

The initial table-root-only rule narrowing completed H37 correctly but failed
H13 (summary-table source) and H41 (19:00 substituted for 18:30). Those failures
were retained as implementation findings. The final reranker receives a bounded
curated-rule catalogue, returns validated table names and rule keys in the same
call, and selected definitions can restore their required source tables under
the existing permissions/caps. Missing, invalid, truncated or legacy selections
retain conservative table-trigger rules. No rule-selector model call is added.

Final fresh compiled-graph runs used real tenant models on ERA HR DB, SQL
generation `openai/gpt-oss-120b`, model-first/14, fifteen-second pauses and the
loaded result-judge-off policy. These bypass HTTP/UI and use the benchmark's
unrestricted table scope without sensitive clearance. They are targeted
validation, not a repeat of the fifteen-case accuracy estimate:

| Case | Final observation |
| --- | --- |
| H13 late/absent days | Visible values 33 and 1 match; nine rules, fourteen tables; 91.2s. |
| H41 requested overtime thresholds | Visible values 174 and 18 match; seven rules, fourteen tables; 85.4s. |
| H37 scheduled hours | Visible 2028 matches; nine rules, fourteen tables; 35.2s. |
| H06 March cutoff | Completes in 22.3s with six general rules and no scoped rule selection; March 1 yields 09:41, while the ambiguous golden chooses the later 09:11 version. No accuracy-pass upgrade. |

No final run needed an execution retry. Separately, the exact stored H37
fanout SQL was passed to the real executor node: the bounded calendar probe
proved duplicate dates and returned regeneration feedback before the wrong
aggregate was executed. Known-correct SQL returned 2028. Actual governance
metadata confirms that stored H13/H41 aggregate lineage no longer includes
unrelated sensitive columns; direct/renamed sensitive values, unresolved
lineage and one-way saved-result masking remain covered by regressions.

The final focused suite has **473 passing tests**, covering rule selection,
permission/cap behavior, legacy/provider fallback, calendar proof/retry limits,
governance, CTE scopes, saved results, cache identity, generation retries and
critic evidence. The calendar probe recognizes a narrow Oracle literal-LEVEL
calendar path and samples at most 31 dates; an unavailable/negative probe does
not prove a query correct. Semantic rule selection can still be wrong, and
older response formats retain broader rules. Those limits remain explicit.
No new presentation artifacts were generated; existing diagnostic logging and
ordinary model usage accounting remain enabled by their loaded settings.

### Few-shot relevance gate (2026-10-30)

**Question.** Does the new few-shot relevance gate (`knowledge_base/few_shot.py`;
design in `NL_QUERY_PIPELINE.md`, "Few-shot relevance gate and curated
feedback") stop showing irrelevant examples without removing relevant ones?

**Method.** Read-only and LLM-free:
- **Questions:** the 77 held-out ORBHRM questions from
  `benchmark/2026-10-23/splits.jsonl` (dev 30, test 35, spare 12), plus the
  reported education question.
- **Examples:** the 30 curated examples on ERA HR DB, which were themselves
  drawn from the separate `few_shot` split.
- **Retrieval:** the selected tables and reranker picks recorded in
  `traces_baseline.jsonl` and `traces_TEST-final.jsonl`, so both arms see
  identical retrieval.
- **Embeddings:** the tenant's own embedding model.
- **Arms:** the real old function (git HEAD) and the real new one.
- **Relevance proxy:** an example counts as relevant when it reads a table,
  other than the `PYEMPMAS`/`PYCODMAS` hubs, that the question's reference SQL
  needs.

**Calibration (pairs, before final selection).** Of 358 question/example pairs
the old topic filter admitted, 107 were relevant and 251 irrelevant.
- Relevant pairs: similarity deciles 0.435 to 0.756.
- Irrelevant pairs: similarity deciles 0.310 to 0.594.
- The old topic filter already rejected 180 relevant pairs.

Neither signal alone separates the two groups: every floor applied on its own,
and the table anchor on its own, cost some questions a relevant example. A
conjunction rule (drop only if similarity < floor AND no shared non-hub table)
at floor 0.40 lost none. On dev, 0.45 already cost H29 one example, so 0.40 was
fixed on dev and then confirmed on test.

**Result (real functions).**

| | Before | After |
|---|---|---|
| Relevant examples shown | 73 | 73 |
| Irrelevant examples shown | 114 | 109 |
| Questions losing a relevant example | — | 0 |
| Education question | bonus example | none |

- 10 questions changed their example set.
- 4 of them filled a freed slot with the next-best candidate.

**Limits.**
- This is a selection measurement, not an accuracy one: the proxy says an
  example shares the needed tables, not that it helps.
- The traces date from 2026-10-23 retrieval. Current selections differ, but
  both arms saw the same ones.
- Showing examples schema-qualified is a prompt-text change that this replay
  does not measure.
- The reduction in irrelevant examples is modest by design: it is the most the
  gate removes without touching a relevant example.

**Paired live run (2026-11-01).** Evidence: `artifacts/fewshot-gate-pair-2026-11-01/`
(`summary.txt`, `analyze.py`, per-arm `examples.jsonl` and `run.log`,
`arm_difference.diff`, per-arm source hashes).

Setup:
- `eval.era_hr_benchmark` on the existing 30-case `selected_30.json`, 3 repeats
  per arm (180 pipelines), gap 15 s, the tenant's live models and metadata.
- **Control:** the working tree with HEAD's `knowledge_base/few_shot.py`,
  `example_selection.py` and `known_mistakes.py`. That is the pre-gate
  selection, unqualified example SQL and the old stop words; `few_shot` was
  patched only to accept and ignore `anchor_tables`.
- **Current:** the working tree as is, with the reviewed-feedback switch off
  and no reviews stored.
- Source hashes confirm the two trees differ only in those three files.
- The arms ran concurrently; the current arm's last ~13 trials ran alone after
  the control finished. The local `.env` had model-first table selection on
  (`RETRIEVAL_TABLE_TOP_K=14`) in both arms.

| Strict comparator (EXACT or EQUIVALENT) | Control | Current |
|---|---|---|
| All 90 paired trials | 37/90 (41.1%) | 42/90 (46.7%) |
| Excluding the H03-r2 pair (current reference query lost its Oracle connection, `DPY-4011`) | 36/89 | 42/89 |
| Per repeat (all trials) | 11 / 15 / 11 | 14 / 13 / 15 |

- **All 90 trials:** +5.56 points; case-clustered 95% interval [0.00, +11.11];
  6 cases better and 1 worse (H03, the reference failure); exact sign test
  p = 0.125.
- **Excluding the reference failure:** +6.74 points, interval
  [+2.25, +11.63], 6 cases better and 0 worse, p = 0.031.
- Median pipeline time 37.2 s versus 37.0 s; p90 89.0 s versus 97.8 s;
  full-pipeline reruns 3 versus 5.

**Reading.** No regression was observed. The gain cannot be attributed to the
gate:
- The few-shot block was the same set of examples in both arms for most
  cases. Its size differs by about 2%, which is the schema qualification.
- Example sets genuinely changed only for H36 and H40 (correct 3/3 in both
  arms), H38, and single repeats of H06 and H29.
- H45 had no few-shot block in either arm and an identical known-mistakes
  block, yet still moved 1 → 2. Movement of that size is run-to-run noise.

These are exposed development cases, not a held-out set. Grading is the
harness's automatic comparator, with no adjudication.

### Current context-assembly audit (2026-10-23)

`eval.context_audit_live` captures the current compiled graph against the live
`ERA HR DB` registration, with real tenant models and read-only Oracle queries.
It supplies reference SQL only to the evaluator, never to graph state. Twelve
employee/leave/attendance cases retain loaded runtime flags; E13–E15 explicitly
probe pruning or legacy grounding. These are selected diagnostics, not an
unbiased accuracy benchmark or an authenticated HTTP/UI test. Table scope is
unrestricted, with no sensitive-data clearance; query/chat history is not
inserted, but ordinary model-usage accounting and normal index maintenance can
run. No model responses, SQL faults or domain fixtures are substituted.

```powershell
# From api/. Choose a new output directory for a new audit.
.venv/Scripts/python.exe -X utf8 -m eval.context_audit_live --out ../artifacts/context-audit-live-2026-10-23 --pause 15
# Separate, labelled hierarchical-context probes; retain earlier attempts.
.venv/Scripts/python.exe -X utf8 -m eval.context_audit_live --out ../artifacts/context-audit-live-2026-10-23 --cases E13,E14,E15 --hierarchical-probes --rerun-completed --pause 15
# Offline rendering/packaging; no model or target calls.
.venv/Scripts/python.exe -X utf8 -m eval.context_audit_report --out ../artifacts/context-audit-live-2026-10-23 --zip
```

Each attempt saves actual model message roles/content and visible outputs,
embedding input texts/dimensions, component inputs/returns, node timings,
credential-free final state, reference results and strict result comparisons.
The renderer adds per-field stored-versus-rendered annotation audits, actual
pruner decisions, candidate/selected examples, confirmed findings, domain/rule
context, and per-attempt application logs including transformed executed SQL.
Candidate eligibility reconstruction is labelled offline; it does not invent
embedding ranks. An assembled critic prompt is distinguished from a prompt
actually transmitted to a model. Hidden reasoning and provider/SDK-internal
behavior are outside the trace.

Failed full-pipeline attempts remain beside reruns; completed result mismatches
are retained rather than rerun to obtain a desired score. A final analyzer plus
executor completion establishes pipeline availability, not SQL correctness or
successful semantic review. Explicit feature probes change process-local flags
only and must not be pooled with the natural-runtime cases. Reusing an output
folder resumes its cases, so use a fresh folder when changing datasource or
application source/configuration; consult the manifest and per-attempt settings.

The first live attempts exposed loaded configuration differences from source
defaults: pruning, hierarchical fusion, graph-first and selective context were
off, while integrated code-domain context was still populated independently of
the older grounding flag. Hard-path semantic review returned `skipped_error`
because its `get_chat(timeout=...)` call is incompatible with the current
factory signature. These are observed runtime findings, not repaired behavior.
See the generated audit's index, raw logs and exact configuration before drawing
conclusions about newer annotation injection or reviewer availability.

The retained audit completed all **18 live pipeline executions** across **15
HTML reports** (12 natural-runtime cases and three reports retaining both
feature-probe configurations). It captured 157 application chat requests with
157 terminal callbacks. Offline evidence checks found all 131 checked nonempty
schema/example/failure/dialect/rule/domain blocks in the corresponding actual
generation prompts; the snapshotted context-bearing metadata tables remained
unchanged. All executions reached the result analyzer, while reference
mismatches and critic `skipped_error` outcomes remain explicit. This validates
capture/assembly on this cohort, not the relevance or semantic truth of every
injected instruction. `verification.json` records the checks and the absence of
a connected browser for visual QA.

**Offline report readability update (2026-10-24).** The renderer now displays
decoded messages with their real roles, ordered prompt sections, individual
schema tables and example/finding cards. Exact UTF-8 message downloads and
SHA-256/character-range display maps preserve the original content; raw message
envelopes remain available separately. This re-render does not rerun models or
change captured application behavior. Selection diagnostics distinguish empty
candidate pools from exclusions and weak topical matches. In particular E11's
exact stored attendance-rate example was excluded because `_tables_in` counts
Oracle's built-in `DUAL` as an out-of-manifest table. The confirmed-finding
path's broad shared-table selection is separately visible. These runtime
retrieval issues are documented, not repaired by changing the HTML display.

Run from `api/` with the existing tenant configuration:

```powershell
.venv/Scripts/python.exe -X utf8 -m eval.prompt_trace_live --pause 20 --timeout 420
```

This diagnostic runner executes five sequential graph turns against the active
`HR Database`: a standalone late-arrival count, its April follow-up, a top-three
employee ranking, its February/top-two correction, and a Medical Leave
application-count probe. Follow-ups consume the actual preceding output, with
the same recap/SQL/routing projection as chat. Each turn includes real model
calls, target SQL execution, visualization and narrative stages, followed by an
independent read-only reference query. No chat/query-history rows are inserted;
normal model-usage accounting still runs. This is graph-level evaluation, not
an authenticated HTTP/UI test. Reference queries adapted from golden cases are
labelled; their execution is not a new curated-dataset approval.

The constructor callback records every application chat invocation reaching
the factory, including direct `ainvoke`/`astream` calls that intent-only
`model_request` diagnostics miss. Actual system/user/assistant message roles and
complete content, visible responses/errors, model identity and graph node are
written incrementally. Embedding calls record their input texts and returned
dimensions, without vector dumps. No client configuration, credentials or hidden
reasoning is exported. Provider-internal prompts and SDK-internal HTTP retries
are outside this application-message trace. SQL generation currently sends one
`HumanMessage`; its embedded instructions are not a separate system message.

Outputs go to timestamped `artifacts/live-prompt-trace-*` directories at the
repository root: one `E01.txt`–`E05.txt` per turn with the six review fields and
all captured calls, `model-calls.jsonl`, full diagnostics, configuration/source
hashes, results and a ZIP. Diagnostics use process-only text limits of two
million characters rather than the production 65,536-character bound.
The prompts may themselves contain business data supplied to narrative models;
this is deliberate full-context evidence for the requested review.

**Controlled coverage is explicit.** E01–E04 retain runtime feature settings.
E05 uses the existing Medical Leave glossary entry, an approved `LT` code
catalog, a harness-only code-only lookup association, and one invalid-column
injection after the first real SQL-model response. The real syntax validator
and graph retry then regenerate SQL. Both the untouched response and injected
SQL are retained. These fixtures are never persisted or presented as natural
model failures. This makes optional grounding/retry prompts inspectable when
the runtime grounding flag is off and stored relationships lack discriminator
rules. Compare the emitted configuration and actual component flags before
claiming which mechanisms ran. The runner does not cover every graph branch
(exports, schema browsing, saved-result DuckDB and public/authenticated surfaces
need their own probes).

**First live run (2026-10-15):** E01–E04 matched their independent reference
results. E03/E04 each exercised a natural semantic-review revision. The E05
controlled probe did not produce an accepted final query: its unqualified
invalid-column injection passed the conservative static checker and reached
Oracle (`ORA-00904`), exercising an execution retry. Later attempts were rejected
by the code-filter guard despite the injected prompt's catalog values. It
finished with `Could not reliably resolve the requested code values.` This is
evidence of prompt/metadata/validator disagreement under the labelled fixture,
not a natural model-failure rate or a successful grounding integration. The
complete run is `artifacts/live-prompt-trace-20261015T060853Z` at repository root.

## Independent Word-suite datasource-rules validation (2026-10-19)

`eval.independent_validation` is a paced ORBHRM diagnostic, using the existing
encrypted datasource registration and tenant model factory. It selects 28
questions from `eval_dataset/NL-SQL_Test_Suite_ORBHRM.docx`. The retained
extraction and case selection are in
[`artifacts/accuracy-validation-2026-10-19`](../../artifacts/accuracy-validation-2026-10-19/).
The Word text is evidence, not authority to execute writes: every reference
passes the application's read-only SQL validation before target execution.

The two conditions are the **same current code and repaired relationships**,
with frozen datasource notes enabled or removed inside the process. This
isolates the incremental prose contribution; it is not a rollback of the
complete change package. No shared dialect row is toggled, and no chat/query
history is inserted. This runs the compiled graph, not authenticated HTTP/UI,
permission-matrix or conversational-follow-up tests.

The retained experiment finished all 56 original graph runs on October 19.
Its original source snapshot and hashes remain in the artifact folder. On
October 21, only this diagnostic's independent executor was repaired: native
references are normalized for Oracle, while captured candidate SQL is passed
unchanged. Q27's original normalization failure is transparently reconciled
using a successful exact-SQL recheck, without overwriting raw trial evidence.
Preparation now also refuses to overwrite a folder with existing trials.

The current harness therefore intentionally differs from the old frozen
manifest. From `api/`, prepare a new output directory for another experiment:

```powershell
$validationOut = '../artifacts/accuracy-validation-new'
if (Test-Path -LiteralPath $validationOut) { throw 'Choose a new output directory' }
New-Item -ItemType Directory -Path $validationOut | Out-Null
Copy-Item -LiteralPath '../artifacts/accuracy-validation-2026-10-19/document-cases.json' -Destination "$validationOut/document-cases.json"
.venv/Scripts/python.exe -X utf8 -m eval.independent_validation prepare --out $validationOut
.venv/Scripts/python.exe -X utf8 -m eval.independent_validation run --out $validationOut --pause 15
```

The output folder must already contain `manifest.json` and
`prepared-cases.json`. `prepare` requires the extracted `document-cases.json`;
use a new `--out` directory for a new experiment rather than overwriting the
retained evidence. Preparation executes references and seven explicit
interpretation alternatives before any candidate model calls. Source hashes
must match at run startup; a code change requires a new prepared experiment.
`--cases Q21 --repeat 2` adds repeat 2 for both conditions while retaining
repeat 1. Replays are not substituted into the primary score.

There is a 15-second pause before every graph invocation; the default deadline
is 600 seconds per turn. Requests are sequential. Actual application chat
messages, roles, visible responses/errors, purpose/model attribution and
diagnostics are written incrementally. Hidden reasoning, provider-internal
prompts, SDK-internal HTTP retries and embedding calls are outside this chat
trace. Target SQL is independently re-executed for result comparison, so this
is not a throughput/load benchmark. Prompt/result artifacts contain business
data and are intended as the requested local review evidence.

The retained analyzer/report builder requires the API environment but performs
no model or target calls. From the repository root:

```powershell
api/.venv/Scripts/python.exe -X utf8 artifacts/accuracy-validation-2026-10-19/build_report.py
```

`report.html` links one readable trace per graph run, including complete SQL
context before generation, system-role presence/absence, all retries, selected
and reference tables. `summary.json` preserves project-matcher scores alongside
an independent full-reference-value matcher, predeclared alternative-reference
scores, provider-failure exclusions, reviewer-response availability and replay
outcomes. Column-subset acceptance is diagnostic, not proof that all requested
values were returned. Empty results and disputed business definitions still
require manual review. See `manual-review.json`, `source-review.txt` and
`assessment.txt` for those qualifications; a raw reference-match rate must not
be called a business-approved production accuracy estimate.

**Final evidence:** both conditions match 7/28 original references, and both
match 8/28 predeclared interpretation alternatives. The exact paired p-value
is 1.0; this small, partly disputed regression sample does not establish either
a broad accuracy gain or equivalence. Current rules improve some specific
behaviors (notably Q09/Q16/Q32), while company identity, output contracts and
reviewer consistency remain unresolved. Two questions were replaced before
model calls because the application's Oracle quoting path breaks `LEVEL`.
Seven selected questions overlap eligible history examples. The report retains
those limitations rather than treating reference matching as business truth.

On October 21, source/model/relationship/note checks still matched the original
setup before the evaluator fix, but the Oracle listener reported service
`orbhrm` unregistered (`DPY-6001` / `ORA-12514`). No delayed model replay was
started. Availability failures are recorded separately and do not replace any
October 19 score. See `availability-and-replay-status.json`,
`primary-completion.json`, and the readable `report.html` in the artifact folder.

### Follow-up retrieval audit (2026-10-21)

From `api/` (application imports require the API `.env`):

```powershell
.venv/Scripts/python.exe -X utf8 ../artifacts/accuracy-validation-2026-10-19/audit_retrieval.py
```

Consumes saved `model-calls.jsonl`, trial records and the read-only current
`retrieval-metadata-inventory.json`; it makes no model or Oracle calls and does
not change feedback or examples. Outputs `retrieval-audit.json` and
`retrieval-review.txt`. The current metadata inventory is not a per-call
historical snapshot; saved prompts are the direct evidence of injected blocks.

The audit confirms identical updated retrieval blocks across all 28 original
pairs. It also finds a false table-reference match in Oracle EXTRACT expressions
(four of nine unique verified questions), nine empty few-shot blocks, and 15
blocks containing lookup examples without current company-999 scope. Known
mistake LIMIT-before-filter ordering and generic employee-token overlap remain
unresolved. The 21 helper tests pass but do not verify those end-to-end selection
properties. These are proposed runtime repairs, not additional live accuracy
results or production changes. See the matching section in `NL_QUERY_PIPELINE.md`.
