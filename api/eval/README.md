# E1 — NL→SQL Evaluation Harness

Execution-match eval harness for the InsightX NL→SQL pipeline. This is the
measurement foundation for the accuracy program: **no accuracy claim in this
project is valid unless it is a before/after delta against a scorecard produced
by this harness.**

---

## 1. Execution-match definition (normative)

This section is the specification. It was written **before** the scorer was
implemented (required by the implementation spec §5) so the semantics are a
deliberate decision rather than an artifact of the code.

A case **passes** when the *generated* SQL, executed against the same datasource
as the *golden* SQL, produces a result that satisfies all of the following.

### 1.1 Column comparison — by value, not by name

Column **names/aliases are ignored entirely.** The model routinely renames
(`districtName` → `district_name`) and Oracle upper-cases unquoted identifiers,
so name matching produces false negatives with no semantic meaning.

Instead each result set is reduced to a set of **column value-vectors** (the
ordered sequence of that column's values across all rows). A case passes when

    every golden column's value-vector is present in the generated result

i.e. golden columns ⊆ generated columns, matched greedily and injectively (one
generated column may satisfy at most one golden column).

**Extra generated columns are tolerated.** This is deliberate and matches how
the human baseline was graded: `SQL Accuracy.md` Prompt 04 was graded PASS while
returning `applicant_id` in addition to the golden's two columns.

### 1.2 Row comparison — multiset, order-insensitive by default

Rows are compared as a **multiset** (bag), so duplicate rows must appear the
same number of times, but ordering is not significant by default.

Two metrics are computed and both are reported:

| Metric | Ordering | Role |
| --- | --- | --- |
| `match_unordered` | ignored | **headline metric**, drives the CI gate |
| `match_ordered` | significant when the golden SQL has a top-level `ORDER BY` | reported as a diagnostic |

**Why unordered is the headline.** The implementation spec proposed
order-sensitivity whenever the golden has an `ORDER BY`. Empirically that
contradicts the human baseline this harness must reproduce: `SQL Accuracy.md`
Prompt 09 orders by `earliest` in the golden and by `districtName` in the
generated SQL, and was still graded PASS; Prompt 01 differs the same way. The
human grader treated ordering as presentational, not semantic. We therefore
report both numbers rather than silently picking one, and gate on the one that
reflects the graded baseline.

### 1.3 Value normalization

Applied to every cell before comparison:

- `Decimal` → `float`; `int` that is integral-valued compares equal to the
  equivalent `float` (Oracle returns `NUMBER` inconsistently).
- `datetime` / `date` → ISO-8601 string, microseconds truncated to milliseconds.
- `str` → stripped of leading/trailing whitespace. Comparison is
  **case-sensitive** (a wrong-case status code is a real defect).
- `bytes` → hex string.
- Everything else → `str()`.

### 1.4 Float tolerance

Numeric values compare equal within `rel_tol = 1e-6`, `abs_tol = 1e-9`
(`math.isclose`). This absorbs `ROUND()`/division differences between two
semantically identical queries without masking real arithmetic errors.

### 1.5 NULL handling

`NULL == NULL` evaluates **true** for comparison purposes. SQL's three-valued
logic governs query execution, not result-set equality — two result sets with a
NULL in the same position are identical result sets.

### 1.6 Failure taxonomy

Every non-passing case is classified, so scorecards attribute error to a
pipeline stage rather than reporting an undifferentiated failure count:

| Outcome | Meaning |
| --- | --- |
| `PASS` | matched per §1.1–1.5 |
| `FAIL_ROWS` | executed and structurally wide enough, but values differ (includes the case where a golden column's value-vector is absent despite sufficient column count) |
| `FAIL_COLUMNS` | **structural** deficiency only: the generated result returned *fewer* columns than the golden |
| `FAIL_EXEC` | generated SQL raised a database error |
| `FAIL_NO_SQL` | pipeline produced no SQL at all |
| `ERROR_GOLDEN` | the **golden** SQL itself failed to execute (harness/data defect, not a model failure — excluded from the denominator) |

---

## 1.7 Pinned baseline configuration

Every scorecard is only comparable to another produced under the SAME model
configuration. The pipeline is non-deterministic even at `temperature=0`
(cloud provider routing), and swapping the generation model changes results far
more than any pipeline change we make — a measurement taken under a different
model is not a measurement of our work.

**Reference configuration (as of 2026-08-14):**

| Purpose | Model |
| --- | --- |
| SQL generation | `z-ai/glm-5.2` (OpenRouter) |
| Narrative / critic | OpenRouter, per tenant config |
| Embeddings | `snowflake-arctic-embed2` (local Ollama, dim-locked) |

The runner records the model actually used in each scorecard. **If the model
line differs between two runs, the delta between them is meaningless** —
re-baseline before drawing any conclusion. An earlier measurement was
invalidated exactly this way when the tenant config changed from
`gpt-oss-120b` to `glm-5.2` mid-run.

## 1.8 ⚠ Measurement variance — read before interpreting any delta

Two `--repeat 3` runs of **identical code** measured **75.86%** and **68.97%**
ninety minutes apart. The observed run-to-run spread is at least **±7 points**,
which is larger than any single change measured in this project.

**Do not report a delta under ~7 points as a result.** Three conclusions were
drawn and published before this was discovered, and none survived replication —
see `eval/VARIANCE.md` for the full account, the causes (cloud provider routing,
retry-path divergence, a shifting few-shot pool), and what would be needed to
resolve smaller effects.

"Zero regressions" remains a meaningful claim; a small accuracy gain does not.

## 2. Golden set composition

Source: `SQL Accuracy.md` (graded outcomes + golden SQL) and
`TRAINING DATA (1).docx` (canonical question/SQL pairs). 30 cases against the
EKYC Oracle datasource.

The spec requires three components; all three are present:

1. **Known failures** (`baseline_grade == "FAIL"`) — P02, P10, P13, P24, P27,
   tagged `known-failure`. These are *diagnostic inputs*, never the target.
2. **Stratified coverage** by category:

   | Category | Count | Cases |
   | --- | --- | --- |
   | `simple` | 6 | P03, P13, P15, P18, P26, P29 |
   | `join` | 10 | P06–P10, P16, P20, P22, P27, P28 |
   | `nested` | 8 | P04, P11, P12, P17, P21, P23, P25, P30 |
   | `analytical` | 6 | P01, P02, P05, P14, P19, P24 |

3. **Regression guard** — the 24 cases graded PASS at baseline. Any of these
   regressing is a blocking CI failure.

### Known limitations (stated, not hidden)

- **Single datasource.** The spec asks for stratification across every
  available datasource; only EKYC has a graded golden set today. The harness is
  datasource-agnostic (cases carry `datasource_id`), so adding HR/AI DB is
  additive. **Until then, all scorecards are EKYC-only and must be read as such.**
- **P21 is `N/A`** in the baseline (golden returns 0 rows, making the match
  vacuous). It is retained in the set but excluded from the accuracy denominator.
- **The 82.75% baseline is not reproducible by definition.** It was a human
  semantic judgment; this harness is deterministic. The harness's own baseline
  number is the reference point going forward, and per-case divergence from the
  human grade is reported explicitly by `runner.py`.

### Contamination check

The 30 eval questions were diffed against the 100 few-shot examples in
`scripts/seed_golden_examples.py`: **0 verbatim overlaps**, 1 near-duplicate
(P03, similarity 0.81). P03 is tagged `near-dup-fewshot` and must be excluded
from any tuning split used to fit a parameter (spec §7.3).

---

## 3. Usage

```bash
# Baseline scorecard against the current, unmodified pipeline
.venv/Scripts/python.exe -m eval.runner --baseline

# Re-run and compare against the stored baseline
.venv/Scripts/python.exe -m eval.runner --compare

# A single case, verbose (debugging)
.venv/Scripts/python.exe -m eval.runner --case P24 -v
```

Scorecards are written to `eval/results/` as timestamped JSON plus a Markdown
summary broken out by category and by datasource.

**The harness only ever issues read-only SELECTs** against the target
datasource — it executes the golden SQL and the generated SQL, nothing else. It
does **not** write `nl_query_history` rows (it invokes the compiled graph
directly rather than `service.run_query`), so evaluating does not pollute
production history or the few-shot feedback loop.
