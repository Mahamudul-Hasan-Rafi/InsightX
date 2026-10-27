"""Benchmark evaluation contracts; these do not invoke models or databases."""
import pytest

from eval.context_benchmark import ARMS, INVARIANTS, assert_identity, normalized_result, prepare_reference_sql, schedule, score
from eval.context_benchmark_report import cluster_interval, exact_p, passed


def test_previous_current_baseline_is_verified_and_preserved(tmp_path,monkeypatch):
    from eval import context_benchmark as benchmark
    repo=tmp_path/'repo'
    for rel,content in {'api/app/__init__.py':'CURRENT = True',
                        'api/eval/__init__.py':'', 'api/eval/datasets/__init__.py':''}.items():
        p=repo/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(content)
    prior=tmp_path/'prior'
    old=prior/'frozen/current/api/app/__init__.py';old.parent.mkdir(parents=True);old.write_text('PREVIOUS = True')
    benchmark.write(prior/'plan.json',{'source_hashes':{'current':{'api/app/__init__.py':benchmark.sha(old.read_bytes())}}})
    monkeypatch.setattr(benchmark,'REPO',repo)
    root=tmp_path/'new'
    hashes=benchmark.freeze_sources(root,prior)
    assert (root/'frozen/baseline/api/app/__init__.py').read_text()=='PREVIOUS = True'
    assert hashes['current']['api/app/__init__.py']!=hashes['baseline']['api/app/__init__.py']
    old.write_text('TAMPERED = True')
    with pytest.raises(ValueError,match='source changed'):
        benchmark.freeze_sources(tmp_path/'refused',prior)


def test_each_seeded_pair_has_both_arms_and_all_repeats():
    jobs=schedule(['H01','H02','H03','H04'],3,20261024)
    assert jobs==schedule(['H01','H02','H03','H04'],3,20261024)
    assert len(jobs)==24
    for i in range(0,len(jobs),2):
        a,b=jobs[i:i+2]
        assert (a['case_id'],a['repeat'])==(b['case_id'],b['repeat'])
        assert {a['arm'],b['arm']}==set(ARMS)
    for repeat in range(1,4):
        heads=[j['arm'] for j in jobs[::2] if j['repeat']==repeat]
        assert heads.count('baseline')==heads.count('current')==2


def test_comparator_does_not_upgrade_swapped_group_values():
    reference={'columns':['department','count'],'rows':[['A',10],['B',20]]}
    incorrect={'columns':['team','staff'],'rows':[['A',20],['B',10]]}
    assert score(reference,incorrect,'SELECT dept,COUNT(*) FROM emp GROUP BY dept')['outcome']!='PASS'


def test_column_permutation_and_whole_row_permutation_can_match():
    reference={'columns':['department','count'],'rows':[['A',10],['B',20]]}
    equivalent={'columns':['staff','team'],'rows':[[20,'B'],[10,'A']]}
    assert score(reference,equivalent,'SELECT dept,COUNT(*) FROM emp GROUP BY dept')['outcome']=='PASS'


def test_masked_output_is_not_treated_as_a_numeric_match():
    reference={'columns':['count'],'rows':[[10]]}
    assert score(reference,{'columns':['count'],'rows':[['•••']]},'SELECT COUNT(*) FROM emp')['outcome']!='PASS'


def test_numeric_normalization_preserves_code_spelling():
    result=normalized_result({'columns':['code','count'],'rows':[{'code':'000161','count':10}]})
    assert result['rows']==[['000161',10.0]]


def test_subset_and_operational_failure_are_not_upgraded_to_pass():
    assert not passed({'completed':True,'sql_completed':True,'raw_comparison':{'outcome':'PASS_COLUMN_SUBSET'}})
    assert not passed({'completed':False,'sql_completed':True,'raw_comparison':{'outcome':'PASS'}})


def test_case_cluster_interval_and_exact_p_are_not_trial_pseudoreplication():
    assert exact_p(0,0)==1 and exact_p(3,3)==1
    assert exact_p(6,0)==.03125
    assert cluster_interval([0,0,0],draws=100)==[0,0]
    assert cluster_interval([1,1,1],draws=100)==[100,100]


def test_early_non_sql_exit_does_not_reduce_paired_sql_latency(tmp_path):
    from eval.context_benchmark import write
    from eval.context_benchmark_report import collect
    write(tmp_path/'metadata-before.json',{})
    cases=[{'id':c,'question':c,'category':'easy','reference_rows':1,
            'exact_positive_example_overlap':False,'reference_cautions':[]} for c in ['H01','H02']]
    for arm in ARMS:
        for cid,ms in [('H01',5 if arm=='baseline' else 1),('H02',100 if arm=='baseline' else 200)]:
            sql=not(arm=='current' and cid=='H01')
            write(tmp_path/'arms'/arm/f'{cid}-r1'/'result.json',{'case_id':cid,'repeat':1,'arm':arm,
                'completed':True,'sql_completed':sql,'concurrency':2,'pipeline_ms':ms,
                'raw_comparison':{'outcome':'PASS' if sql else 'NON_SQL'}})
    _,summary=collect(tmp_path,{'cases':cases,'repeats':1})
    assert summary['arms']['baseline']['median_pipeline_ms_by_concurrency']['2']==100
    assert summary['arms']['current']['median_pipeline_ms_by_concurrency']['2']==200
    assert summary['arms']['current']['raw_matches']==1


def test_reference_comment_is_removed_without_removing_a_condition():
    sql=prepare_reference_sql("SELECT 1 FROM dual -- Delete this comment\nWHERE 1=1")
    assert 'Delete' not in sql and 'WHERE 1 = 1' in sql


@pytest.mark.parametrize('sql',['SELECT 1 FROM dual; DELETE FROM employees','DELETE FROM employees'])
def test_reference_preparation_does_not_hide_actual_writes(sql):
    with pytest.raises(ValueError):
        prepare_reference_sql(sql)


@pytest.mark.parametrize('field',INVARIANTS)
def test_drift_is_not_silently_accepted(field):
    before={k:'same' for k in INVARIANTS}
    after={**before,field:'changed'}
    with pytest.raises(ValueError,match='changed'):
        assert_identity(before,after)
