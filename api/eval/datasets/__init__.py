"""
eval/datasets — golden suites, selected by `python -m eval.runner --suite NAME`.

Each suite module exposes GOLDEN_CASES, cases_for(...) and its datasource
constants. The registry resolves them LAZILY so importing one suite never
imports (or runs the sanity assertions of) another.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Suite:
    name: str
    datasource_id: str
    schema: str
    tenant: str
    cases_for: Callable[..., list[dict]]
    categories: tuple[str, ...]
    # Baseline scorecard path, relative to eval/results/. EKYC keeps the
    # original name so every existing `--compare` keeps working.
    baseline_name: str
    # The REGISTERED datasource name (datasources.name) — distinct from
    # `schema` — so runner.py can resolve the live id by name instead of
    # trusting `datasource_id`, which goes stale the moment a datasource is
    # deleted and re-registered under a new uuid (see each golden module's
    # own *_DATASOURCE_NAME comment for the incident this fixes).
    datasource_name: str


def get_suite(name: str) -> Suite:
    if name == "ekyc":
        m = importlib.import_module("eval.datasets.ekyc_golden")
        return Suite("ekyc", m.EKYC_DATASOURCE_ID, m.EKYC_SCHEMA, m.EKYC_TENANT, m.cases_for,
                     ("simple", "join", "nested", "analytical"), "baseline.json",
                     m.EKYC_DATASOURCE_NAME)
    if name == "orbhrm":
        m = importlib.import_module("eval.datasets.orbhrm_golden")
        return Suite("orbhrm", m.ORBHRM_DATASOURCE_ID, m.ORBHRM_SCHEMA, m.ORBHRM_TENANT, m.cases_for,
                     m.CATEGORIES, "baseline_orbhrm.json", m.ORBHRM_DATASOURCE_NAME)
    if name == "orbhrm_dump":
        m = importlib.import_module("eval.datasets.orbhrm_golden")
        return Suite("orbhrm_dump", m.ORBHRM_DUMP_DATASOURCE_ID,
                     m.ORBHRM_DUMP_SCHEMA, m.ORBHRM_DUMP_TENANT, m.cases_for,
                     m.CATEGORIES, "baseline_orbhrm_dump.json",
                     m.ORBHRM_DUMP_DATASOURCE_NAME)
    if name == "orbhrm_codelookup":
        # Fifteen ORBHRM cases whose answer depends on resolving a BUSINESS
        # LABEL to a stored CODE. A separate suite rather than more rows in
        # `orbhrm`, because it answers a different question: `orbhrm` measures
        # the pipeline broadly, this measures the capability the
        # per-datasource dialect adds — so a dialect change shows up as a move
        # in THIS suite's accuracy instead of being diluted across the larger
        # set. Same "HR Database" registration as `orbhrm`. Every case is
        # baseline_grade "NA" (never human-graded); runner._na_excludes treats
        # an all-NA suite as ungraded rather than excluded.
        m = importlib.import_module("eval.datasets.orbhrm_codelookup_golden")
        return Suite("orbhrm_codelookup", m.ORBHRM_DATASOURCE_ID, m.ORBHRM_SCHEMA, m.ORBHRM_TENANT,
                     m.cases_for, ("simple", "join", "nested", "analytical"),
                     "baseline_orbhrm_codelookup.json", m.ORBHRM_DATASOURCE_NAME)
    if name == "tpcds":
        # Public benchmark (scripts/benchmarks/): 16 TPC-DS SF1 queries with
        # questions written from their business intent. Run with --sql-only.
        m = importlib.import_module("eval.datasets.tpcds_golden")
        return Suite("tpcds", m.TPCDS_DATASOURCE_ID, m.TPCDS_SCHEMA, m.TPCDS_TENANT, m.cases_for,
                     m.CATEGORIES, "baseline_tpcds.json", m.TPCDS_DATASOURCE_NAME)
    if name == "job":
        # Public benchmark: 10 Join Order Benchmark queries over IMDB with
        # questions written from each query's filters. Run with --sql-only.
        m = importlib.import_module("eval.datasets.job_golden")
        return Suite("job", m.JOB_DATASOURCE_ID, m.JOB_SCHEMA, m.JOB_TENANT, m.cases_for,
                     m.CATEGORIES, "baseline_job.json", m.JOB_DATASOURCE_NAME)
    if name.startswith("bird_"):
        # BIRD dev (Li et al., NeurIPS 2023): one suite per database, all
        # defined in bird_golden.py. Questions carry BIRD's evidence.
        m = importlib.import_module("eval.datasets.bird_golden")
        db = name[len("bird_"):]
        if db in m.DATABASES:
            schema, ds_name, ds_id = m.DATABASES[db]
            return Suite(name, ds_id, schema, m.BIRD_TENANT, m.cases_for_db(db),
                         m.CATEGORIES, f"baseline_{name}.json", ds_name)
    raise ValueError(f"Unknown suite {name!r} (expected: {', '.join(SUITE_NAMES)})")


SUITE_NAMES = ("ekyc", "orbhrm", "orbhrm_dump", "orbhrm_codelookup", "tpcds", "job",
               "bird_financial", "bird_formula_1", "bird_debit_card_specializing")
