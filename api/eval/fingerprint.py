"""
eval/fingerprint.py
───────────────────
A privacy-preserving fingerprint of a reference result set (plan §A3).

ORBHRM reference results contain employee names and HR data, so the expected
results are NEVER committed. What is committed is a fingerprint — row count,
column count and a SHA-256 over the sorted, normalised rows — which is enough
to detect that the reference data changed underneath the suite (a restore, a
backfill, a masking job) without storing a single value.

Grading itself still executes the reference SQL live on every run, exactly as
the EKYC harness always has; the fingerprint only answers "is this still the
result the suite was verified against?"
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from eval.matcher import normalize_value


def fingerprint_rows(columns: list[Any], rows: list[list[Any]]) -> dict[str, Any]:
    """Order-insensitive fingerprint of one result set."""
    normalised = sorted(
        json.dumps([repr(normalize_value(v)) for v in row], ensure_ascii=False)
        for row in rows
    )
    digest = hashlib.sha256("\n".join(normalised).encode("utf-8")).hexdigest()
    return {"row_count": len(rows), "col_count": len(columns), "sha256": digest}


def load_fingerprints(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("cases", {})


def write_fingerprints(path: Path, suite: str, cases: dict[str, Any]) -> None:
    payload = {
        "suite": suite,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "note": ("Fingerprints only — no result values are stored. Regenerate with "
                 "`python -m eval.verify_golden --suite " + suite + "`."),
        "cases": dict(sorted(cases.items())),
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def drift(stored: dict[str, Any] | None, live: dict[str, Any]) -> str:
    """'' when the live fingerprint matches the stored one, else a description."""
    if not stored or stored.get("status") != "verified":
        return ""
    for key in ("row_count", "col_count", "sha256"):
        if stored.get(key) != live.get(key):
            return (f"reference result drifted since verification "
                    f"({key}: {stored.get(key)} -> {live.get(key)})")
    return ""
