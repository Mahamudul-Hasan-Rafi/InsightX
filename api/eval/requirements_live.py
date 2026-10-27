"""Development-only live validation; never opens the 35-case held-out dataset."""
import argparse
import asyncio
import json
import logging
from pathlib import Path
import time

from eval import context_audit_live as audit
from eval.context_benchmark import DS,SCHEMA,TENANT,sha,write,now


async def main(args):
    from app.core.config import settings
    from app.db.session import AsyncSessionLocal,engine
    from eval.datasets.orbhrm_golden import cases_for
    from app.modules.nl_query.intent import diagnostics
    root=Path(args.out).resolve();root.mkdir(parents=True,exist_ok=True)
    audit.OUT=root
    logging.basicConfig(filename=root/'pipeline.log',level=logging.INFO,encoding='utf-8')
    graph=audit.instrument()
    # Instrument before service imports bind get_chat in graph-node modules.
    from app.modules.nl_query.service import _initial_state
    source={str(p.relative_to(Path('app'))).replace('\\','/'):sha(p.read_bytes()) for p in Path('app').rglob('*.py')}
    write(root/'manifest.json',{'at':now(),'settings':{k:getattr(settings,k,None) for k in audit.FIELDS},
        'app_sha256':source,'boundary':'Real graph, tenant models, current scoped metadata, Oracle; development smoke, no accuracy claim.'})
    cases={c['id']:c for c in cases_for()};results=[]
    for cid in args.ids.split(','):
        directory=root/cid;directory.mkdir(exist_ok=True)
        attempt=max([int(p.name.split('-')[-1]) for p in directory.glob('attempt-*')],default=0)+1
        target=directory/f'attempt-{attempt:02d}';target.mkdir()
        token=audit.ACTIVE.set({'report_id':cid,'attempt':attempt});started=time.perf_counter()
        try:
            async with AsyncSessionLocal() as db:
                initial=_initial_state(DS,SCHEMA,cases[cid]['question'],TENANT,'requirements-live',allowed_tables=None)
                with diagnostics.diagnostic_scope(diagnostic_id=initial['intent_diagnostic_id']):
                    state=await asyncio.wait_for(graph.get_graph().ainvoke(initial,
                        config={'configurable':{'db':db},'recursion_limit':100}),timeout=900)
                audit.write_json(target/'state.json',state)
                events=[json.loads(s) for s in (target/'events.jsonl').read_text(encoding='utf-8').splitlines()]
                requests=[e for e in events if e['event']=='chat_request']
                result={'case_id':cid,'attempt':attempt,'elapsed_ms':round((time.perf_counter()-started)*1000),
                    'error':state.get('error_message'),'route':state.get('route'),'generated_sql':state.get('generated_sql'),
                    'row_count':state.get('row_count'),'definition_columns':len((state.get('definition_catalog') or {}).get('columns',[])),
                    'requirements':state.get('answer_requirements'),'requirements_verdict':state.get('requirements_verdict'),
                    'requirements_diagnostics':state.get('requirements_diagnostics'),
                    'judge_score':state.get('result_judge_score'),'judge_verdict':state.get('result_judge_verdict'),
                    'judge_retries':state.get('result_judge_retry_count'),'judge_history':state.get('result_judge_history'),
                    'model_requests':[{'node':r.get('node'),'model':r.get('model')} for r in requests]}
                write(target/'summary.json',result);results.append(result)
                print(cid,'error=',result['error'],'requirements=',result['requirements_verdict'],
                      'judge=',result['judge_verdict'],result['judge_score'],'rows=',result['row_count'],flush=True)
        finally:audit.ACTIVE.reset(token)
    write(root/'summary.json',results)
    await engine.dispose()


if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--out',required=True);ap.add_argument('--ids',default='H01,H04,H13')
    asyncio.run(main(ap.parse_args()))
