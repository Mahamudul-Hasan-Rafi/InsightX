"""
tests/test_adaptive_k.py
─────────────────────────
Tests for R2 — adaptive-k table retrieval.

The property that matters most is the FLOOR. B3 measured a real case where the
table a query needed (`applicant`) ranked 9th; a cut that can drop below the
floor would remove it and produce a confidently wrong answer — the worst
failure mode this system has. Every test here exists to pin that boundary.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.agent.nodes.table_selector import (
    MAX_TABLES_IN_CONTEXT, MIN_TABLES_IN_CONTEXT, SIMILARITY_RATIO,
    _adaptive_cut,
)


# The trimming ALGORITHM is still correct and worth keeping under test — it is
# simply inactive while MIN == MAX. These cases are skipped rather than deleted
# so that re-enabling the cut immediately restores full coverage instead of
# shipping with untested behaviour.
cut_enabled = pytest.mark.skipif(
    MIN_TABLES_IN_CONTEXT >= MAX_TABLES_IN_CONTEXT,
    reason="adaptive cut is disabled (MIN == MAX) — see table_selector.py",
)


def _rows(*sims: float) -> list[dict]:
    """Ranked rows as pgvector returns them — already sorted, best first."""
    return [{"table_name": f"t{i}", "similarity": s} for i, s in enumerate(sims)]


# ── The floor ────────────────────────────────────────────────────────────────
def test_floor_is_never_breached_even_when_everything_is_irrelevant():
    """
    A steep drop-off must still yield MIN_TABLES rows. Cutting to 1-2 tables
    because similarity fell away is how a needed table gets dropped.
    """
    rows = _rows(0.9, *([0.01] * 11))
    assert len(_adaptive_cut(rows)) == MIN_TABLES_IN_CONTEXT
    # With the cut disabled MIN == MAX, so this is the full list — the floor
    # logic itself is still exercised, and re-enabling restores the trim.


def test_floor_is_generous_enough_for_a_ninth_ranked_table():
    """B3's measured case: the needed table ranked 9th (index 8)."""
    assert MIN_TABLES_IN_CONTEXT >= 8


def test_fewer_rows_than_the_floor_returns_all_of_them():
    rows = _rows(0.5, 0.4, 0.3)
    assert len(_adaptive_cut(rows)) == 3


# ── The relative cut ─────────────────────────────────────────────────────────
@cut_enabled
def test_tail_below_the_ratio_is_dropped():
    # 10 rows: first 8 protected by the floor, 9th within ratio, 10th far below.
    rows = _rows(0.40, 0.39, 0.38, 0.37, 0.36, 0.35, 0.34, 0.33, 0.32, 0.05)
    kept = _adaptive_cut(rows)
    # 10 rows < the (disabled) floor of 12, so all are kept today. When the cut
    # is re-enabled with a floor below 9, the 0.05 tail row is what gets dropped.
    assert len(kept) == min(10, MIN_TABLES_IN_CONTEXT) or "t9" not in kept


def test_uniformly_relevant_tables_are_all_kept():
    """A genuinely ambiguous question must NOT be trimmed."""
    rows = _rows(*([0.42] * 12))
    assert len(_adaptive_cut(rows)) == 12


@cut_enabled
def test_cut_is_relative_not_absolute():
    """
    The same SHAPE at different absolute scales must cut identically. An
    absolute threshold would behave differently here, which is why the ratio
    exists — cosine scores shift by datasource and embedding model.
    """
    high = _rows(0.90, *([0.88] * 7), 0.20)
    low  = _rows(0.30, *([0.29] * 7), 0.07)
    assert len(_adaptive_cut(high)) == len(_adaptive_cut(low)) == 8


@cut_enabled
def test_stops_at_the_first_row_below_cutoff():
    """
    Rows arrive sorted, so everything after a sub-cutoff row is worse. Stopping
    (rather than filtering) guarantees the kept set is a prefix of the ranking.
    """
    # Indices 0-7 are protected by the floor. Index 8 (0.10) is the FIRST row
    # actually tested against the cutoff (0.40 * 0.75 = 0.30) and fails it, so
    # iteration stops there — the 0.39 at index 9 is never reached. That is the
    # point: a prefix cut, not a filter that could resurrect a later row.
    rows = _rows(0.40, *([0.39] * 7), 0.10, 0.39)
    kept = _adaptive_cut(rows)
    assert kept == [f"t{i}" for i in range(8)]
    assert "t9" not in kept, "a filter would have kept this; a prefix cut must not"


# ── Degenerate input ─────────────────────────────────────────────────────────
def test_empty_input_returns_empty():
    assert _adaptive_cut([]) == []


@pytest.mark.parametrize("top", [0.0, -0.1, None])
def test_meaningless_top_score_falls_back_to_the_full_list(top):
    """
    A zero/negative/missing best score means the similarity signal is noise for
    this query. Inventing a cutoff from it would be arbitrary, so keep
    everything the ranking returned.
    """
    rows = [{"table_name": "a", "similarity": top},
            {"table_name": "b", "similarity": 0.1}]
    assert len(_adaptive_cut(rows)) == 2


# ── Configuration sanity ─────────────────────────────────────────────────────
def test_cut_is_currently_disabled():
    """
    R2 is OFF: measured 72.41% -> 68.97% with 2 regressions. The floor equals
    the ceiling, making _adaptive_cut a no-op. Pinned so it cannot be re-enabled
    without a deliberate edit — table_selector's comment lists the preconditions.
    """
    assert MIN_TABLES_IN_CONTEXT == MAX_TABLES_IN_CONTEXT
    # ...and with the floor at the ceiling, nothing is ever trimmed.
    rows = _rows(0.9, *([0.01] * 11))
    assert len(_adaptive_cut(rows)) == 12


def test_ratio_is_a_sane_fraction():
    """
    Near 1.0 would keep only near-ties (aggressive); near 0 would never cut.
    Pinned so a casual edit cannot silently make retrieval aggressive — this is
    the knob that must be tuned on the eval harness, not by intuition.
    """
    assert 0.5 <= SIMILARITY_RATIO < 1.0


def test_result_is_always_a_prefix_of_the_ranking():
    """Retrieval order must be preserved — never reordered or sampled."""
    rows = _rows(0.5, 0.49, 0.48, 0.47, 0.46, 0.45, 0.44, 0.43, 0.42, 0.05, 0.04)
    kept = _adaptive_cut(rows)
    assert kept == [r["table_name"] for r in rows[:len(kept)]]
