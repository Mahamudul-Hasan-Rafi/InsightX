"""
tests/test_schema_drift_baseline.py
───────────────────────────────────
Pins the rule that decides whether a schema-drift finding is real DRIFT or
merely a BASELINE being established for the first time.

THE BUG THIS GUARDS. `_scan` used to tag a new_column entry with:

    "genuine": (row is not None) or not table_is_undocumented

where `table_is_undocumented` meant "has no TableAnnotation row". That flagged
485 of 494 EKYC column annotations — every column of every table — which the
Schema Drift tab rendered as "44 tables need review" and which no amount of
re-scanning would ever clear. Measured breakdown of those 485:

  432 (89%)  columns annotated BEFORE migration 019 added `data_type`
             (nullable, no backfill). data_type IS NULL routes them into
             new_columns, and `row is not None` then declared them genuine —
             a one-time baseline backfill reported as a schema change.
   53 (11%)  columns on six scratch tables whose description-less
             TableAnnotation stubs a PREVIOUS reconcile had created. Having a
             row made each table certify itself as "documented" on the next
             run, so all of its columns became genuine drift.

Verified at the time: zero of the 494 stored types actually differed from live
Oracle, so `type_changed` was not involved at all.

Pure fixtures — no database, no live schema. Matches the style of
test_retrieval_quality.py, including its lesson that a source-level guard must
strip comments first, because the fix's own explanatory prose quotes the code
it replaced.
"""
from __future__ import annotations

import inspect

from app.modules.annotations import deviation_detector
from app.modules.annotations.deviation_detector import (
    baselined_table_names,
    is_genuine_new_column,
)


class _Col:
    """Minimal stand-in for a ColumnAnnotation row."""

    def __init__(self, last_verified_at=None, is_stale=False, data_type=None):
        self.last_verified_at = last_verified_at
        self.is_stale = is_stale
        self.data_type = data_type


def _strip_comments(src: str) -> str:
    return "\n".join(
        line for line in src.splitlines() if not line.lstrip().startswith("#")
    )


# ── The baseline set ─────────────────────────────────────────────────────────

def test_table_with_no_verified_column_is_not_baselined():
    """The state of every table before its first-ever scan."""
    cols = {"account": {"id": _Col(), "balance": _Col()}}
    assert baselined_table_names(cols) == set()


def test_one_verified_column_baselines_the_table():
    """A scan stamps last_verified_at; that is the whole signal."""
    cols = {"account": {"id": _Col(last_verified_at="2026-09-06"), "balance": _Col()}}
    assert baselined_table_names(cols) == {"account"}


def test_baseline_is_per_table():
    cols = {
        "account":   {"id": _Col(last_verified_at="2026-09-06")},
        "applicant": {"id": _Col()},
    }
    assert baselined_table_names(cols) == {"account"}


# ── The genuine-drift predicate, one test per measured contributor ───────────

def test_legacy_null_data_type_row_is_not_drift():
    """
    Contributor A, 432 of the 485 EKYC flags. A column a human annotated in
    June, whose `data_type` is NULL only because migration 019 added that
    column without a backfill. `row is not None` used to make this genuine.
    """
    assert not is_genuine_new_column(
        row_exists=True, row_is_stale=False, table_is_baselined=False
    )


def test_reconcile_stub_table_does_not_self_certify_as_baselined():
    """
    Contributor B, 53 of the 485. Reconcile creates a description-less
    TableAnnotation stub; keying on that row's existence let the table declare
    itself documented on the very next run, flagging all of its columns.
    A stub carries no verified columns, so it establishes no baseline.
    """
    assert baselined_table_names({"TEMP_NRB_TO_RB": {"DISTRICT": _Col()}}) == set()
    assert not is_genuine_new_column(
        row_exists=False, row_is_stale=False, table_is_baselined=False
    )


def test_partly_annotated_table_is_not_drift_on_first_scan():
    """
    Contributor C, latent. put_table_annotations only creates a column row for
    columns given text, so a table with a description and 3 of 20 columns
    annotated has no row for the other 17 — which are not new, just
    undocumented.
    """
    assert not is_genuine_new_column(
        row_exists=False, row_is_stale=False, table_is_baselined=False
    )


def test_new_column_on_a_baselined_table_is_drift():
    """The feature's actual purpose — this MUST still flag."""
    assert is_genuine_new_column(
        row_exists=False, row_is_stale=False, table_is_baselined=True
    )


def test_revived_stale_column_is_drift():
    """A dropped column that came back is a real change to re-verify."""
    assert is_genuine_new_column(
        row_exists=True, row_is_stale=True, table_is_baselined=True
    )


def test_column_annotated_between_scans_is_not_drift():
    """
    A human adds an annotation for a previously-unannotated column on an
    already-baselined table. The row exists and is live, so nothing changed
    structurally — that is documentation, not drift.
    """
    assert not is_genuine_new_column(
        row_exists=True, row_is_stale=False, table_is_baselined=True
    )


# ── Source guards ────────────────────────────────────────────────────────────

def test_scan_uses_the_baseline_signal_and_not_the_old_one():
    src = _strip_comments(inspect.getsource(deviation_detector._scan))
    assert "is_genuine_new_column(" in src, "_scan no longer uses the shared predicate"
    assert "baselined_table_names(" in src, "_scan no longer derives the baseline set"
    assert "table_is_undocumented" not in src, (
        "_scan still keys drift off whether a TableAnnotation row exists, which "
        "reconcile creates itself — the self-certifying signal that flagged "
        "every column of every table"
    )


def test_reconcile_still_gates_needs_review_and_the_notification_on_genuine():
    """
    The fix works by changing ONE flag. That only holds while reconcile keeps
    writing `needs_review=genuine` and keeps feeding `genuine_count` from the
    same flag — otherwise the notification and the badge could disagree.
    """
    src = _strip_comments(inspect.getsource(deviation_detector.reconcile_deviations))
    assert src.count("needs_review     = genuine") + src.count("needs_review=genuine") >= 2, (
        "reconcile no longer writes needs_review from the genuine flag"
    )
    assert "genuine_new_columns" in src and "genuine_count" in src, (
        "the US 116898 schema_drift notification no longer shares the genuine flag"
    )


def test_detect_deviations_stays_read_only():
    """
    Detect is the button the user presses to LOOK. It must never write — the
    badges are persisted reconcile state, and a write here would make the
    read-only guarantee in this module's docstring false.
    """
    src = inspect.getsource(deviation_detector.detect_deviations)
    for forbidden in ("db.add", "db.delete", "sa_update", "commit(", "flush("):
        assert forbidden not in src, f"detect_deviations now writes ({forbidden})"


def test_genuine_is_internal_and_never_reaches_the_public_report():
    """`genuine` gates needs_review; the report says what DIFFERS. Not the same thing."""
    src = inspect.getsource(deviation_detector._report_from_scan)
    assert "genuine" not in src, "the internal drift flag leaked into DeviationReport"
