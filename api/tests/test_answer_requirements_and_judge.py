import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from app.core.config import settings
from app.modules.nl_query import query_requirements as qr
from app.modules.nl_query.agent.nodes import result_judge as judge
from app.modules.nl_query.agent.edges import route_requirements,route_result_judge
from app.modules.nl_query.retrieval_semantics import check_semantic_contract


def catalog(**changes):
    row={'table_name':'REQUESTS','column_name':'STATUS','value_semantics':{'codes':{'P':'pending','A':'approved'}},'needs_review':False}
    return {'tables':[],'columns':[{**row,**changes}]}


def state():
    bindings,_=qr.metadata_bindings(catalog(),'Count pending requests','S')
    return {'question':'Count pending requests','effective_question':'Count pending requests','tenant_id':'t',
        'generated_sql':"SELECT COUNT(*) FROM S.REQUESTS WHERE STATUS = 'P'",'db_config':{'engine':'oracle'},
        'answer_requirements':{'bindings':bindings},'columns':['count'],'rows':[[2]],'row_count':1}


def test_metadata_enum_is_column_bound_and_unverified_is_advisory():
    bindings,unresolved=qr.metadata_bindings(catalog(),'Count pending requests','S')
    assert len(bindings)==1 and bindings[0]['value']=='P'
    bad=catalog(value_semantics={'codes':{'P':'pending','A':'approved (unverified)'}})
    assert not qr.metadata_bindings(bad,'Count pending requests','S')[0]
    assert not qr.metadata_bindings(catalog(needs_review=True),'Count pending requests','S')[0]
    assert not qr.metadata_bindings(catalog(),'Count not pending requests','S')[0]


def test_requested_output_role_uses_unique_reviewed_source_column():
    definitions={'columns':[
        {'table_name':'PYEMPMAS','column_name':'PYGRDCDE','business_description':'Employee division code',
         'synonyms':['division'],'needs_review':False},
        {'table_name':'PYEMPMAS','column_name':'PYDIVCDE','business_description':'Employee department code',
         'synonyms':['department'],'needs_review':False},
        {'table_name':'PYEMPMAS','column_name':'PYDIVCOD','synonyms':['geographic division'],
         'needs_review':False},
        # Another selected table may have the same business term. Only tables
        # actually referenced by this SQL can supply the output binding.
        {'table_name':'PYLATDTL','column_name':'PYGRDCDE','synonyms':['division'],'needs_review':False},
    ]}
    question='Show each employee\'s department and corresponding division'
    wrong=("SELECT d.PYCODDES AS division FROM ORBHRM.PYEMPMAS e "
           "JOIN ORBHRM.PYCODMAS d ON d.PYHDRCDE='DV' "
           "AND d.PYHDRCDE || d.PYSOFCDE=e.PYDIVCDE")
    correct=wrong.replace("d.PYHDRCDE='DV'","d.PYHDRCDE='GR'").replace('e.PYDIVCDE','e.PYGRDCDE')
    assert 'PYEMPMAS.PYGRDCDE' in qr.check_output_role_sources(wrong,definitions,question,'oracle')[0]
    assert 'PYEMPMAS.PYGRDCDE' in qr.check_output_role_sources(
        wrong.replace('AS division','AS division_name'),definitions,question,'oracle')[0]
    assert qr.check_output_role_sources(correct,definitions,question,'oracle')==[]
    assert qr.check_output_role_sources(wrong,definitions,'Show employee geographic division','oracle')==[]
    definitions['columns'][0]['needs_review']=True
    assert qr.check_output_role_sources(wrong,definitions,question,'oracle')==[]


@pytest.mark.asyncio
async def test_wrong_output_role_uses_existing_bounded_requirements_revision(monkeypatch):
    monkeypatch.setattr(settings,'query_requirements_mode','enforce')
    state={'question':'Show employee division','effective_question':'Show employee division',
           'generated_sql':'SELECT d.PYCODDES AS division FROM ORBHRM.PYEMPMAS e '
                           'JOIN ORBHRM.PYCODMAS d ON d.PYHDRCDE || d.PYSOFCDE=e.PYDIVCDE',
           'db_config':{'engine':'oracle'},'answer_requirements':{},
           'definition_catalog':{'columns':[{'table_name':'PYEMPMAS','column_name':'PYGRDCDE',
                                             'synonyms':['division'],'needs_review':False}]}}
    first=await qr.checked_requirements_node(state,{})
    assert first['requirements_verdict']=='revise'
    assert 'PYEMPMAS.PYGRDCDE' in first['requirements_feedback']
    second=await qr.checked_requirements_node({**state,'requirements_retry_count':1},{})
    assert second['requirements_verdict']=='blocked'


def test_ambiguous_label_does_not_choose_a_column():
    cat=catalog();cat['columns'].append({**cat['columns'][0],'table_name':'OTHER'})
    assert not qr.metadata_bindings(cat,'Count pending requests','S')[0]


def test_correct_table_scope_and_equivalent_predicate_shapes():
    s=state();contract=s['answer_requirements']
    assert not check_semantic_contract(s['generated_sql'],contract,'oracle')
    assert not check_semantic_contract("SELECT COUNT(*) FROM S.REQUESTS WHERE STATUS IN ('P')",contract,'oracle')
    assert check_semantic_contract("SELECT COUNT(*) FROM S.REQUESTS WHERE STATUS IN ('P','A')",contract,'oracle')
    assert not check_semantic_contract("SELECT COUNT(CASE WHEN STATUS='P' THEN 1 END) FROM S.REQUESTS",contract,'oracle')


@pytest.mark.parametrize('sql,expected',[
    ("SELECT COUNT(*) FROM S.REQUESTS WHERE STATUS='P'",1),
    ("SELECT COUNT(*) FROM OTHER.REQUESTS",0),
    ("SELECT NAME FROM S.EMPLOYEES",0),
    ("WITH REQUESTS AS (SELECT NAME FROM S.EMPLOYEES) SELECT * FROM REQUESTS",0),
    ("WITH x AS (SELECT * FROM S.REQUESTS) SELECT * FROM x",1),
])
def test_reviewer_and_checker_agree_on_conditional_binding_table_scope(sql,expected):
    s=state();s['generated_sql']=sql
    original=s['answer_requirements']['bindings'].copy()
    sent=judge.judge_payload(s)['requirements']
    assert len(sent['bindings'])==expected
    assert sent['inactive_binding_count']==1-expected
    assert s['answer_requirements']['bindings']==original


@pytest.mark.asyncio
async def test_zero_revision_budget_keeps_review_advisory_without_claiming_a_revision(monkeypatch):
    monkeypatch.setattr(settings,'result_judge_enabled',True)
    monkeypatch.setattr(settings,'result_judge_max_retries',0)
    llm=SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=json.dumps({
        'score':0.2,'issues':['A reviewer concern.'],'limitations':['Only a sample was reviewed.']}))))
    monkeypatch.setattr(judge,'get_chat',AsyncMock(return_value=llm))
    s=state()
    out=await judge.result_judge_node(s,{'configurable':{'db':object()}})
    assert route_result_judge(out)=='ready' and out['rows']==s['rows']
    assert not out['result_judge_feedback'] and 'result_judge_retry_count' not in out
    assert 'no automatic SQL revision' in out['result_judge_warning']


@pytest.mark.asyncio
async def test_requirement_revision_is_bounded_and_blocks_before_execution(monkeypatch):
    monkeypatch.setattr(settings,'query_requirements_mode','enforce')
    s=state();s['generated_sql']=s['generated_sql'].replace("'P'","'A'")
    first=await qr.checked_requirements_node(s,{})
    assert route_requirements(first)=='revise'
    final=await qr.checked_requirements_node({**s,**first},{})
    assert route_requirements(final)=='blocked' and final['rows']==[]
    monkeypatch.setattr(settings,'query_requirements_mode','shadow')
    assert route_requirements(await qr.checked_requirements_node(s,{}))=='ready'


@pytest.mark.asyncio
async def test_empty_grant_set_does_not_read_annotations():
    db=AsyncMock()
    assert await qr.load_definitions({'selected_tables':['SECRET'],'allowed_tables':[]},db)=={'tables':[],'columns':[]}
    db.execute.assert_not_called()
    # Quoted schema/table identities can differ by case. The new definition
    # reader must not widen a canonical grant through case folding.
    assert await qr.load_definitions({'selected_tables':['Private'],'allowed_tables':['private']},db)=={'tables':[],'columns':[]}
    db.execute.assert_not_called()


def test_definitions_keep_provenance_and_whole_entries():
    result=qr.render_definitions(catalog(),max_chars=2000)
    assert 'curated' not in result.lower() or 'not inferred approval' in result
    assert 'pending' in result and 'REQUESTS' in result


def test_result_sample_is_governed_bounded_and_explicitly_partial():
    s={**state(),'rows':[['•••','x'*2000] for _ in range(50)],'columns':['private','text'],'row_count':50}
    sample=judge.result_sample(s)
    assert len(sample['rows'])<=20 and sample['sample_is_partial']
    assert sample['rows'][0][0]=='•••' and len(sample['rows'][0][1])<=501


@pytest.mark.parametrize('score',[True,'0.9',float('nan'),1.1,-0.1])
def test_invalid_scores_are_not_acceptance(score):
    with pytest.raises(ValidationError):judge.Judgement(score=score,issues=[],limitations=['Sample does not establish completeness.'])


@pytest.mark.parametrize('reply',[{'score':0.9},{'score':0.9,'issues':[],'limitations':[]}])
def test_score_without_full_review_is_not_acceptance(reply):
    with pytest.raises(ValidationError):judge.Judgement.model_validate(reply)


def test_settings_repr_does_not_disclose_credentials():
    value=repr(settings)
    assert all(key+'=' not in value for key in ('database_url','credential_encryption_key',
        'keycloak_client_secret','keycloak_admin_password','neo4j_password','minio_secret_key'))


@pytest.mark.asyncio
async def test_judge_low_score_without_proof_is_advisory_and_preserves_masking(monkeypatch):
    monkeypatch.setattr(settings,'result_judge_enabled',True)
    monkeypatch.setattr(settings,'result_judge_max_retries',1)
    monkeypatch.setattr(settings,'result_judge_threshold',0.8)
    llm=SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=json.dumps({'score':0.2,'issues':['SQL counts applications instead of employees.'],'limitations':['A result sample does not prove full population coverage.']}))))
    factory=AsyncMock(return_value=llm);monkeypatch.setattr(judge,'get_chat',factory)
    s={**state(),'rows':[['•••']]}
    first=await judge.result_judge_node(s,{'configurable':{'db':object()}})
    assert route_result_judge(first)=='ready' and first['rows']==s['rows']
    assert first['result_judge_verdict']=='advisory' and not first['result_judge_feedback']
    assert 'result_judge_retry_count' not in first
    assert llm.ainvoke.await_count==1
    sent=json.loads(llm.ainvoke.call_args.args[0][1].content)
    assert first['result_judge_history'][0]['score']==0.2
    assert sent['acceptance_threshold']==0.8


@pytest.mark.asyncio
@pytest.mark.parametrize('content',['','{"score":0.9}','{"score":0.9,"issues":[],"limitations":[]}'])
async def test_judge_unavailable_or_empty_does_not_trigger_regeneration(monkeypatch,content):
    monkeypatch.setattr(settings,'result_judge_enabled',True)
    llm=SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=content)))
    monkeypatch.setattr(judge,'get_chat',AsyncMock(return_value=llm))
    out=await judge.result_judge_node(state(),{'configurable':{'db':object()}})
    assert out['result_judge_verdict']=='unavailable' and route_result_judge(out)=='ready'
    assert out['result_judge_score'] is None and out['rows']==[[2]]


@pytest.mark.asyncio
@pytest.mark.parametrize('model_override',['','qwen/qwen3-coder-30b-a3b-instruct'])
async def test_judge_uses_sql_purpose_and_publishes_only_on_accept(monkeypatch,model_override):
    monkeypatch.setattr(settings,'result_judge_enabled',True)
    monkeypatch.setattr(settings,'result_judge_model_override',model_override)
    llm=SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content='{"score":0.9,"issues":[],"limitations":["Sample cannot verify aggregate population"]}')))
    factory=AsyncMock(return_value=llm);monkeypatch.setattr(judge,'get_chat',factory)
    out=await judge.result_judge_node(state(),{'configurable':{'db':object()}})
    assert out['result_judge_verdict']=='accepted' and out['rows']==[[2]]
    assert factory.call_args.kwargs['purpose']=='sql'
    assert factory.call_args.kwargs['model_override']==(model_override or None)
    assert len(json.loads(llm.ainvoke.call_args.args[0][1].content)['result']['rows'])<=20


@pytest.mark.asyncio
async def test_stale_ollama_intent_override_rejected_before_cloud_http(monkeypatch):
    from app.core import llm_factory
    from app.modules.model_config import service
    monkeypatch.setattr(service,'get_effective_config',AsyncMock(return_value=SimpleNamespace(
        provider_narrative='openrouter',use_cloud=True)))
    with pytest.raises(ValueError,match='Ollama model tag'):
        await llm_factory.get_chat(purpose='narrative',tenant_id='t',db=object(),
                                  model_override='granite4.1:3b',prefer_local=False)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,executions',[('advisory',1),('verified',2)])
async def test_real_graph_revision_requires_proof_and_runs_all_guards_again(monkeypatch,mode,executions):
    from app.modules.nl_query.agent import graph as g
    from app.modules.chat.service import _published_result
    from app.modules.nl_query.service import _initial_state
    monkeypatch.setattr(settings,'result_judge_enabled',True)
    monkeypatch.setattr(settings,'result_judge_threshold',0.8)
    monkeypatch.setattr(settings,'result_judge_max_retries',1)
    monkeypatch.setattr(settings,'query_requirements_mode','enforce')
    async def nothing(state,config):return {}
    monkeypatch.setattr(settings,'result_judge_regeneration_mode',mode)
    for name in ('deterministic_gate_node','export_detector_node','question_resolver_node','context_loader_node','visualization_node'):
        monkeypatch.setattr(g,name,nothing)
    monkeypatch.setattr(g,'intent_classifier_node',AsyncMock(return_value={'route':'sql_query','intent':'aggregation'}))
    monkeypatch.setattr(g,'table_selector_node',AsyncMock(return_value={'selected_tables':['REQUESTS']}))
    bindings,_=qr.metadata_bindings(catalog(),'Count pending requests','S')
    monkeypatch.setattr(g,'query_requirements_node',AsyncMock(return_value={'answer_requirements':{'bindings':bindings}}))
    guards=[]
    async def generate(state,config):
        from app.modules.nl_query.review_evidence import freeze
        sql="SELECT ID FROM S.REQUESTS WHERE STATUS='P' ORDER BY ID"+(' FETCH FIRST 2 ROWS ONLY' if state.get('result_judge_retry_count') else '')
        return {'generated_sql':sql,'generation_evidence':freeze(state,sql,{'question':state['question']},
            engine='oracle',model='test',layout='context_v3')}
    async def safe(state,config):guards.append('safety');return {'safety_passed':True}
    async def syntax(state,config):guards.append('syntax');return {'syntax_passed':True}
    monkeypatch.setattr(g,'sql_generator_node',generate);monkeypatch.setattr(g,'safety_validator_node',safe);monkeypatch.setattr(g,'syntax_validator_node',syntax)
    monkeypatch.setattr(g,'semantic_critic_node',AsyncMock(return_value={'critic_verdict':'pass'}))
    counter=0
    async def execute(state,config):
        nonlocal counter
        counter+=1
        return {'columns':['total'],'rows':[[999 if counter==1 else 17]],'row_count':1,'execution_error':''}
    monkeypatch.setattr(g,'sql_executor_node',execute)
    replies=[{'score':0.1,'issues':['Missing row cap.'],'limitations':['Sample is partial.'],
        'findings':[{'message':'Missing row cap.','severity':'high','check':'requested_limit',
                     'citations':[{'source':'question','quote':'top 2'}]}]},
        {'score':0.9,'issues':[],'limitations':['Sample is partial.']}]
    model=SimpleNamespace(ainvoke=AsyncMock(side_effect=[SimpleNamespace(content=json.dumps(v)) for v in replies]))
    monkeypatch.setattr(judge,'get_chat',AsyncMock(return_value=model))
    monkeypatch.setattr(g,'result_analyzer_node',AsyncMock(return_value={'narrative':'17'}))
    graph=g._build_graph();outputs=[]
    initial=_initial_state('00000000-0000-0000-0000-000000000001','S','List top 2 pending requests','t','u')
    async for chunk in graph.astream(initial,config={'configurable':{'db':object()}},stream_mode='updates'):
        for node,value in chunk.items():
            result=_published_result(node,value or {})
            if result is not None:outputs.append(result)
    assert counter==executions and guards==['safety','syntax']*executions
    assert [o['rows'] for o in outputs]==[[[17 if mode=='verified' else 999]]]


@pytest.mark.asyncio
async def test_preview_selects_before_generation_checks_requirements_and_never_executes(monkeypatch):
    from app.modules.nl_query import service
    from app.modules.nl_query.agent.nodes import table_selector,sql_generator
    monkeypatch.setattr(settings,'query_requirements_mode','enforce')
    monkeypatch.setattr(settings,'retrieval_sufficiency_enabled',False)
    monkeypatch.setattr(service,'_assert_datasource_exists',AsyncMock())
    monkeypatch.setattr(service,'get_datasource_runtime_config',AsyncMock(return_value={'engine':'oracle'}))
    monkeypatch.setattr(service.context_builder,'ensure_index_fresh',AsyncMock())
    # The removed stale scaffold called this before `selected` existed.
    premature=AsyncMock(side_effect=AssertionError('Schema belongs to the shared generator'))
    monkeypatch.setattr(service.context_builder,'build_schema_context',premature)
    monkeypatch.setattr(table_selector,'table_selector_node',AsyncMock(return_value={'selected_tables':['REQUESTS']}))
    bindings,_=qr.metadata_bindings(catalog(),'Count pending requests','S')
    monkeypatch.setattr(qr,'query_requirements_node',AsyncMock(return_value={'answer_requirements':{'bindings':bindings}}))
    gen=AsyncMock(side_effect=[{'generated_sql':"SELECT COUNT(*) FROM S.REQUESTS WHERE STATUS='A'"},
                              {'generated_sql':"SELECT COUNT(*) FROM S.REQUESTS WHERE STATUS='P'"}])
    monkeypatch.setattr(sql_generator,'sql_generator_node',gen)
    executor=AsyncMock(side_effect=AssertionError('Preview must never execute target SQL'))
    monkeypatch.setattr(service,'execute_sql',executor)
    db=MagicMock();db.flush=AsyncMock()
    result=await service.generate_sql_preview('00000000-0000-0000-0000-000000000001','S','Count pending requests','t','u',db)
    assert gen.await_count==2 and "'P'" in result['sql']
    executor.assert_not_called();premature.assert_not_called()
