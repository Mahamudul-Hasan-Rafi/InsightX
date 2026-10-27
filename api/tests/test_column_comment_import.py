"""
Import from DDL column comments, and single-table annotation export/import
(2026-10-27).

Pure and source-inspection tests in the style of test_annotation_transfer.py:
no metadata DB, no target database, no network. The planning, mapping and diff
logic is deliberately written as pure functions so every rule below can be
pinned without either.
"""
import asyncio
import inspect
import uuid

import pytest

from app.modules.annotations import comment_import as ci
from app.modules.annotations import router as router_mod
from app.modules.annotations import transfer_service as ts
from app.modules.annotations.router import router
from app.modules.annotations.schemas import (
    AnnotationExport,
    ExportedCodeLookup,
    ExportedColumn,
    ExportedQueryRule,
    ExportedRelationship,
    ExportedTable,
    ImportTableAnnotationsResponse,
)
from app.modules.datasources import schema_inspector as si
from tests.test_annotation_transfer import _code_only, _strip_comments


class _Row:
    def __init__(self, **kw):
        defaults = dict(annotation=None, pii_flag=False, sensitivity_tag=None,
                        data_quality_flag=None, coverage_note=None, is_stale=False,
                        description=None)
        defaults.update(kw)
        for k, v in defaults.items():
            setattr(self, k, v)


def _col(table, name, annotation=None, **kw):
    return _Row(table_name=table, column_name=name, annotation=annotation, **kw)


def _tbl(name, description=None, **kw):
    return _Row(table_name=name, description=description, **kw)


DS = str(uuid.uuid4())


# ═════════════════════════════════════════════════════════════════════════════
# Reading comments from the target database
# ═════════════════════════════════════════════════════════════════════════════

def test_grouping_drops_blank_comments_and_strips_edges_only():
    grouped = si._group_column_comments([
        ("T", "A", "  Employee code.  "),
        ("T", "B", "   "),            # a "cleared" comment
        ("T", "C", None),
        ("T", "D", "line one\nline two"),
        ("U", "X", "Other table."),
    ])
    assert grouped == {
        "T": {"A": "Employee code.", "D": "line one\nline two"},
        "U": {"X": "Other table."},
    }


@pytest.mark.parametrize("cls, fragments", [
    (si.PostgresDriver, ("col_description", "attisdropped", "attnum > 0", "nspname = $1")),
    (si.OracleDriver, ("all_col_comments", "UPPER(:schema_name)", "comments IS NOT NULL")),
    (si.MSSQLDriver, ("MS_Description", "minor_id > 0", "ep.class = 1", "s.name = ?")),
])
def test_each_driver_reads_its_engines_own_comment_store(cls, fragments):
    """Oracle's owner is UPPER()-folded like columns(); PostgreSQL skips system
    columns and DROP COLUMN ghosts; SQL Server reads the MS_Description
    extended property on columns only (minor_id > 0)."""
    method = cls._sync_column_comments if cls is si.MSSQLDriver else cls.column_comments
    src = inspect.getsource(method)
    for fragment in fragments:
        assert fragment in src, f"{cls.__name__} comment SQL lost {fragment!r}"


def test_comment_read_stays_under_the_browser_ceiling_and_reads_clearly(monkeypatch):
    class Slow(si.EngineDriver):
        async def inspect(self, schema_name=None): ...
        async def browse(self, *a): ...
        async def search(self, *a): ...
        async def columns(self, *a): ...
        async def key_columns(self, *a): ...
        async def discover_relationships(self, *a): ...
        async def schema_columns(self, *a): ...
        async def column_comments(self, schema_name):
            await asyncio.sleep(5)

    monkeypatch.setattr(si, "_get_driver", lambda _c: Slow({"datasource_id": "d"}))
    monkeypatch.setattr(si, "_SCHEMA_SNAPSHOT_TIMEOUT", 0.05)
    with pytest.raises(TimeoutError, match="column comments"):
        asyncio.run(si.discover_column_comments({}, "ORBHRM"))


def test_column_comments_is_not_abstract():
    """A test double faking only the drift methods must stay instantiable."""
    assert "column_comments" not in si.EngineDriver.__abstractmethods__


# ═════════════════════════════════════════════════════════════════════════════
# Planning a comment import
# ═════════════════════════════════════════════════════════════════════════════

COMMENTS = {
    "PYEMPMAS": {
        "PYEMPCDE": "Employee code.",
        "PYEMPNAM": "Employee full name.",
        "PYDIVCDE": "Department code.",
        "PYGRDCDE": "Division.",
    },
    "PYLEVDTL": {"PYLEVTYP": "Leave type."},
}


def _plan(**kw):
    defaults = dict(
        comments=COMMENTS,
        stored_columns=[
            _col("PYEMPMAS", "PYEMPCDE", None),                       # fill
            _col("PYEMPMAS", "PYEMPNAM", "Name as on the NID."),      # conflict
            _col("PYEMPMAS", "PYDIVCDE", "Department   code."),       # same (spacing)
            _col("PYEMPMAS", "PYGRDCDE", "old", is_stale=True),       # stale
        ],
        stored_tables=[_tbl("PYEMPMAS", "Employee master.")],
        allowed_tables=None,
    )
    defaults.update(kw)
    return ci.plan_comment_import(**defaults)


def test_each_column_gets_the_right_status():
    plan = _plan()
    status = {(i.table_name, i.column_name): i.status for i in plan.items}
    assert status == {
        ("PYEMPMAS", "PYEMPCDE"): "fill",
        ("PYEMPMAS", "PYEMPNAM"): "conflict",
        ("PYEMPMAS", "PYDIVCDE"): "same",
        ("PYEMPMAS", "PYGRDCDE"): "stale",
        ("PYLEVDTL", "PYLEVTYP"): "fill",
    }


def test_fill_empty_never_overwrites_and_overwrite_replaces_conflicts_only():
    plan = _plan()
    fill = {i.column_name for i in plan.writes("fill_empty")}
    over = {i.column_name for i in plan.writes("overwrite")}
    assert fill == {"PYEMPCDE", "PYLEVTYP"}
    assert over == {"PYEMPCDE", "PYLEVTYP", "PYEMPNAM"}
    # Identical text and stale rows are written in neither mode.
    assert "PYDIVCDE" not in over and "PYGRDCDE" not in over


def test_a_dropped_table_is_skipped_even_for_fresh_columns():
    plan = _plan(stored_columns=[], stored_tables=[_tbl("PYLEVDTL", "x", is_stale=True)])
    assert {i.status for i in plan.items if i.table_name == "PYLEVDTL"} == {"stale"}


def test_stored_rows_are_matched_case_insensitively():
    """A row stored as pyempmas.pyempcde must be updated, not shadowed by a
    second upper-case row the unique constraint would reject."""
    plan = _plan(stored_columns=[_col("pyempmas", "pyempcde", "Written by hand.")],
                 stored_tables=[])
    item = next(i for i in plan.items if i.column_name == "PYEMPCDE")
    assert item.status == "conflict" and item.row is not None


def test_ungranted_tables_are_invisible_not_just_skipped():
    plan = _plan(allowed_tables={"PYLEVDTL"})
    assert {i.table_name for i in plan.items} == {"PYLEVDTL"}
    assert ci.summarize_plan(plan)["tables"] == [
        {"table_name": "PYLEVDTL", "fill": 1, "conflict": 0, "same": 0, "stale": 0}
    ]


def test_an_empty_allowed_set_means_nothing_not_everything():
    """guards.py's sentinel: None is unrestricted, an empty set sees nothing."""
    assert _plan(allowed_tables=set()).items == []


def test_table_scope_matches_case_insensitively():
    plan = _plan(table_names={"pylevdtl"})
    assert [i.column_name for i in plan.items] == ["PYLEVTYP"]


def test_tables_entering_the_index_are_called_out():
    """PYLEVDTL has no description and no annotated column today, so a fill
    brings it into the NL-to-SQL index (is_indexable_table). PYEMPMAS is
    already documented."""
    assert _plan().newly_indexable == {"PYLEVDTL"}


def test_preview_lists_conflicts_first_and_caps_items(monkeypatch):
    monkeypatch.setattr(ci, "MAX_PREVIEW_ITEMS", 2)
    summary = ci.summarize_plan(_plan())
    assert summary["items"][0]["status"] == "conflict"
    assert len(summary["items"]) == 2 and summary["items_truncated"] is True
    # Counts stay exact whatever the cap.
    assert (summary["fill"], summary["conflict"], summary["same"], summary["stale"]) == (2, 1, 1, 1)


def test_preview_reports_columns_without_a_comment():
    live = {"PYEMPMAS": [{"name": n, "type": "X"} for n in ("A", "B", "C", "D", "E", "F")],
            "PYLEVDTL": [{"name": "PYLEVTYP", "type": "X"}]}
    summary = ci.summarize_plan(_plan(live_columns=live))
    assert summary["live_columns"] == 7 and summary["columns_without_comment"] == 2


class _FakeDB:
    def __init__(self):
        self.added, self.flushed = [], 0

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        self.flushed += 1

    async def execute(self, *_a, **_k):
        class _R:
            def all(self):
                return []
        return _R()


def test_apply_writes_annotation_text_and_nothing_else():
    plan = _plan()
    conflict_row = next(i.row for i in plan.items if i.status == "conflict")
    fill_row = next(i.row for i in plan.items if i.column_name == "PYEMPCDE")
    db = _FakeDB()
    result = asyncio.run(ci.apply_comment_import(
        plan=plan, mode="fill_empty", datasource_id=DS, schema_name="ORBHRM",
        tenant_id="t", db=db,
    ))
    assert fill_row.annotation == "Employee code."
    assert conflict_row.annotation == "Name as on the NID."          # kept
    assert [a.column_name for a in db.added] == ["PYLEVTYP"]           # new row
    assert db.added[0].annotation == "Leave type." and db.flushed == 1
    assert result["columns_created"] == 1 and result["columns_updated"] == 1
    assert result["conflicts_kept"] == 1 and result["tables_newly_indexable"] == ["PYLEVDTL"]


def test_apply_overwrite_replaces_the_conflict():
    plan = _plan()
    asyncio.run(ci.apply_comment_import(
        plan=plan, mode="overwrite", datasource_id=DS, schema_name="ORBHRM",
        tenant_id="t", db=_FakeDB(),
    ))
    row = next(i.row for i in plan.items if i.status == "conflict")
    assert row.annotation == "Employee full name."


def test_apply_never_touches_governance_metadata_or_drift_fields():
    body = _code_only(inspect.getsource(ci.apply_comment_import))
    for forbidden in ("pii_flag", "sensitivity_tag", "business_description",
                      "data_quality_flag", "last_verified_at", "needs_review",
                      "is_stale", "data_type", "put_table_annotations", "commit("):
        assert forbidden not in body, f"comment import writes {forbidden!r}"
    assert "await db.flush()" in body


# ═════════════════════════════════════════════════════════════════════════════
# Single-table import — choosing, mapping, rewriting, diffing
# ═════════════════════════════════════════════════════════════════════════════

def _doc(tables, relationships=(), query_rules=None, code_lookups=None):
    return AnnotationExport(
        tables=list(tables), relationships=list(relationships),
        query_rules=query_rules, code_lookups=code_lookups,
    )


def _etable(name, *cols, description=None):
    return ExportedTable(table_name=name, description=description,
                         columns=[ExportedColumn(column_name=c, annotation=f"{c} doc") for c in cols])


def test_a_one_table_file_applies_to_a_differently_named_table():
    src = ts.select_source_table(_doc([_etable("PYEMPMAS_TEST", "A")]), "PYEMPMAS")
    assert src.table_name == "PYEMPMAS_TEST"


def test_a_schema_file_is_searched_for_the_target_exact_then_folded():
    doc = _doc([_etable("pyempmas", "A"), _etable("PYLEVDTL", "B")])
    assert ts.select_source_table(doc, "PYEMPMAS").table_name == "pyempmas"
    doc = _doc([_etable("PYEMPMAS", "A"), _etable("pyempmas", "B")])
    assert ts.select_source_table(doc, "PYEMPMAS").table_name == "PYEMPMAS"


def test_a_schema_file_without_the_table_is_refused_with_its_contents():
    doc = _doc([_etable("A", "x"), _etable("B", "y")])
    with pytest.raises(ts.TableImportError, match="It contains: A, B"):
        ts.select_source_table(doc, "PYEMPMAS")
    with pytest.raises(ts.TableImportError, match="no table annotations"):
        ts.select_source_table(_doc([]), "PYEMPMAS")


def test_columns_map_exact_then_case_insensitive_and_report_the_rest():
    mapping, extra, ambiguous, remapped = ts.map_table_columns(
        ["EMP_CODE", "emp_name", "GONE", "dup"],
        {"EMP_CODE", "EMP_NAME", "DUP", "Dup", "NEW_COL"},
    )
    assert mapping == {"EMP_CODE": "EMP_CODE", "emp_name": "EMP_NAME"}
    assert remapped == ["emp_name -> EMP_NAME"]
    assert extra == ["GONE"] and ambiguous == ["dup"]


def test_two_file_columns_never_land_on_one_live_column():
    mapping, *_ = ts.map_table_columns(["A", "a"], {"A"})
    assert mapping == {"A": "A"}


def test_without_a_live_column_list_names_map_to_themselves():
    assert ts.map_table_columns(["A"], None) == ({"A": "A"}, [], [], [])


def test_rewrite_renames_the_table_relationships_and_lookup_and_drops_rules():
    doc = _doc(
        [_etable("EMP_TEST", "code", "gone")],
        relationships=[
            ExportedRelationship(from_table="EMP_TEST", from_column="code",
                                 to_table="DEPT", to_column="id"),
            ExportedRelationship(from_table="X", from_column="a", to_table="Y", to_column="b"),
        ],
        query_rules=[ExportedQueryRule(title="r", rule_text="t")],
        code_lookups=[ExportedCodeLookup(table_name="emp_test"), ExportedCodeLookup(table_name="OTHER")],
    )
    out = ts.rewrite_table_document(doc, doc.tables[0], "EMP", {"code": "CODE"})
    assert [t.table_name for t in out.tables] == ["EMP"]
    assert [c.column_name for c in out.tables[0].columns] == ["CODE"]
    assert [(r.from_table, r.from_column, r.to_table) for r in out.relationships] == [("EMP", "CODE", "DEPT")]
    assert out.query_rules is None
    assert [c.table_name for c in out.code_lookups] == ["EMP"]


def test_rewrite_leaves_lookups_unsaid_when_the_file_has_none_for_the_table():
    """None, not [] — a replace must not delete a declaration the file never
    mentioned."""
    doc = _doc([_etable("EMP", "a")], code_lookups=[ExportedCodeLookup(table_name="OTHER")])
    assert ts.rewrite_table_document(doc, doc.tables[0], "EMP", {"a": "a"}).code_lookups is None


def test_merge_diff_never_blanks_and_reports_changed_fields():
    table = ExportedTable(table_name="EMP", columns=[
        ExportedColumn(column_name="A", annotation="new text"),
        ExportedColumn(column_name="B", annotation=None, pii_flag=True),
        ExportedColumn(column_name="C", annotation="same"),
        ExportedColumn(column_name="D", annotation="fresh"),
    ])
    stored = {
        "A": _col("EMP", "A", "old text"),
        "B": _col("EMP", "B", "keep me"),
        "C": _col("EMP", "C", "same"),
        "Z": _col("EMP", "Z", "not in the file"),
    }
    diff = ts.diff_table_columns(table, stored, None, replace=False)
    by = {c["column_name"]: c for c in diff["changes"]}
    assert by["A"] == {"column_name": "A", "status": "changed", "fields": ["annotation"]}
    assert by["B"]["fields"] == ["pii_flag"]           # blank annotation does not erase
    assert by["C"]["status"] == "unchanged" and by["D"]["status"] == "new"
    assert "Z" not in by and diff["cleared"] == 0     # merge leaves the rest alone


def test_replace_diff_clears_what_the_file_omits_and_blanks_what_it_leaves_empty():
    table = ExportedTable(table_name="EMP", columns=[
        ExportedColumn(column_name="B", annotation=None),
    ])
    stored = {
        "B": _col("EMP", "B", "keep me", pii_flag=True),
        "Z": _col("EMP", "Z", "not in the file"),
        "S": _col("EMP", "S", None),                    # a bare stub: nothing to lose
    }
    diff = ts.diff_table_columns(table, stored, None, replace=True)
    by = {c["column_name"]: c for c in diff["changes"]}
    assert set(by["B"]["fields"]) == {"annotation", "pii_flag"}
    assert by["Z"]["status"] == "cleared" and "S" not in by
    assert diff["changes"][0]["status"] == "cleared"   # losses listed first


def test_table_level_fields_are_diffed_too():
    table = ExportedTable(table_name="EMP", description="New description.")
    assert ts.diff_table_columns(table, {}, _tbl("EMP", "Old."), replace=False)["table_fields_changed"] == ["description"]
    assert ts.diff_table_columns(table, {}, None, replace=False)["table_fields_changed"] == ["created"]


def test_the_table_import_reuses_the_schema_write_path_scoped_to_one_table():
    body = _code_only(inspect.getsource(ts.import_table_annotations))
    assert "import_schema_annotations(" in body and "scope_tables={target_table}" in body
    # The preview is the real write rolled back, not a re-implementation.
    assert "begin_nested()" in body and "nested.rollback()" in body
    # Stored rows for the diff are read before the savepoint (a rollback
    # expires them; touching one after would lazy-load in async context).
    assert body.index("diff_table_columns(") < body.index("begin_nested()")


def test_scope_tables_narrows_every_replace_wipe():
    body = _code_only(inspect.getsource(ts.import_schema_annotations))
    assert "scope_tables is not None" in body
    assert "targets &= scope_tables" in body
    # relationships: either end in scope; lookups: folded into their scope set
    assert "or_(" in body and "lookup_scope" in body


def test_a_table_export_carries_no_query_rules_and_only_its_own_lookup():
    body = _code_only(inspect.getsource(ts.export_schema_annotations))
    assert "only_table is None" in body
    # ast.unparse renders string literals with single quotes.
    assert "c.get('table_name') == only_table" in body


def test_table_export_filename_includes_the_table():
    name = ts.build_export_filename("HR Test", "ORBHRM", "PYEMPMAS")
    assert name.startswith("HR_Test_ORBHRM_PYEMPMAS_annotations_") and name.endswith(".json")
    assert "PYEMPMAS" not in ts.build_export_filename("HR Test", "ORBHRM")


def test_response_model_accepts_a_preview_result():
    ImportTableAnnotationsResponse(
        datasource_id=DS, schema_name="S", mode="merge", table_name="EMP",
        source_table_name="EMP_TEST", renamed=True, dry_run=True,
        column_diff={"new": 1, "changes": [{"column_name": "A", "status": "new", "fields": []}],
                     "extra_in_file": ["GONE"], "case_remapped": ["a -> A"]},
    )


# ═════════════════════════════════════════════════════════════════════════════
# Routes
# ═════════════════════════════════════════════════════════════════════════════

def _paths():
    return [(sorted(getattr(r, "methods", None) or []), getattr(r, "path", "")) for r in router.routes]


def test_comment_routes_precede_the_table_routes_and_every_catch_all():
    """POST .../column-comments/import has the same shape as
    POST .../{table_name}/import — declared later it would be swallowed as an
    import into a table called 'column-comments'."""
    paths = [p for _, p in _paths()]
    comments = max(i for i, p in enumerate(paths) if "/column-comments/" in p)
    table_import = paths.index("/{datasource_id}/{schema_name}/{table_name}/import")
    table_export = paths.index("/{datasource_id}/{schema_name}/{table_name}/export")
    catch_all = min(i for i, p in enumerate(paths) if p.endswith("/{table_name}"))
    assert comments < table_import < catch_all and table_export < catch_all


def test_new_routes_keep_their_guards_outside_any_try():
    for fn in (router_mod.export_table_annotations, router_mod.import_table_annotations):
        src = inspect.getsource(fn)
        assert src.index("_require_table_access") < src.index("try:")
        assert src.index("_require_datasource_access") < src.index("try:")


def test_table_export_is_read_only_but_table_scoped():
    src = _code_only(inspect.getsource(router_mod.export_table_annotations))
    assert "EditPerm" not in src and "get_allowed_tables" in src


def test_writes_require_the_edit_role():
    for fn in (router_mod.import_table_annotations, router_mod.preview_column_comments,
               router_mod.import_column_comments):
        assert "EditPerm" in inspect.getsource(fn)


def test_a_table_missing_from_the_live_schema_is_refused():
    src = _strip_comments(inspect.getsource(router_mod.import_table_annotations))
    assert "HTTP_409_CONFLICT" in src and "table_name not in live_tables" in src


def test_a_dry_run_schedules_no_reindex():
    src = _code_only(inspect.getsource(router_mod.import_table_annotations))
    assert "if not dry_run:" in src
    assert src.index("if not dry_run:") < src.index("add_task(")


def test_comment_import_replans_instead_of_replaying_the_preview():
    src = _code_only(inspect.getsource(router_mod.import_column_comments))
    assert "_read_live_comments(" in src and "plan_comment_import(" in src


def test_a_request_naming_an_ungranted_table_is_refused():
    src = _code_only(inspect.getsource(router_mod._comment_scope))
    assert "HTTP_403_FORBIDDEN" in src and "allowed is not None" in src


# ── "Choose columns" (2026-10-27) ────────────────────────────────────────────

def test_selection_writes_exactly_the_ticked_columns_including_a_conflict():
    plan = _plan()
    db = _FakeDB()
    result = asyncio.run(ci.apply_comment_import(
        plan=plan, mode="fill_empty", datasource_id=DS, schema_name="ORBHRM",
        tenant_id="t", db=db,
        # a ticked conflict (overwritten), a ticked fill, and three that are
        # no longer writable: identical, stale, and not commented at all.
        selected={("pyempmas", "pyempnam"), ("PYLEVDTL", "PYLEVTYP"),
                  ("PYEMPMAS", "PYDIVCDE"), ("PYEMPMAS", "PYGRDCDE"), ("PYEMPMAS", "NOPE")},
    ))
    conflict_row = next(i.row for i in plan.items if i.column_name == "PYEMPNAM")
    fill_row = next(i.row for i in plan.items if i.column_name == "PYEMPCDE")
    assert conflict_row.annotation == "Employee full name."     # ticked -> overwritten
    assert fill_row.annotation is None                          # not ticked -> untouched
    assert [a.column_name for a in db.added] == ["PYLEVTYP"]
    assert result["mode"] == "selected"
    assert sorted(result["skipped_selection"]) == ["PYEMPMAS.NOPE", "PYEMPMAS.PYDIVCDE", "PYEMPMAS.PYGRDCDE"]


def test_selection_cannot_reach_an_ungranted_table():
    plan = _plan(allowed_tables={"PYLEVDTL"})
    to_write, skipped = plan.writes_selected({("PYEMPMAS", "PYEMPCDE")})
    assert to_write == [] and skipped == ["PYEMPMAS.PYEMPCDE"]


def test_the_route_passes_the_selection_through():
    src = _code_only(inspect.getsource(router_mod.import_column_comments))
    assert "payload.columns" in src and "selected=" in src
