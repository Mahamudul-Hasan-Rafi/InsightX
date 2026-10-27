"""One frozen, live remeasurement of the existing 35-case test cohort.

No model/prompt/reference tuning. Pipeline failures retain traces and restart;
completed outputs are checkpointed before grading and never regenerated.
Run from api/: python -m eval.context_test prepare|run|report --out ../artifacts/...
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import csv
import json
import logging
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import time

from eval.context_benchmark import (DS, TENANT, SCHEMA, REPO, now, read, write, sha,
    snapshot, assert_identity, normalized_result, prepare_reference_sql, result_digest, score)


def log_access(root, ids):
    path = REPO/'api/eval/splits.jsonl'
    rows = [json.loads(s) for s in path.read_text(encoding='utf-8').splitlines() if s.strip()]
    module_sha = sha((REPO/'api/eval/datasets/orbhrm_heldout_test.py').read_bytes())
    selected = [r for r in rows if r['case_id'] in ids]
    if len(selected) != len(ids) or any(r['role'] != 'test' for r in selected):
        raise ValueError('Test cases missing, duplicated, or assigned another role')
    if any(r['test_module_sha256'] != module_sha for r in selected):
        raise ValueError('Test module differs from recorded split hash')
    write(root/'splits-before.json', selected)
    for r in selected:
        r.setdefault('used_in', []).append({'run':str(root), 'arm':'current-context-v3',
            'at':now(), 'protocol':'single frozen pass; no test-driven tuning'})
    path.write_bytes(('\n'.join(json.dumps(r) for r in rows)+'\n').encode('utf-8'))
    write(root/'splits-after.json', selected)
    return module_sha


async def execute_retry(sql, directory, name):
    """Retry evaluation reads only. Never invokes the generation graph."""
    from app.db.session import AsyncSessionLocal
    from app.modules.datasources.service import get_datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql
    failures=[]
    for attempt in range(1,4):
        try:
            async with AsyncSessionLocal() as db:
                cfg=await get_datasource_runtime_config(DS,TENANT,db)
                cfg['schema_name']=SCHEMA
                result=normalized_result(await execute_sql(cfg,sql,max_rows=10001))
            if len(result['rows'])>=10001:
                raise ValueError('Evaluation result reaches truncation threshold')
            write(directory/(name+'.json'),result)
            return result
        except Exception as exc:
            failures.append({'attempt':attempt,'type':type(exc).__name__,'message':str(exc)})
            write(directory/(name+'-errors.json'),failures)
            if attempt==3:raise
            await asyncio.sleep(3)


async def prepare(args):
    from app.core.config import settings
    from app.db.session import AsyncSessionLocal, engine
    from eval.context_audit_live import FIELDS, snapshot as metadata_snapshot
    from eval.datasets.orbhrm_heldout_test import cases_for
    root=Path(args.out).resolve();root.mkdir(parents=True,exist_ok=True)
    if (root/'plan.json').exists() or (root/'splits-after.json').exists():
        raise ValueError('Refusing to overwrite an existing test access')
    ids=read(REPO/'api/eval/benchmark/2026-10-23/test_ids.json')
    module_sha=log_access(root,ids)
    by_id={c['id']:c for c in cases_for()};cases=[by_id[i] for i in ids]
    frozen=root/'frozen/current/api'
    shutil.copytree(REPO/'api/app',frozen/'app',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    shutil.copytree(REPO/'api/eval',frozen/'eval',
        ignore=shutil.ignore_patterns('__pycache__','*.pyc','reports','benchmark','curation'))
    hashes={str(p.relative_to(frozen.parent)).replace('\\','/'):sha(p.read_bytes())
            for p in frozen.rglob('*.py')}
    settings_snapshot={k:getattr(settings,k,None) for k in FIELDS}
    settings_snapshot['critic_persist_mistakes_enabled']=False
    historical=REPO/'api/eval/reports/2026-10-23-TEST-final'
    for name in ('examples_rescored.jsonl','adjudication.json','run_meta.json'):
        shutil.copy2(historical/name,root/('historical-'+name))
    plan={'created_utc':now(),'cases':cases,'case_digest':sha(cases),'dataset_sha256':module_sha,
        'source_hashes':hashes,'settings':settings_snapshot,'python':sys.executable,
        'commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip(),
        'cohort':'Previously measured 35-case test cohort, all T01-T35, one pass; not pristine held-out.',
        'boundary':'Direct production graph, real tenant models/metadata/Oracle; unrestricted table scope, default clearance; no HTTP/auth/UI; no feedback inserts; critic mistake persistence disabled.',
        'scoring':'Frozen historical automatic question-essence comparator, with joint-row verification of accepted answers. Strict full-reference and governed-visible scores separate. No format exceptions, exclusions or golden edits.',
        'recovery':'Restart only broken pipelines; retain every attempt. Save completed graph before raw SQL reexecution. Grading/read failures never regenerate completed answers.'}
    async with AsyncSessionLocal() as db:
        plan['identity']=await snapshot(db,validate=True)
        metadata=await metadata_snapshot(db,DS);write(root/'metadata-before.json',metadata)
        positives=metadata['nl_query_examples']+[r for r in metadata['nl_query_history'] if r.get('is_correct') is True]
        for c in cases:
            key=' '.join(c['question'].casefold().split())
            c['exact_positive_example_overlap']=any(' '.join((e.get('question') or '').casefold().split())==key for e in positives)
        plan['case_digest']=sha(cases)
        write(root/'plan.json',plan)
    for c in cases:
        sql=prepare_reference_sql(c['golden_sql'])
        c['reference_execution_input']=sql
        result=await execute_retry(sql,root/'references',c['id'])
        c['reference_digest']=result_digest(result)
        print('REFERENCE',c['id'],len(result['rows']),flush=True)
    async with AsyncSessionLocal() as db:assert_identity(plan['identity'],await snapshot(db))
    plan['case_digest']=sha(cases);plan['prepared_utc']=now();write(root/'plan.json',plan)
    await engine.dispose()
    print('PREPARED 35 cases; configuration frozen',flush=True)


def comparisons(c,reference,actual):
    from eval.era_hr_benchmark import compare, _as_rows, _essential_column
    from eval.context_adjudication import projection_evidence
    verdict,reason,notes=compare(reference,actual,c['question'],c['golden_sql'])
    cols,rows=_as_rows(reference)
    required=[col for i,col in enumerate(cols) if _essential_column(col,c['question'],[r[i] for r in rows])]
    # A helper-name heuristic can misclassify a count alias containing `_no_`
    # (e.g. staff_with_no_absence). When it finds no requested fields, require
    # the complete reference rather than declaring identical scalar answers
    # non-equivalent. This fallback cannot broaden reference agreement.
    if not required and rows:required=cols
    joint=projection_evidence(reference,actual,required)
    # The historical comparator compares independent column multisets. Require
    # the same subjects and measures to occur together before counting a pass.
    accepted=verdict in ('EXACT','EQUIVALENT') and joint['matches']
    return {'historical_automatic':verdict,'reason':reason,'notes':notes,
            'required_fields':required,'joint_evidence':joint,'correct':accepted,
            'strict':score(reference,actual,c['golden_sql'])}


async def worker(args):
    root=Path(args.out).resolve();plan=read(root/'plan.json')
    from app.core.config import settings
    import app.core.config as loaded
    frozen=root/'frozen/current/api'
    if not Path(loaded.__file__).resolve().is_relative_to(frozen):raise ValueError('Wrong import tree')
    for rel,digest in plan['source_hashes'].items():
        if sha((frozen.parent/rel).read_bytes())!=digest:raise ValueError('Frozen source changed: '+rel)
    for key,value in plan['settings'].items():setattr(settings,key,value)
    from eval import context_audit_live as audit
    audit.OUT=root/'cases';audit.OUT.mkdir(exist_ok=True)
    logging.basicConfig(filename=root/'pipeline.log',level=logging.INFO,encoding='utf-8')
    settings.intent_diagnostics_enabled=False
    graph=audit.instrument()
    from app.db.session import AsyncSessionLocal,engine
    from app.modules.nl_query.service import _initial_state
    from app.modules.nl_query.intent import diagnostics
    write(root/'worker-start.json',{'at':now(),'loaded_module':loaded.__file__,'sources_verified':True,
                                  'effective_settings':{k:getattr(settings,k,None) for k in audit.FIELDS}})
    for index,c in enumerate(plan['cases'],1):
        directory=audit.OUT/c['id'];directory.mkdir(exist_ok=True)
        result_path=directory/'result.json'
        if result_path.exists() and read(result_path).get('graded'):continue
        checkpoint=directory/'pipeline-completed.json'
        if checkpoint.exists():record=read(checkpoint)
        else:
            first=max([int(p.name.split('-')[-1]) for p in directory.glob('attempt-*')],default=0)+1
            for attempt in range(first,first+3):
                attempt_dir=directory/f'attempt-{attempt:02d}';attempt_dir.mkdir()
                token=audit.ACTIVE.set({'report_id':c['id'],'attempt':attempt})
                record={'case_id':c['id'],'question':c['question'],'attempt':attempt,'started_utc':now()}
                started=time.perf_counter()
                try:
                    async with AsyncSessionLocal() as db:
                        assert_identity(plan['identity'],await snapshot(db))
                        state=_initial_state(DS,SCHEMA,c['question'],TENANT,'context-test',allowed_tables=None)
                        with diagnostics.diagnostic_scope(diagnostic_id=state['intent_diagnostic_id']):
                            final=await asyncio.wait_for(graph.get_graph().ainvoke(state,
                                config={'configurable':{'db':db},'recursion_limit':96}),timeout=900)
                        audit.write_json(attempt_dir/'state.json',final)
                        if final.get('error_message'):raise RuntimeError(final['error_message'])
                        events=[json.loads(s) for s in (attempt_dir/'events.jsonl').read_text(encoding='utf-8').splitlines()]
                        ends={e.get('node') for e in events if e['event']=='node_end'}
                        record.update(pipeline_completed=True,generated_sql=final.get('generated_sql') or '',
                            sql_completed=bool(final.get('generated_sql') and {'sql_executor','result_analyzer'}<=ends),
                            pipeline_ms=round((time.perf_counter()-started)*1000),
                            critic=final.get('critic_verdict'),selected_tables=final.get('selected_tables') or [],
                            prompt_composition=final.get('prompt_composition') or {},
                            clarification=final.get('clarification_question'),route=final.get('route'),
                            retry_counts={k:final.get(k,0) for k in ('retry_count','exec_retry_count','critic_retry_count')},
                            answer_checks={k:final.get(k) for k in ('requirements_verdict','requirements_retry_count','result_judge_verdict','result_judge_score','result_judge_retry_count','result_judge_warning')},
                            finished_utc=now())
                        write(attempt_dir/'visible-result.json',normalized_result(final))
                        # Durable boundary: later evaluation failures cannot reroll this answer.
                        write(checkpoint,record)
                except Exception as exc:
                    record.update(pipeline_completed=False,**diagnostics.error_details(exc),finished_utc=now())
                finally:
                    write(attempt_dir/'attempt.json',record);audit.ACTIVE.reset(token)
                if record.get('pipeline_completed'):break
                print('RESTART',c['id'],attempt,record.get('error_type'),flush=True)
                await asyncio.sleep(5)
            if not record.get('pipeline_completed'):
                write(result_path,record)
                raise RuntimeError('Pipeline remains broken: '+c['id']+'; resume same run after recovery')
        attempt_dir=directory/f'attempt-{record["attempt"]:02d}'
        reference=read(root/'references'/f'{c["id"]}.json')
        visible=read(attempt_dir/'visible-result.json')
        record['visible_comparison']=comparisons(c,reference,visible)
        if record['sql_completed']:
            raw_path=attempt_dir/'raw-result.json'
            raw=read(raw_path) if raw_path.exists() else await execute_retry(record['generated_sql'],attempt_dir,'raw-result')
            record['raw_comparison']=comparisons(c,reference,raw)
            record['raw_digest']=result_digest(raw)
        else:record['raw_comparison']={'correct':False,'historical_automatic':'NON_SQL'}
        async with AsyncSessionLocal() as db:assert_identity(plan['identity'],await snapshot(db))
        record['graded']=True;write(result_path,record)
        print(f'RESULT {index}/35 {c["id"]} correct={record["raw_comparison"]["correct"]} '
              f'automatic={record["raw_comparison"]["historical_automatic"]} ms={record["pipeline_ms"]}',flush=True)
        await asyncio.sleep(3)
    checks=[]
    for c in plan['cases']:
        result=await execute_retry(c['reference_execution_input'],root/'reference-recheck',c['id'])
        checks.append({'case_id':c['id'],'unchanged':result_digest(result)==c['reference_digest']})
    async with AsyncSessionLocal() as db:
        identity=await snapshot(db);assert_identity(plan['identity'],identity)
    write(root/'final-check.json',{'at':now(),'identity':identity,'references':checks})
    await engine.dispose()
    if not all(c['unchanged'] for c in checks):raise ValueError('Reference data changed')
    print('COMPLETE all 35; reference and identity rechecks passed',flush=True)


async def run(args):
    from dotenv import dotenv_values
    root=Path(args.out).resolve();plan=read(root/'plan.json')
    if not plan.get('prepared_utc'):raise ValueError('Preparation incomplete')
    env={**{k:v for k,v in dotenv_values(REPO/'api/.env').items() if v is not None},**os.environ}
    env['PYTHONPATH']=str(root/'frozen/current/api');env['PYTHONIOENCODING']='utf-8'
    env['SQL_PROMPT_LAYOUT']=plan['settings']['sql_prompt_layout']
    process=await asyncio.create_subprocess_exec(plan['python'],'-X','utf8','-u','-m','eval.context_test',
        'worker','--out',str(root),cwd=root/'frozen/current/api',env=env)
    code=await process.wait()
    if code:raise RuntimeError('Worker exited: '+str(code))


async def history(args):
    """Replay archived SQL, not historical models; verify archived value digests."""
    from eval.era_hr_benchmark import _as_rows
    from eval.context_adjudication import restore_null
    from app.db.session import AsyncSessionLocal,engine
    import hashlib
    root=Path(args.out).resolve();plan=read(root/'plan.json')
    original=[json.loads(s) for s in (root/'historical-examples_rescored.jsonl').read_text(encoding='utf-8').splitlines()]
    old={r['example_id']:r for r in original};results=[];checks=[]
    async with AsyncSessionLocal() as db:assert_identity(plan['identity'],await snapshot(db))
    for c in plan['cases']:
        cid=c['id'];h=old[cid];directory=root/'historical'/cid
        if h['question']!=c['question'] or prepare_reference_sql(h['reference_sql'])!=c['reference_execution_input']:
            raise ValueError('Historical cohort/reference changed: '+cid)
        path=directory/'generated.json'
        gen=read(path) if path.exists() else await execute_retry(prepare_reference_sql(h['final_sql']),directory,'generated')
        ref=read(root/'references'/f'{cid}.json')
        for side,data in (('reference',ref),('generated',gen)):
            cols,rows=_as_rows(restore_null(data));expected=h[side+'_result']['column_digests']
            if set(cols)!=set(expected):raise ValueError('Historical columns differ: '+cid+' '+side)
            for i,col in enumerate(cols):
                vals=[row[i] for row in rows]
                options=[vals,[int(x) if isinstance(x,float) and x.is_integer() else x for x in vals],
                         [float(x) if isinstance(x,int) and not isinstance(x,bool) else x for x in vals]]
                hashes={hashlib.sha256(json.dumps(sorted(repr(x) for x in v),sort_keys=True).encode()).hexdigest()[:16] for v in options}
                checks.append({'case_id':cid,'side':side,'column':col,'matched':expected[col] in hashes,'archived_digest':expected[col]})
        row={'case_id':cid,'sql':h['final_sql'],'published_verdict':h.get('rescored_verdict',h['verdict']),
             'comparison':comparisons(c,ref,gen)}
        write(directory/'replay.json',row);results.append(row)
        print('HISTORICAL',cid,row['comparison']['correct'],flush=True)
    async with AsyncSessionLocal() as db:assert_identity(plan['identity'],await snapshot(db))
    write(root/'historical-replay.json',results);write(root/'historical-digest-checks.json',checks)
    await engine.dispose()
    if not all(c['matched'] for c in checks):raise ValueError('Historical values changed; comparison needs qualification')


def report(args):
    from html import escape
    from eval.context_audit_report import document,section,table,pre,detail,message_reader
    from eval.context_benchmark_report import exact_p,cluster_interval,tokens
    root=Path(args.out).resolve();plan=read(root/'plan.json');records=[];links=[];message_count=0;diagnostics=[]
    historical=[json.loads(s) for s in (root/'historical-examples_rescored.jsonl').read_text(encoding='utf-8').splitlines()]
    old={r['example_id']:r for r in historical}
    for c in plan['cases']:
        cid=c['id'];directory=root/'cases'/cid;r=read(directory/'result.json');records.append(r)
        attempt=directory/f'attempt-{r["attempt"]:02d}'
        reference=read(root/'references'/f'{cid}.json')
        r['worker_raw_comparison']=r['raw_comparison']
        r['worker_visible_comparison']=r['visible_comparison']
        r['visible_comparison']=comparisons(c,reference,read(attempt/'visible-result.json'))
        if r['sql_completed']:r['raw_comparison']=comparisons(c,reference,read(attempt/'raw-result.json'))
        body=section('Question',pre(c['question'])+detail('Dataset notes, ambiguity and example overlap',c))
        body+=section('Actual reference and generated SQL',table(['Reference SQL','Generated SQL'],[[pre(c['golden_sql']),pre(r['generated_sql'])]]))
        body+=section('Scoring and execution',table(['Reference agreement','Historical automatic verdict','Critic','Pipeline time'],[[str(r['raw_comparison']['correct']),r['raw_comparison']['historical_automatic'],str(r['critic']),f'{r["pipeline_ms"]/1000:.2f} s']])+detail('Complete comparisons and frozen worker record',r))
        body+=section('Actual results',detail('Reference',reference)+detail('Generated raw',read(attempt/'raw-result.json') if (attempt/'raw-result.json').exists() else 'No SQL terminal')+detail('Governed visible output',read(attempt/'visible-result.json')))
        replay=read(root/'historical'/cid/'replay.json')
        body+=section('Historical result and live SQL replay',pre(replay)+detail('Original published record',old[cid]))
        for ad in sorted(directory.glob('attempt-*')):
            events=[json.loads(s) for s in (ad/'events.jsonl').read_text(encoding='utf-8').splitlines()] if (ad/'events.jsonl').exists() else []
            chronology=[(e.get('node',''),e['event'],e.get('duration_ms','')) for e in events if e['event'] in ('node_start','node_end','node_error')]
            body+=section(ad.name+' chronology',table(['Node','Event','Duration ms'],chronology))
            chats=[e for e in events if e['event']=='chat_request']
            responses={e['call_id']:e for e in events if e['event'] in ('chat_response','chat_error')}
            generation=[e for e in chats if e.get('node')=='sql_generator']
            first_messages=[m for batch in generation[0]['messages'] for m in batch] if generation else []
            diagnostics.append({'case_id':cid,'attempt':ad.name,'chat_requests':len(chats),
                'generator_models':sorted({e.get('model','') for e in generation}),
                'critic_models':sorted({e.get('model','') for e in chats if e.get('node')=='semantic_critic'}),
                'first_generation_roles':[m['role'] for m in first_messages],
                'chat_errors':dict(Counter(e.get('error_type','unknown') for e in events if e['event']=='chat_error')),
                'model_requests':[{'node':e.get('node'),'purpose':e.get('purpose'),'model':e.get('model')} for e in chats],
                'first_generation_characters':sum(len(m['content']) for m in first_messages if isinstance(m['content'],str)),
                'few_shot_examples':sum(e.get('output','').count('-- Question:') for e in events if e['event']=='component' and e.get('component','').endswith('fetch_few_shot_examples') and isinstance(e.get('output'),str)),
                'known_mistake_examples':sum(e.get('output','').count('-- Question:') for e in events if e['event']=='component' and e.get('component','').endswith('fetch_known_mistakes') and isinstance(e.get('output'),str)),
                'example_count_scope':'Sum across fetch invocations in this attempt; retries can fetch again. Inspect each exact generation message for its actual examples.',
                'usage':tokens({'model_usage':[e for e in events if e['event']=='chat_response']})})
            for n,e in enumerate(chats,1):
                content=message_reader(e['messages'],ad,f'call-{n:02d}')
                # The reusable reader assumes a shallower report directory.
                content=content.replace(f'{directory.name}/{ad.name}/',f'cases/{cid}/{ad.name}/')
                message_count+=sum(len(b) for b in e['messages'])
                body+=section(f'{ad.name} call {n}: {e.get("node")} · {e.get("model")}',content+detail('Actual response / usage',responses.get(e['call_id'])))
            body+=section(ad.name+' context components', ''.join(detail(e.get('component','component'),e) for e in events if e['event'] in ('component','component_error')))
            state_link=f' · <a href="cases/{cid}/{ad.name}/state.json">Final state</a>' if (ad/'state.json').exists() else ''
            event_link=f'<a href="cases/{cid}/{ad.name}/events.jsonl">Events JSONL</a>' if (ad/'events.jsonl').exists() else 'No graph events captured before failure.'
            body+=section(ad.name+' raw evidence',event_link+state_link+f' · <a href="cases/{cid}/{ad.name}/attempt.json">Attempt record</a>')
        (root/f'{cid}.html').write_bytes(document(cid,c['question'],body).encode('utf-8'))
    correct=sum(r['raw_comparison']['correct'] for r in records)
    auto=sum(r['raw_comparison']['historical_automatic'] in ('EXACT','EQUIVALENT') for r in records)
    old_pass=sum(old[c['id']].get('rescored_verdict',old[c['id']]['verdict']) in ('EXACT','EQUIVALENT') for c in plan['cases'])
    hrows={r['case_id']:r for r in read(root/'historical-replay.json')}
    deltas=[int(r['raw_comparison']['correct'])-int(hrows[r['case_id']]['comparison']['correct']) for r in records]
    gains=deltas.count(1);losses=deltas.count(-1)
    summary={'cases':len(records),'correct':correct,'accuracy':correct/len(records),'automatic_correct':auto,
        'historical_correct':old_pass,'historical_accuracy':old_pass/len(records),
        'historical_joint_verified_correct':sum(r['comparison']['correct'] for r in hrows.values()),
        'gain_cases':gains,'loss_cases':losses,'paired_difference_percentage_points':100*sum(deltas)/len(deltas),
        'case_bootstrap_95_interval':cluster_interval(deltas),'exact_paired_p':exact_p(gains,losses),
        'strict_correct':sum(r['raw_comparison'].get('strict',{}).get('outcome')=='PASS' for r in records),
        'visible_correct':sum(r['visible_comparison']['correct'] for r in records),
        'pipeline_attempts':sum(len(list((root/'cases'/r['case_id']).glob('attempt-*'))) for r in records),
        'sql_terminals':sum(r['sql_completed'] for r in records),'critic':dict(Counter(r.get('critic') for r in records)),
        'median_pipeline_ms':statistics.median(r['pipeline_ms'] for r in records),
        'ambiguous_cases':sum(bool(c.get('ambiguous')) for c in plan['cases']),
        'exact_positive_overlaps':sum(c['exact_positive_example_overlap'] for c in plan['cases'])}
    summary['by_domain']={domain:{'correct':sum(r['raw_comparison']['correct'] for c,r in zip(plan['cases'],records) if c['domain']==domain),
                                   'cases':sum(c['domain']==domain for c in plan['cases'])}
                          for domain in sorted({c['domain'] for c in plan['cases']})}
    summary['by_difficulty']={level:{'correct':sum(r['raw_comparison']['correct'] for c,r in zip(plan['cases'],records) if c['difficulty']==level),
                                   'cases':sum(c['difficulty']==level for c in plan['cases'])}
                              for level in sorted({c['difficulty'] for c in plan['cases']})}
    write(root/'context-diagnostics.json',diagnostics)
    write(root/'graded-results.json',records)
    summary['reported_token_usage']=dict(sum((Counter(d['usage']) for d in diagnostics),Counter()))
    summary['answer_checks']={key:dict(Counter(str((r.get('answer_checks') or {}).get(key)) for r in records))
        for key in ('requirements_verdict','result_judge_verdict','result_judge_retry_count')}
    summary['median_first_generation_characters']=statistics.median(d['first_generation_characters'] for d in diagnostics if d['first_generation_characters'])
    summary['median_selected_tables']=statistics.median(len(r['selected_tables']) for r in records)
    summary['critic_pass_but_result_mismatch']=[r['case_id'] for r in records if r['critic'] in ('pass','verified_fix') and not r['raw_comparison']['correct']]
    summary['captured_chat_errors']=dict(sum((Counter(d['chat_errors']) for d in diagnostics),Counter()))
    summary['generator_model_requests']=dict(Counter(m['model'] for d in diagnostics for m in d['model_requests'] if m['node']=='sql_generator'))
    summary['critic_model_requests']=dict(Counter(m['model'] for d in diagnostics for m in d['model_requests'] if m['node']=='semantic_critic'))
    summary['current_pass_cases']=[r['case_id'] for r in records if r['raw_comparison']['correct']]
    summary['current_mismatch_cases']=[r['case_id'] for r in records if not r['raw_comparison']['correct']]
    summary['automatic_pass_rejected_by_joint_check']=[r['case_id'] for r in records if r['raw_comparison']['historical_automatic'] in ('EXACT','EQUIVALENT') and not r['raw_comparison']['correct']]
    empty={c['id'] for c in plan['cases'] if not read(root/'references'/f'{c["id"]}.json')['rows']}
    summary['empty_reference_cases']=sorted(empty)
    summary['empty_reference_matches']=sum(r['raw_comparison']['correct'] for r in records if r['case_id'] in empty)
    summary['nonempty_reference_agreement']={'matches':sum(r['raw_comparison']['correct'] for r in records if r['case_id'] not in empty),'cases':len(records)-len(empty)}
    write(root/'summary.json',summary)
    with (root/'cases.csv').open('w',newline='',encoding='utf-8') as f:
        writer=csv.DictWriter(f,fieldnames=['case_id','domain','difficulty','ambiguous','historical_correct','current_correct','automatic_verdict','strict_outcome','visible_correct','pipeline_ms','critic','attempts'])
        writer.writeheader()
        for c,r in zip(plan['cases'],records):
            writer.writerow({'case_id':c['id'],'domain':c['domain'],'difficulty':c['difficulty'],'ambiguous':bool(c.get('ambiguous')),
                'historical_correct':hrows[c['id']]['comparison']['correct'],'current_correct':r['raw_comparison']['correct'],
                'automatic_verdict':r['raw_comparison']['historical_automatic'],'strict_outcome':r['raw_comparison'].get('strict',{}).get('outcome'),
                'visible_correct':r['visible_comparison']['correct'],'pipeline_ms':r['pipeline_ms'],'critic':r['critic'],
                'attempts':len(list((root/'cases'/c['id']).glob('attempt-*')))})
    rows=[]
    for c,r in zip(plan['cases'],records):
        h=old[c['id']].get('rescored_verdict',old[c['id']]['verdict'])
        rows.append([f'<a href="{c["id"]}.html">{c["id"]}</a>',escape(c['question']),escape(c['domain']),str(bool(c.get('ambiguous'))),h,r['raw_comparison']['historical_automatic'],str(r['raw_comparison']['correct']),str(r['critic'])])
    conclusion='No net gain' if gains==losses else 'Observed change'
    body=section('Results',table(['Version','Reference matches','Rate'],[
        ['Historical, re-executed and verified',f'{old_pass}/35',f'{100*old_pass/35:.1f}%'],
        ['Current, one frozen live pass',f'{correct}/35',f'{100*correct/35:.1f}%']])+
        f'<p><b>{conclusion}:</b> {gains} cases improved and {losses} regressed. Paired difference {100*sum(deltas)/35:.2f} percentage points; case-bootstrap 95% interval {summary["case_bootstrap_95_interval"]}; exact paired p={summary["exact_paired_p"]:.4f}.</p>'+
        f'<p>All 35 completed: {summary["sql_terminals"]} SQL terminals, {35-summary["sql_terminals"]} clarification; {summary["pipeline_attempts"]} retained attempts. Full-reference agreement and governed-visible agreement are both {summary["strict_correct"]}/35 and {summary["visible_correct"]}/35 respectively.</p>'+detail('All metrics and case lists',summary))
    body+=section('Agreement by domain',table(['Domain','Matches','Cases'],[[d,v['correct'],v['cases']] for d,v in summary['by_domain'].items()]))
    body+=section('Measurement contract',detail('Frozen scope, scoring and recovery policy',{k:plan[k] for k in ('cohort','boundary','scoring','recovery')},True))
    body+=section('All 35 cases',table(['Case','Question','Domain','Ambiguous','Historical','Current automatic','Joint verified reference agreement','Critic'],rows))
    summary_conflicts={'employee_division_reference_uses_PYDIVCDE_DV':[c['id'] for c in plan['cases'] if c['domain']=='employee' and 'division' in c['question'].casefold() and 'PYDIVCDE' in c['golden_sql']],
        'grade_reference_uses_PYGRDCDE_GR':[c['id'] for c in plan['cases'] if 'grade' in c['question'].casefold() and 'PYGRDCDE' in c['golden_sql']],
        'attendance_reference_uses_historical_PYATNYER':[c['id'] for c in plan['cases'] if 'PYATNYER' in c['golden_sql']]}
    write(root/'reference-convention-cautions.json',summary_conflicts)
    body+=section('Reference conventions require interpretation', '<p>The frozen current dialect defines organizational division as PYGRDCDE/GR, department as PYDIVCDE/DV, rank as PYDESCDE/DG, and attendance through raw PYACSLOG punches plus applicable rules. Some historical references use different definitions or historical attendance summaries. These disagreements remain failures against the unchanged references; this run does not decide which interpretation a business owner intended. The count above measures reference agreement, not independently established business accuracy.</p>'+pre(summary_conflicts))
    body+=section('Interpretation', '<p>These are result-agreement rates on a previously measured cohort. Ambiguous questions remain in the denominator. No mismatches were repaired or regenerated. Historical/current model routing and critic configuration differ, so this does not isolate context changes. One pass does not measure run-to-run variance. Agent-generated verification is not independent business adjudication.</p>')
    body+=section('Observed runtime diagnostics',pre({'model_requests':dict(Counter(r.get('model') for d in diagnostics for r in d['model_requests'])),
        'chat_errors':dict(sum((Counter(d['chat_errors']) for d in diagnostics),Counter())),
        'non_sql_cases':[r['case_id'] for r in records if not r['sql_completed']]}))
    evidence=[('plan.json','Frozen plan'),('final-check.json','Final checks'),('summary.json','Summary'),
        ('cases.csv','Case CSV'),('graded-results.json','Final grades and original worker grades'),
        ('context-diagnostics.json','Actual context/model diagnostics'),('historical-replay.json','Historical SQL replay'),
        ('historical-digest-checks.json','Historical provenance checks'),('splits-before.json','Prior test exposures'),
        ('splits-after.json','Updated access log'),('verification.json','Offline verification')]
    evidence += [(name,label) for name,label in [('scoring-amendment.json','Evaluator edge-case correction'),
        ('workspace-verification.json','Workspace/source/credential checks'),('evaluator-final.py','Final evaluator source')]
        if (root/name).exists()]
    body+=section('Evidence',' · '.join(f'<a href="{name}">{label}</a>' for name,label in evidence))
    (root/'index.html').write_bytes(document('Current system · 35-case test evaluation','One pass on the previously measured test cohort; no test-driven tuning.',body).encode('utf-8'))
    for page in root.glob('*.html'):
        for href in re.findall(r'href="([^"]+)"',page.read_text(encoding='utf-8')):
            # This report writes its verification artifact after these checks.
            # Validate its own forward link once the artifact exists below.
            if href!='verification.json' and not (root/href.split('#')[0]).exists():raise ValueError('Broken link: '+href)
            links.append(href)
    source_count=0
    for rel,digest in plan['source_hashes'].items():
        if sha((root/'frozen/current'/rel).read_bytes())!=digest:raise ValueError('Frozen source changed')
        source_count+=1
    exact_messages=0
    for directory in (root/'cases').glob('T*'):
        checkpoint=read(directory/'pipeline-completed.json')
        attempts=sorted(directory.glob('attempt-*'))
        # Model failures may restart. Completed outputs may not.
        completed=[read(ad/'attempt.json') for ad in attempts if read(ad/'attempt.json').get('pipeline_completed')]
        if len(completed)!=1:raise ValueError('Completed output was rerolled: '+directory.name)
        if completed[0]['generated_sql']!=checkpoint['generated_sql']:raise ValueError('Checkpoint SQL differs')
        for ad in attempts:
            events=[json.loads(s) for s in (ad/'events.jsonl').read_text(encoding='utf-8').splitlines()] if (ad/'events.jsonl').exists() else []
            for n,e in enumerate([e for e in events if e['event']=='chat_request'],1):
                manifest=read(ad/f'call-{n:02d}-display-map.json')
                for item in manifest:
                    original=e['messages'][item['batch']-1][item['message']-1]['content']
                    if isinstance(original,str):
                        captured=(ad/item['file']).read_bytes()
                        if captured!=original.encode('utf-8') or sha(captured)!=item['sha256']:
                            raise ValueError('Displayed message differs from capture')
                        exact_messages+=1
    if exact_messages!=message_count:raise ValueError('Unexpected non-text/unverified captured messages')
    checks=read(root/'final-check.json')
    if not all(c['unchanged'] for c in checks['references']):raise ValueError('Reference drift')
    if not all(c['matched'] for c in read(root/'historical-digest-checks.json')):raise ValueError('Historical digest drift')
    write(root/'verification.json',{'frozen_source_files':source_count,'local_links':len(links),'captured_messages':message_count,
        'exact_messages_verified':exact_messages,'case_count':len(records),'completed_outputs_rerolled':0,
        'reporter_sha256':sha(Path(__file__).read_bytes()),'at':now()})
    if not all((root/href.split('#')[0]).exists() for href in links):raise ValueError('Unresolved report link')
    print(json.dumps(summary,indent=2),flush=True)


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('command',choices=['prepare','run','worker','history','report']);ap.add_argument('--out',required=True)
    args=ap.parse_args()
    if args.command=='report':report(args)
    else:asyncio.run({'prepare':prepare,'run':run,'worker':worker,'history':history}[args.command](args))


if __name__=='__main__':main()
