"""
"Generate with AI" (2026-10-27): the governed data profile and the
draft-only generator. Pure and source-inspection tests — no target database,
no LLM. The governance contract is the point:

  restricted          never SELECTed
  confidential / PII  statistics only — no value, min/max or frequent value
                      ever reaches the prompt
  LOB / binary        name + type only
"""
import asyncio
import inspect

import pytest

from app.modules.annotations import data_profile as dp
from app.modules.annotations import service
from tests.test_annotation_transfer import _code_only

COLUMNS = [
    {"name": "EMP_ID", "type": "NUMBER(10)", "is_primary_key": True},
    {"name": "STATUS", "type": "VARCHAR2(1)"},
    {"name": "NID", "type": "VARCHAR2(20)"},          # PII
    {"name": "SALARY", "type": "NUMBER(12,2)"},       # confidential
    {"name": "TAX_ID", "type": "VARCHAR2(20)"},       # restricted
    {"name": "PHOTO", "type": "BLOB"},
    {"name": "JOINED", "type": "DATE"},
]
ANNOTATIONS = [
    {"column_name": "NID", "pii_flag": True, "sensitivity_tag": None},
    {"column_name": "SALARY", "pii_flag": False, "sensitivity_tag": "confidential"},
    {"column_name": "TAX_ID", "pii_flag": False, "sensitivity_tag": "restricted"},
    {"column_name": "STATUS", "pii_flag": False, "sensitivity_tag": "public"},
]


def _plan():
    return dp.plan_columns("PYEMPMAS", COLUMNS, ANNOTATIONS)


# ── What may be read ─────────────────────────────────────────────────────────

def test_columns_are_split_by_governance_and_type():
    plan = _plan()
    assert plan.values == ["EMP_ID", "STATUS", "JOINED"]
    assert plan.stats_only == ["NID", "SALARY"]
    assert plan.name_only == ["TAX_ID", "PHOTO"]


@pytest.mark.parametrize("engine, fragments", [
    ("postgresql", ['FROM "ORBHRM"."PYEMPMAS" TABLESAMPLE SYSTEM (1.5) LIMIT 2000']),
    ("oracle", ['FROM "PYEMPMAS" SAMPLE (1.5) FETCH FIRST 2000 ROWS ONLY']),
    ("mssql", ["SELECT TOP 2000", "FROM [ORBHRM].[PYEMPMAS] TABLESAMPLE (1.5 PERCENT)"]),
])
def test_sample_sql_never_selects_a_restricted_or_binary_column(engine, fragments):
    plan = _plan()
    sql = dp.build_sample_sql(engine=engine, schema="ORBHRM", table="PYEMPMAS",
                              columns=plan.selected, sample_rows=2000, percent=1.5)
    for f in fragments:
        assert f in sql
    assert "TAX_ID" not in sql and "PHOTO" not in sql
    assert "NID" in sql   # governed columns ARE read, for statistics only


def test_no_sampling_clause_when_the_table_fits():
    sql = dp.build_sample_sql(engine="postgresql", schema="s", table="t", columns=["a"],
                              sample_rows=2000, percent=None)
    assert "TABLESAMPLE" not in sql and sql.endswith("LIMIT 2000")


def test_sample_percent():
    assert dp.sample_percent(None, 2000) is None
    assert dp.sample_percent(1500, 2000) is None
    assert dp.sample_percent(1_000_000, 2000) == 0.6
    assert dp.sample_percent(3000, 2000) == 100.0


def test_unsafe_identifiers_are_refused():
    with pytest.raises(ValueError):
        dp.build_sample_sql(engine="oracle", schema="s", table='T"; DROP', columns=["a"],
                            sample_rows=10, percent=None)


# ── What leaves the module ───────────────────────────────────────────────────

def test_a_governed_column_yields_statistics_only():
    values = ["1234567890", "9876543210", None, "1234567890"]
    stats = dp.profile_column(values, col_type="VARCHAR2(20)", show_values=False)
    assert set(stats) <= {"rows", "non_null_pct", "distinct", "length", "shapes"}
    text = dp.render_column(stats, budget=500)
    assert "1234567890" not in text and "9876543210" not in text
    assert "9999999999" in text and "values withheld" in text


def test_an_ordinary_column_shows_frequent_and_random_values_and_range():
    values = ["A"] * 70 + ["I"] * 25 + ["P"] * 5
    stats = dp.profile_column(values, col_type="VARCHAR2(1)", show_values=True)
    text = dp.render_column(stats, budget=500)
    assert "'A' x70" in text and "'I' x25" in text
    nums = dp.profile_column([1, 5, 3, None], col_type="NUMBER", show_values=True)
    assert (nums["min"], nums["max"]) == (1.0, 5.0)


def test_build_profile_never_carries_a_governed_value():
    plan = _plan()
    result_cols = plan.selected
    rows = [[i, "A", f"NID{i:08d}", 50000 + i, f"2020-01-0{i % 9 + 1}"] for i in range(50)]
    rendered = dp.build_profile(plan, COLUMNS, result_cols, rows)
    assert set(rendered) == {"EMP_ID", "STATUS", "JOINED", "NID", "SALARY"}
    assert "NID000" not in rendered["NID"]
    assert "50000" not in rendered["SALARY"] and "range" not in rendered["SALARY"]
    assert "range" in rendered["EMP_ID"]


def test_a_wide_table_stays_within_the_prompt_budget():
    cols = [{"name": f"C{i}", "type": "VARCHAR2(100)"} for i in range(300)]
    plan = dp.plan_columns("T", cols, [])
    rows = [[f"value-{r}-{c}-" + "x" * 50 for c in range(300)] for r in range(40)]
    rendered = dp.build_profile(plan, cols, [c["name"] for c in cols], rows)
    assert sum(len(v) for v in rendered.values()) <= 300 * dp.per_column_budget(300)
    assert dp.per_column_budget(300) == 120


def test_profile_falls_back_to_first_rows_when_sampling_fails(monkeypatch):
    from app.modules.datasources import schema_inspector
    from app.modules.nl_query import executor

    async def fake_search(config, schema, query):
        return {"objects": [{"name": "PYEMPMAS", "row_count": 1_000_000}]}

    seen = []

    async def fake_execute(config, sql, max_rows=None):
        seen.append(sql)
        if "SAMPLE" in sql:
            raise RuntimeError("ORA-00933 something about the SAMPLE clause")
        return {"columns": ["EMP_ID", "STATUS", "JOINED", "NID", "SALARY"],
                "rows": [[1, "A", "2020-01-01", "X1", 10]]}

    monkeypatch.setattr(schema_inspector, "search_schema_tables", fake_search)
    monkeypatch.setattr(executor, "execute_sql", fake_execute)
    profile = asyncio.run(dp.profile_table(
        config={"engine": "oracle", "datasource_id": "d"}, schema_name="ORBHRM",
        table_name="PYEMPMAS", columns=COLUMNS, annotations=ANNOTATIONS,
    ))
    assert len(seen) == 2 and "SAMPLE" in seen[0] and "SAMPLE" not in seen[1]
    assert profile.method == "first_rows" and profile.sampled_rows == 1
    assert profile.governed == ["NID", "SALARY"] and profile.name_only == ["TAX_ID", "PHOTO"]
    # Driver text is never echoed back (it can quote data); only its type.
    assert all("ORA-00933" not in w for w in profile.warnings)


# ── The generator ────────────────────────────────────────────────────────────

def test_fields_requested_are_the_empty_ones_unless_overwrite():
    existing = {"annotation": "Has text.", "business_description": "", "synonyms": ["a"],
                "semantic_role": None}
    fields = service._fields_to_write(existing, service._GEN_COLUMN_FIELDS, "annotation", overwrite=False)
    assert "annotation" not in fields and "synonyms" not in fields
    assert "business_description" in fields and "semantic_role" in fields
    assert service._fields_to_write(existing, service._GEN_COLUMN_FIELDS, "annotation",
                                    overwrite=False, force_legacy=True)[0] == "annotation"
    assert "extended_annotation" not in service._GEN_COLUMN_FIELDS


def test_generated_fields_are_validated_and_invalid_ones_dropped():
    raw = {
        "annotation": "  Employee status.  ",
        "synonyms": "state, employment status",
        "semantic_role": "status",
        "value_semantics": {"valid_values": [{"nested": 1}]},   # invalid: not scalars
        "unit": None,
        "not_requested": "x",
    }
    out = service._clean_fields(raw, ["annotation", "synonyms", "semantic_role",
                                      "value_semantics", "unit"], allow_value_semantics=True)
    assert out == {"annotation": "Employee status.", "synonyms": ["state", "employment status"],
                   "semantic_role": "status"}


def test_value_semantics_is_never_accepted_for_a_withheld_column():
    out = service._clean_fields({"value_semantics": {"valid_values": ["A", "B"]}},
                                ["value_semantics"], allow_value_semantics=False)
    assert out == {}


def test_the_prompt_never_receives_governed_values():
    """The prompt builder only ever sees the RENDERED profile, which for a
    governed column holds statistics; it also marks them as withheld."""
    prompt = service._build_annotation_prompt(
        table_name="T", schema_name="S", profile_header="Data sample: 10 rows.",
        other_tables=[], existing_table={}, table_fields=["description"],
        batch=[{"name": "NID", "type": "VARCHAR2(20)", "_fields": ["annotation"], "_existing": {}},
               {"name": "TAX_ID", "type": "VARCHAR2(20)", "_fields": ["annotation"], "_existing": {}}],
        profile={"NID": "100% non-null; value shapes: 9999999999 (values withheld: governed column)"},
        governed={"NID"}, name_only={"TAX_ID"},
    )
    assert "sample (governed: values withheld)" in prompt
    assert "not sampled (restricted or binary column)" in prompt


def test_generation_writes_nothing():
    """Drafts only (owner decision): no save path, no commit, no re-index."""
    body = _code_only(inspect.getsource(service.generate_annotations))
    for forbidden in ("put_table_annotations", "commit(", "index_single_table", "db.add("):
        assert forbidden not in body, f"generation must not call {forbidden}"


def test_role_vocabulary_matches_the_editor():
    from pathlib import Path
    editor = Path(__file__).resolve().parents[2] / "web/app/component/datasource/StructuredAnnotationEditor.tsx"
    if not editor.exists():
        pytest.skip("frontend not present")
    src = editor.read_text(encoding="utf-8")
    for role in service._TABLE_ROLES + service._COLUMN_ROLES:
        assert f'"{role}"' in src, f"role {role!r} is not offered by the editor"
