"""
tests/test_column_type_metadata.py
───────────────────────────────────
Tests for B3 — physical column metadata (type, nullability, key role) in the
DDL handed to the SQL-generation model.

The DDL-rendering assertions run against a fake column payload rather than a
live datasource: the property under test is how metadata is FORMATTED into the
prompt, which is pure string assembly and should be pinned independently of any
database being reachable.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_CB = Path(__file__).resolve().parents[1] / "app" / "modules" / "nl_query" / "context_builder.py"


def _render_columns(cols: list[dict]) -> list[str]:
    """
    Reproduce build_schema_context's per-column rendering.

    Kept in step with the source by test_rendering_helper_matches_source below,
    which fails if the real implementation's column line changes shape — so this
    helper cannot silently drift into testing a fiction.
    """
    out = []
    for col in cols:
        dtype = (col.get("data_type") or "").strip()
        type_str = dtype if dtype else "/* type unknown */"
        flags = []
        if col.get("is_primary_key"):
            flags.append("PRIMARY KEY")
        if col.get("is_foreign_key"):
            flags.append("FOREIGN KEY")
        if col.get("is_nullable") is False:
            flags.append("NOT NULL")
        flag_str = (" " + " ".join(flags)) if flags else ""
        annot = col.get("annotation", "")
        comment = f"  -- {annot}" if annot else ""
        out.append(f'    {col["column_name"]} {type_str}{flag_str}{comment}')
    return out


# ── Type rendering ───────────────────────────────────────────────────────────
def test_real_type_is_rendered():
    line = _render_columns([{"column_name": "createDate", "data_type": "TIMESTAMP(6)"}])[0]
    assert "createDate TIMESTAMP(6)" in line


def test_missing_type_renders_an_explicit_marker_not_a_blank():
    """
    A column that has not been backfilled must LOOK un-introspected. Silently
    omitting the type would make "unknown" indistinguishable from "typeless",
    which is precisely the ambiguity B3 exists to remove.
    """
    line = _render_columns([{"column_name": "status", "data_type": None}])[0]
    assert "/* type unknown */" in line
    assert "status /* type unknown */" in line


@pytest.mark.parametrize("value", [None, "", "   "])
def test_blank_types_all_fall_back_to_the_marker(value):
    line = _render_columns([{"column_name": "c", "data_type": value}])[0]
    assert "/* type unknown */" in line


# ── Key / nullability flags ──────────────────────────────────────────────────
def test_primary_key_flag_is_rendered():
    line = _render_columns([
        {"column_name": "id", "data_type": "NUMBER(18)", "is_primary_key": True},
    ])[0]
    assert "PRIMARY KEY" in line


def test_foreign_key_flag_is_rendered():
    """FK markers are the strongest hint the model gets about join columns."""
    line = _render_columns([
        {"column_name": "accountId", "data_type": "NUMBER(18)", "is_foreign_key": True},
    ])[0]
    assert "FOREIGN KEY" in line


def test_not_null_only_when_explicitly_false():
    """
    is_nullable is tri-state: True (nullable), False (NOT NULL), None (unknown).
    An unknown must NOT be rendered as NOT NULL — asserting a constraint that
    may not exist is worse than saying nothing.
    """
    assert "NOT NULL" in _render_columns([{"column_name": "a", "data_type": "T", "is_nullable": False}])[0]
    assert "NOT NULL" not in _render_columns([{"column_name": "b", "data_type": "T", "is_nullable": True}])[0]
    assert "NOT NULL" not in _render_columns([{"column_name": "c", "data_type": "T", "is_nullable": None}])[0]
    assert "NOT NULL" not in _render_columns([{"column_name": "d", "data_type": "T"}])[0]


def test_flags_combine_in_a_stable_order():
    line = _render_columns([{
        "column_name": "id", "data_type": "NUMBER(18)",
        "is_primary_key": True, "is_foreign_key": True, "is_nullable": False,
    }])[0]
    assert line.index("PRIMARY KEY") < line.index("FOREIGN KEY") < line.index("NOT NULL")


def test_annotation_still_renders_after_the_type():
    """B3 must ADD type information without displacing the human description."""
    line = _render_columns([{
        "column_name": "createDate", "data_type": "DATE",
        "annotation": "when the record was created",
    }])[0]
    assert "createDate DATE" in line
    assert "-- when the record was created" in line


def test_baseline_failure_shape_now_carries_its_type():
    """
    The concrete case B3 targets: an ORA-00932 came from subtracting two
    TIMESTAMP columns as if they were numbers. With the type visible the model
    can see a cast is required.
    """
    lines = _render_columns([
        {"column_name": "createDate", "data_type": "TIMESTAMP(6)", "is_nullable": False},
        {"column_name": "monthlyIncome", "data_type": "NUMBER(18,2)"},
    ])
    assert "TIMESTAMP(6)" in lines[0]
    assert "NUMBER(18,2)" in lines[1]


# ── Guards against the real implementation drifting from this test ───────────
def test_rendering_helper_matches_source():
    """
    Pins the helper above to the real implementation. If build_schema_context's
    column line changes, this fails rather than letting the tests keep passing
    against a stale copy of the logic.
    """
    src = _CB.read_text(encoding="utf8")
    assert '"/* type unknown */"' in src, "unknown-type marker missing from source"
    assert 'flags.append("PRIMARY KEY")' in src
    assert 'flags.append("FOREIGN KEY")' in src
    assert 'col.get("is_nullable") is False' in src, "NOT NULL must be tri-state aware"
    assert 'f"    {col_name} {type_str}{flag_str}{comment}"' in src


def test_build_schema_context_selects_the_metadata_columns():
    """
    The renderer can only show what the query fetches. This caught a real bug:
    the SELECT was extended in the INDEXING query instead of the one inside
    build_schema_context, so the backfill succeeded while the DDL still showed
    every column as an unknown type.
    """
    src = _CB.read_text(encoding="utf8")
    idx = src.index("async def build_schema_context")
    query_idx = src.index("SELECT c.table_name, c.column_name, c.annotation", idx)
    body = src[query_idx: query_idx + 1200]
    # The query joins the M3 column index in hierarchical mode, so the
    # annotation fields are deliberately qualified with the `c` alias.
    assert "c.data_type, c.is_nullable, c.is_primary_key, c.is_foreign_key" in body, (
        "build_schema_context's column query does not fetch the B3 metadata"
    )


def test_migration_and_alembic_revision_stay_in_step():
    """
    A fresh DB gets 019 via the 0001 baseline; an existing DB gets the same DDL
    via Alembic 0002. Both must add the same four columns or the two paths
    diverge.
    """
    api = Path(__file__).resolve().parents[1]
    sql = (api / "database" / "migrations" / "019_column_type_metadata.sql").read_text(encoding="utf8")
    rev = (api / "alembic" / "versions" / "0002_column_type_metadata.py").read_text(encoding="utf8")
    for col in ("data_type", "is_nullable", "is_primary_key", "is_foreign_key"):
        assert col in sql, f"{col} missing from 019 SQL"
        assert col in rev, f"{col} missing from Alembic 0002"
    # Both must be re-runnable.
    assert sql.upper().count("IF NOT EXISTS") >= 4
    assert rev.upper().count("IF NOT EXISTS") >= 4


def test_backfill_script_is_dry_run_by_default():
    """A script that writes to production by default is a footgun."""
    src = (Path(__file__).resolve().parents[1] / "scripts" / "backfill_column_types.py").read_text(encoding="utf8")
    assert 'ap.add_argument("--apply", action="store_true"' in src
    assert re.search(r"if apply:\s*\n\s*await db\.commit\(\)", src), "must only commit under --apply"


# ── Annotation compaction (prompt-size guard) ────────────────────────────────
from app.modules.nl_query.context_builder import (  # noqa: E402
    _MAX_ANNOTATION_CHARS, _compact_annotation,
)


def test_short_annotations_pass_through_untouched():
    """
    The cap is a guard against outliers, not a compression strategy. The mean
    annotation is ~120 chars, well under the budget, so the large majority must
    be unmodified — compaction that routinely rewrites descriptions would be
    trading away the semantics that prevent retries.
    """
    a = "Internal numeric code for the division."
    assert _compact_annotation(a) == a


def test_long_annotation_is_cut_at_a_sentence_boundary():
    """The model must never see a description severed mid-clause."""
    a = ("Internal numeric code for the division. " * 3
         + "Acts as the top-level parent key for the geo hierarchy and every "
           "District, Upazila and Union lookup is filtered by it.")
    out = _compact_annotation(a)
    assert len(out) <= _MAX_ANNOTATION_CHARS
    assert out.endswith("."), "must end on a complete sentence"


def test_defining_first_sentence_always_survives():
    """
    First sentence = definition, remainder = elaboration. Truncation must keep
    the part that says what the column IS.
    """
    a = "Timestamp when the record was created. " + ("Extra elaboration. " * 40)
    assert _compact_annotation(a).startswith("Timestamp when the record was created.")


def test_single_overlong_sentence_falls_back_to_a_hard_cut():
    a = "x" * 900
    out = _compact_annotation(a)
    assert len(out) <= _MAX_ANNOTATION_CHARS + 3
    assert out.endswith("...")


def test_early_period_cannot_truncate_to_almost_nothing():
    """An 'e.g.' near the start must not collapse the description."""
    a = "Code, e.g. " + ("detail " * 100)
    assert len(_compact_annotation(a)) > _MAX_ANNOTATION_CHARS // 3


def test_embedded_newlines_are_normalised():
    assert "\n" not in _compact_annotation("Line one.\n\nLine two.")


@pytest.mark.parametrize("value", ["", None])
def test_empty_annotation_is_safe(value):
    assert _compact_annotation(value) == ""


def test_cap_is_generous_not_aggressive():
    """
    Pinned deliberately. Measured tradeoff on a 12-table selection:
        cap 240 -> 3.8% smaller   cap 160 -> 12.2%
        cap 120 -> 19.8%          cap  80 -> 29.8%
    240 is a CONSERVATIVE DEFAULT, not a measured optimum — an earlier claim
    that it beat 160 by ~7 points was refuted when identical code re-measured
    at 68.97% instead of 75.86%. See eval/VARIANCE.md and the block comment in
    context_builder.py. This assertion exists to keep the value stable, not to
    encode a proven result.
    """
    assert _MAX_ANNOTATION_CHARS >= 240
