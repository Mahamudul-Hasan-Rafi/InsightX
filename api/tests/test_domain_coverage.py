"""Only a current full-inventory profile can support an early domain refusal."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app.modules.nl_query import datasource_profile as profiles
from app.modules.nl_query.intent import conversational_gate as gate
from test_datasource_profile import _DB


@pytest.fixture(autouse=True)
def reset_caches():
    profiles.forget()
    profiles._TABLE_PRESENT = None
    gate._BLURB_CACHE.clear()
    yield
    profiles.forget()
    profiles._TABLE_PRESENT = None
    gate._BLURB_CACHE.clear()


@pytest.mark.parametrize("case,expected", [
    ("missing", (False, "missing_profile")),
    ("stale", (False, "profile_inventory_mismatch")),
    ("different_text", (False, "partial_or_cached_blurb")),
    ("current", (True, "current_profile")),
])
def test_refusal_requires_the_profile_and_assessed_text_to_cover_current_inventory(case, expected):
    db = _DB(annotations=[("PYEMPMAS", None, "Employee master.")])
    inventory = asyncio.run(profiles.build_inventory(datasource_id="d", tenant_id="t", schema_name="s", db=db))
    if case != "missing":
        db.profile_row = ("Employee records.", "employees", [],
                          "old-inventory" if case == "stale" else profiles.fingerprint(inventory))
    result = asyncio.run(gate.domain_rejection_supported(
        datasource_id="d", tenant_id="t", schema_name="s", db=db,
        blurb="tax" if case == "different_text" else "employees"))
    assert result == expected


def test_a_new_persisted_profile_replaces_the_cached_twelve_table_blurb():
    gate._BLURB_CACHE["t:d:s"] = "tax slabs"
    db = _DB(profile_row=("Employee records.", "employees, payroll, tax", [], "fp"))
    result = asyncio.run(gate.domain_blurb(datasource_id="d", tenant_id="t", schema_name="s", db=db))
    assert result == "employees, payroll, tax"


def test_unavailable_coverage_does_not_reject_the_request(monkeypatch):
    monkeypatch.setattr(profiles, "ensure_profile", AsyncMock(side_effect=RuntimeError("metadata unavailable")))
    result = asyncio.run(gate.domain_rejection_supported(datasource_id="d", tenant_id="t", schema_name="s",
                                                        db=None, blurb="tax"))
    assert result == (False, "coverage_check_unavailable")


def test_coverage_check_preserves_cancellation(monkeypatch):
    monkeypatch.setattr(profiles, "ensure_profile", AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(gate.domain_rejection_supported(datasource_id="d", tenant_id="t", schema_name="s",
                                                    db=None, blurb="tax"))
