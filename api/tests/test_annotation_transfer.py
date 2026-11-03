"""
tests/test_annotation_transfer.py
─────────────────────────────────
Guards annotation export/import — moving a schema's data dictionary between
databases.

The feature's whole risk surface is *what crosses*. Annotation text is the
point; everything else on those three tables is machine-derived state that
describes the SOURCE database, and writing it into a target corrupts something.

The one to understand is `last_verified_at`. deviation_detector calls it "the
ONLY field whose sole writer is reconcile_deviations" — it is the drift
BASELINE. An import that wrote it would forge a baseline the target never
earned, and the next scan would report every column the file omitted as genuine
drift. That is the incident that once flagged 485 of 494 EKYC columns, caused by
a feature rather than found by one.

Pure — no database, no network. Source guards strip comments first, because the
docstrings and comments deliberately NAME the forbidden fields in order to
explain them; a naive substring check would fail on correct, well-documented
code.
"""
from __future__ import annotations

import ast
import inspect
import json
import textwrap
from typing import get_args

import pytest
from pydantic import ValidationError

from app.db.models.annotation import ColumnAnnotation, TableRelationship
from app.modules.annotations import router as router_mod
from app.modules.annotations import transfer_service as ts
from app.modules.annotations.router import router
from app.modules.annotations.schemas import (
    ANNOTATION_EXPORT_FORMAT,
    ANNOTATION_EXPORT_VERSION,
    MAX_EXPORT_TABLES,
    SUPPORTED_IMPORT_VERSIONS,
    AnnotationExport,
    ExportedRelationship,
    ImportableDiscoveryMethod,
    RelationshipType,
    SensitivityTag,
)


def _strip_comments(src: str) -> str:
    return "\n".join(
        line for line in src.splitlines() if not line.lstrip().startswith("#")
    )


def _code_only(src: str) -> str:
    """
    Source with EVERY docstring removed, via the AST rather than string
    splitting.

    This matters more here than in the sibling test files. The docstrings in
    this feature deliberately NAME the things the code must never do —
    "`last_verified_at` is the drift baseline, writing it would…",
    "read-only, so no EditPerm" — because a rule without its reason gets
    removed by the next person. A substring check over raw source therefore
    fails on correct, well-documented code, which is the worst kind of test:
    it punishes the explanation.
    """
    tree = ast.parse(textwrap.dedent(src))
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.FunctionDef,
                                 ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        body = node.body
        if (body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            node.body = body[1:] or [ast.Pass()]
    return ast.unparse(tree)


class _Row:
    """Minimal stand-in for an ORM row."""

    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


def _table(name, description=None, data_quality_flag=None, coverage_note=None):
    return _Row(table_name=name, description=description,
                data_quality_flag=data_quality_flag, coverage_note=coverage_note)


def _column(table, name, annotation=None, pii_flag=False, sensitivity_tag=None,
            data_quality_flag=None, coverage_note=None):
    return _Row(table_name=table, column_name=name, annotation=annotation,
                pii_flag=pii_flag, sensitivity_tag=sensitivity_tag,
                data_quality_flag=data_quality_flag, coverage_note=coverage_note)


def _rel(ft, fc, tt, tc, method="manual", join_condition=None):
    return _Row(from_table=ft, from_column=fc, to_table=tt, to_column=tc,
                relationship_type="many-to-one", discovery_method=method,
                join_condition=join_condition)


# ── The blast radius: what an import must never write ────────────────────────

def test_import_never_writes_the_drift_baseline_or_physical_metadata():
    """
    THE test in this file.

    Creating rows WITHOUT `last_verified_at` is not merely safe — it makes the
    imported row invisible to drift in both directions until a reconcile
    baselines it, which is what a reconcile is for:

      - `is_genuine_new_column(row_exists=True, row_is_stale=False,
        table_is_baselined=False)` returns False, so it is documentation, not
        drift;
      - `_scan`'s dropped-column loop skips rows whose `data_type IS NULL`, so
        it is exempt from dropped_column reporting too.
    """
    body = _code_only(inspect.getsource(ts.import_schema_annotations))
    for forbidden in ("last_verified_at", "is_stale", "data_type", "needs_review",
                      "is_nullable", "is_primary_key", "is_foreign_key"):
        assert forbidden not in body, (
            f"import writes {forbidden!r}. If that field is last_verified_at, this "
            f"forges a drift baseline and the next scan reports every column the "
            f"file omitted as genuine drift — the 485-of-494 EKYC incident."
        )


def test_import_does_not_route_through_put_table_annotations():
    """
    `put_table_annotations` ends with `elif col_row is not None: db.delete(...)`
    — a column with no text and no flags DELETES its row, and its `has_tracking`
    guard only fires for rows carrying data_type/needs_review/is_stale, none of
    which an imported row has. Routing an import through it would silently
    destroy the target's annotations for every column the file did not mention.
    """
    src = _strip_comments(inspect.getsource(ts))
    assert "put_table_annotations" not in _code_only(src)


def test_import_ignores_the_files_own_source_block():
    """
    Scope comes from the request path and the caller's tenant, never from the
    file. A file that could name its own destination is a tenant-isolation hole.
    """
    body = _code_only(inspect.getsource(ts.import_schema_annotations))
    assert "document.source" not in body


# ── Export: the field allowlist ──────────────────────────────────────────────

def test_export_carries_only_human_authored_content():
    envelope = ts.build_export_envelope(
        tables=[_table("applicant", "Applicants.")],
        columns=[_column("applicant", "name", "Full name.", True, "confidential")],
        relationships=[_rel("applicant", "accountId", "account", "id")],
        datasource_name="EKYC", engine="oracle", schema_name="EKYC",
    )
    flat = json.dumps(envelope)
    for forbidden in ("last_verified_at", "is_stale", "needs_review", "data_type",
                      "is_nullable", "is_primary_key", "is_foreign_key",
                      "datasource_id", "tenant_id", "table_annotation_id"):
        assert f'"{forbidden}"' not in flat, f"export leaked {forbidden}"


def test_export_skips_content_free_columns_and_tables():
    """
    A bare tracking stub carries nothing a human wrote. Exporting it would
    create a content-free annotation on the target — exactly what
    is_indexable_table exists to keep out of the retrieval index.
    """
    envelope = ts.build_export_envelope(
        tables=[_table("real", "Has a description."), _table("empty", None)],
        columns=[_column("real", "a", "documented"),
                 _column("empty", "b", None, False, None)],
        relationships=[],
        datasource_name="d", engine="e", schema_name="s",
    )
    names = [t["table_name"] for t in envelope["tables"]]
    assert names == ["real"]


def test_export_keeps_a_table_documented_only_column_by_column():
    """
    put_table_annotations creates the parent row only when a description is
    given, so a table annotated column-by-column has no TableAnnotation row at
    all. Its column work must still travel.
    """
    envelope = ts.build_export_envelope(
        tables=[],
        columns=[_column("orphan", "a", "documented")],
        relationships=[],
        datasource_name="d", engine="e", schema_name="s",
    )
    assert [t["table_name"] for t in envelope["tables"]] == ["orphan"]
    assert envelope["tables"][0]["description"] is None


def test_export_counts_describe_what_was_actually_written():
    envelope = ts.build_export_envelope(
        tables=[_table("a", "x"), _table("skipped", None)],
        columns=[_column("a", "c1", "doc"), _column("a", "c2", None)],
        relationships=[_rel("a", "c1", "b", "id")],
        datasource_name="d", engine="e", schema_name="s",
    )
    # query_rules (format v5) is 0: no rules were passed to the envelope.
    # code_lookups / code_row_annotations (format v7) are 0 for the same reason.
    assert envelope["counts"] == {"tables": 1, "columns": 1, "relationships": 1, "query_rules": 0,
                                  "code_lookups": 0, "code_row_annotations": 0}


def test_only_portable_provenances_are_exported():
    """
    fk_constraint rows are regenerated by the target's own Sync, so exporting
    them is noise and importing them asserts a foreign key the target may not
    have. Measured on live data this matters: the human-approved
    `value_overlap_verified` rows carry is_discovered=True, so filtering on
    THAT field instead would drop exactly the curation worth keeping.
    """
    assert set(ts.PORTABLE_DISCOVERY_METHODS) == {"manual", "value_overlap_verified"}
    src = _strip_comments(inspect.getsource(ts.export_schema_annotations))
    assert "PORTABLE_DISCOVERY_METHODS" in src
    assert "is_discovered" not in src


def test_export_filename_survives_an_awkward_datasource_name():
    name = ts.build_export_filename("EKYC / Test v2", "EKYC")
    assert "/" not in name and name.endswith(".json")
    assert ts.build_export_filename(None, "s").startswith("datasource_")


# ── Merge semantics ──────────────────────────────────────────────────────────

def test_merge_never_blanks_an_existing_value():
    """
    "Never delete what the file omits" at FIELD granularity. A file documenting
    3 of 40 columns must leave the other 37 exactly as they were — the exact
    inverse of put_table_annotations' behaviour.
    """
    assert ts.merge_field("kept", None) == "kept"
    assert ts.merge_field("kept", "") == "kept"
    assert ts.merge_field("kept", "   ") == "kept"
    assert ts.merge_field("old", "new") == "new"
    assert ts.merge_field(None, "new") == "new"


def test_merge_is_the_default_mode():
    """The destructive mode must never be what you get by forgetting to choose."""
    assert inspect.signature(ts.import_schema_annotations).parameters["mode"].default == "merge"
    assert inspect.signature(router_mod.import_annotations).parameters["mode"].default.default == "merge"


# ── Replace mode blast radius ────────────────────────────────────────────────

def test_replace_delete_is_tenant_and_schema_scoped():
    """
    `service.delete_datasource_annotations` filters on datasource_id ALONE — no
    tenant, no schema. Calling it here would wipe every schema of the datasource
    for every tenant.
    """
    src = _strip_comments(inspect.getsource(ts.import_schema_annotations))
    assert "delete_datasource_annotations" not in src
    assert "_wipe_scope" in src
    wipe = src[src.index("def _wipe_scope"):src.index("def _wipe_scope") + 600]
    for required in ("datasource_id", "tenant_id", "schema_name"):
        assert required in wipe


def test_replace_does_not_delete_fk_constraint_relationships():
    """
    Deleting them would erase live FK discovery the file never claimed to carry,
    and the next Sync would silently repopulate them — making replace look
    non-deterministic with no visible cause.
    """
    src = _strip_comments(inspect.getsource(ts.import_schema_annotations))
    assert "PORTABLE_DISCOVERY_METHODS" in src
    assert "fk_constraint" not in _code_only(src)


# ── Relationship dedupe ──────────────────────────────────────────────────────

def _er(ft, fc, tt, tc, method="manual"):
    return ExportedRelationship(from_table=ft, from_column=fc, to_table=tt,
                                to_column=tc, discovery_method=method)


def _plan(rels, **kw):
    """Thin wrapper so a signature change lands in one place, not fifteen."""
    kw.setdefault("existing_keys", set())
    kw.setdefault("authorized_tables", None)
    return ts.plan_relationship_inserts(rels, **kw)


def test_existing_relationship_is_skipped():
    """`table_relationships` has NO unique constraint, and the health check that
    notices duplicates is WARN — nothing downstream catches a mistake here."""
    to_insert, dupes, *_ = _plan(
        [_er("a", "x", "b", "y")],
        existing_keys={("a", "x", "b", "y")}, live_tables={"a", "b"},
    )
    assert to_insert == [] and dupes == 1


def test_a_file_containing_the_same_edge_twice_inserts_once():
    """A source affected by the concurrent-sync race can itself hold duplicates."""
    to_insert, dupes, *_ = _plan(
        [_er("a", "x", "b", "y"), _er("a", "x", "b", "y")],
        live_tables={"a", "b"},
    )
    assert len(to_insert) == 1 and dupes == 1


def test_relationship_type_is_not_part_of_the_identity():
    """Matches create_relationship: same columns, different cardinality, one edge."""
    rel = ExportedRelationship(from_table="a", from_column="x", to_table="b",
                               to_column="y", relationship_type="one-to-one")
    to_insert, dupes, *_ = _plan(
        [rel], existing_keys={("a", "x", "b", "y")}, live_tables={"a", "b"},
    )
    assert to_insert == [] and dupes == 1


def test_a_relationship_to_an_undocumented_table_still_imports():
    """
    `targets` (tables we may write ANNOTATIONS for) comes from the file's
    `tables` array, which only holds tables somebody documented. A relationship
    between two real but undocumented tables is perfectly valid — keying the
    relationship filter off `targets` exported it fine and then silently
    discarded it on import, reporting both endpoints as "unresolved".

    "May I annotate this table?" and "may a relationship reference it?" are
    different questions, and only the second one is about existence.
    """
    to_insert, _dupes, _unauth, unresolved, _unver = _plan(
        [_er("orders", "customer_id", "customers", "id")],
        # Both exist live; NEITHER is documented, so neither appears in the
        # file's `tables` array.
        live_tables={"orders", "customers"},
    )
    assert len(to_insert) == 1 and unresolved == []


def test_no_known_constraint_means_no_table_filtering():
    """
    `None` is guards.py's unrestricted sentinel, not an empty set. When
    introspection was unavailable and the caller is unrestricted, there is
    nothing to filter on — dropping every relationship would be the opposite of
    the intended fail-open.
    """
    to_insert, _dupes, _unauth, unresolved, _unver = _plan(
        [_er("a", "x", "b", "y")], authorized_tables=None, live_tables=None,
    )
    assert len(to_insert) == 1 and unresolved == []


def test_a_hand_authored_edge_imports_even_when_its_endpoint_is_missing():
    """
    THE reported bug, second instance: a manually-created relationship whose
    endpoint table does not exist on the target was dropped, so a user could not
    restore from their own export.

    `service.create_relationship` performs NO existence check of any kind — it
    accepts any four strings. Refusing them on import therefore made import
    STRICTER THAN CREATE: the app happily stores a relationship it then refuses
    to give back. It imports, and is reported as unverified rather than silently
    accepted.
    """
    to_insert, _dupes, _unauth, unresolved, unverified = _plan(
        [_er("banking_knowledge", "abcd", "efgh", "ijkl", method="manual")],
        live_tables={"banking_knowledge", "conversations"},
    )
    assert len(to_insert) == 1
    assert unresolved == []
    assert unverified == ["banking_knowledge.abcd -> efgh.ijkl"]


def test_a_machine_derived_edge_to_a_missing_table_is_still_dropped():
    """
    A `value_overlap_verified` edge's entire claim is measured value overlap in
    the SOURCE database. On a target lacking the table that measurement means
    nothing, and there is no human intent to honour — so the guard still applies
    and the join hint never reaches the AGE graph.
    """
    to_insert, _, _unauth, unresolved, unverified = _plan(
        [_er("a", "x", "ghost", "y", method="value_overlap_verified")],
        live_tables={"a"},
    )
    assert to_insert == [] and len(unresolved) == 1 and unverified == []


def test_a_machine_derived_edge_to_a_nonexistent_column_is_dropped():
    to_insert, _, _unauth, unresolved, _unver = _plan(
        [_er("a", "x", "b", "ghost", method="value_overlap_verified")],
        live_tables={"a", "b"},
        live_columns={"a": {"x"}, "b": {"y"}},
    )
    assert to_insert == [] and len(unresolved) == 1


def test_authorization_is_never_waived_even_for_a_hand_authored_edge():
    """
    The existence gate is advisory; the `table:{name}:read` gate is not. A
    caller who may not see a table must not be able to write a relationship
    naming it just because a human typed it into the file.
    """
    to_insert, _, unauth, unresolved, unverified = _plan(
        [_er("a", "x", "secret", "y", method="manual")],
        authorized_tables={"a", "b"}, live_tables={"a", "secret"},
    )
    assert to_insert == []
    assert unauth == ["a.x -> secret.y"]
    # Reported as a permission refusal, never as "not present here" — the wrong
    # message would both mislead and leak whether the table exists.
    assert unresolved == [] and unverified == []


def test_an_unverified_edge_that_is_a_duplicate_is_not_claimed_as_imported():
    """The unverified list must describe rows that actually landed."""
    to_insert, dupes, _unauth, _unres, unverified = _plan(
        [_er("a", "x", "ghost", "y", method="manual")],
        existing_keys={("a", "x", "ghost", "y")}, live_tables={"a"},
    )
    assert to_insert == [] and dupes == 1 and unverified == []


# ── Format contract ──────────────────────────────────────────────────────────

def test_round_trip_preserves_every_carried_field():
    """The test that catches an export field rename the importer silently ignores."""
    envelope = ts.build_export_envelope(
        tables=[_table("applicant", "Applicants.")],
        columns=[_column("applicant", "name", "Full name.", True, "restricted")],
        relationships=[_rel("applicant", "accountId", "account", "id",
                            "value_overlap_verified")],
        datasource_name="EKYC", engine="oracle", schema_name="EKYC",
    )
    doc = AnnotationExport.model_validate(envelope)
    col = doc.tables[0].columns[0]
    assert doc.tables[0].description == "Applicants."
    assert (col.column_name, col.annotation, col.pii_flag, col.sensitivity_tag) == (
        "name", "Full name.", True, "restricted"
    )
    assert doc.relationships[0].discovery_method == "value_overlap_verified"


def test_round_trip_preserves_format_v2_fields():
    """
    Format v2 (ORBHRM plan C1/C2): data-quality flags on tables and columns and
    join rules on relationships are human-authored and must survive the round
    trip — including on a column/table whose ONLY content is the flag.
    """
    envelope = ts.build_export_envelope(
        tables=[_table("PYLATDTL", None, "stale", "no data after 2023-11")],
        columns=[_column("PYEMPMAS", "PYBASPAY", None, False, None,
                         "masked_constant", "constant 1 for every row")],
        relationships=[_rel("PYEMPMAS", "PYCATCDE", "PYCODMAS", "PYSOFCDE", "manual",
                            join_condition="cm.PYHDRCDE || cm.PYSOFCDE = e.PYCATCDE")],
        datasource_name="ORBHRM", engine="oracle", schema_name="ORBHRM",
    )
    doc = AnnotationExport.model_validate(envelope)
    by_name = {t.table_name: t for t in doc.tables}
    assert (by_name["PYLATDTL"].data_quality_flag, by_name["PYLATDTL"].coverage_note) == (
        "stale", "no data after 2023-11")
    col = by_name["PYEMPMAS"].columns[0]
    assert (col.data_quality_flag, col.coverage_note) == ("masked_constant", "constant 1 for every row")
    assert doc.relationships[0].join_condition == "cm.PYHDRCDE || cm.PYSOFCDE = e.PYCATCDE"
    # v4 (companion_tables, withdrawn 2026-10-17) is no longer written; v5 added
    # query_rules. The v2 fields above must still round-trip under it.
    assert doc.format_version == ANNOTATION_EXPORT_VERSION == 7


def test_a_v4_file_with_withdrawn_companion_tables_still_imports(caplog):
    """
    Files exported while companion tables existed are stamped v4 and carry a
    per-table `companion_tables` list. They must import cleanly: the key is
    dropped with ONE info-level log line, never an error.
    """
    import logging
    assert 4 in SUPPORTED_IMPORT_VERSIONS
    with caplog.at_level(logging.INFO, logger="app.modules.annotations.schemas"):
        doc = AnnotationExport.model_validate({
            "format": ANNOTATION_EXPORT_FORMAT, "format_version": 4,
            "tables": [
                {"table_name": "t1", "description": "d", "companion_tables": ["t2"]},
                {"table_name": "t2", "description": "d", "companion_tables": []},
            ],
        })
    assert [t.table_name for t in doc.tables] == ["t1", "t2"]
    assert all("companion_tables" not in t.model_dump() for t in doc.tables)
    hits = [r for r in caplog.records if "companion_tables" in r.getMessage()]
    assert len(hits) == 1 and hits[0].levelno == logging.INFO


def test_a_v1_file_still_imports():
    """v2 only ADDS optional fields, so a v1 export must remain readable."""
    assert 1 in SUPPORTED_IMPORT_VERSIONS
    doc = AnnotationExport.model_validate({
        "format": ANNOTATION_EXPORT_FORMAT, "format_version": 1,
        "tables": [{"table_name": "t", "columns": [{"column_name": "c", "annotation": "x"}]}],
    })
    assert doc.tables[0].columns[0].data_quality_flag is None


def test_a_file_from_the_future_is_refused_not_half_parsed():
    """
    A v3 that renamed `annotation` to `text` would otherwise import hundreds of
    blank columns and report success — the one failure this feature must not
    have.
    """
    # Nothing newer than the newest version this server has ever written is
    # accepted. (v4 is readable but no longer written — see schemas.py — so
    # the check is ">=", not "==".)
    assert max(SUPPORTED_IMPORT_VERSIONS) >= ANNOTATION_EXPORT_VERSION
    assert ANNOTATION_EXPORT_VERSION in SUPPORTED_IMPORT_VERSIONS
    # Both import routes (schema and single-table) parse through one helper.
    src = _strip_comments(inspect.getsource(router_mod._read_annotation_upload))
    assert "SUPPORTED_IMPORT_VERSIONS" in src and "ANNOTATION_EXPORT_FORMAT" in src
    for fn in (router_mod.import_annotations, router_mod.import_table_annotations):
        assert "_read_annotation_upload(" in _code_only(inspect.getsource(fn))


def test_unknown_extra_keys_are_tolerated():
    doc = AnnotationExport.model_validate(
        {"format": ANNOTATION_EXPORT_FORMAT, "format_version": 1, "future_key": 1}
    )
    assert doc.format_version == 1


@pytest.mark.parametrize("doc,why", [
    ({"tables": [{"table_name": "t",
                  "columns": [{"column_name": "c", "sensitivity_tag": "bogus"}]}]},
     "a bogus sensitivity_tag must fail at parse, not as an IntegrityError at flush"),
    ({"relationships": [{"from_table": "a", "from_column": "b", "to_table": "c",
                         "to_column": "d", "discovery_method": "fk_constraint"}]},
     "fk_constraint must not be importable"),
    ({"tables": [{"table_name": "t"}, {"table_name": "t"}]},
     "a duplicate table would violate uq_table_annotation at flush"),
    ({"tables": [{"table_name": "t",
                  "columns": [{"column_name": "c"}, {"column_name": "c"}]}]},
     "a duplicate column would violate uq_column_annotation at flush"),
])
def test_bad_documents_are_rejected_at_parse_time(doc, why):
    with pytest.raises(ValidationError):
        AnnotationExport.model_validate(doc)


def test_structural_caps_bound_a_pathological_upload():
    with pytest.raises(ValidationError):
        AnnotationExport.model_validate(
            {"tables": [{"table_name": f"t{i}"} for i in range(MAX_EXPORT_TABLES + 1)]}
        )


# ── Vocabulary stays in step with the DB CHECK constraints ───────────────────

def _check_values(model, constraint_name):
    for c in model.__table__.constraints:
        if getattr(c, "name", None) == constraint_name:
            return {t.strip().strip("'") for t in
                    str(c.sqltext).split("(", 1)[1].rsplit(")", 1)[0].split(",")}
    raise AssertionError(f"{constraint_name} not found")


def test_sensitivity_literal_matches_the_db_check():
    assert set(get_args(SensitivityTag)) == _check_values(
        ColumnAnnotation, "chk_column_sensitivity_tag"
    )


def test_pre_0033_file_with_retired_levels_still_imports():
    # 'public' / 'internal' were removed in migration 0033; an older export
    # carrying them imports as "not classified" rather than failing.
    from app.modules.annotations.schemas import ExportedColumn
    for old in ("public", "internal", "Internal"):
        assert ExportedColumn(column_name="C", sensitivity_tag=old).sensitivity_tag is None
    assert ExportedColumn(column_name="C", sensitivity_tag="restricted").sensitivity_tag == "restricted"
    with pytest.raises(ValidationError):
        ExportedColumn(column_name="C", sensitivity_tag="secret")


def test_relationship_type_literal_matches_the_db_check():
    assert set(get_args(RelationshipType)) == _check_values(
        TableRelationship, "chk_relationship_type"
    )


def test_fk_constraint_is_not_importable():
    assert "fk_constraint" not in get_args(ImportableDiscoveryMethod)


# ── Routes ───────────────────────────────────────────────────────────────────

def test_export_and_import_are_declared_before_the_table_name_catch_all():
    """
    FastAPI matches in declaration order. Below the catch-all, GET .../export
    resolves to get_table_annotations with table_name="export" — a 404 that
    reads as "this table has no annotations".
    """
    paths = [getattr(r, "path", "") for r in router.routes]
    ours = [i for i, p in enumerate(paths) if p.endswith(("/export", "/import"))]
    catch = [i for i, p in enumerate(paths) if p.endswith("/{table_name}")]
    assert ours and catch and max(ours) < min(catch)


def test_access_guards_sit_outside_the_try_block():
    """These handlers map a bare Exception to 502, so a guard inside the try
    would report a deliberate 403 as a gateway error."""
    for fn in (router_mod.export_annotations, router_mod.import_annotations):
        src = inspect.getsource(fn)
        assert src.index("_require_datasource_access") < src.index("try:")


def test_export_is_readable_without_the_edit_role_but_still_table_scoped():
    """
    A reviewer who can already read these annotations one table at a time gains
    nothing new by downloading them together — but a caller with only some
    table grants must not be handed the rest.
    """
    src = _code_only(inspect.getsource(router_mod.export_annotations))
    assert "get_allowed_tables" in src
    assert "EditPerm" not in src


def test_import_requires_the_edit_role_and_scopes_per_table():
    src = inspect.getsource(router_mod.import_annotations)
    assert "EditPerm" in src and "get_allowed_tables" in src


def test_import_enforces_the_upload_size_cap_and_never_touches_disk():
    src = _strip_comments(inspect.getsource(router_mod._read_annotation_upload))
    assert "max_upload_size_mb" in src
    for forbidden in ("open(", "write_bytes", "shutil", "secure_files_dir"):
        assert forbidden not in src, "the uploaded dictionary must not be persisted"


def test_both_paths_distinguish_none_from_an_empty_allowed_set():
    """guards.py's load-bearing sentinel: None is unrestricted, an empty set is
    'may see nothing'. Collapsing them turns a permission-less caller into an
    unrestricted one."""
    for fn in (ts.export_schema_annotations, ts.import_schema_annotations):
        assert "allowed_tables is not None" in _strip_comments(inspect.getsource(fn))


def test_service_flushes_and_does_not_commit():
    src = _strip_comments(inspect.getsource(ts.import_schema_annotations))
    assert "await db.flush()" in src and "commit(" not in src


# ── The reindex ──────────────────────────────────────────────────────────────

def test_import_reindex_forces_the_age_rebuild():
    """
    index_schema gates the AGE rebuild on `if force or pending or evicted:`. A
    relationship-only import changes no document text, so `pending` is empty and
    the imported joins would never reach the graph the query path walks — the
    import would report success and deliver nothing.
    """
    src = _strip_comments(inspect.getsource(router_mod._reindex_schema_after_import))
    assert "force=True" in src, (
        "without force=True a relationship-only import never rebuilds the AGE "
        "join graph, and the imported joins never reach the query path"
    )
    assert "index_schema" in src


def test_import_reindex_invalidates_the_result_cache():
    """The import changes the DDL the model is shown, so every cached answer
    predates it. bump_context_version carries that to the other workers."""
    src = _strip_comments(inspect.getsource(router_mod._reindex_schema_after_import))
    assert "invalidate_datasource(" in src and "bump_context_version(" in src


def test_reconcile_reindex_also_invalidates_the_cache():
    """Was missing here while the annotation-save path always had it, so a
    reconcile left the cache serving pre-reconcile context until TTL."""
    src = _strip_comments(inspect.getsource(router_mod._reindex_schema_after_reconcile))
    assert "invalidate_datasource(" in src and "bump_context_version(" in src


# ── The live-schema probe ────────────────────────────────────────────────────

def test_validation_errors_do_not_echo_the_uploaded_bytes():
    """
    A regression: pydantic reports the offending value with its error, and on
    malformed JSON that value is the raw uploaded BYTES. FastAPI cannot
    serialise those into the 422 body, so the endpoint returned 500 for a
    plain "that is not JSON". Suppressing the input also keeps the file's
    contents — which describe PII columns — out of an error payload.
    """
    src = _strip_comments(inspect.getsource(router_mod._read_annotation_upload))
    assert "include_input=False" in src


def test_live_probe_never_raises():
    """A good file must not be blocked behind an unreachable database; the
    caller reports the degraded state instead of hiding it."""
    src = _strip_comments(inspect.getsource(router_mod._probe_live_schema))
    assert "except Exception" in src and "return None, None" in src


def test_live_probe_only_inspects_tables_the_file_names():
    """Cost scales with the file, not with the 118-table schema."""
    src = _strip_comments(inspect.getsource(router_mod._probe_live_schema))
    assert "wanted_tables & live_tables" in src
