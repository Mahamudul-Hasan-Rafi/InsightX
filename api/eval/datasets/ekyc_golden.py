"""
eval/datasets/ekyc_golden.py
─────────────────────────────
The EKYC golden set — 30 (question, verified SQL) pairs with the grade each
received in the human baseline (`SQL Accuracy.md`, 82.75% = 24/29).

SOURCES (both read verbatim; neither is paraphrased here)
  - `TRAINING DATA (1).docx` — canonical question + golden SQL pairs.
  - `SQL Accuracy.md`        — the graded run: PASS/FAIL per prompt, plus the
                               golden SQL actually used for grading.

Where the two disagree on the golden SQL (P05 and P14 carry a
`FETCH FIRST 20 ROWS ONLY` in the .docx but not in the graded run — the graded
run reports 115 and 266 rows respectively, i.e. unfetched), the **graded run's**
version is used, because that is the SQL the baseline percentage was actually
computed against.

`baseline_grade` is recorded ONLY so the harness can report where its
deterministic scorer diverges from the human judgment (see README §2). It is
never an input to scoring — a case's outcome is computed purely by executing
both queries. Nothing in the pipeline may branch on it (spec §7.4).

GOLDEN-SET AMENDMENT (2026-08-14) — three questions were UNDERSPECIFIED
──────────────────────────────────────────────────────────────────────
P05, P24 and P30 shipped with golden SQL containing constraints the QUESTION
never stated — `FETCH FIRST 30/15 ROWS ONLY` and `WHERE monthlyIncome IS NOT
NULL`. Nothing in those questions asked for a row limit or a null filter, so the
cases were unpassable by construction: matching them required guessing an
unstated number. Measured, they cost ~10 accuracy points that no amount of
retrieval, enrichment or critic work could ever recover.

The fix amends the QUESTION to state the constraint, NOT the golden SQL. The
alternative — deleting the constraint from golden so it matches whatever the
model happens to emit — would be fitting the test to the implementation and
would delete real coverage. Stated constraints keep these cases testing
something valuable: whether the model honours an explicit limit/filter it was
given, which is exactly the defect class the semantic critic hunts (LIMITS).

Amended cases carry the `golden-constraint-amended` tag so the change is
auditable and so any scorecard comparison spanning the amendment can be
identified as non-comparable.

Categories (stratification axis, see README §2):
  simple     — single table, no join, straightforward aggregation
  join       — one or more joins, no window function or subquery
  nested     — scalar subquery / EXISTS / derived table
  analytical — window function (RANK, ROW_NUMBER, SUM OVER, ...)
"""

from __future__ import annotations

# The EKYC datasource + schema every case below targets. Taken from the
# baseline run's own logs in `SQL Accuracy.md`
# (".../nl-query/713582a3-426f-40d9-b849-6dd53296fd30/suggestions?schema_name=EKYC").
#
# Overridable via environment: a backup-restore re-registers the datasource
# under a NEW UUID (CLAUDE.local.md §1a), after which this constant no longer
# resolves and every run aborts with "Data source ... not found". Set
# EVAL_EKYC_DATASOURCE_ID rather than editing the constant, so the recorded
# baseline's provenance stays intact.
import os  # noqa: E402

EKYC_DATASOURCE_ID = os.environ.get("EVAL_EKYC_DATASOURCE_ID", "713582a3-426f-40d9-b849-6dd53296fd30")
EKYC_SCHEMA        = os.environ.get("EVAL_EKYC_SCHEMA", "EKYC")
EKYC_TENANT        = os.environ.get("EVAL_EKYC_TENANT", "InsightX")
# The REGISTERED datasource name (datasources.name), not the schema — used by
# runner.py's _resolve_datasource_id() to find the live id by name rather than
# trust this file's possibly-stale EKYC_DATASOURCE_ID after exactly the
# backup-restore re-registration the comment above describes. A wrong guess
# here is harmless: the resolver falls back to EKYC_DATASOURCE_ID when no row
# matches, i.e. today's existing behaviour.
EKYC_DATASOURCE_NAME = os.environ.get("EVAL_EKYC_DATASOURCE_NAME", "EKYC")


# Each case:
#   id             — stable identifier, used by --case and in scorecards
#   question       — the natural-language input given to the pipeline
#   golden_sql     — verified-correct SQL, executed to produce expected results
#   category       — simple | join | nested | analytical
#   baseline_grade — PASS | FAIL | NA  (human grade; reporting only)
#   tags           — free-form; `known-failure` and `near-dup-fewshot` are
#                    consumed by the runner (tuning-split exclusion, §7.3)
GOLDEN_CASES: list[dict] = [
    {
        "id": "P01",
        "question": "Show me each district along with the number of applicants and rank them by applicant count using a window function.",
        "golden_sql": 'SELECT d."districtName", COUNT(a."id") AS applicant_count, RANK() OVER (ORDER BY COUNT(a."id") DESC) AS rnk FROM EKYC."applicant" a JOIN EKYC."applicant_address" addr ON a."presentAddressId" = addr."id" JOIN EKYC."district" d ON addr."districtCode" = d."districtCode" GROUP BY d."districtName" ORDER BY rnk',
        "category": "analytical",
        "baseline_grade": "PASS",
        "tags": ["window", "join"],
    },
    {
        "id": "P02",
        "question": "For each branch, show the running total of accounts ordered by branch code.",
        "golden_sql": 'SELECT "branchOrAgentPointCode", COUNT(*) AS account_count, SUM(COUNT(*)) OVER (ORDER BY "branchOrAgentPointCode") AS running_total FROM EKYC."account" GROUP BY "branchOrAgentPointCode" ORDER BY "branchOrAgentPointCode"',
        "category": "analytical",
        "baseline_grade": "FAIL",
        # Baseline failure mechanism: model joined loan_branch (not required) and
        # added an unrequested status='A' filter, shrinking the row set.
        "tags": ["window", "known-failure", "spurious-status-filter", "unneeded-join"],
    },
    {
        "id": "P03",
        "question": "How many accounts were opened in the last 90 days?",
        "golden_sql": 'SELECT COUNT(*) AS recent_accounts FROM EKYC."account" WHERE "createDate" >= SYSDATE - 90',
        "category": "simple",
        "baseline_grade": "PASS",
        # 0.81 similarity to a seeded few-shot example — excluded from tuning splits.
        "tags": ["date-filter", "near-dup-fewshot"],
    },
    {
        "id": "P04",
        "question": "Show me applicants whose risk score is in the top 10 percent.",
        "golden_sql": 'SELECT a."name", rg."score" FROM EKYC."applicant" a JOIN EKYC."risk_grading" rg ON a."riskGradingId" = rg."id" WHERE rg."score" >= (SELECT PERCENTILE_CONT(0.9) WITHIN GROUP (ORDER BY "score") FROM EKYC."risk_grading") ORDER BY rg."score" DESC',
        "category": "nested",
        "baseline_grade": "PASS",
        "tags": ["subquery", "join", "extra-columns-tolerated"],
    },
    {
        "id": "P05",
        "question": "For each applicant who has a recorded monthly income, show their name and the rank of their monthly income within their profession.",
        "golden_sql": 'SELECT a."name", a."profession", a."monthlyIncome", RANK() OVER (PARTITION BY a."profession" ORDER BY a."monthlyIncome" DESC) AS income_rank FROM EKYC."applicant" a WHERE a."monthlyIncome" IS NOT NULL ORDER BY a."profession", income_rank',
        "category": "analytical",
        "baseline_grade": "PASS",
        # NOTE: graded PASS despite the generated SQL returning only 2 of the 4
        # golden columns. A deterministic column-subset scorer will mark this
        # FAIL_COLUMNS — an expected, documented divergence (README §2).
        "tags": ["golden-constraint-amended", "window", "partition", "grade-divergence-expected"],
    },
    {
        "id": "P06",
        "question": "List branches that have zero pending applicants.",
        "golden_sql": 'SELECT acc."branchOrAgentPointCode" FROM EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" GROUP BY acc."branchOrAgentPointCode" HAVING SUM(CASE WHEN a."verificationStatus" = \'P\' THEN 1 ELSE 0 END) = 0',
        "category": "join",
        "baseline_grade": "PASS",
        "tags": ["having", "case-agg"],
    },
    {
        "id": "P07",
        "question": "Show me the difference between max and min risk score for each product type.",
        "golden_sql": 'SELECT acc."productType", MAX(rg."score") - MIN(rg."score") AS score_range FROM EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" JOIN EKYC."risk_grading" rg ON a."riskGradingId" = rg."id" GROUP BY acc."productType"',
        "category": "join",
        "baseline_grade": "PASS",
        "tags": ["multi-join", "aggregate"],
    },
    {
        "id": "P08",
        "question": "Count how many applicants have a nominee whose share percentage is exactly 100.",
        "golden_sql": 'SELECT COUNT(DISTINCT a."id") AS applicant_count FROM EKYC."applicant" a JOIN EKYC."nominee" n ON n."applicantId" = a."id" WHERE n."percentage" = 100',
        "category": "join",
        "baseline_grade": "PASS",
        "tags": ["count-distinct"],
    },
    {
        "id": "P09",
        "question": "For each district, show the earliest and latest account creation date.",
        "golden_sql": 'SELECT d."districtName", MIN(acc."createDate") AS earliest, MAX(acc."createDate") AS latest FROM EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" JOIN EKYC."applicant_address" addr ON a."presentAddressId" = addr."id" JOIN EKYC."district" d ON addr."districtCode" = d."districtCode" GROUP BY d."districtName" ORDER BY earliest',
        "category": "join",
        "baseline_grade": "PASS",
        # Graded PASS with a different ORDER BY than the golden — the empirical
        # basis for making the unordered metric the headline (README §1.2).
        "tags": ["multi-join", "dates", "order-differs"],
    },
    {
        "id": "P10",
        "question": "Show me the number of distinct professions represented in each division.",
        "golden_sql": 'SELECT dv."divisionName", COUNT(DISTINCT a."profession") AS profession_count FROM EKYC."applicant" a JOIN EKYC."applicant_address" addr ON a."presentAddressId" = addr."id" JOIN EKYC."division" dv ON addr."divisionCode" = dv."divisionCode" GROUP BY dv."divisionName" ORDER BY profession_count DESC',
        "category": "join",
        "baseline_grade": "FAIL",
        # Baseline failure mechanism: `applicant` was never retrieved by
        # table_selector, so the model emitted a CROSS JOIN of division x
        # profession. Retrieval miss (R1/R2) + Cartesian product (V1).
        "tags": ["known-failure", "retrieval-miss", "cross-join", "spurious-status-filter"],
    },
    {
        "id": "P11",
        "question": "List the products that have never had an account opened against them.",
        "golden_sql": 'SELECT p."name" AS product_name FROM EKYC."product" p WHERE NOT EXISTS (SELECT 1 FROM EKYC."account" acc WHERE acc."productCode" = p."code")',
        "category": "nested",
        "baseline_grade": "PASS",
        "tags": ["not-exists", "zero-rows"],
    },
    {
        "id": "P12",
        "question": "Show me the total maturity amount and its percentage of the overall total for each product type.",
        "golden_sql": 'SELECT "productType", SUM("transactionOrMaturityAmount") AS total_amount, ROUND(SUM("transactionOrMaturityAmount") * 100.0 / (SELECT SUM("transactionOrMaturityAmount") FROM EKYC."account"), 2) AS pct_of_total FROM EKYC."account" GROUP BY "productType"',
        "category": "nested",
        "baseline_grade": "PASS",
        "tags": ["scalar-subquery", "float-tolerance"],
    },
    {
        "id": "P13",
        "question": "For each verification log status, show the average execution time and how many logs exceeded 1 second.",
        "golden_sql": 'SELECT "status", ROUND(AVG("executionTime"), 3) AS avg_time, SUM(CASE WHEN "executionTime" > 1 THEN 1 ELSE 0 END) AS over_one_sec FROM EKYC."verification_log" GROUP BY "status"',
        "category": "simple",
        "baseline_grade": "FAIL",
        # Baseline failure mechanism: model used `> 1000`, assuming milliseconds.
        # The column's UNIT is seconds. Column *type* metadata (B3) does not
        # encode units — B3 alone will not fix this case.
        "tags": ["known-failure", "unit-semantics", "not-fixed-by-B3"],
    },
    {
        "id": "P14",
        "question": "Show applicants along with a running count of applicants ordered by their create date within each branch.",
        "golden_sql": 'SELECT acc."branchOrAgentPointCode", a."name", a."createDate", ROW_NUMBER() OVER (PARTITION BY acc."branchOrAgentPointCode" ORDER BY a."createDate") AS seq_no FROM EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" ORDER BY acc."branchOrAgentPointCode", seq_no',
        "category": "analytical",
        "baseline_grade": "PASS",
        "tags": ["window", "partition", "join"],
    },
    {
        "id": "P15",
        "question": "How many applicants have a monthly income between 20000 and 50000?",
        "golden_sql": 'SELECT COUNT(*) AS applicant_count FROM EKYC."applicant" WHERE "monthlyIncome" BETWEEN 20000 AND 50000',
        "category": "simple",
        "baseline_grade": "PASS",
        "tags": ["range-filter"],
    },
    {
        "id": "P16",
        "question": "Show me the number of nominees per applicant, only for applicants with more than 2 nominees, along with the applicant's district.",
        "golden_sql": 'SELECT a."name", d."districtName", COUNT(n."id") AS nominee_count FROM EKYC."applicant" a JOIN EKYC."nominee" n ON n."applicantId" = a."id" JOIN EKYC."applicant_address" addr ON a."presentAddressId" = addr."id" JOIN EKYC."district" d ON addr."districtCode" = d."districtCode" GROUP BY a."name", d."districtName" HAVING COUNT(n."id") > 2 ORDER BY nominee_count DESC',
        "category": "join",
        "baseline_grade": "PASS",
        "tags": ["multi-join", "having"],
    },
    {
        "id": "P17",
        "question": "Compare each branch's average risk score against the overall average risk score.",
        "golden_sql": 'SELECT acc."branchOrAgentPointCode", ROUND(AVG(rg."score"), 2) AS branch_avg, (SELECT ROUND(AVG("score"), 2) FROM EKYC."risk_grading") AS overall_avg FROM EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" JOIN EKYC."risk_grading" rg ON a."riskGradingId" = rg."id" GROUP BY acc."branchOrAgentPointCode" ORDER BY branch_avg DESC',
        "category": "nested",
        "baseline_grade": "PASS",
        # Passed only after an execution-retry (first attempt: ORA-00979).
        "tags": ["scalar-subquery", "needed-exec-retry"],
    },
    {
        "id": "P18",
        "question": "Show me the applicant count for each combination of gender and marital status.",
        "golden_sql": 'SELECT "gender", "maritalStatus", COUNT(*) AS applicant_count FROM EKYC."applicant" GROUP BY "gender", "maritalStatus" ORDER BY applicant_count DESC',
        "category": "simple",
        "baseline_grade": "PASS",
        "tags": ["multi-group-by"],
    },
    {
        "id": "P19",
        "question": "For each month, show the number of accounts opened and the cumulative total to date.",
        "golden_sql": 'SELECT TO_CHAR("createDate",\'YYYY-MM\') AS month, COUNT(*) AS account_count, SUM(COUNT(*)) OVER (ORDER BY TO_CHAR("createDate",\'YYYY-MM\')) AS cumulative_total FROM EKYC."account" GROUP BY TO_CHAR("createDate",\'YYYY-MM\') ORDER BY month',
        "category": "analytical",
        "baseline_grade": "PASS",
        "tags": ["window", "date-bucket"],
    },
    {
        "id": "P20",
        "question": "List the 10 most recently created applicants along with their account status.",
        "golden_sql": 'SELECT a."name", a."createDate", acc."status" FROM EKYC."applicant" a JOIN EKYC."account" acc ON a."accountId" = acc."id" ORDER BY a."createDate" DESC FETCH FIRST 10 ROWS ONLY',
        "category": "join",
        "baseline_grade": "PASS",
        "tags": ["limit", "join"],
    },
    {
        "id": "P21",
        "question": "Show me applicants who do not have any nominee added.",
        "golden_sql": 'SELECT a."name" FROM EKYC."applicant" a WHERE NOT EXISTS (SELECT 1 FROM EKYC."nominee" n WHERE n."applicantId" = a."id") FETCH FIRST 20 ROWS ONLY',
        "category": "nested",
        # Golden returns 0 rows, so any empty result matches vacuously.
        # Excluded from the accuracy denominator (README §2).
        "baseline_grade": "NA",
        "tags": ["not-exists", "zero-rows", "excluded-from-denominator"],
    },
    {
        "id": "P22",
        "question": "For each district, show applicant count only where more than 5 applicants live there.",
        "golden_sql": 'SELECT d."districtName", COUNT(a."id") AS applicant_count FROM EKYC."applicant" a JOIN EKYC."applicant_address" addr ON a."presentAddressId" = addr."id" JOIN EKYC."district" d ON addr."districtCode" = d."districtCode" GROUP BY d."districtName" HAVING COUNT(a."id") > 5 ORDER BY applicant_count DESC',
        "category": "join",
        "baseline_grade": "PASS",
        # Generated SQL carried a spurious status='A' filter that happened not to
        # change the result — evidence the mechanism is systemic, not incidental.
        "tags": ["having", "spurious-status-filter-benign"],
    },
    {
        "id": "P23",
        "question": "Show the total FATCA records and what percentage of applicants have a FATCA record.",
        "golden_sql": 'SELECT (SELECT COUNT(*) FROM EKYC."fatca") AS total_fatca, ROUND((SELECT COUNT(*) FROM EKYC."fatca") * 100.0 / (SELECT COUNT(*) FROM EKYC."applicant"), 2) AS pct_of_applicants FROM DUAL',
        "category": "nested",
        "baseline_grade": "PASS",
        "tags": ["scalar-subquery", "dual"],
    },
    {
        "id": "P24",
        "question": "For each profession, show applicants count and rank professions within each division by count. Show only the first 30 rows.",
        "golden_sql": 'SELECT dv."divisionName", a."profession", COUNT(*) AS applicant_count, RANK() OVER (PARTITION BY dv."divisionName" ORDER BY COUNT(*) DESC) AS rnk FROM EKYC."applicant" a JOIN EKYC."applicant_address" addr ON a."presentAddressId" = addr."id" JOIN EKYC."division" dv ON addr."divisionCode" = dv."divisionCode" GROUP BY dv."divisionName", a."profession" ORDER BY dv."divisionName", rnk FETCH FIRST 30 ROWS ONLY',
        "category": "analytical",
        "baseline_grade": "FAIL",
        # Baseline failure mechanism: joined the `profession` lookup and grouped
        # by p."displayName" instead of the raw a."profession" code, plus two
        # spurious status='A' filters, plus the missing FETCH FIRST 30.
        "tags": ["golden-constraint-amended", "known-failure", "window", "spurious-status-filter", "wrong-grain", "unneeded-join"],
    },
    {
        "id": "P25",
        "question": "Show me accounts with a maturity amount more than double the average maturity amount.",
        "golden_sql": 'SELECT "branchOrAgentPointCode", "transactionOrMaturityAmount" FROM EKYC."account" WHERE "transactionOrMaturityAmount" > 2 * (SELECT AVG("transactionOrMaturityAmount") FROM EKYC."account") ORDER BY "transactionOrMaturityAmount" DESC',
        "category": "nested",
        "baseline_grade": "PASS",
        "tags": ["scalar-subquery"],
    },
    {
        "id": "P26",
        "question": "Count applicants grouped by verification status and verification type together.",
        "golden_sql": 'SELECT "verificationStatus", "verificationType", COUNT(*) AS applicant_count FROM EKYC."applicant" GROUP BY "verificationStatus", "verificationType" ORDER BY applicant_count DESC',
        "category": "simple",
        "baseline_grade": "PASS",
        "tags": ["multi-group-by"],
    },
    {
        "id": "P27",
        "question": "For each upazila, show how many unions it has, only for upazilas with more than 3 unions.",
        "golden_sql": 'SELECT u."upazilaCode", COUNT(un."id") AS union_count FROM EKYC."upazila" u JOIN EKYC."union" un ON un."upazilaCode" = u."upazilaCode" GROUP BY u."upazilaCode" HAVING COUNT(un."id") > 3 ORDER BY union_count DESC',
        "category": "join",
        "baseline_grade": "FAIL",
        # Baseline failure mechanism: two spurious status='A' filters, plus
        # grouping by (upazilaCode, upazilaName) instead of upazilaCode alone.
        "tags": ["known-failure", "having", "spurious-status-filter", "wrong-grain"],
    },
    {
        "id": "P28",
        "question": "Show me the average number of days between account creation and the applicant's create date, per branch.",
        "golden_sql": 'SELECT acc."branchOrAgentPointCode", ROUND(AVG(EXTRACT(DAY FROM (a."createDate" - acc."createDate"))), 2) AS avg_day_diff FROM EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" GROUP BY acc."branchOrAgentPointCode" ORDER BY avg_day_diff DESC',
        "category": "join",
        "baseline_grade": "PASS",
        # Passed only after an execution-retry (first attempt: ORA-00932,
        # INTERVAL DAY TO SECOND vs NUMBER).
        "tags": ["date-arithmetic", "needed-exec-retry"],
    },
    {
        "id": "P29",
        "question": "List the nominee relations that appear for more than 10 nominees, with their count.",
        "golden_sql": 'SELECT "relation", COUNT(*) AS nominee_count FROM EKYC."nominee" GROUP BY "relation" HAVING COUNT(*) > 10 ORDER BY nominee_count DESC',
        "category": "simple",
        "baseline_grade": "PASS",
        "tags": ["having"],
    },
    {
        "id": "P30",
        "question": "Show each account's applicant count compared to the overall average applicants per account, for the 15 accounts with the most applicants.",
        "golden_sql": 'SELECT acc."id", COUNT(a."id") AS applicant_count, (SELECT ROUND(COUNT(*) * 1.0 / COUNT(DISTINCT "accountId"), 2) FROM EKYC."applicant") AS avg_per_account FROM EKYC."account" acc JOIN EKYC."applicant" a ON a."accountId" = acc."id" GROUP BY acc."id" ORDER BY applicant_count DESC FETCH FIRST 15 ROWS ONLY',
        "category": "nested",
        "baseline_grade": "PASS",
        "tags": ["golden-constraint-amended", "scalar-subquery", "limit"],
    },
]


def cases_for(
    *,
    category: str | None = None,
    exclude_tags: set[str] | None = None,
    only_ids: set[str] | None = None,
) -> list[dict]:
    """
    Filter helper used by the runner and by tuning/held-out split construction.

    exclude_tags is how spec §7.3's split discipline is enforced in practice:
    a tuning split is built with exclude_tags={"near-dup-fewshot"} so no
    parameter is ever fit on a question that is a near-duplicate of a seeded
    few-shot example.
    """
    out = GOLDEN_CASES
    if category:
        out = [c for c in out if c["category"] == category]
    if only_ids:
        out = [c for c in out if c["id"] in only_ids]
    if exclude_tags:
        out = [c for c in out if not (set(c["tags"]) & exclude_tags)]
    return list(out)


# Sanity assertions — these run at import time so a malformed edit to the set
# fails loudly and immediately rather than silently skewing a scorecard.
assert len(GOLDEN_CASES) == 30, f"expected 30 golden cases, got {len(GOLDEN_CASES)}"
assert len({c["id"] for c in GOLDEN_CASES}) == 30, "duplicate case id in golden set"
assert {c["category"] for c in GOLDEN_CASES} == {"simple", "join", "nested", "analytical"}
assert len([c for c in GOLDEN_CASES if c["baseline_grade"] == "FAIL"]) == 5
assert len([c for c in GOLDEN_CASES if c["baseline_grade"] == "PASS"]) == 24
assert len([c for c in GOLDEN_CASES if c["baseline_grade"] == "NA"]) == 1
