"""
api/scripts/_orbhrm_seed_common.py
──────────────────────────────────
Shared plumbing for the ORBHRM accuracy-plan seed scripts
(seed_orbhrm_vocabulary.py, seed_orbhrm_quality_flags.py,
seed_orbhrm_join_rules.py).

Every seed script follows this repo's data-cleanup convention (see
scripts/clear_baseline_review_flags.py): DRY RUN BY DEFAULT, `--apply` to
write, metadata-DB only, and a printed audit of exactly what would change.
Migrations own schema; a human owns data.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_API_DIR = Path(__file__).resolve().parents[1]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

# Defaults match the datasource the ORBHRM suite was recorded against
# (eval/datasets/orbhrm_golden.py). Always overridable.
DEFAULT_DATASOURCE_ID = "4a969ece-60be-44fd-a011-3d388d3dabc5"
DEFAULT_TENANT = "InsightX"
DEFAULT_SCHEMA = "ORBHRM"


def base_parser(description: str) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("--apply", action="store_true", help="Write changes (default: dry run).")
    ap.add_argument("--datasource-id", default=DEFAULT_DATASOURCE_ID)
    ap.add_argument("--tenant", default=DEFAULT_TENANT)
    ap.add_argument("--schema", default=DEFAULT_SCHEMA)
    return ap


async def assert_datasource(db, datasource_id: str, tenant: str) -> str:
    """Refuse to run against a datasource that does not exist for this tenant."""
    from app.modules.datasources.service import get_datasource_name
    name = await get_datasource_name(datasource_id, tenant, db)
    if not name:
        raise SystemExit(f"Datasource {datasource_id} not found for tenant {tenant!r}.")
    return name


def banner(apply: bool, ds_name: str, schema: str) -> None:
    mode = "APPLY — changes WILL be written" if apply else "DRY RUN — nothing is written (pass --apply)"
    print(f"== {mode}\n== datasource: {ds_name}   schema: {schema}\n")
