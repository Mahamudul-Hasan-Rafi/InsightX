"""Offline reports over iterative development validation; no accuracy grading."""
import argparse
import json
from pathlib import Path
import re
from html import escape

from eval.context_benchmark import read,write,sha,now
from eval.context_audit_report import document,section,table,pre,detail,message_reader


def main(root):
    rows=[];messages=0;judge_samples=0;links=0;cases=0
    for phase in ('.','verified','final','history-aware'):
        base=root/phase
        if not (base/'manifest.json').exists():continue
        for summary in sorted(base.glob('H*/attempt-*/summary.json')):
            result=read(summary);directory=summary.parent;events=[json.loads(s) for s in (directory/'events.jsonl').read_text(encoding='utf-8').splitlines()]
            requests=[e for e in events if e['event']=='chat_request']
            responses={e['call_id']:e for e in events if e['event'] in ('chat_response','chat_error')}
            prefix='prototype' if phase=='.' else phase
            page=f'{prefix}-{result["case_id"]}.html';cases+=1
            body=section('Actual outcome',pre(result))
            if phase=='.':body+=section('Capture limitation','The first prototype bound some factory imports before instrumentation. Node outputs and final state are real; SQL-generation/judge model messages were not captured in that prototype. Later phases correct this. Nothing is reconstructed or substituted.')
            body+=section('Chronology',table(['Node','Event','Duration ms'],[(e.get('node',''),e['event'],e.get('duration_ms','')) for e in events if e['event'] in ('node_start','node_end','node_error')]))
            for n,e in enumerate(requests,1):
                content=message_reader(e['messages'],directory,f'call-{n:02d}')
                old=f'{directory.parent.name}/{directory.name}/'
                content=content.replace('href="'+old,'href="'+str(directory.relative_to(root)).replace('\\','/')+'/')
                messages+=sum(len(b) for b in e['messages'])
                if e.get('node')=='result_judge':
                    payload=json.loads(e['messages'][-1][-1]['content'])
                    assert len(payload['result']['rows'])<=20
                    judge_samples+=1
                body+=section(f'Call {n}: {e.get("node")} · {e.get("model")}',content+detail('Actual response / usage',responses.get(e['call_id'])))
            relative=str(directory.relative_to(root)).replace('\\','/')
            body+=section('Evidence',f'<a href="{relative}/events.jsonl">Events</a> · <a href="{relative}/state.json">State</a> · <a href="{relative}/summary.json">Outcome</a>')
            (root/page).write_bytes(document(result['case_id']+' · '+prefix,'Real development validation; not held-out accuracy.',body).encode('utf-8'))
            rows.append([prefix,f'<a href="{page}">{result["case_id"]}</a>',result.get('requirements_verdict'),result.get('judge_verdict'),result.get('judge_score'),result.get('judge_retries'),result.get('row_count'),escape(str(result.get('error') or ''))])
    body=section('What was validated','Gemini lightweight routing; scoped enriched definitions; bounded grounded-requirement checks; governed 20-row result judging; safe generation retries and final warnings. These are iterative development probes, not an accuracy comparison. Unavailable and contradictory reviews are retained, not rerolled into preferred scores.')
    body+=section('All retained runs',table(['Phase','Case','Requirements','Judge','Score','Judge revisions','Rows','Error'],rows))
    body+=section('Interpretation','A judge score is not a correctness probability. In one run the judge requested an active-status filter and then criticized it after regeneration; another returned score 0 with no issues and was treated as unavailable. Current annotation/rule conflicts still require business review. First prototype factory capture was incomplete; later phases contain exact generator/judge messages.')
    evidence=[]
    for label,path in (
        ('Initial preview failure','preview-H04/attempt-01/error.json'),
        ('Successful repaired SQL preview','preview-H04/attempt-02/response.json'),
        ('Actual preview model events','preview-H04/attempt-02/events.jsonl'),
        ('Final scoped metadata read','scoped-definitions-verification.json'),
        ('Final relevant test results','validation/requirements-final-tests.log'),
        ('Reproduced pre-change failures','validation/requirements-baseline-tests.log'),
        ('Final source manifest (iterations have their own manifests)','final-source-manifest.json'),
        ('Validation notes','README.txt'),
    ):
        if (root/path).exists():evidence.append(f'<a href="{path}">{label}</a>')
    if evidence:body+=section('Additional verification','<p>'+'</p><p>'.join(evidence)+'</p>')
    (root/'index.html').write_bytes(document('Definitions, requirements and result-aware judging','Development validation only; original 35-case test artifacts remain unchanged.',body).encode('utf-8'))
    verified=0
    for phase in ('.','verified','final','history-aware'):
        for f in (root/phase).glob('H*/attempt-*/events.jsonl'):
            events=[json.loads(s) for s in f.read_text(encoding='utf-8').splitlines()]
            for n,e in enumerate([e for e in events if e['event']=='chat_request'],1):
                manifest=read(f.parent/f'call-{n:02d}-display-map.json')
                for item in manifest:
                    content=e['messages'][item['batch']-1][item['message']-1]['content']
                    assert (f.parent/item['file']).read_bytes()==content.encode('utf-8')
                    verified+=1
    for page in root.glob('*.html'):
        for href in re.findall(r'href="([^"]+)"',page.read_text(encoding='utf-8')):
            assert (root/href).exists(),href
            links+=1
    assert verified==messages
    result={'at':now(),'case_reports':cases,'exact_messages_verified':verified,'judge_samples_at_most_20':judge_samples,'local_links_verified':links}
    write(root/'verification.json',result);print(json.dumps(result,indent=2))


if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--out',required=True)
    main(Path(ap.parse_args().out).resolve())
