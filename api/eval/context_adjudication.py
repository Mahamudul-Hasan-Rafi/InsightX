"""Offline, evidence-backed adjudication of the frozen 27-case live cohort.

Historical automatic scoring and question-specific projection evidence are kept
separate. Projection matches are review proposals, never automatic adjudication.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import redirect_stdout
from datetime import date
import hashlib
import json
from pathlib import Path
import re

from eval.context_benchmark import read, write
from eval.era_hr_benchmark import _as_rows, compare
from eval.matcher import compare_results, NULL


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()


def restore_null(result):
    return {'columns':result['columns'],'rows':[[None if v==NULL else v for v in row] for row in result['rows']]}


def normalized(result, *, cutoff=False):
    cols,rows=_as_rows(restore_null(result))
    if cutoff:
        rows=[[v[:2]+':'+v[2:] if isinstance(v,str) and re.fullmatch(r'\d{4}',v)
               else f'{int(v)//100:02}:{int(v)%100:02}' if isinstance(v,(int,float)) and float(v).is_integer() and 0<=v<=2359 and v%100<60
               else v for v in row] for row in rows]
    return {'columns':cols,'rows':rows}


def projection_evidence(ref,gen,required,*,cutoff=False):
    """Joint bags of rows, unlike the old independent-column digest scorer."""
    ref=normalized(ref,cutoff=cutoff);gen=normalized(gen,cutoff=cutoff)
    indices=[ref['columns'].index(c) for c in required]
    projected=[[row[i] for i in indices] for row in ref['rows']]
    if not required:
        matched=not ref['rows'] and not gen['rows']
        return {'matches':matched,'outcome':'EMPTY_EQUIVALENT' if matched else 'EMPTY_MISMATCH',
                'reference_rows':len(ref['rows']),'generated_rows':len(gen['rows']),'column_candidates':{}}
    candidates={name:[gen['columns'][j] for j in range(len(gen['columns']))
        if Counter(repr(row[i]) for row in ref['rows'])==Counter(repr(row[j]) for row in gen['rows'])]
        for name,i in zip(required,indices)}
    verdict=compare_results(projected,gen['rows'],'')
    return {'matches':verdict.outcome=='PASS','outcome':verdict.outcome,
            'reference_rows':len(ref['rows']),'generated_rows':len(gen['rows']),
            'column_candidates':candidates,'unmatched_required':[k for k,v in candidates.items() if not v],
            'joint_reference_digest':digest(sorted(map(repr,projected)))}


def date_list_evidence(ref,gen):
    """H45 review: midnight date rows or an ISO LISTAGG, plus explicit/implicit count."""
    ref=restore_null(ref);gen=restore_null(gen)
    ri={c.casefold():i for i,c in enumerate(ref['columns'])}
    gi={c.casefold():i for i,c in enumerate(gen['columns'])}
    def day(value):
        if not isinstance(value,str):raise ValueError('Date must be explicit ISO text')
        if 'T' in value:
            value,time=value.split('T',1)
            if time!='00:00:00':raise ValueError('Only midnight timestamps can lose their time')
        return date.fromisoformat(value).isoformat()
    expected=[day(row[ri['absent_date']]) for row in ref['rows']]
    counts={int(row[ri['total_absent_days']]) for row in ref['rows']}
    if len(counts)!=1 or next(iter(counts))!=len(set(expected)):
        return {'matches':False,'reason':'Reference cardinality is not self-consistent'}
    field=next((k for k in ('absent_date','absent_dates') if k in gi),None)
    if not field:return {'matches':False,'reason':'No absence dates'}
    actual=[]
    for row in gen['rows']:
        value=row[gi[field]]
        actual.extend(day(x.strip()) for x in value.split(',') if x.strip())
    explicit=next((k for k in ('absent_days','total_absent_days') if k in gi),None)
    explicit_ok=not explicit or all(row[gi[explicit]]==next(iter(counts)) for row in gen['rows'])
    named=next((k for k in ('employee_name','emp_name') if k in gi),None)
    subject_ok=not named or 'employee_name' not in ri or all(
        row[gi[named]]==ref['rows'][0][ri['employee_name']] for row in gen['rows'])
    return {'matches':Counter(expected)==Counter(actual) and explicit_ok and subject_ok,
            'dates':actual,'reference_total':next(iter(counts)),
            'count_source':explicit or 'cardinality of complete matching date list'}


def ranking_evidence(gen,candidates,measure):
    fields=candidates.get(measure,[])
    if not fields:return False
    cols,rows=_as_rows(restore_null(gen))
    vals=[row[cols.index(fields[0])] for row in rows]
    return all(a>=b for a,b in zip(vals,vals[1:]))


def explicit_no_hold_evidence(ref,gen,identity_reference,sql):
    """Separately reported semantic judgement, not a continuity-score upgrade."""
    if ref['rows'] or len(gen['rows'])!=1:return False
    g=dict(zip(gen['columns'],restore_null(gen)['rows'][0]))
    identity=dict(zip(identity_reference['columns'],identity_reference['rows'][0]))
    status=g.get('salary_on_hold',g.get('current_hold_status',g.get('currently_on_hold','')))
    return (g.get('employee_code')==identity['employee_code'] and g.get('employee_name')==identity['employee_name']
        and str(status).casefold().startswith('no') and g.get('hold_start_date') is None
        and g.get('hold_end_date') is None and 'LEFT JOIN' in sql.upper() and 'SYSDATE' in sql.upper()
        and 'PYEFFDTE' in sql.upper() and 'PYEXPDTE' in sql.upper())


def decoded_code_evidence(ref,gen,verified_labels,sql):
    """H68 only: validated LV namespace/prefix with identical decoded labels."""
    cols,rows=_as_rows(restore_null(gen))
    label='leave_type' if 'leave_type' in cols else 'eligible_leave_type'
    if not {label,'leave_code'}<=set(cols):return False
    pairs={(str(row[cols.index('leave_code')]).zfill(3),row[cols.index(label)]) for row in rows}
    expected={(str(row[0])[2:],row[1]) for row in verified_labels['rows']}
    permitted={row[ref['columns'].index('permitted_leave_code')] for row in ref['rows']}
    return (pairs==expected and len(rows)==len(ref['rows'])
        and {'LV'+code for code,_ in pairs}==permitted
        and "'LV'" in sql and 'PYHDRCDE' in sql and '||' in sql and 'PYSOFCDE' in sql)


def aggregate_names_evidence(ref,gen):
    """Optional H56 interpretation: a count plus the complete LISTAGG of names."""
    ref=restore_null(ref);gen=restore_null(gen)
    if len(gen['rows'])!=1:return False
    rcols={c.casefold():i for i,c in enumerate(ref['columns'])}
    g=dict(zip(gen['columns'],gen['rows'][0]))
    if not {'promoted_employee_count','promoted_employees'}<=set(g):return False
    names=[row[rcols['employee_name']] for row in ref['rows']]
    if len(set(names))!=len(names):return False  # Names must identify these subjects unambiguously.
    return (g['promoted_employee_count']==len(names) and isinstance(g['promoted_employees'],str)
        and Counter(n.strip() for n in g['promoted_employees'].split(','))==Counter(names))


def historical_digest_checks(root):
    """Recompute provenance checks; integral float/int differences are serialization only."""
    original=read(root/'historical-original-records.json');checks=[]
    for item in read(root/'historical-replay.json'):
        cid=item['case_id']
        for side in ('reference','generated'):
            data=read(root/'historical'/cid/f'{side}-result.json');cols,rows=_as_rows(restore_null(data))
            expected=original[cid][side+'_result'].get('column_digests',{})
            for i,col in enumerate(cols):
                vals=[row[i] for row in rows]
                options=[vals,[int(x) if isinstance(x,float) and x.is_integer() else x for x in vals],
                    [float(x) if isinstance(x,int) and not isinstance(x,bool) else x for x in vals]]
                hashes={hashlib.sha256(json.dumps(sorted(repr(x) for x in v),sort_keys=True).encode()).hexdigest()[:16] for v in options}
                checks.append({'case_id':cid,'side':side,'column':col,'archived_digest':expected.get(col),
                               'matched':expected.get(col) in hashes})
    return checks


def prepare(root,source):
    if (root/'manifest.json').exists():raise ValueError('Prepared evidence is immutable; use a fresh output folder')
    contracts=read(root/'contracts.json');plan=read(source/'plan.json')
    cases={c['id']:c for c in plan['cases'] if c['id'] not in contracts['excluded_cases']}
    assert set(cases)==set(contracts['required_reference_columns']) and len(cases)==27
    manifest={'source':str(source),'cases':cases,'repeats':plan['repeats'],'excluded_cases':contracts['excluded_cases'],
              'source_sha256':{},'contract_sha256':hashlib.sha256((root/'contracts.json').read_bytes()).hexdigest(),
              'purpose':'Adjudicate already completed real model/Oracle outputs, not a new generation experiment.'}
    trials=[]
    for cid,case in sorted(cases.items()):
        refpath=source/'references'/f'{cid}.json';ref=read(refpath)
        write(root/'references'/refpath.name,ref)
        manifest['source_sha256'][str(refpath.relative_to(source))]=hashlib.sha256(refpath.read_bytes()).hexdigest()
        for arm in ('baseline','current'):
            for repeat in range(1,plan['repeats']+1):
                directory=source/'arms'/arm/f'{cid}-r{repeat}'
                rp=directory/'result.json';record=read(rp);attempt=directory/f'attempt-{record["attempt"]:02d}'
                manifest['source_sha256'][str(rp.relative_to(source))]=hashlib.sha256(rp.read_bytes()).hexdigest()
                dest=root/'evidence'/arm/f'{cid}-r{repeat}'
                write(dest/'original-result.json',record)
                trial={'case_id':cid,'arm':arm,'repeat':repeat,'question':case['question'],
                       'full_reference_verdict':record['raw_comparison']['outcome'],
                       'reference_rows':len(ref['rows']),'required_columns':contracts['required_reference_columns'][cid],
                       'sql':record.get('generated_sql'),'source_attempt':record['attempt']}
                if record.get('sql_completed'):
                    gp=attempt/'raw-generated-result.json';gen=read(gp)
                    manifest['source_sha256'][str(gp.relative_to(source))]=hashlib.sha256(gp.read_bytes()).hexdigest()
                    write(dest/gp.name,gen)
                    try:
                        verdict,reason,notes=compare(restore_null(ref),restore_null(gen),case['question'],case['golden_sql'])
                    except Exception as exc:
                        verdict,reason,notes='SCORER_ERROR',type(exc).__name__+': '+str(exc),''
                    trial.update(historical_automatic_verdict=verdict,historical_automatic_reason=reason,
                                 historical_automatic_notes=notes,generated_columns=gen['columns'],generated_rows=len(gen['rows']),
                                 evidence=projection_evidence(ref,gen,trial['required_columns'],cutoff=cid=='H06'))
                else:
                    trial.update(historical_automatic_verdict='NO_SQL',historical_automatic_reason=record['raw_comparison'].get('detail'),
                                 generated_rows=None,generated_columns=[],evidence={'matches':False,'outcome':'NO_SQL'})
                trials.append(trial)
    write(root/'manifest.json',manifest);write(root/'review-input.json',trials)
    print('Prepared',len(trials),'trial outputs and',len(cases),'references')


async def historical_replay(root,source):
    """Execute archived accepted SQL, without asking any model to regenerate it."""
    from app.db.session import AsyncSessionLocal,engine
    from app.modules.datasources.service import get_datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql
    from eval.context_benchmark import (DS,TENANT,SCHEMA,assert_identity,
        normalized_result,prepare_reference_sql,result_digest,snapshot)
    original=Path(__file__).resolve().parents[1]/'eval/reports/2026-10-23-ddl_prune_only/examples_final.jsonl'
    historical={r['example_id']:r for r in map(json.loads,original.read_text(encoding='utf-8').splitlines())}
    manifest=read(root/'manifest.json');plan=read(source/'plan.json')
    saved=root/'historical-original-records.json'
    if saved.exists() and read(saved)!=historical:
        raise ValueError('Historical source changed after replay preparation')
    if not saved.exists():write(saved,historical)
    comparisons=[]
    try:
        async with AsyncSessionLocal() as db:
            assert_identity(plan['identity'],await snapshot(db,validate=True))
            cfg=await get_datasource_runtime_config(DS,TENANT,db);cfg['schema_name']=SCHEMA
            with (root/'historical-execution.log').open('a',encoding='utf-8') as log:
                for cid,c in sorted(manifest['cases'].items()):
                    dest=root/'historical'/cid;dest.mkdir(parents=True,exist_ok=True)
                    if (dest/'replay.json').exists():
                        comparisons.append(read(dest/'replay.json'));continue
                    old=historical[cid]
                    sql=prepare_reference_sql(old['final_sql'])
                    with redirect_stdout(log):
                        ref=normalized_result(await execute_sql(cfg,c['reference_execution_input'],max_rows=10001))
                        gen=normalized_result(await execute_sql(cfg,sql,max_rows=10001))
                    if result_digest(ref)!=c['reference_digest']:
                        raise ValueError('Historical replay reference drift: '+cid)
                    if len(gen['rows'])>=10001:raise ValueError('Historical replay truncated: '+cid)
                    write(dest/'reference-result.json',ref);write(dest/'generated-result.json',gen)
                    verdict,reason,notes=compare(restore_null(ref),restore_null(gen),c['question'],c['golden_sql'])
                    record={'case_id':cid,'original_sql':old['final_sql'],'execution_sql':sql,
                        'original_verdict':old['verdict'],'original_rescored_verdict':old.get('rescored_verdict'),
                        'original_final_verdict':old['final_verdict'],
                        'original_record_sha256':digest(old),'reference_unchanged':True,
                        'canonical_reference_sql_equal':prepare_reference_sql(old['reference_sql'])==c['reference_execution_input'],
                        'replay_automatic_verdict':verdict,'replay_reason':reason,
                        'evidence':projection_evidence(ref,gen,read(root/'contracts.json')['required_reference_columns'][cid],cutoff=cid=='H06')}
                    write(dest/'replay.json',record);comparisons.append(record)
                    print('HISTORICAL SQL REPLAY',cid,verdict,'reference unchanged',flush=True)
            assert_identity(plan['identity'],await snapshot(db))
    finally:
        await engine.dispose()
    write(root/'historical-replay.json',comparisons)
    print('Historical SQL replay complete:',len(comparisons),'queries; zero model generations')


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out',required=True);ap.add_argument('--source',required=True)
    ap.add_argument('--historical-live',action='store_true')
    args=ap.parse_args();root=Path(args.out).resolve();source=Path(args.source).resolve()
    if args.historical_live:asyncio.run(historical_replay(root,source))
    else:prepare(root,source)


if __name__=='__main__':main()
