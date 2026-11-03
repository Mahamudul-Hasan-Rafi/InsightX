"""D1–D3 representation/validation/metrics tests, without live services."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.modules.annotations.schemas import (
    TableAnnotationPutPayload, ColumnAnnotationItem, AnnotationExport,
)
from app.modules.annotations.normalized import (
    TABLE_FIELDS, COLUMN_FIELDS, metadata_values, apply_metadata, has_metadata,
)
from app.modules.nl_query.context_builder import table_heading, _build_table_document
from app.modules.nl_query.column_retrieval import column_identity, exact_identifiers, fuse_columns
from eval.footprint import Footprint, extract_footprint
from eval.retrieval_metrics import column_search_metrics


def test_structured_only_columns_and_tables_reach_the_document():
    """2026-10-27: a column/table documented ONLY through structured metadata
    is no longer a bare name in the document — fallback, never override."""
    from app.modules.nl_query.context_builder import (
        column_document_text, column_has_description, effective_table_description,
    )
    col = {"column_name": "C", "annotation": None,
           "business_description": "Working days in the period.", "synonyms": ["paid days", "Days"]}
    doc = _build_table_document("S", "T", "", [col], [])
    assert "  - C: Working days in the period. Also called: Days, paid days." in doc
    assert column_has_description(col)
    # Legacy text always wins, unchanged.
    assert column_document_text({**col, "annotation": "Legacy."}) == "Legacy."
    assert effective_table_description({"description": None, "business_description": "Biz."}) == "Biz."
    assert effective_table_description({"table_description": "Legacy.", "business_description": "Biz."}) == "Legacy."
    assert not column_has_description({"annotation": " ", "business_description": None})


def test_legacy_heading_and_document_are_unchanged_by_deep_metadata():
    legacy = table_heading("S","T","Employee master.")
    assert table_heading("S","T","Employee master.", {"extended_annotation":"Join SQL", "coverage_note":"warning"}) == legacy
    assert legacy == "TABLE: T\nSCHEMA: S\nDESCRIPTION: Employee master."
    assert table_heading("S","T","Employee master.",{"business_description":"   "})==legacy
    col = {"column_name":"C","annotation":"Working days."}
    assert _build_table_document("S","T","Employee master.",[col],[]) == _build_table_document(
        "S","T","Employee master.",[{**col,"synonyms":["paid days"],"unit":"days","extended_annotation":"deep"}],[])


def test_normalized_table_identity_is_deterministic_and_compact():
    m = dict(business_description="Employee master.", synonyms=["staff","employee","staff"],
             grain="one row per employee", semantic_role="master", business_domains=["HR","employee"],
             extended_annotation="DO NOT EMBED",coverage_note="DO NOT EMBED")
    card = table_heading("S","T","legacy",m)
    assert "BUSINESS DESCRIPTION: Employee master." in card
    assert "SYNONYMS: employee\nstaff" in card
    assert "GRAIN: one row per employee" in card and "ROLE: master" in card
    assert "DOMAINS: employee\nHR" in card and "DO NOT EMBED" not in card
    assert table_heading("S","T","legacy",{**m,"synonyms":list(reversed(m["synonyms"]))}) == card


@pytest.mark.parametrize("field,value", [
    ("synonyms","staff"),("synonyms",[" "]),("synonyms",[1]),
    ("business_domains",[False]),("semantic_role",""),
])
def test_invalid_table_metadata_rejected(field,value):
    with pytest.raises(ValidationError):
        TableAnnotationPutPayload(**{field:value})


@pytest.mark.parametrize("value", [[],{"valid_values":{}},{"valid_values":[{}]},
    {"known_invalid_values":"ALL"},{"sentinel_values":{"ALL":False}},
    {"boolean_encoding":{"Y":1}},{"code_domain":42},{"x":float("nan")},
    {"x":("tuple",)},{1:"not a JSON key"},
])
def test_invalid_value_semantics_rejected(value):
    with pytest.raises(ValidationError):
        ColumnAnnotationItem(column_name="C",value_semantics=value)


def test_nullable_fields_and_open_roles_and_value_semantics():
    p = ColumnAnnotationItem(column_name="C",semantic_role="code / dimension",temporal_role="valid_from",
        value_semantics={"valid_values":["A",1,None],"boolean_encoding":{"Y":True,"N":False},
                         "sentinel_values":{"ALL":"all divisions"},"code_domain":"CT","future":{"a":1}})
    assert p.unit is None and p.synonyms is None
    assert p.value_semantics["boolean_encoding"]["N"] is False


def test_patch_omission_preserves_and_explicit_null_clears_only_requested_fields():
    row = SimpleNamespace(**{name:None for name in COLUMN_FIELDS},annotation="human prose",
                          data_quality_flag="stale",coverage_note="coverage",pii_flag=True)
    row.unit="days"; row.synonyms=["paid days"]
    apply_metadata(row,ColumnAnnotationItem(column_name="C",annotation="changed"),COLUMN_FIELDS)
    assert row.unit == "days" and row.synonyms == ["paid days"]
    apply_metadata(row,ColumnAnnotationItem(column_name="C",unit=None),COLUMN_FIELDS)
    assert row.unit is None and row.annotation == "human prose" and row.pii_flag
    assert row.data_quality_flag == "stale" and row.coverage_note == "coverage"
    assert has_metadata(row,COLUMN_FIELDS)


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_edit", [False, True])
async def test_manual_save_preserves_tracking_on_structured_only_patch(monkeypatch, legacy_edit):
    from unittest.mock import AsyncMock, Mock
    from app.modules.annotations import service

    table = SimpleNamespace(id="parent", description=" human table prose ",
        data_quality_flag="stale", coverage_note="table coverage", needs_review=True,
        is_stale=False, **{name: None for name in TABLE_FIELDS})
    column = SimpleNamespace(annotation=" human column prose ", pii_flag=True,
        sensitivity_tag="confidential", data_quality_flag="stale", coverage_note="column coverage",
        needs_review=True, is_stale=False, data_type="NUMBER", last_verified_at="unchanged",
        table_annotation_id="parent", **{name: None for name in COLUMN_FIELDS})
    db = SimpleNamespace(execute=AsyncMock(side_effect=[
        Mock(scalar_one_or_none=lambda: table), Mock(scalar_one_or_none=lambda: column)]),
        flush=AsyncMock(), add=Mock(), delete=AsyncMock())
    monkeypatch.setattr(service, "get_table_annotations", AsyncMock(return_value={}))
    payload = TableAnnotationPutPayload(grain="one row per employee",
        **({"description": "Updated prose"} if legacy_edit else {}),
        annotations=[ColumnAnnotationItem(column_name="C", unit="days",
            **({"annotation": "Updated prose"} if legacy_edit else {}))])
    await service.put_table_annotations("00000000-0000-0000-0000-000000000001", "S", "T", "tenant", payload, db)
    assert table.needs_review is (not legacy_edit) and column.needs_review is (not legacy_edit)
    assert table.grain == "one row per employee" and column.unit == "days"
    assert table.description == ("Updated prose" if legacy_edit else " human table prose ")
    assert column.annotation == ("Updated prose" if legacy_edit else " human column prose ")
    assert column.pii_flag and column.sensitivity_tag == "confidential"
    assert table.data_quality_flag == column.data_quality_flag == "stale"
    assert table.coverage_note == "table coverage" and column.coverage_note == "column coverage"
    assert not table.is_stale and not column.is_stale
    assert column.data_type == "NUMBER" and column.last_verified_at == "unchanged"
    db.delete.assert_not_awaited()


@pytest.mark.parametrize("spoofed", ["tenant_id", "allowed_tables", "clearance"])
def test_column_retrieval_request_rejects_caller_authorization(spoofed):
    from app.modules.nl_query.schemas import ColumnRetrievalRequest
    with pytest.raises(ValidationError):
        ColumnRetrievalRequest(schema_name="S", question="working days", **{spoofed: "admin"})


@pytest.mark.asyncio
async def test_column_retrieval_endpoint_derives_tenant_and_table_grants(monkeypatch):
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from app.core.config import settings
    from app.modules.nl_query import router, column_retrieval
    from app.modules.nl_query.schemas import ColumnRetrievalRequest
    monkeypatch.setattr(settings, "m3_column_index_enabled", True)
    monkeypatch.setattr(router, "get_datasource_name", AsyncMock(return_value="HR"))
    monkeypatch.setattr(router, "get_allowed_datasources", lambda user: {"HR"})
    monkeypatch.setattr(router, "get_allowed_tables", lambda user, ds: {"T"})
    retrieve = AsyncMock(return_value={"columns": []})
    monkeypatch.setattr(column_retrieval, "retrieve_columns", retrieve)
    payload = ColumnRetrievalRequest(schema_name="S", question="working days")
    user = {"tenant_id": "tenant-from-auth"}
    await router.retrieve_columns_endpoint("ds", payload, "db", user)
    retrieve.assert_awaited_once_with("ds", "S", "tenant-from-auth", "working days", "db",
        allowed_tables={"T"}, top_k=20, include_details=False)
    monkeypatch.setattr(router, "get_allowed_datasources", lambda user: {"OTHER"})
    with pytest.raises(HTTPException) as error:
        await router.retrieve_columns_endpoint("ds", payload, "db", user)
    assert error.value.status_code == 403 and retrieve.await_count == 1
    monkeypatch.setattr(router, "get_allowed_datasources", lambda user: {"HR"})
    monkeypatch.setattr(settings, "m3_column_index_enabled", False)
    with pytest.raises(HTTPException) as error:
        await router.retrieve_columns_endpoint("ds", payload, "db", user)
    assert error.value.status_code == 503 and retrieve.await_count == 1


def test_compact_column_identity_fallback_and_semantic_fields():
    row = dict(table_name="T",schema_name="S",column_name="C",annotation="Working days. Long examples\nSQL instructions.",
        synonyms=["proration days","paid days"],semantic_role="measure",unit="days",
        temporal_role="pay_period",data_type="NUMBER",value_semantics={"code_domain":"CT","valid_values":["DO NOT EMBED"]},
        extended_annotation="DO NOT EMBED",coverage_note="DO NOT EMBED")
    card = column_identity(row)
    assert "Working days." in card and "Long examples" not in card and "DO NOT EMBED" not in card
    assert "UNIT: days" in card and "TEMPORAL ROLE: pay_period" in card
    assert "CODE DOMAIN: CT" in card and "SYNONYMS: paid days\nproration days" in card
    assert "BUSINESS DESCRIPTION: Normalized." in column_identity({**row,"business_description":"Normalized."})
    assert column_identity({"table_name":"T","schema_name":"S","column_name":"C"}) == "TABLE: T\nSCHEMA: S\nCOLUMN: C"


def test_exact_identifier_boundaries_and_qualification():
    bare,tables,columns = exact_identifiers('show PYWHOURS and "PYEMPMAS"."PYCATCDE", ORBHRM.T.C')
    assert "PYWHOURS" in bare and "PYCATCDE" not in bare
    assert list(zip(tables,columns)) == [("PYEMPMAS","PYCATCDE"),("T","C")]
    assert "PYWHOURS" not in exact_identifiers("PYWHOURS_TOTAL")[0]
    assert exact_identifiers("other.T.C", "S") == ([], [], [])
    assert exact_identifiers('"s"."T"."C"', "S")[1:] == (["T"], ["C"])


def hit(table,col):
    return {"id":f"{table}.{col}","table_name":table,"schema_name":"S","column_name":col,"embed_model":"m"}


def test_exact_pins_then_fixed_rrf_with_deterministic_ties():
    result = fuse_columns({"exact":[hit("Z","ID")],"dense":[hit("A","DAYS"),hit("B","DAYS")],
                           "lexical":[hit("B","DAYS"),hit("A","DAYS")]},20)
    assert [h["table_name"] for h in result] == ["Z","A","B"]
    assert result[0]["exact_match"] and result[1]["identity_dense_rank"]==1
    assert result[1]["lexical_rank"]==2 and result[-1]["fused_rank"]==3


def test_column_metrics_are_independent_of_ddl_and_table_selection():
    fp = Footprint(columns={("A","DAYS"),("Z","ID")})
    columns = fuse_columns({"exact":[hit("Z","ID")],"dense":[hit("A","DAYS")],"lexical":[]},20)
    m = column_search_metrics(fp,{"columns":columns,"parent_table_best_rank":{"Z":1,"A":2},"best_parent_table_hit":"Z"})
    assert m["column_retrieval_recall@5"] == 1 and m["column_mrr"] == .75
    assert m["best_parent_table_hit_from_columns"] == "Z"
    assert column_search_metrics(fp,None) == {}


def test_table_experiment_channel_metrics_include_equivalents_and_repeated_trials():
    import sys
    scripts = str(Path(__file__).resolve().parents[1]/"scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from evaluate_table_identities import channel_metrics
    trace = [{"table": "ALT", "identity_dense_rank": 2, "final_rank": 1}]
    sc = {"records": [{"case_id": "CASE", "retrieval_trace": trace,
        "retrieval_trace_trials": [trace, [{"table": "ALT", "identity_dense_rank": 4, "final_rank": 2}]]}]}
    cases = [{"id": "CASE", "golden_sql": "SELECT C FROM T",
        "footprint": {"acceptable_tables": {"T": ["ALT"]}}}]
    measured = channel_metrics(sc, cases)
    assert measured["identity_dense_rank"]["mrr"] == .375
    assert measured["final_rank"]["mrr"] == .75
    assert measured["identity_dense_rank"]["recall@5"] == 1
    assert measured["document_dense_rank"]["mrr"] == 0


@pytest.mark.asyncio
async def test_table_experiment_resets_flag_and_keeps_diagnostics_on_restore_failure(tmp_path, monkeypatch):
    import sys, json
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock
    from app.core.config import settings
    scripts = str(Path(__file__).resolve().parents[1]/"scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import evaluate_table_identities as experiment
    @asynccontextmanager
    async def session(): yield None
    monkeypatch.setattr(experiment, "AsyncSessionLocal", session)
    monkeypatch.setattr(experiment, "_resolve_datasource_id", AsyncMock(return_value="synthetic-ds"))
    monkeypatch.setattr(experiment, "_select_cases", lambda *args, **kwargs: [])
    monkeypatch.setattr(experiment, "_build_scorecard", lambda *args, **kwargs: {"records": [], "retrieval": {}})
    monkeypatch.setattr(experiment, "_write", lambda *args: tmp_path/"scorecard.json")
    monkeypatch.setattr(experiment, "RESULTS_DIR", tmp_path)
    baseline = {key: "fixed" for key in ("metadata_digest", "embed_model", "document_digest",
        "model_config_digest", "settings_digest", "identity_digest")}
    monkeypatch.setattr(experiment, "snapshot", AsyncMock(side_effect=[baseline, baseline, baseline,
        RuntimeError("synthetic measurement failure"), RuntimeError("synthetic restoration failure")]))
    flags = []
    async def refresh(suite, normalized):
        flags.append(normalized)
        settings.retrieval_normalized_table_identity_enabled = normalized
        return {}
    monkeypatch.setattr(experiment, "refresh", refresh)
    monkeypatch.setattr(settings, "retrieval_normalized_table_identity_enabled", True)
    with pytest.raises(RuntimeError, match="restoration"):
        await experiment.run(SimpleNamespace(suite="orbhrm", repeat=3, concurrency=1))
    assert flags == [False, True, False]
    assert settings.retrieval_normalized_table_identity_enabled
    report = json.loads(next(tmp_path.glob("*-table-identity-experiment-*.json")).read_text())
    assert report["restore_error"] == "RuntimeError"


def test_reviewed_column_overrides_and_equivalents():
    fp = extract_footprint("SELECT t.c FROM t",{"required_columns":[["T","D"]],
        "ignore_columns":[["T","C"]],"acceptable_columns":{"T.D":["T.E"]}})
    assert fp.columns == {("T","D")}
    assert fp.acceptable_columns[("T","D")] == {("T","E")}


def test_reviewed_reference_corrections_do_not_change_table_or_ddl_gate():
    from eval.footprint import column_footprint
    from eval.datasets import get_suite
    cases={c["id"]:c for c in get_suite("orbhrm").cases_for(include_excluded=True)}
    ordinary=extract_footprint(cases["H09"]["golden_sql"])
    reviewed=column_footprint(cases["H09"],"orbhrm")
    assert ("PYLEVAPR","APPROVED_LEAVES") in ordinary.columns
    assert ("PYLEVAPR","APPROVED_LEAVES") not in reviewed.columns
    assert reviewed.tables==ordinary.tables and ("PYLEVAPR","PYEMPCDE") in reviewed.columns


def test_portable_v1_v2_v3_are_importable():
    for version in (1,2,3):
        doc = AnnotationExport.model_validate({"format":"insightx.annotations","format_version":version,
            "source":{"datasource_name":"test","schema_name":"S","exported_at":"2026-10-02T00:00:00Z"},
            "tables":[{"table_name":"T","business_description":"Current staff","columns":[
                {"column_name":"C","unit":"days","value_semantics":{"code_domain":"CT"}}]}]})
        assert doc.tables[0].columns[0].unit == "days"


def test_curation_requires_review_and_forbids_legacy_and_unknown_fields():
    import sys
    scripts = str(Path(__file__).resolve().parents[1]/"scripts")
    if scripts not in sys.path:
        sys.path.insert(0,scripts)
    from curate_annotations import validate_entries,FORMAT
    doc = {"format":FORMAT,"format_version":1,"entries":[{"table":"T","column":"C","fields":{"unit":"days"},"reviewed":False}]}
    assert validate_entries(doc) == []
    doc["entries"][0]["reviewed"] = True
    assert validate_entries(doc)[0][2].unit == "days"
    doc["entries"][0]["fields"]["annotation"] = "erase legacy"
    with pytest.raises(ValueError):
        validate_entries(doc)


def test_curation_miss_counts_distinguish_absent_evidence_from_zero(tmp_path):
    import sys, json
    scripts = str(Path(__file__).resolve().parents[1]/"scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from curate_annotations import usage_counts
    path = tmp_path/"table-only.json"
    path.write_text(json.dumps({"records": [{"retrieval": {"missing_tables": ["T"]}}]}))
    _, _, misses, evidence = usage_counts(None, path)
    assert evidence == {"table"} and misses["T"] == 1
    path.write_text(json.dumps({"cases": [{"retrieval": {"missing_retrieved_columns": []}}]}))
    _, _, misses, evidence = usage_counts(None, path)
    assert evidence == {"column"} and misses[("T", "C")] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("apply",[False,True])
async def test_curation_dry_run_and_reviewed_apply_preserve_legacy(tmp_path,monkeypatch,apply,capsys):
    import sys
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock,Mock
    scripts=str(Path(__file__).resolve().parents[1]/"scripts")
    if scripts not in sys.path: sys.path.insert(0,scripts)
    import curate_annotations as curator
    from app.modules.datasources import service,schema_inspector
    from app.modules.nl_query import context_builder,result_cache
    row=SimpleNamespace(table_name="T",column_name="C",annotation="human prose",unit="days",
        data_quality_flag="stale",coverage_note="keep",pii_flag=True,is_stale=False)
    table=SimpleNamespace(table_name="T",description="human table")
    db=SimpleNamespace(execute=AsyncMock(side_effect=[Mock(scalars=lambda:Mock(all=lambda:[table])),
        Mock(scalars=lambda:Mock(all=lambda:[row]))]),commit=AsyncMock(),rollback=AsyncMock(),add=Mock())
    @asynccontextmanager
    async def session(): yield db
    monkeypatch.setattr(curator,"AsyncSessionLocal",session)
    monkeypatch.setattr(curator,"assert_datasource",AsyncMock())
    monkeypatch.setattr(service,"get_datasource_runtime_config",AsyncMock(return_value={"engine":"test"}))
    monkeypatch.setattr(schema_inspector,"inspect_table_columns",AsyncMock(return_value=[{"name":"C"}]))
    bump=AsyncMock(); monkeypatch.setattr(result_cache,"bump_context_version",bump)
    cache=Mock(); monkeypatch.setattr(result_cache,"get_cache",lambda:cache)
    monkeypatch.setattr(context_builder,"index_single_table",AsyncMock(return_value=True))
    path=tmp_path/"reviewed.json"
    path.write_text(__import__("json").dumps({"format":curator.FORMAT,"format_version":1,"entries":[
        {"table":"T","column":"C","fields":{"unit":"hours"},"reviewed":True}]}))
    args=SimpleNamespace(datasource_id="00000000-0000-0000-0000-000000000001",tenant="test",
        schema="S",command="import",input=str(path),apply=apply)
    await curator.run(args)
    assert row.unit == ("hours" if apply else "days")
    assert row.annotation=="human prose" and row.pii_flag and row.data_quality_flag=="stale" and row.coverage_note=="keep"
    assert bump.await_count == int(apply)
    assert db.commit.await_count == (2 if apply else 0)
    assert '"before": "days", "after": "hours"' in capsys.readouterr().out


@pytest.mark.asyncio
@pytest.mark.parametrize("failure",["introspection","missing_column"])
async def test_curation_validates_every_target_before_any_write(tmp_path,monkeypatch,failure):
    import sys,json
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock,Mock
    scripts=str(Path(__file__).resolve().parents[1]/"scripts")
    if scripts not in sys.path: sys.path.insert(0,scripts)
    import curate_annotations as curator
    from app.modules.datasources import service,schema_inspector
    db=SimpleNamespace(execute=AsyncMock(return_value=Mock(scalars=lambda:Mock(all=lambda:[]))),
        commit=AsyncMock(),add=Mock())
    @asynccontextmanager
    async def session(): yield db
    monkeypatch.setattr(curator,"AsyncSessionLocal",session)
    monkeypatch.setattr(curator,"assert_datasource",AsyncMock())
    monkeypatch.setattr(service,"get_datasource_runtime_config",AsyncMock(return_value={"engine":"test"}))
    result=RuntimeError("synthetic introspection failure") if failure=="introspection" else [{"name":"C"}]
    monkeypatch.setattr(schema_inspector,"inspect_table_columns",AsyncMock(side_effect=[[{"name":"C"}],result]))
    path=tmp_path/"reviewed.json"
    path.write_text(json.dumps({"format":curator.FORMAT,"format_version":1,"entries":[
        {"table":"T","column":"C","fields":{"unit":"hours"},"reviewed":True},
        {"table":"U","column":"UNKNOWN","fields":{"unit":"hours"},"reviewed":True}]}))
    args=SimpleNamespace(datasource_id="00000000-0000-0000-0000-000000000001",tenant="test",
        schema="S",command="import",input=str(path),apply=True)
    with pytest.raises((ValueError,RuntimeError)): await curator.run(args)
    db.add.assert_not_called(); db.commit.assert_not_awaited()
