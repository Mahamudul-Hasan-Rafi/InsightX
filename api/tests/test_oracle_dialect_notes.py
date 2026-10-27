"""Oracle syntax guidance must work for both legacy HR and quoted schemas."""
import pytest

from app.modules.nl_query.context_builder import build_sql_prompt


@pytest.mark.parametrize("schema,ddl", [
    ("ORBHRM", 'CREATE TABLE ORBHRM."PYEMPMAS" ("PYEMPCDE" VARCHAR2(6));'),
    ("EKYC", 'CREATE TABLE EKYC."account" ("customerId" VARCHAR2(20));'),
])
def test_oracle_notes_preserve_datasource_identifier_case(schema, ddl):
    prompt = build_sql_prompt(
        question="Count records", schema_name=schema, schema_context=ddl,
        join_paths=[], sql_model="test", engine="oracle",
    )
    assert ddl in prompt
    notes = prompt.split("### SQL Dialect Notes", 1)[1].split("RULES", 1)[0]
    assert "unquoted identifiers\n    are folded to uppercase" in notes
    assert "Do not change case inside quotes" in notes
    assert "FETCH FIRST N ROWS ONLY" in notes
    assert "CONCAT accepts exactly two arguments" in notes
    assert "lowercase quoted" not in prompt
    assert "FROM account will FAIL" not in prompt
    assert "customerId" not in notes
    assert "productType" not in notes
