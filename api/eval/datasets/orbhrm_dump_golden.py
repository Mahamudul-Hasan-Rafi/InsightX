"""
eval/datasets/orbhrm_dump_golden.py
────────────────────────────────────
The ORBHRM golden cases (orbhrm_golden.py), pointed at the "HR Test DB Dump"
registration instead of "HR Database". Same questions, same verified SQL — only
the datasource constants differ, so results are directly comparable.
"""
from __future__ import annotations

from eval.datasets.orbhrm_golden import GOLDEN_CASES, cases_for  # noqa: F401

ORBHRM_DATASOURCE_NAME = "HR Test DB Dump"
ORBHRM_DATASOURCE_ID   = "ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd"
ORBHRM_SCHEMA          = "orbhrm"      # as registered (lower case)
ORBHRM_TENANT          = "InsightX"
