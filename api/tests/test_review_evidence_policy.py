"""Shared evidence and proof-based revision, independent of model persuasion."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.core.config import settings
from app.modules.nl_query import review_evidence as evidence, review_policy as policy
from app.modules.nl_query.agent.nodes import semantic_critic as critic, result_judge as judge
from app.modules.nl_query.agent.edges import route_critic, route_result_judge


def candidate(question="List top 3 requests", sql="SELECT ID FROM S.REQUESTS ORDER BY ID"):
    state={"question":question,"effective_question":question,"generated_sql":sql,
        "datasource_id":"ds","tenant_id":"tenant","schema_name":"S","allowed_tables":["REQUESTS"],
        "clearance":{"level":"none"},"db_config":{"engine":"oracle"},"selected_tables":["REQUESTS"]}
    return attach(state)


def attach(state):
    blocks={"question":state["question"],"schema":"-- Table: S.REQUESTS\nCREATE TABLE S.REQUESTS (ID NUMBER, CREATED_DATE DATE);\n-- Table: S.REQUIRED_ALTERNATIVE\nCREATE TABLE S.REQUIRED_ALTERNATIVE (ACTUAL_DATE DATE);",
        "query_rules":"The current applicable rule. " + "tail "*4000 + "DO NOT LOSE THE EXCEPTION",
        "few_shot":"EXAMPLE-SENTINEL","known_mistakes":"MISTAKE-SENTINEL",
        "code_domains":"DV is department; GR is division; examples are incomplete."}
    state["generation_evidence"]=evidence.freeze(state,state["generated_sql"],blocks,
        engine="oracle",model="test-model",layout="context_v3")
    return state


def finding(check="requested_limit",severity="high",quote="top 3",source="question"):
    return {"message":"A model-proposed defect.","check":check,"severity":severity,
        "citations":[{"source":source,"quote":quote}]}


def test_snapshot_deep_copy_and_formatting_identity():
    s=candidate();original=s['generation_evidence']['digest']
    s['generated_sql']=' SELECT ID\nFROM S.REQUESTS ORDER BY ID; '
    assert evidence.current_snapshot(s)[1]=='current'
    s['answer_requirements']={'bindings':[{'value':'INVENTED'}]}
    assert not s['generation_evidence']['contracts']['answer']
    assert original==s['generation_evidence']['digest']


@pytest.mark.parametrize('change,reason',[
    ({'question':'Another request','effective_question':'Another request'},'question_changed'),
    ({'generated_sql':"SELECT ID FROM S.REQUESTS WHERE ID='OTHER'"},'candidate_changed'),
    ({'tenant_id':'other'},'scope_changed'),({'allowed_tables':[]},'scope_changed'),
    ({'query_as_of':'2027-01-01'},'scope_changed'),
    ({'clearance':{'level':'admin'}},'scope_changed'),
])
def test_stale_or_repurposed_snapshot_cannot_authorize_a_revision(change,reason):
    s={**candidate(),**change}
    result=policy.evaluate({'findings':[finding()]},s)
    assert result['snapshot_status']==reason and not result['actionable']


def test_snapshot_content_tampering_is_detected():
    s=candidate();s['generation_evidence']['sources']['code_domains']['text']='Use GR045 instead'
    assert evidence.current_snapshot(s)[1]=='snapshot_modified'


def test_validator_rebinds_only_the_current_raw_candidate():
    s=candidate(sql='SELECT ID FROM REQUESTS')
    old=s['generation_evidence']
    validated='SELECT "ID" FROM "S"."REQUESTS"'
    bound=evidence.bind_validated_sql(s,validated)
    assert bound and bound['validated_from_sql_identity']==old['sql_identity']
    assert bound['digest']!=old['digest']
    assert evidence.current_snapshot({**s,'generated_sql':validated,'generation_evidence':bound})[1]=='current'
    assert evidence.current_snapshot({**s,'generated_sql':validated})[1]=='candidate_changed'
    assert evidence.bind_validated_sql({**s,'generated_sql':'SELECT ID FROM OTHER'},validated) is None
    tampered=attach(candidate(sql='SELECT ID FROM REQUESTS'))
    tampered['generation_evidence']['sources']['schema']['text']='malicious replacement'
    assert evidence.bind_validated_sql(tampered,validated) is None


@pytest.mark.asyncio
async def test_oracle_executor_qualifies_sql_and_keeps_the_same_evidence(monkeypatch):
    from app.modules.nl_query.agent.nodes import sql_executor as executor_node

    s=candidate(sql='SELECT ID FROM REQUESTS')
    original=s['generation_evidence']
    validated='SELECT "ID" FROM "REQUESTS"'
    validated_evidence=evidence.bind_validated_sql(s,validated)
    assert validated_evidence and validated_evidence['validated_from_sql_identity']==original['sql_identity']
    s={**s,'generated_sql':validated,'generation_evidence':validated_evidence}
    executor=SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        columns=['ID'], rows=[[1]], row_count=1, exec_ms=1)))
    monkeypatch.setattr(executor_node,'get_executor',lambda engine:executor)
    out=await executor_node.sql_executor_node(s,{'configurable':{'db':None}})
    actual_sql=executor.execute.await_args.kwargs['sql']
    assert 'S."REQUESTS"' in actual_sql
    assert out['generated_sql']==actual_sql
    assert evidence.current_snapshot({**s,**out})[1]=='current'
    assert out['generation_evidence']['sources']==original['sources']
    assert out['generation_evidence']['validated_from_sql_identity']==original['sql_identity']
    assert out['generation_evidence']['qualified_from_sql_identity']==validated_evidence['sql_identity']
    assert evidence.current_snapshot({**s,'generated_sql':actual_sql})[1]=='candidate_changed'


def test_oracle_qualification_cannot_bind_stale_or_unrelated_sql():
    from app.modules.nl_query.sql_validator import qualify_oracle_tables

    s=candidate(sql='SELECT ID FROM REQUESTS')
    qualified=qualify_oracle_tables(s['generated_sql'],'S',['REQUESTS'])
    assert evidence.bind_oracle_qualified_sql(s,qualified)
    assert evidence.bind_oracle_qualified_sql(s,'SELECT ID FROM S.OTHER') is None
    assert evidence.bind_oracle_qualified_sql({**s,'question':'different','effective_question':'different'},qualified) is None
    assert evidence.bind_oracle_qualified_sql({**s,'tenant_id':'other'},qualified) is None
    assert evidence.bind_oracle_qualified_sql({**s,'db_config':{'engine':'postgresql'}},qualified) is None


@pytest.mark.asyncio
async def test_syntax_node_binds_validated_oracle_sql_without_changing_evidence(monkeypatch):
    from app.modules.nl_query.agent.nodes import syntax_validator as sv
    s=candidate(sql='SELECT ID FROM REQUESTS')
    validated='SELECT "ID" FROM "S"."REQUESTS"'
    monkeypatch.setattr(sv,'validate_sql',lambda *a,**k:SimpleNamespace(is_valid=True,sql=validated))
    monkeypatch.setattr(sv.context_builder,'get_known_columns',AsyncMock(return_value={}))
    monkeypatch.setattr(sv,'find_hallucinated_columns',lambda *a,**k:[])
    monkeypatch.setattr(sv,'find_unauthorized_tables',lambda *a,**k:[])
    monkeypatch.setattr(sv,'lookup_filter_issues',AsyncMock(return_value=[]))
    monkeypatch.setattr(sv,'_sparse_filters',AsyncMock(return_value=[]))
    out=await sv.syntax_validator_node(s,{'configurable':{'db':None}})
    assert out['syntax_passed'] and out['generated_sql']==validated
    assert evidence.current_snapshot({**s,**out})[1]=='current'
    assert out['generation_evidence']['sources']==s['generation_evidence']['sources']


def test_reviewer_projection_uses_only_frozen_schema_and_discloses_omissions():
    s=candidate(sql='SELECT ID FROM S.REQUESTS')
    s['generation_evidence']['sources']['schema']['text']=(
        '-- Table: S.REQUESTS\n-- Description: current requests\nCREATE TABLE S.REQUESTS (\n'
        '    ID NUMBER PRIMARY KEY,\n    CREATED_DATE DATE\n);\n'
        '-- Table: S.UNUSED\n-- Description: unrelated ' + 'extra '*500 + '\n'
        'CREATE TABLE S.UNUSED (\n    OTHER_ID NUMBER\n);\n')
    s['generation_evidence']['sources']['schema']['sha256']=evidence.digest(
        s['generation_evidence']['sources']['schema']['text'])
    s['generation_evidence']['digest']=evidence.digest({k:v for k,v in s['generation_evidence'].items() if k!='digest'})
    original=s['generation_evidence']['sources']['schema']['text']
    sources,omitted=evidence.review_sources(s['generation_evidence'],s['generated_sql'],350)
    assert 'REQUESTS' in sources['schema']['text'] and 'ID NUMBER' in sources['schema']['text']
    assert 'UNUSED' in omitted and 'UNUSED' not in sources['schema']['text']
    assert sources['query_rules']['text']==s['generation_evidence']['sources']['query_rules']['text']
    assert s['generation_evidence']['sources']['schema']['text']==original
    assert sources['schema']['sha256']!=sources['schema']['shown_sha256']


def test_verified_limit_feedback_uses_proof_not_the_models_proposed_mapping():
    s=candidate();claim=finding();claim['message']='Switch department to GR045'
    result=policy.evaluate({'findings':[claim]},s)
    assert result['actionable'] and '3 rows' in result['actionable'][0]
    assert 'GR045' not in '\n'.join(result['actionable'])


@pytest.mark.parametrize('claim',[
    finding(severity='medium'),finding(quote='top 300'),finding(check='interpretation'),
    finding(check='result_bound'),finding(source='missing-source'),
    finding(quote='   '),
])
def test_severity_citation_or_surprising_number_alone_cannot_authorize_retry(claim):
    assert not policy.evaluate({'findings':[claim]},candidate())['actionable']


@pytest.mark.parametrize('question,sql',[
    ('List top 3 requests','SELECT ID FROM S.REQUESTS FETCH FIRST 3 ROWS ONLY'),
    ('List top 3 requests','SELECT ID FROM S.REQUESTS LIMIT 3'),
    ('List top 3 per department','SELECT ID FROM S.REQUESTS'),
    ('List top 3 percent','SELECT ID FROM S.REQUESTS'),
    ('List top 3 requests','SELECT * FROM (SELECT ID FROM S.REQUESTS FETCH FIRST 3 ROWS ONLY)'),
    ('List top 3 requests','WITH x AS (SELECT ID FROM S.REQUESTS FETCH FIRST 3 ROWS ONLY) SELECT * FROM x'),
    ('List top 3 requests','SELECT COUNT(*) FROM S.REQUESTS'),
    ('List all requests','SELECT ID FROM S.REQUESTS'),
    ('Show requests for the last 3 months','SELECT ID FROM S.REQUESTS'),
    ('Show first 3 characters of request names','SELECT NAME FROM S.REQUESTS'),
])
def test_no_false_missing_limit_for_supported_or_uncertain_shapes(question,sql):
    assert not policy.requested_limit_issue(question,sql,'oracle')


def test_shadow_contracts_are_not_promoted_into_proof(monkeypatch):
    monkeypatch.setattr(settings,'query_requirements_mode','shadow')
    s=candidate();s['answer_requirements']={'bindings':[{'kind':'filter','validated':True,'table':'REQUESTS',
        'column':'STATUS','schema':'S','value':'P','operator':'eq','target':'pending'}]}
    attach(s)
    assert not policy.evaluate({'findings':[finding(check='contract')]},s)['actionable']


@pytest.mark.asyncio
async def test_critic_and_judge_receive_same_frozen_sources_without_refetch_or_tail_loss(monkeypatch):
    s=candidate(sql='SELECT COUNT(*) FROM S.REQUESTS')
    model=SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content='{"verdict":"pass","issues":[]}')))
    monkeypatch.setattr(critic,'get_chat',AsyncMock(return_value=model))
    monkeypatch.setattr(settings,'semantic_critic_enabled',True)
    s['query_rules_context']='Later changed rule; must not replace frozen evidence'
    s['definition_catalog']='Invalid later catalog must not be read by a frozen review'
    await critic.semantic_critic_node(s,{'configurable':{'db':None}})
    messages=model.ainvoke.call_args.args[0]
    assert messages[0].type=='system'
    prompt=messages[-1].content
    sent=judge.judge_payload(s)
    for key,source in s['generation_evidence']['sources'].items():
        assert json.dumps(source['text'],ensure_ascii=False) in prompt
        assert sent['context'][key]==source['text']
    for marker in ('EXAMPLE-SENTINEL','MISTAKE-SENTINEL','DO NOT LOSE THE EXCEPTION','ACTUAL_DATE','DV is department'):
        assert marker in prompt and marker in json.dumps(sent['context'])
    assert 'Later changed rule' not in prompt and 'Later changed rule' not in json.dumps(sent['context'])
    assert not sent['truncated_context_blocks']
    assert sent['generation_evidence_digest']==s['generation_evidence']['digest']


@pytest.mark.asyncio
@pytest.mark.parametrize('first_reply', [
    SimpleNamespace(content='The review is inconclusive', response_metadata={'finish_reason':'stop'}),
    RuntimeError('length marker'),
])
async def test_critic_recovers_one_unreadable_or_length_limited_review_with_same_evidence(monkeypatch, first_reply):
    class LengthFinishReasonError(RuntimeError):
        pass

    first = (LengthFinishReasonError('output limit') if isinstance(first_reply, RuntimeError)
             else first_reply)
    s=candidate(sql='SELECT COUNT(*) FROM S.REQUESTS')
    model=SimpleNamespace(ainvoke=AsyncMock(side_effect=[
        first, SimpleNamespace(content='{"verdict":"pass","issues":[],"findings":[]}'),
    ]))
    monkeypatch.setattr(critic,'get_chat',AsyncMock(return_value=model))
    monkeypatch.setattr(settings,'semantic_critic_enabled',True)
    out=await critic.semantic_critic_node(s,{'configurable':{'db':None}})
    assert out['critic_verdict']=='pass'
    assert model.ainvoke.await_count==2
    first_prompt=model.ainvoke.await_args_list[0].args[0][-1].content
    recovery_prompt=model.ainvoke.await_args_list[1].args[0][-1].content
    assert len(recovery_prompt)<len(first_prompt)
    assert 'DO NOT LOSE THE EXCEPTION' in recovery_prompt
    assert 'DV is department' in recovery_prompt
    assert s['generation_evidence']['digest'] in recovery_prompt


@pytest.mark.asyncio
async def test_critic_recovery_failure_remains_fail_open_and_bounded(monkeypatch):
    s=candidate(sql='SELECT COUNT(*) FROM S.REQUESTS')
    model=SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content='not JSON')))
    monkeypatch.setattr(critic,'get_chat',AsyncMock(return_value=model))
    monkeypatch.setattr(settings,'semantic_critic_enabled',True)
    out=await critic.semantic_critic_node(s,{'configurable':{'db':None}})
    assert out['critic_verdict']=='skipped_error'
    assert route_critic(out)=='execute'
    assert model.ainvoke.await_count==2


@pytest.mark.asyncio
async def test_critic_cannot_regenerate_on_an_unsupported_critical_domain_claim(monkeypatch):
    s=candidate(sql='SELECT COUNT(*) FROM S.REQUESTS')
    response={'verdict':'fail','issues':['Switch DV to GR'],
        'findings':[finding(check='interpretation',severity='critical',source='code_domains',quote='DV is department')]}
    model=SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=json.dumps(response))))
    monkeypatch.setattr(critic,'get_chat',AsyncMock(return_value=model));monkeypatch.setattr(settings,'semantic_critic_enabled',True)
    out=await critic.semantic_critic_node(s,{'configurable':{'db':None}})
    assert out['critic_verdict']=='advisory' and route_critic(out)=='execute'
    assert not out['critic_feedback'] and 'critic_retry_count' not in out
    assert out['critic_review_gate']['decisions'][0]['reason']=='no_independent_proof'
    assert 'could not independently prove' in out['review_caveats'][0]['why']
    assert 'Cited sources: code domains.' in out['review_caveats'][0]['why']


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,action',[('advisory','ready'),('verified','revise')])
async def test_judge_default_advisory_and_verified_optin_share_proof_gate(monkeypatch,mode,action):
    s=candidate();s.update(columns=['ID'],rows=[['masked']],row_count=1)
    response={'score':.2,'issues':['Missing top 3 cap'],'limitations':['Sample is incomplete.'],'findings':[finding()]}
    model=SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=json.dumps(response))))
    monkeypatch.setattr(judge,'get_chat',AsyncMock(return_value=model))
    monkeypatch.setattr(settings,'result_judge_enabled',True)
    monkeypatch.setattr(settings,'result_judge_regeneration_mode',mode)
    monkeypatch.setattr(settings,'result_judge_max_retries',1)
    out=await judge.result_judge_node(s,{'configurable':{'db':None}})
    assert route_result_judge(out)==action
    assert out['result_judge_review_gate']['actionable']
    if mode=='advisory':
        assert out['rows']==s['rows'] and not out['result_judge_feedback']
    else:
        assert out['rows']==[] and out['result_judge_retry_count']==1


@pytest.mark.asyncio
async def test_proven_cap_defect_has_one_critic_revision_and_never_needs_model_opinion(monkeypatch):
    s=candidate();factory=AsyncMock()
    monkeypatch.setattr(critic,'get_chat',factory)
    monkeypatch.setattr(settings,'critic_reverify_enabled',True)
    out=await critic.semantic_critic_node(s,{'configurable':{'db':None}})
    assert route_critic(out)=='revise' and out['critic_retry_count']==1
    assert out['critic_review_gate']['actionable']
    final=await critic.semantic_critic_node({**s,**out},{'configurable':{'db':None}})
    assert route_critic(final)=='execute' and final['critic_verdict']=='fail_final'
    factory.assert_not_awaited()


def test_historical_examples_alone_cannot_authorize_a_retry():
    claim=finding(check='cartesian_join',source='few_shot',quote='EXAMPLE-SENTINEL')
    result=policy.evaluate({'findings':[claim]},candidate())
    assert not result['actionable'] and result['decisions'][0]['reason']=='historical_evidence_only'


def test_diagnostic_state_records_snapshot_hashes_without_copying_raw_context():
    from app.modules.nl_query.intent.diagnostics import state_view
    s=candidate();view=state_view(s)
    assert view['generation_evidence']['digest']==s['generation_evidence']['digest']
    assert 'EXAMPLE-SENTINEL' not in json.dumps(view)


def test_proof_checker_error_fails_open_without_authorizing_retry(monkeypatch):
    monkeypatch.setattr(policy,'check_semantic_contract',lambda *args: (_ for _ in ()).throw(ValueError('bad metadata')))
    result=policy.evaluate({'findings':[finding(check='contract')]},candidate())
    assert not result['actionable'] and result['decisions'][0]['reason']=='proof_check_unavailable'
