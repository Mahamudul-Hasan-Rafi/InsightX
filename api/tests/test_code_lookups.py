"""
Generic lookup tables (migration 0026) — pure-function contract tests.

No database, no target datasource, no embedder: every function exercised here
is pure by design (SQL builders, key hashing, hierarchy grouping, rendering,
fusion), so the safety and neutrality contracts are pinned without a live DB.
"""
import pytest
from pydantic import ValidationError

from app.modules.code_domains import data_browser as db_
from app.modules.code_domains import rendering
from app.modules.code_domains.indexer import build_lookup_sql, group_hierarchy
from app.modules.code_domains.retrieval import (
    GroundingResult,
    drop_rows_covered_by_domains,
    exact_tokens,
    lexical_query,
    select_row_ids,
)
from app.modules.code_domains.schemas import CodeLookupSourceCreate, RowAnnotationUpsert
from app.modules.nl_query.context_builder import rank_fusion


# ── Declaration schema: every hint optional, CHECK constraints mirrored ─────

def test_a_flat_declaration_needs_only_the_table():
    src = CodeLookupSourceCreate(schema_name="S", table_name="T")
    assert src.structure_kind() == "flat"
    assert src.reference_format == "code_only"


def test_category_needs_code_and_label():
    with pytest.raises(ValidationError):
        CodeLookupSourceCreate(schema_name="S", table_name="T", discriminator_column="D", code_column="C")


def test_hierarchy_needs_code_and_defaults_root_marker_to_null():
    with pytest.raises(ValidationError):
        CodeLookupSourceCreate(schema_name="S", table_name="T", parent_column="P")
    src = CodeLookupSourceCreate(schema_name="S", table_name="T", parent_column="P", code_column="C")
    assert src.structure_kind() == "hierarchy" and src.root_markers == [None]


def test_category_and_hierarchy_are_mutually_exclusive():
    with pytest.raises(ValidationError):
        CodeLookupSourceCreate(schema_name="S", table_name="T", discriminator_column="D",
                               code_column="C", label_column="L", parent_column="P")


def test_root_markers_accept_punctuation_and_dedupe_blank_to_null():
    src = CodeLookupSourceCreate(schema_name="S", table_name="T", parent_column="P",
                                 code_column="C", root_markers=["***", "", None, "***"])
    assert src.root_markers == ["***", None]


def test_legacy_filter_pair_is_folded_into_row_filters():
    src = CodeLookupSourceCreate(schema_name="S", table_name="T", filter_column="F", filter_value="999")
    assert [f.model_dump() for f in src.row_filters] == [{"column": "F", "value": "999"}]
    assert src.filter_column is None


def test_unsafe_filter_values_and_identifiers_are_refused():
    with pytest.raises(ValidationError):
        CodeLookupSourceCreate(schema_name="S", table_name="T", row_filters=[{"column": "F", "value": "1' OR '1'='1"}])
    with pytest.raises(ValidationError):
        CodeLookupSourceCreate(schema_name="S", table_name="X; DROP TABLE y")


def test_parts_needs_a_composite_key_and_concatenated_needs_a_category():
    with pytest.raises(ValidationError):
        CodeLookupSourceCreate(schema_name="S", table_name="T", key_columns=["A"], reference_format="parts")
    src = CodeLookupSourceCreate(schema_name="S", table_name="T", reference_format="concatenated")
    assert src.reference_format == "code_only"


def test_row_annotation_payload_is_validated():
    ok = RowAnnotationUpsert(row_key={"CODE": "001"}, annotation="  sick leave  ", synonyms=["Sick", "sick", ""])
    assert ok.annotation == "sick leave" and ok.synonyms == ["Sick"]
    with pytest.raises(ValidationError):
        RowAnnotationUpsert(row_key={}, annotation="x")
    with pytest.raises(ValidationError):
        RowAnnotationUpsert(row_key={"A": "1"}, annotation="   ")


# ── Row identity ──────────────────────────────────────────────────────────────

def test_norm_value_is_engine_neutral():
    assert db_.norm_value("LV   ") == "LV"
    assert db_.norm_value("") is None and db_.norm_value(None) is None
    assert db_.norm_value(3.0) == "3" and db_.norm_value(3.5) == "3.5"


def test_key_hash_ignores_column_case_and_padding():
    assert db_.row_key_hash({"code": "001 "}) == db_.row_key_hash({"CODE": "001"})
    assert db_.row_key_hash({"CODE": "001"}) != db_.row_key_hash({"CODE": "002"})


def test_key_resolution_prefers_declared_then_pk_then_fingerprint():
    storable = ["A", "B", "C"]
    assert db_.resolve_row_key(declared=["B"], pk_columns=["A"], storable_columns=storable) == (["B"], "declared")
    assert db_.resolve_row_key(declared=None, pk_columns=["A"], storable_columns=storable) == (["A"], "pk")
    assert db_.resolve_row_key(declared=None, pk_columns=[], storable_columns=storable) == (storable, "fingerprint")


def test_a_governed_key_column_degrades_to_the_fingerprint():
    # "SSN" is not storable (governed) — a key containing it can never be stored.
    assert db_.resolve_row_key(declared=None, pk_columns=["SSN"], storable_columns=["A"]) == (["A"], "fingerprint")


def test_snapshot_keeps_only_storable_columns_and_caps_values():
    snap = db_.snapshot_of({"A": "x" * 500, "SSN": "123"}, ["A"])
    assert set(snap) == {"A"} and len(snap["A"]) == db_.SNAPSHOT_VALUE_MAX


# ── SQL builders: quoting, literals, pagination per engine ───────────────────

TYPES = {"CODE": "VARCHAR2(10)", "N": "NUMBER(5)", "NOTE": "CLOB", "D": "DATE"}


@pytest.mark.parametrize("engine,tail", [
    ("postgresql", "LIMIT 51 OFFSET 100"),
    ("oracle", "OFFSET 100 ROWS FETCH NEXT 51 ROWS ONLY"),
    ("mssql", "OFFSET 100 ROWS FETCH NEXT 51 ROWS ONLY"),
])
def test_page_sql_paginates_natively_and_fetches_one_extra(engine, tail):
    sql = db_.build_page_sql(engine=engine, schema="HR", table="LOOKUP", columns=["CODE", "N"], types=TYPES,
                             order_columns=["CODE"], descending=False, offset=100, limit=50, filters=[])
    assert sql.endswith(tail) and "ORDER BY" in sql


def test_oracle_stays_unqualified_but_postgres_is_schema_qualified():
    ora = db_.build_page_sql(engine="oracle", schema="HR", table="T", columns=["CODE"], types=TYPES,
                             order_columns=[], descending=False, offset=0, limit=10, filters=[])
    pg = db_.build_page_sql(engine="postgresql", schema="hr", table="t", columns=["CODE"], types=TYPES,
                            order_columns=[], descending=False, offset=0, limit=10, filters=[])
    assert 'FROM "T"' in ora and 'FROM "hr"."t"' in pg


def test_lob_columns_are_never_ordered():
    sql = db_.build_page_sql(engine="oracle", table="T", columns=["NOTE", "CODE"], types=TYPES,
                             order_columns=["NOTE"], descending=True, offset=0, limit=5, filters=[])
    assert 'ORDER BY "CODE" DESC' in sql


def test_literals_escape_quotes_and_numbers_stay_numeric():
    assert db_.sql_literal("O'BRIEN") == "'O''BRIEN'"
    assert db_.sql_literal("12", numeric=True) == "12"
    assert db_.sql_literal("12; DROP", numeric=True) == "'12; DROP'"


def test_match_sql_only_narrows_on_comparable_key_columns():
    sql = db_.build_match_sql(engine="oracle", table="T", columns=["CODE", "D"], types=TYPES,
                              filters=[{"column": "N", "value": "999"}], row_key={"CODE": "LV", "D": "2024-01-01"})
    assert "\"CODE\" = 'LV'" in sql and '"N" = 999' in sql
    assert '"D" =' not in sql  # a date literal is NLS-dependent: verified in Python instead


def test_contains_filter_is_an_escaped_case_insensitive_like():
    sql = db_.build_page_sql(engine="postgresql", table="T", columns=["CODE"], types=TYPES, order_columns=[],
                             descending=False, offset=0, limit=5, filters=[], contains=("CODE", "o'b"))
    assert "UPPER(CAST(\"CODE\" AS TEXT)) LIKE '%O''B%'" in sql


def test_unsafe_identifiers_never_reach_sql():
    with pytest.raises(ValueError):
        db_.build_page_sql(engine="oracle", table='T"; DROP', columns=["CODE"], types=TYPES,
                           order_columns=[], descending=False, offset=0, limit=5, filters=[])


# ── Indexer: hierarchy grouping + generalized lookup SQL ─────────────────────

def test_hierarchy_groups_children_under_each_parent():
    rows = [[None, "LV", "Leave"], ["LV", "001", "Annual"], ["LV", "002", "Sick"],
            ["***", "CT", "Category"], ["CT", "001", "Officer"], ["LV", "001", "dup"]]
    groups, labels = group_hierarchy(rows, [None, "***"])
    assert groups == {"LV": [{"code": "001", "label": "Annual"}, {"code": "002", "label": "Sick"}],
                      "CT": [{"code": "001", "label": "Officer"}]}
    assert labels["LV"] == "Leave"


def test_hierarchy_skips_self_parented_rows_and_keeps_orphans():
    groups, _ = group_hierarchy([["X", "X", "loop"], ["GHOST", "1", "child"]], [None])
    assert "X" not in groups and groups["GHOST"] == [{"code": "1", "label": "child"}]


def test_lookup_sql_keeps_null_parents_for_a_hierarchy_and_applies_every_filter():
    sql = build_lookup_sql({"table_name": "T", "parent_column": "P", "code_column": "C",
                            "row_filters": [{"column": "CO", "value": "999"}, {"column": "ACT", "value": "Y"}]},
                           "oracle")
    assert '"P" IS NOT NULL' not in sql and "\"CO\" = '999'" in sql and "\"ACT\" = 'Y'" in sql
    assert sql.startswith('SELECT "P", "C", "C"')  # label falls back to the code


def test_lookup_sql_is_schema_qualified_on_postgresql_only():
    # PostgreSQL sets no search_path, so a bare name resolved to public and the
    # group read failed ("relation code_value_view does not exist").
    src = {"schema_name": "erp", "table_name": "code_value_view", "discriminator_column": "code_group",
           "code_column": "code_id", "label_column": "code_label"}
    assert 'FROM "erp"."code_value_view" WHERE' in build_lookup_sql(src, "postgresql")
    # Oracle keeps the unqualified name: its executor sets CURRENT_SCHEMA.
    assert 'FROM "code_value_view" WHERE' in build_lookup_sql({**src, "schema_name": "ERP"}, "oracle")


def test_category_lookup_sql_is_unchanged_for_a_legacy_declaration():
    sql = build_lookup_sql({"table_name": "PYCODMAS", "discriminator_column": "PYHDRCDE",
                            "code_column": "PYSOFCDE", "label_column": "PYCODDES",
                            "filter_column": "PYCOMCDE", "filter_value": "999"}, "oracle")
    assert sql == ('SELECT "PYHDRCDE", "PYSOFCDE", "PYCODDES" FROM "PYCODMAS" WHERE "PYHDRCDE" IS NOT NULL '
                   "AND \"PYSOFCDE\" IS NOT NULL AND \"PYCOMCDE\" = '999' ORDER BY \"PYHDRCDE\", \"PYSOFCDE\"")


# ── Rendering ────────────────────────────────────────────────────────────────

def test_a_value_without_a_note_keeps_the_pre_0026_document():
    values = [{"code": "001", "label": "ANNUAL LEAVE"}]
    kw = dict(table="T", discriminator_column="D", discriminator_value="LV", code_column="C",
              label_column="L", reference_format="code_only", approved_label=None)
    plain = rendering.build_domain_document(values=values, **kw)
    noted = rendering.build_domain_document(values=[{**values[0], "note": "what HR calls vacation"}], **kw)
    assert plain.endswith("VALUES (1): ANNUAL LEAVE")
    assert noted.endswith("VALUES (1): ANNUAL LEAVE (what HR calls vacation)")


def test_row_document_leads_with_the_meaning():
    doc = rendering.build_row_document(table="T", row_key={"CODE": "LV003"}, key_kind="pk", code_column="CODE",
                                       label_column="DESC", snapshot={"CODE": "LV003", "DESC": "MEDICAL", "X": "y"},
                                       annotation="Sick leave", synonyms=["sick", "medical leave"])
    lines = doc.splitlines()
    assert lines[0] == "LOOKUP ROW: T" and lines[1] == "MEANING: Sick leave"
    assert "ALSO CALLED: sick, medical leave" in doc and "LABEL: MEDICAL" in doc and "X = y" in doc


def test_row_block_is_empty_for_no_rows_and_names_the_join():
    assert rendering.render_code_row_block([], "HR") == ""
    block = rendering.render_code_row_block([{
        "table": "LEAVES", "row_key": {"CODE": "3"}, "key_kind": "pk", "snapshot": {"CODE": "3"},
        "annotation": "sick leave", "synonyms": None,
        "source": {"code_column": "CODE", "reference_format": "code_only"},
    }], "HR")
    assert "TABLE HR.LEAVES" in block and "JOIN: LEAVES.CODE = <referencing column>" in block
    assert "CODE = '3'" in block and "-- meaning: sick leave" in block


def test_composite_keys_render_one_equality_per_part():
    hint = rendering.row_join_hint("T", {"reference_format": "parts"}, [("A", "1"), ("B", "2")])
    assert hint == "T.A = <referencing A> AND T.B = <referencing B>"


def test_fingerprint_keys_display_only_the_code_column():
    key = rendering.display_key({"A": "1", "CODE": "X", "B": "2"}, "fingerprint", "CODE")
    assert key == [("CODE", "X")]


# ── Retrieval: fusion, floor, dedupe, neutrality ─────────────────────────────

def test_dense_only_hits_need_the_floor_but_lexical_and_exact_do_not():
    ranked = select_row_ids(dense=["a", "b", "c"], sims={"a": 0.9, "b": 0.1, "c": 0.05},
                            lexical=["c"], exact=["d"], top_k=10, min_similarity=0.3, fuse=rank_fusion)
    ids = dict(ranked)
    assert ids == {"a": "similarity", "c": "lexical", "d": "exact"}


def test_row_top_k_is_respected():
    dense = [str(i) for i in range(40)]
    ranked = select_row_ids(dense=dense, sims={d: 0.9 for d in dense}, lexical=[], exact=[],
                            top_k=15, min_similarity=0.3, fuse=rank_fusion)
    assert len(ranked) == 15 and ranked[0][0] == "0"


def test_query_builders_only_emit_safe_tokens():
    # Stopwords ("how", "many", "in") and pure digits are dropped; plurals fold.
    assert lexical_query("How many sick-leaves in 2024?") == "sick:* | leave:*"
    assert exact_tokens("code LV003 or x") == ["code", "lv003", "or"]


def test_rows_already_folded_into_a_domain_are_dropped():
    domains = [{"table": "PYCODMAS", "discriminator_value": "LV",
                "values": [{"code": "003", "label": "MEDICAL", "note": "sick leave"}]}]
    row = {"table": "PYCODMAS", "snapshot": {"PYHDRCDE": "LV", "PYSOFCDE": "003"},
           "source": {"discriminator_column": "PYHDRCDE", "code_column": "PYSOFCDE"}}
    other = {**row, "snapshot": {"PYHDRCDE": "CT", "PYSOFCDE": "003"}}
    assert drop_rows_covered_by_domains([row, other], domains) == [other]


def test_row_context_alone_makes_grounding_non_empty():
    assert GroundingResult().is_empty()
    assert not GroundingResult(code_row_context="### CODE VALUES\n").is_empty()
