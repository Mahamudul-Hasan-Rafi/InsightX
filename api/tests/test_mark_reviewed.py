"""
tests/test_mark_reviewed.py
───────────────────────────
Guards the bulk "mark reviewed" endpoint.

Until this existed, `needs_review` had exactly two clear sites, both inside
put_table_annotations() — a manual per-table save. That is right for one table
and unworkable for a schema-wide flood: clearing the 485 flags the
pre-baseline detector left on EKYC meant opening 44 tables and pressing Save.

Two properties matter more than the happy path, and both are testable without
a database:

  1. ROUTE ORDER. FastAPI matches in declaration order, so if this route were
     registered after `/{table_name}`, the literal "mark-reviewed" would be
     taken as a table name and the endpoint would silently 404/405 — the exact
     hazard annotations/router.py's own header warns about for /relationships.

  2. BLAST RADIUS. This clears a review acknowledgement. If it ever touched
     is_stale it would resurrect dropped tables into the M3 context; if it
     touched data_type/last_verified_at it would destroy the drift baseline
     and make the very next scan re-report the whole schema — the bug it
     exists to clean up after.
"""
from __future__ import annotations

import inspect

from app.modules.annotations import service
from app.modules.annotations.router import router
from app.modules.annotations.schemas import MarkReviewedPayload


def _paths() -> list[str]:
    return [getattr(r, "path", "") for r in router.routes]


# ── Route order ──────────────────────────────────────────────────────────────

def test_mark_reviewed_is_registered_before_the_table_name_catch_all():
    paths = _paths()
    mark = [i for i, p in enumerate(paths) if p.endswith("/mark-reviewed")]
    catch = [i for i, p in enumerate(paths) if p.endswith("/{table_name}")]
    assert mark, "the mark-reviewed route is not registered at all"
    assert catch, "the /{table_name} routes vanished — this guard needs updating"
    assert max(mark) < min(catch), (
        "mark-reviewed is declared after /{table_name}, so FastAPI will match "
        "the literal string 'mark-reviewed' as a table name"
    )


# ── Payload contract ─────────────────────────────────────────────────────────

def test_omitting_table_names_means_the_whole_schema():
    """None, not [] — an empty list must not silently mean 'everything'."""
    assert MarkReviewedPayload().table_names is None


def test_table_level_flags_are_cleared_by_default():
    """
    The pending-review list ORs the table flag with the column count, so
    clearing only columns would leave rows listed with no visible reason and
    no way to dismiss them.
    """
    assert MarkReviewedPayload().include_tables is True


def test_a_single_table_can_be_scoped():
    p = MarkReviewedPayload(table_names=["account"])
    assert p.table_names == ["account"]


# ── Blast radius ─────────────────────────────────────────────────────────────

def test_clear_needs_review_writes_only_the_review_flag():
    src = inspect.getsource(service.clear_needs_review)
    body = src.split('"""', 2)[-1]  # drop the docstring, which names these fields
    for forbidden in (
        "is_stale",
        "data_type",
        "last_verified_at",
        "pii_flag",
        "sensitivity_tag",
        "annotation=",
        "description",
    ):
        assert forbidden not in body, (
            f"clear_needs_review touches {forbidden!r} — it must write "
            f"needs_review and nothing else"
        )
    assert "needs_review=False" in body


def test_clear_needs_review_is_scoped_to_tenant_and_datasource_and_schema():
    body = inspect.getsource(service.clear_needs_review)
    for required in ("datasource_id ==", "schema_name   ==", "tenant_id     =="):
        assert required in body, f"missing scope clause: {required}"


def test_clear_needs_review_only_counts_rows_it_actually_changed():
    """
    Filtering on needs_review IS TRUE means rowcount reports real changes, not
    rows merely visited — the number is shown back to the user.
    """
    assert "needs_review.is_(True)" in inspect.getsource(service.clear_needs_review)


def test_clear_needs_review_flushes_and_does_not_commit():
    """Services flush; get_db() commits on clean return. Same as every sibling."""
    src = inspect.getsource(service.clear_needs_review)
    assert "await db.flush()" in src
    assert "commit(" not in src


def test_empty_allowed_set_clears_nothing():
    """
    `None` means unrestricted and an empty set means 'may see nothing' — the
    load-bearing sentinel distinction from guards.py. Collapsing them would
    turn a permission-less caller into an unrestricted one.
    """
    src = inspect.getsource(service.clear_needs_review)
    assert "allowed_tables is not None" in src, (
        "clear_needs_review no longer distinguishes None (unrestricted) from "
        "an empty set (no access)"
    )


# ── Authorization ────────────────────────────────────────────────────────────

def test_route_gates_datasource_access_before_the_try_block():
    """
    These handlers map a bare Exception to 502, so a guard inside the try
    would turn a deliberate 403 into a misleading gateway error.
    """
    from app.modules.annotations import router as router_mod

    src = inspect.getsource(router_mod.mark_reviewed)
    guard = src.index("_require_datasource_access")
    try_at = src.index("try:")
    assert guard < try_at, "the access guard moved inside the try block"


def test_route_requires_the_edit_role_and_per_table_scoping():
    from app.modules.annotations import router as router_mod

    src = inspect.getsource(router_mod.mark_reviewed)
    assert "EditPerm" in src, "a mutating endpoint with no feat:annotation:edit gate"
    assert "get_allowed_tables" in src, (
        "no per-table scoping — a caller holding only some table:read grants "
        "could clear review state on tables they cannot see"
    )


def test_route_does_not_trigger_a_reindex():
    """
    Clearing a review flag changes nothing _build_table_document renders, so
    the embedding is unaffected. Scheduling a reindex here would burn a full
    re-embed against a shared Ollama host for a no-op.
    """
    from app.modules.annotations import router as router_mod

    src = inspect.getsource(router_mod.mark_reviewed)
    assert "BackgroundTasks" not in src and "add_task" not in src
