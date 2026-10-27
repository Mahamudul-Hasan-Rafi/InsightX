"""Check benchmark source/messages/results; optionally recheck live references."""
import argparse
import asyncio
from pathlib import Path
import json

from eval.context_benchmark import (ARMS, DS, TENANT, SCHEMA, assert_identity,
    normalized_result, read, result_digest, score, sha, snapshot, write)
from eval.verify_context_audit import Links


async def verify_references(root,plan):
    from app.db.session import AsyncSessionLocal,engine
    from app.modules.datasources.service import get_datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql
    rows=[]
    async with AsyncSessionLocal() as db:
        assert_identity(plan['identity'],await snapshot(db,validate=True))
        cfg=await get_datasource_runtime_config(DS,TENANT,db);cfg['schema_name']=SCHEMA
        for c in plan['cases']:
            current=normalized_result(await execute_sql(cfg,c['reference_execution_input'],max_rows=10001))
            same=result_digest(current)==c['reference_digest']
            rows.append({'case_id':c['id'],'unchanged':same,'row_count':len(current['rows'])})
            print('REFERENCE RECHECK',c['id'],same,flush=True)
        assert_identity(plan['identity'],await snapshot(db))
    await engine.dispose()
    write(root/'reference-recheck.json',rows)
    return rows


def verify_files(root,plan):
    errors=[];generations=0;messages=0;attempts=0;postprocessing_failures=[]
    cases={c['id']:c for c in plan['cases']}
    for arm in ARMS:
        api=root/'frozen'/arm/'api'
        actual={str(p.relative_to(api.parent)).replace('\\','/'):sha(p.read_bytes()) for p in api.rglob('*.py')}
        if actual!=plan['source_hashes'][arm]:errors.append(arm+': frozen source hash mismatch')
        for path in (root/'arms'/arm).glob('H*-r*/attempt-*/attempt.json'):
            attempts+=1
            a=read(path)
            event_path=path.parent/'events.jsonl'
            events=[json.loads(s) for s in event_path.read_text(encoding='utf-8').splitlines()] if event_path.exists() else []
            ends={e.get('node') for e in events if e['event']=='node_end'}
            if a.get('sql_completed') and not {'sql_executor','result_analyzer'}<=ends:
                errors.append(str(path)+': missing successful terminal nodes')
            if (path.parent/'raw-generated-result.json').exists():
                raw=read(path.parent/'raw-generated-result.json')
                expected=score(read(root/'references'/f'{a["case_id"]}.json'),raw,cases[a['case_id']]['golden_sql']) if len(raw['rows'])<10001 else {'outcome':'TRUNCATED'}
                if a.get('completed') and expected!=a['raw_comparison']:
                    errors.append(str(path)+': raw comparison is not reproducible')
            if a.get('sql_completed') and not a.get('completed'):
                postprocessing_failures.append(str(path.relative_to(root)))
            for i,e in enumerate([e for e in events if e['event']=='chat_request' and e.get('node')=='sql_generator'],1):
                generations+=1
                for b,batch in enumerate(e['messages'],1):
                    roles=[m['role'] for m in batch]
                    layout=plan.get('settings',{}).get(arm,{}).get('sql_prompt_layout','context_v3' if arm=='current' else 'legacy')
                    if roles!=(['system','user'] if layout=='context_v3' else ['user']):errors.append(str(path)+': wrong chat-role envelope')
                    for n,m in enumerate(batch,1):
                        p=path.parent/f'generation-{i:02d}-batch-{b:02d}-message-{n:02d}.txt'
                        if not p.exists() or p.read_bytes()!=m['content'].encode('utf-8'):
                            errors.append(str(p)+': captured message mismatch')
                        messages+=1
    for c in plan['cases']:
        if result_digest(read(root/'references'/f'{c["id"]}.json'))!=c['reference_digest']:
            errors.append(c['id']+': saved reference changed')
    links=0
    from urllib.parse import unquote,urlsplit
    for p in root.glob('*.html'):
        parser=Links();parser.feed(p.read_text(encoding='utf-8'))
        for href in parser.links:
            url=urlsplit(href)
            if url.scheme or not url.path:continue
            links+=1
            target=(p.parent/unquote(url.path)).resolve()
            if not target.is_relative_to(root) or not target.exists():errors.append(p.name+': bad link '+href)
    return {'failures':errors,'attempts_checked':attempts,'generations_checked':generations,
            'exact_messages_checked':messages,'local_links_checked':links,
            'postprocessing_failures_after_sql_completion':postprocessing_failures,
            'visual_qa':'Offline structure, source and exact-message checks; no browser visual QA.'}


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--out',required=True);ap.add_argument('--recheck-live-references',action='store_true')
    args=ap.parse_args();root=Path(args.out).resolve();plan=read(root/'plan.json')
    result=verify_files(root,plan)
    if args.recheck_live_references:
        rows=asyncio.run(verify_references(root,plan))
        result['reference_data_unchanged']=all(r['unchanged'] for r in rows)
        if not result['reference_data_unchanged']:result['failures'].append('Reference data changed during benchmark')
    elif (root/'reference-recheck.json').exists():
        # An offline refresh must not erase the already completed live check.
        rows=read(root/'reference-recheck.json')
        result['reference_data_unchanged']=(len(rows)==len(plan['cases'])
            and {r['case_id'] for r in rows}=={c['id'] for c in plan['cases']}
            and all(r['unchanged'] for r in rows))
        result['live_reference_check_source']='Previously completed reference-recheck.json; this invocation is offline.'
        if not result['reference_data_unchanged']:result['failures'].append('Saved final reference checks are incomplete or failed')
    write(root/'verification.json',result)
    print(json.dumps(result,indent=2))
    if result['failures']:raise SystemExit(1)


if __name__=='__main__':main()
