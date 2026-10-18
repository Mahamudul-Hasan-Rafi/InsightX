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
    raise ValueError(f"Unknown suite {name!r} (expected: ekyc, orbhrm, orbhrm_dump)")


SUITE_NAMES = ("ekyc", "orbhrm", "orbhrm_dump")
