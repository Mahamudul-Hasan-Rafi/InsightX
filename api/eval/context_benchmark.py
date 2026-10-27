"""Frozen-source, paired live benchmark for the 2026-10-24 context changes.

Run from api/. prepare freezes cases, source trees, metadata/model identities
and executed references before candidate calls. run uses isolated persistent
workers in a balanced, seeded schedule. No shared dialect/feedback mutation.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
import zipfile

REPO = Path(__file__).resolve().parents[2]
DS = '162fe678-d864-4e4e-bf65-ce8fdf885782'
TENANT = 'InsightX'
SCHEMA = 'ORBHRM'
ARMS = ('baseline', 'current')
INVARIANTS = ('datasource_id', 'tenant', 'schema', 'embedding_model', 'sql_model',
              'model_config_fingerprint', 'metadata_fingerprint',
              'table_index_fingerprint', 'column_index_fingerprint', 'context_fingerprints')


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding='utf-8')


def sha(value):
    data = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True, default=str).encode()
    return hashlib.sha256(data).hexdigest()


def normalized_result(value):
    from eval.matcher import normalize_value
    columns = value.get('columns') or []
    return {'columns': columns, 'rows': [
        [normalize_value(v) for v in ([row.get(c) for c in columns] if isinstance(row, dict) else row)]
        for row in value.get('rows') or []]}


def score(reference, actual, reference_sql):
    """Use the existing strict, row-association-preserving suite comparator."""
    from eval.matcher import compare_results
    return asdict(compare_results(reference['rows'], actual['rows'], reference_sql))


def prepare_reference_sql(sql):
    """Normalize reference identifiers/comments, preserving all SQL clauses."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
    from app.modules.nl_query.sql_validator import qualify_oracle_tables, validate_sql
    statements=sqlglot.parse(sql,read='oracle',error_level=sqlglot.ErrorLevel.RAISE)
    if len(statements)!=1 or not isinstance(statements[0],exp.Query):
        raise ValueError('Reference must contain one read-only query')
    text=normalize_identifiers(statements[0],dialect='oracle').sql(dialect='oracle',comments=False)
    text=qualify_oracle_tables(text,SCHEMA,[])
    check=validate_sql(text,'oracle')
    if not check.is_valid:
        raise ValueError('Reference refused: '+str(check.error))
    return text


def result_digest(result):
    return sha({'columns': result['columns'], 'rows': sorted(map(repr, result['rows']))})


async def snapshot(db, *, validate=False):
    from sqlalchemy import text
    from eval.scope import evaluation_snapshot
    scope = await evaluation_snapshot(SimpleNamespace(datasource_id=DS, tenant=TENANT, schema=SCHEMA),
                                      db, require_indexes=validate)
    params = {'ds': DS, 'tenant': TENANT, 'schema': SCHEMA}
    context = {}
    for name in ('m3_code_domains', 'm3_code_lookup_sources', 'm3_query_rules', 'datasource_dialects',
                 'nl_query_examples', 'm3_known_mistakes', 'nl_query_history'):
        context[name] = (await db.execute(text(f'''
            SELECT md5(coalesce(jsonb_agg(to_jsonb(t) ORDER BY t.id)::text, '[]'))
            FROM {name} t WHERE datasource_id=CAST(:ds AS uuid) AND tenant_id=:tenant
              AND UPPER(schema_name)=UPPER(:schema)
        '''), params)).scalar_one()
    context['tenant_model_config'] = (await db.execute(text('''
        SELECT md5(to_jsonb(t)::text) FROM tenant_model_config t WHERE tenant_id=:tenant
    '''), params)).scalar_one()
    from app.modules.datasources.service import get_datasource_runtime_config
    config = await get_datasource_runtime_config(DS, TENANT, db)
    context['connection'] = sha(config)  # Opaque identity only; never serialize credentials.
    scope['context_fingerprints'] = context
    return scope


def assert_identity(expected, actual):
    changed = [key for key in INVARIANTS if expected[key] != actual[key]]
    if changed:
        raise ValueError('Benchmark scope/model/metadata/index changed: ' + ', '.join(changed))


def schedule(ids, repeats, seed):
    rng = random.Random(seed)
    jobs = []
    for repeat in range(1, repeats + 1):
        order = list(ids)
        rng.shuffle(order)
        for index, case_id in enumerate(order):
            arms = ARMS if (index + repeat) % 2 else ARMS[::-1]
            jobs.extend({'case_id': case_id, 'repeat': repeat, 'arm': arm} for arm in arms)
    return jobs


def freeze_sources(root, baseline_from=None):
    """Archive HEAD and current app separately; copy one common evaluator."""
    frozen = root/'frozen'
    baseline = frozen/'baseline'
    archive = frozen/'baseline-app.zip'
    frozen.mkdir(parents=True)
    if baseline_from:
        previous=read(Path(baseline_from)/'plan.json')
        prior=Path(baseline_from)/'frozen/current'
        for rel,digest in previous['source_hashes']['current'].items():
            if rel.startswith('api/app/') and sha((prior/rel).read_bytes())!=digest:
                raise ValueError('Previous current-arm source changed: '+rel)
        shutil.copytree(prior/'api/app',baseline/'api/app',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    else:
        subprocess.run(['git', 'archive', '-o', str(archive), 'HEAD', 'api/app'], cwd=REPO, check=True)
        with zipfile.ZipFile(archive) as z:
            z.extractall(baseline)
    shutil.copytree(REPO/'api/app', frozen/'current/api/app', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    hashes = {}
    for arm in ARMS:
        target = frozen/arm/'api/eval'
        target.mkdir(parents=True)
        for p in (REPO/'api/eval').glob('*.py'):
            shutil.copy2(p, target/p.name)
        shutil.copytree(REPO/'api/eval/datasets', target/'datasets',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        # Footprint overrides are shared evaluation inputs, not arm changes.
        for p in (REPO/'api/eval').glob('*.json'):
            shutil.copy2(p, target/p.name)
        hashes[arm] = {str(p.relative_to(frozen/arm)).replace('\\', '/'): sha(p.read_bytes())
                       for p in (frozen/arm/'api').rglob('*.py')}
    return hashes


async def prepare(args):
    from app.core.config import settings
    from app.db.session import AsyncSessionLocal, engine
    from app.modules.datasources.service import get_datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql
    from app.modules.nl_query.sql_validator import qualify_oracle_tables, validate_sql
    from eval.context_audit_live import FIELDS, snapshot as metadata_snapshot
    from eval.datasets.orbhrm_golden import cases_for
    import sqlglot
    from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
    root = Path(args.out).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if (root/'plan.json').exists():
        raise ValueError('Refusing to overwrite a prepared benchmark; use run to resume')
    ids = read(REPO/'api/eval/reports/era-hr-benchmark-2026-10-22/selected_30.json')
    by_id = {c['id']: c for c in cases_for()}
    cases = [by_id[i] for i in ids]
    current = {k: getattr(settings, k, None) for k in FIELDS}
    old_manifest = read(REPO/'artifacts/context-audit-live-2026-10-23/manifest.json')
    baseline = {**current, **old_manifest['settings'], 'sql_prompt_layout': 'legacy',
                'retrieval_table_top_k': 12, 'critic_persist_mistakes_enabled': False}
    current['critic_persist_mistakes_enabled'] = False
    backup = read(REPO/'artifacts/context-fixes-2026-10-24/dialect-pre-apply.json')
    old_metadata = read(REPO/'artifacts/context-audit-live-2026-10-23/metadata-before.json')
    old_row = next(r for r in old_metadata['datasource_dialects'] if r['datasource_id'] == DS)
    assert old_row['version'] == backup['version'] == 10
    backup['updated_at'] = old_row['updated_at']
    write(root/'baseline-dialect-v10.json', backup)
    baseline_from=getattr(args,'baseline_from',None)
    if baseline_from:
        previous=read(Path(baseline_from)/'plan.json')
        baseline={**current,**previous['settings']['current']}
        baseline['critic_persist_mistakes_enabled']=False
    hashes = freeze_sources(root,baseline_from)
    logging.basicConfig(filename=root/'prepare.log', level=logging.INFO, encoding='utf-8')
    async with AsyncSessionLocal() as db:
        identity = await snapshot(db, validate=True)
        metadata = await metadata_snapshot(db, DS)
        write(root/'metadata-before.json', metadata)
        live_dialect = next(r for r in metadata['datasource_dialects'] if r['datasource_id'] == DS)
        assert live_dialect['version'] == 11
        examples = metadata['nl_query_examples'] + [r for r in metadata['nl_query_history'] if r.get('is_correct') is True]
        for c in cases:
            key = ' '.join(c['question'].casefold().split())
            c['exact_positive_example_overlap'] = any(' '.join((e.get('question') or '').casefold().split()) == key for e in examples)
            c['reference_cautions'] = [t for t in c.get('tags', []) if any(w in t for w in ('ambiguous', 'questionable', 'verified-only'))]
            if c['id'] == 'H04':
                c['reference_cautions'].append('bare-versus-composite leave-code representation can differ')
            c['reference_execution_input'] = prepare_reference_sql(c['golden_sql'])
            c['reference_transformations'] = ['Oracle identifier normalization','remove nonexecutable SQL comments','schema qualification']
            cfg = await get_datasource_runtime_config(DS, TENANT, db)
            cfg['schema_name'] = SCHEMA
            started = time.perf_counter()
            result = normalized_result(await execute_sql(cfg, c['reference_execution_input'], max_rows=10001))
            if len(result['rows']) >= 10001:
                raise ValueError('Reference exceeds evaluation row budget: ' + c['id'])
            c['reference_rows'] = len(result['rows'])
            c['reference_digest'] = result_digest(result)
            c['reference_ms'] = round((time.perf_counter()-started)*1000)
            write(root/'references'/f'{c["id"]}.json', result)
            print('REFERENCE', c['id'], len(result['rows']), c['reference_ms'], flush=True)
        assert_identity(identity, await snapshot(db))
    plan = {'created_utc': now(), 'commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip(),
            'boundary': 'Direct compiled graphs with real tenant models, metadata and Oracle; no authenticated HTTP/UI. Unrestricted table scope, no sensitive clearance. '+('Baseline replays the previous current application/settings on the common live v11 metadata. ' if baseline_from else 'Baseline alone replays archived v10 dialect/freshness in process. ')+'Shared live dialect remains v11. No query history/feedback inserts; ordinary accounting/index maintenance can occur.',
            'baseline_from':str(Path(baseline_from).resolve()) if baseline_from else None,
            'comparison': 'Existing strict result matcher, preserving row association; raw accepted SQL re-execution versus raw reference is primary; governed visible-result comparison is separate. Empty-reference matches are labelled. No post-hoc reference edits/adjudication. First completed output per trial is accepted; mismatches are never rerun.',
            'cohort': 'Existing 30-case benchmark selected_30.json; development diagnostics, not an unseen held-out set.',
            'repeats': args.repeats, 'seed': args.seed, 'cases': cases, 'case_digest': sha(cases),
            'source_hashes': hashes, 'identity': identity, 'settings': {'baseline': baseline, 'current': current},
            'schedule': schedule(ids, args.repeats, args.seed), 'python': sys.executable}
    write(root/'plan.json', plan)
    await engine.dispose()
    print('PREPARED',len(cases),'cases,',len(plan['schedule']),'scheduled live runs',flush=True)


async def worker(args):
    root = Path(args.out).resolve()
    plan = read(root/'plan.json')
    from app.core.config import settings
    for key, value in plan['settings'][args.arm].items():
        if hasattr(settings, key):
            setattr(settings, key, value)
    from eval import context_audit_live as audit
    audit.OUT = root/'arms'/args.arm
    audit.OUT.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=audit.OUT/'pipeline.log', level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(name)s %(message)s', encoding='utf-8')
    settings.intent_diagnostics_enabled = False  # Callback/node evidence remains complete below.
    if args.arm == 'baseline' and not plan.get('baseline_from'):
        from app.modules.nl_query import dialect
        from app.modules.nl_query.knowledge_base import few_shot
        notes = read(root/'baseline-dialect-v10.json')
        async def archived_dialect(datasource_id, schema_name, tenant_id, db):
            if (str(datasource_id), schema_name.upper(), tenant_id) != (DS, SCHEMA, TENANT):
                raise ValueError('Archived dialect used outside its registered scope')
            return dialect.DialectNotes(notes['syntax_notes'], notes['business_rules'])
        async def archived_freshness(db, params):
            return datetime.fromisoformat(notes['updated_at'])
        dialect.load_dialect = archived_dialect
        few_shot._active_rules_updated_at = archived_freshness
    graph = audit.instrument()
    import app.core.config as loaded_config
    frozen_api = root/'frozen'/args.arm/'api'
    if not Path(loaded_config.__file__).resolve().is_relative_to(frozen_api):
        raise ValueError('Worker imported application outside its frozen source tree')
    actual_sources = {str(p.relative_to(frozen_api.parent)).replace('\\','/'):sha(p.read_bytes())
                      for p in (frozen_api/'app').rglob('*.py')}
    expected_sources = {k:v for k,v in plan['source_hashes'][args.arm].items() if k.startswith('api/app/')}
    if actual_sources != expected_sources:
        raise ValueError('Worker application source differs from frozen manifest')
    write(audit.OUT/'worker-start.json',{'started_utc':now(),'application_module':loaded_config.__file__,
        'source_verified':True,'effective_settings':{k:getattr(settings,k,None) for k in audit.FIELDS}})
    from app.db.session import AsyncSessionLocal, engine
    from app.modules.datasources.service import get_datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql
    from app.modules.nl_query.service import _initial_state
    from app.modules.nl_query.sql_validator import validate_sql
    from app.modules.nl_query.intent import diagnostics
    cases = {c['id']: c for c in plan['cases']}
    print('READY', flush=True)
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line or line.strip() == 'STOP':
            break
        job = json.loads(line)
        c = cases[job['case_id']]
        report_id = f'{c["id"]}-r{job["repeat"]}'
        case_dir = audit.OUT/report_id
        case_dir.mkdir(exist_ok=True)
        final_record = read(case_dir/'result.json') if (case_dir/'result.json').exists() else None
        if final_record and final_record.get('completed'):
            print('RESULT '+json.dumps({'job':job,'completed':True,'resumed':True}),flush=True)
            continue
        checkpoint=case_dir/'pipeline-completed.json'
        first = read(checkpoint)['attempt'] if checkpoint.exists() else max([int(p.name.split('-')[-1]) for p in case_dir.glob('attempt-*')], default=0)+1
        for attempt in range(first,first+3):
            directory = case_dir/f'attempt-{attempt:02d}'
            directory.mkdir(exist_ok=checkpoint.exists())
            token = audit.ACTIVE.set({'report_id':report_id,'attempt':attempt})
            started = time.perf_counter()
            record = {**job,'attempt':attempt,'started_utc':now(),'question':c['question'],
                      'source_hash':sha(plan['source_hashes'][args.arm]),'dialect_version':10 if args.arm=='baseline' and not plan.get('baseline_from') else 11}
            try:
                async with AsyncSessionLocal() as db:
                    assert_identity(plan['identity'], await snapshot(db))
                    if checkpoint.exists():
                        record=read(checkpoint)
                        final=read(directory/'state.json')
                    else:
                        state = _initial_state(DS,SCHEMA,c['question'],TENANT,'context-benchmark',allowed_tables=None)
                        graph_started = time.perf_counter()
                        with diagnostics.diagnostic_scope(diagnostic_id=state['intent_diagnostic_id']):
                            final = await asyncio.wait_for(graph.get_graph().ainvoke(state,
                                config={'configurable':{'db':db},'recursion_limit':96}),timeout=900)
                        record['pipeline_ms'] = round((time.perf_counter()-graph_started)*1000)
                        audit.write_json(directory/'state.json',final)
                    events = [json.loads(s) for s in (directory/'events.jsonl').read_text(encoding='utf-8').splitlines()]
                    ends = {e.get('node') for e in events if e['event']=='node_end'}
                    if final.get('error_message'):
                        raise RuntimeError(final['error_message'])
                    # Persist the authored answer before any evaluator reads.
                    # A later grading outage must never cause a new generation.
                    if not checkpoint.exists():write(checkpoint,record)
                    sql = final.get('generated_sql') or ''
                    reference = read(root/'references'/f'{c["id"]}.json')
                    visible = normalized_result(final)
                    record.update(completed=True,sql_completed=bool(sql and {'sql_executor','result_analyzer'}<=ends),
                                  generated_sql=sql,critic=final.get('critic_verdict'),
                                  visible_comparison=score(reference,visible,c['golden_sql']))
                    if record['sql_completed']:
                        if not validate_sql(sql,'oracle').is_valid:
                            raise ValueError('Accepted SQL failed read-only validation on re-execution')
                        cfg = await get_datasource_runtime_config(DS,TENANT,db)
                        cfg['schema_name']=SCHEMA
                        raw = normalized_result(await execute_sql(cfg,sql,max_rows=10001))
                        write(directory/'raw-generated-result.json',raw)
                        record['raw_comparison']=score(reference,raw,c['golden_sql']) if len(raw['rows'])<10001 else {'outcome':'TRUNCATED'}
                        record['raw_digest']=result_digest(raw)
                    else:
                        record['raw_comparison']={'outcome':'NON_SQL','detail':final.get('clarification_question') or final.get('narrative') or final.get('route')}
                    record['row_count']=len(visible['rows'])
                    record['masked_cells']=sum(v=='•••' for row in visible['rows'] for v in row)
                    record['selected_tables']=final.get('selected_tables') or []
                    record['context_metrics']=final.get('context_metrics') or {}
                    from eval.footprint import column_footprint
                    from eval.retrieval_metrics import compute_all
                    record['retrieval']=compute_all(column_footprint(c,'orbhrm'),final)
                    record['prompt_composition']=final.get('prompt_composition') or {}
                    record['retry_counts']={k:final.get(k,0) for k in ('retry_count','exec_retry_count','critic_retry_count')}
                    record['answer_checks']={k:final.get(k) for k in ('requirements_verdict','requirements_retry_count','result_judge_verdict','result_judge_score','result_judge_retry_count','result_judge_warning')}
                    record['chat_calls']=sum(e['event']=='chat_request' for e in events)
                    record['chat_errors']=sum(e['event']=='chat_error' for e in events)
                    generation=[e for e in events if e['event']=='chat_request' and e.get('node')=='sql_generator']
                    record['generation_count']=len(generation)
                    record['generation_prompt_chars']=[sum(len(m['content']) for b in e['messages'] for m in b if isinstance(m['content'],str)) for e in generation]
                    record['generator_models']=sorted({e.get('model') for e in generation if e.get('model')})
                    record['applied_rule_count']=len(final.get('query_rules_applied') or [])
                    record['dropped_rules']=final.get('query_rules_dropped') or []
                    record['few_shot_count']=sum(e['output'].count('-- Question:') for e in events if e['event']=='component' and e.get('component','').endswith('fetch_few_shot_examples'))
                    record['negative_count']=sum(e['output'].count('-- Question:') for e in events if e['event']=='component' and e.get('component','').endswith('fetch_known_mistakes'))
                    record['model_usage']=[e for e in events if e['event']=='chat_response']
                    assert_identity(plan['identity'], await snapshot(db))
            except Exception as exc:
                record.update(completed=False,raw_comparison={'outcome':'OPERATIONAL_ERROR'},**diagnostics.error_details(exc))
            finally:
                record['duration_ms']=round((time.perf_counter()-started)*1000)
                record['finished_utc']=now()
                write(directory/'attempt.json',record)
                write(case_dir/'result.json',record)
                audit.ACTIVE.reset(token)
            if record['completed'] or checkpoint.exists():
                break
            await asyncio.sleep(5)
        print('RESULT '+json.dumps({'job':job,'completed':record['completed'],
            'raw':record['raw_comparison']['outcome'],'visible':record.get('visible_comparison',{}).get('outcome'),
            'pipeline_ms':record.get('pipeline_ms'),'attempts':attempt}),flush=True)
    await engine.dispose()


async def run(args):
    root=Path(args.out).resolve();plan=read(root/'plan.json')
    if 'execution_protocol' not in plan:
        plan['execution_protocol']={'at_utc':now(),'serial_trials_already_recorded':0,
            'remaining_pair_concurrency':args.concurrency,
            'controller_sha256':sha(Path(__file__).read_bytes()),
            'latency_policy':'Compare latency within the same worker-load group.'}
        write(root/'plan.json',plan)
    workers={}
    slots=max(1,args.concurrency//2)
    for arm,slot in ((a,s) for s in range(slots) for a in ARMS):
        from dotenv import dotenv_values
        env={**{k:v for k,v in dotenv_values(REPO/'api/.env').items() if v is not None}, **os.environ}
        env['PYTHONPATH']=str(root/'frozen'/arm/'api')
        env['SQL_PROMPT_LAYOUT']=plan['settings'][arm]['sql_prompt_layout']
        env['PYTHONIOENCODING']='utf-8'
        err=(root/f'{arm}-worker-{slot}-stderr.log').open('a',encoding='utf-8')
        process=await asyncio.create_subprocess_exec(plan['python'],'-u','-m','eval.context_benchmark','worker',
            '--out',str(root),'--arm',arm,cwd=root/'frozen'/arm/'api',env=env,
            stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=err)
        workers[(arm,slot)]=(process,err)
        while True:
            line=(await process.stdout.readline()).decode('utf-8').strip()
            if line=='READY':break
            if not line:
                await process.wait()
                raise RuntimeError(arm+' worker did not start; inspect its stderr log')
    async def one_job(index,job,slot):
        job={**job,'concurrency':args.concurrency}
        record_path=root/'arms'/job['arm']/f'{job["case_id"]}-r{job["repeat"]}'/'result.json'
        if record_path.exists() and read(record_path).get('completed'):
            return
        print(f'START {index}/{len(plan["schedule"])} {job}',flush=True)
        process,_=workers[(job['arm'],slot)]
        process.stdin.write((json.dumps(job)+'\n').encode())
        await process.stdin.drain()
        while True:
            raw=await process.stdout.readline()
            if not raw:raise RuntimeError('Benchmark worker exited; resume after diagnosing stderr')
            line=raw.decode('utf-8').strip()
            if line.startswith('RESULT '):
                print(line,flush=True)
                with (root/'progress.jsonl').open('a',encoding='utf-8') as f:
                    f.write(json.dumps({'at':now(),**json.loads(line[7:])})+'\n')
                break
    try:
        jobs=list(enumerate(plan['schedule'],1))
        async def consume(slot):
            for start in range(args.start_pair*2+slot*2,len(jobs),slots*2):
                pair=jobs[start:start+2]
                if args.concurrency>=2:
                    await asyncio.gather(*(one_job(i,j,slot) for i,j in pair))
                else:
                    for i,j in pair:await one_job(i,j,slot)
                await asyncio.sleep(args.gap)
        await asyncio.gather(*(consume(slot) for slot in range(slots)))
    finally:
        for process,err in workers.values():
            if process.returncode is None:
                process.stdin.write(b'STOP\n');await process.stdin.drain()
                await process.wait()
            err.close()


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('command',choices=['prepare','worker','run'])
    ap.add_argument('--out',required=True)
    ap.add_argument('--arm',choices=ARMS)
    ap.add_argument('--repeats',type=int,default=3)
    ap.add_argument('--baseline-from',help='Previous benchmark root: replay its frozen current app/settings on common live metadata.')
    ap.add_argument('--seed',type=int,default=20261024)
    ap.add_argument('--gap',type=float,default=3)
    ap.add_argument('--concurrency',type=int,choices=[1,2,4,6],default=1)
    ap.add_argument('--start-pair',type=int,default=0,help='Skip an already dispatched prefix; resume from zero for final completeness.')
    args=ap.parse_args()
    asyncio.run({'prepare':prepare,'worker':worker,'run':run}[args.command](args))


if __name__=='__main__':main()
