"""Regression cases from the captured context audit, not live-model scores."""
import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from app.modules.nl_query.knowledge_base import few_shot as fs, known_mistakes as km
from app.modules.nl_query.knowledge_base.example_selection import choose_examples, structural_precedent
from app.modules.nl_query.agent.sql_prompt_contract import generation_messages
from app.modules.nl_query.context_builder import build_sql_prompt


def test_oracle_calendar_does_not_exclude_a_real_attendance_example():
    sql = "WITH days AS (SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365) SELECT e.PYEMPCDE FROM ORBHRM.PYEMPMAS e JOIN days d ON e.PYJOINDT <= d.d"
    assert fs._tables_in(sql) == {"PYEMPMAS"}
    assert fs._tables_in('SELECT * FROM SYS.DUAL') == set()
    assert fs._tables_in('SELECT * FROM OTHER.DUAL') == {"DUAL"}
    assert fs._tables_in('SELECT * FROM DUAL', 'postgresql') == {"DUAL"}


def test_pattern_transfer_requires_matching_domain_and_analytical_task():
    assert structural_precedent('List employees in the Officer category', 'Show the designation of employee 000010')
    assert not structural_precedent('List employees in the Officer category', 'How many leave applications did each employee submit?')
    assert not structural_precedent('Count leave applications', 'Show all leave applications')


def test_exact_example_beats_nearby_embedding_and_wrong_task_shape():
    q='List employees in the Officer category'
    rows=[{'question':'Which employee had the most leave applications?','executed_sql':'SELECT 1'},
          {'question':q,'executed_sql':'SELECT 2'},
          {'question':'Show employee designation','executed_sql':'SELECT 3'}]
    chosen=choose_examples(rows,q,[.99,.30,.70],limit=2)
    assert chosen[0] is rows[1]
    assert chosen[1] is rows[2]


def test_examples_keep_sql_but_drop_benchmark_claims_and_editorial_comments():
    block=fs._format_examples([{'question':'List officers', 'executed_sql':"-- Verified result: 479 rows\n-- A curated answer must win\nSELECT PYEMPCDE FROM PYEMPMAS WHERE PYCATCDE = 'CT002'",'_example_source':'curated example'}])
    assert 'Verified result' not in block and 'must win' not in block
    assert '-- Question: List officers' in block and "'CT002'" in block and 'SQL:' in block


class Result:
    def __init__(self, rows):self.rows=rows
    def mappings(self):return self
    def all(self):return self.rows


class DB:
    def __init__(self, rows, fail=False):self.rows=rows;self.fail=fail;self.savepoints=0
    @asynccontextmanager
    async def begin_nested(self):
        self.savepoints+=1
        yield
    async def execute(self, sql, params):
        if self.fail:raise RuntimeError('optional relation missing')
        return Result(self.rows if 'FROM m3_known_mistakes' in str(sql) else [])


def findings(db, question='List leave types and yearly entitlement', tables=None):
    return asyncio.run(km._fetch_confirmed_findings('11111111-1111-1111-1111-111111111111','S','tenant',tables or ['PYCODMAS'],db,question=question))


def test_confirmed_findings_use_question_and_bad_sql_instead_of_shared_hub():
    relevant={'question':'List leave types and yearly entitlement','bad_sql':'SELECT PYYRLATN FROM PYCODMAS',
              'issue':'Wrong entitlement column PYYRLATN; use the entitlement field.', 'occurrences':1,'tables':['PYCODMAS']}
    unrelated={'question':'Average late arrivals per home district','bad_sql':'SELECT PYCNTCDE FROM PYEMPMAS',
               'issue':'Wrong grouping column for home district','occurrences':100,'tables':['PYCODMAS']}
    db=DB([unrelated,relevant]);rows=findings(db)
    assert [r['question'] for r in rows]==[relevant['question']]
    assert rows[0]['bad_sql']==relevant['bad_sql'] and db.savepoints==1


def test_actual_bad_sql_scope_overrides_incorrect_stored_table_manifest():
    row={'question':'List leave types and yearly entitlement','bad_sql':'SELECT * FROM PYCODMAS JOIN SECRET_PAYROLL ON 1=1',
         'issue':'Wrong entitlement field','occurrences':1,'tables':['PYCODMAS']}
    assert findings(DB([row]))==[]


def test_optional_confirmed_findings_failure_is_savepoint_isolated():
    db=DB([],fail=True)
    assert findings(db)==[] and db.savepoints==1


def test_negative_prompt_contains_original_question_sql_and_diagnostic():
    row={'question':'List leave types and yearly entitlement','bad_sql':'SELECT PYYRLATN FROM PYCODMAS',
         'issue':'Wrong entitlement field PYYRLATN','occurrences':1,'tables':['PYCODMAS']}
    block=asyncio.run(km.fetch_known_mistakes('11111111-1111-1111-1111-111111111111','S','tenant',['PYCODMAS'],DB([row]),question=row['question']))
    assert row['question'] in block and row['bad_sql'] in block and row['issue'] in block
    assert 'Rejected SQL' in block


def test_real_system_message_precedes_datasource_evidence():
    messages=generation_messages('### Question\nHow many employees?', 'oracle')
    assert [m.type for m in messages]==['system','human']
    assert 'Plan and verify internally' in messages[0].content
    assert 'SQL only' in messages[0].content and 'result grain' in messages[0].content
    assert messages[1].content=='### Question\nHow many employees?'


def test_one_datasource_umbrella_preserves_both_rule_sources():
    prompt=build_sql_prompt(question='Count employees',schema_name='HR',schema_context='CREATE TABLE HR.EMP (ID INT);',
        join_paths=[],sql_model='test',engine='oracle',layout='context_v3',dialect_rules='LOOKUPS MUST USE COMPANY 999',
        query_rules_context='### DATA SOURCE RULES (written by the team)\nFULL RULE: exclude holidays')
    assert prompt.count('### Datasource Guidance')==1
    assert '### Datasource Rules' not in prompt and '### DATA SOURCE RULES' not in prompt
    assert 'LOOKUPS MUST USE COMPANY 999' in prompt and 'FULL RULE: exclude holidays' in prompt
    assert 'lowercase quoted' not in prompt and 'customerId' not in prompt
