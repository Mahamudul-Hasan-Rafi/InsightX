"""Offline scorecards over the frozen context benchmark, including uncertainty."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from html import escape
import json
import math
from pathlib import Path
import random
import re
import statistics

from eval.context_benchmark import ARMS, read, write
from eval.context_audit_report import detail, document, message_reader, pre, section, table


def exact_p(gains, losses):
    """Exact paired binomial/McNemar test on case-majority outcomes."""
    n=gains+losses
    return min(1.0,2*sum(math.comb(n,k) for k in range(min(gains,losses)+1))/2**n) if n else 1.0


def cluster_interval(deltas, *, seed=20261024, draws=10000):
    """Resample whole cases, preserving their repeated trials as one cluster."""
    if not deltas:return None
    rng=random.Random(seed)
    samples=sorted(100*sum(rng.choices(deltas,k=len(deltas)))/len(deltas) for _ in range(draws))
    bounds=[round(samples[int(draws*.025)],2),round(samples[min(draws-1,int(draws*.975))],2)]
    return [v if v else 0.0 for v in bounds]


def passed(record, key='raw_comparison'):
    return bool(record and record.get('completed') and record.get('sql_completed')
                and record.get(key,{}).get('outcome')=='PASS')


def median(values):
    values=[v for v in values if v is not None]
    return round(statistics.median(values),2) if values else None


def context_diagnostics(root, records):
    """Describe actual first-generation payloads; never infer retrieval from settings."""
    rows=[]
    for (arm,cid,repeat),record in sorted(records.items()):
        directory=root/'arms'/arm/f'{cid}-r{repeat}'
        attempt=directory/f'attempt-{record["attempt"]:02d}'
        event_file=attempt/'events.jsonl'
        events=[json.loads(s) for s in event_file.read_text(encoding='utf-8').splitlines()] if event_file.exists() else []
        generation=next((e for e in events if e['event']=='chat_request' and e.get('node')=='sql_generator'),None)
        messages=[m for batch in generation['messages'] for m in batch] if generation else []
        sections={}
        for m in messages:
            value=m.get('content','')
            if not isinstance(value,str):continue
            headings=list(re.finditer(r'(?m)^### ([^\n]+)',value))
            for index,heading in enumerate(headings):
                sections[heading.group(1)]=value[heading.start():headings[index+1].start() if index+1<len(headings) else len(value)]
        examples=next((v for k,v in sections.items() if k.startswith('Reference Examples')),'')
        negatives=next((v for k,v in sections.items() if k.startswith('Known Mistakes')),'')
        rejected=re.findall(r'-- Rejected SQL[^\n]*\n(.*?)(?=\n-- Recorded finding|\Z)',negatives,re.S)
        attempts=[read(p) for p in directory.glob('attempt-*/attempt.json')]
        rows.append({'arm':arm,'case_id':cid,'repeat':repeat,'completed':record.get('completed',False),
            'sql_completed':record.get('sql_completed',False),'outcome':record.get('raw_comparison',{}).get('outcome'),
            'visible_outcome':record.get('visible_comparison',{}).get('outcome'),
            'attempts':len(attempts),'pipeline_ms':record.get('pipeline_ms'),
            'total_attempt_duration_ms':sum(a.get('duration_ms',0) for a in attempts),
            'selected_table_count':len(record.get('selected_tables',[])),
            'first_generation_roles':[m.get('role') for m in messages],
            'first_generation_chars':sum(len(m['content']) for m in messages if isinstance(m.get('content'),str)),
            'first_generation_example_questions':re.findall(r'(?m)^-- Question: (.+)$',examples),
            'first_generation_negative_questions':re.findall(r'(?m)^-- Question: (.+)$',negatives),
            'first_generation_unique_rejected_sql':len({' '.join(s.split()) for s in rejected}),
            'first_generation_section_chars':{k:len(v) for k,v in sections.items()},
            'critic':record.get('critic'), 'model_usage':tokens(record)})
    write(root/'context-diagnostics.json',{'definition':'First SQL-generation request in the final recorded attempt. All prior failed attempts remain in their original event files. Duration totals include all recorded attempts but exclude inter-attempt waits.', 'trials':rows})
    columns=['arm','case_id','repeat','completed','sql_completed','outcome','visible_outcome','attempts','pipeline_ms',
             'total_attempt_duration_ms','selected_table_count','first_generation_chars','critic']
    with (root/'trials.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader()
        writer.writerows({k:r[k] for k in columns} for r in rows)


def tokens(record):
    result=Counter()
    for event in record.get('model_usage',[]):
        usage=event.get('usage') or next((m.get('usage') for m in event.get('metadata',[]) if m.get('usage')),None)
        if not usage:continue
        result['calls_with_usage']+=1
        result['input_tokens']+=usage.get('input_tokens',usage.get('prompt_tokens',0)) or 0
        result['output_tokens']+=usage.get('output_tokens',usage.get('completion_tokens',0)) or 0
        result['total_tokens']+=usage.get('total_tokens',0) or 0
    return dict(result)


def collect(root,plan):
    records={}
    metadata=read(root/'metadata-before.json')
    negative_questions={' '.join((r.get('question') or '').casefold().split()) for r in metadata.get('m3_known_mistakes',[])}
    for arm in ARMS:
        for p in (root/'arms'/arm).glob('H*-r*/result.json'):
            r=read(p);records[(arm,r['case_id'],r['repeat'])]=r
    expected=len(plan['cases'])*plan['repeats']
    stats={}
    for arm in ARMS:
        rows=[r for (a,_,_),r in records.items() if a==arm]
        outcomes=Counter(r.get('raw_comparison',{}).get('outcome','missing') for r in rows)
        trials=[]
        for rep in range(1,plan['repeats']+1):
            rr=[r for r in rows if r['repeat']==rep]
            trials.append({'repeat':rep,'recorded':len(rr),'expected':len(plan['cases']),
                           'matches':sum(passed(r) for r in rr),
                           'rate_pct':round(100*sum(passed(r) for r in rr)/len(rr),2) if len(rr)==len(plan['cases']) else None})
        rates=[r['rate_pct'] for r in trials if r['rate_pct'] is not None]
        usage=Counter()
        for r in rows:usage.update(tokens(r))
        nonempty=[r for r in rows if next(c for c in plan['cases'] if c['id']==r['case_id'])['reference_rows']>0]
        attempts=[read(p) for p in (root/'arms'/arm).glob('H*-r*/attempt-*/attempt.json')]
        first=[r for r in attempts if r['attempt']==1]
        all_attempt_usage=Counter()
        execution_error_reviews=Counter()
        for path in (root/'arms'/arm).glob('H*-r*/attempt-*/attempt.json'):
            event_path=path.parent/'events.jsonl'
            events=[json.loads(s) for s in event_path.read_text(encoding='utf-8').splitlines()] if event_path.exists() else []
            all_attempt_usage.update(tokens({'model_usage':[e for e in events if e['event']=='chat_response']}))
            prior_review='none'
            for event in events:
                if event.get('event')!='node_end':continue
                output=event.get('output') or {}
                if event.get('node')=='semantic_critic':prior_review=output.get('critic_verdict') or 'none'
                if event.get('node')=='sql_executor' and output.get('execution_error'):
                    execution_error_reviews[prior_review]+=1
        latency_groups={str(load):median([r.get('pipeline_ms') for r in rows
            if r.get('completed') and r.get('sql_completed') and r.get('concurrency',1)==load
            and (peer:=records.get(('current' if arm=='baseline' else 'baseline',r['case_id'],r['repeat'])))
            and peer.get('completed') and peer.get('sql_completed') and peer.get('concurrency',1)==load])
            for load in sorted({1,2,*[r.get('concurrency',1) for r in records.values()]})}
        stats[arm]={'recorded':len(rows),'expected':expected,'completed':sum(r.get('completed',False) for r in rows),
            'sql_completed':sum(r.get('sql_completed',False) for r in rows),
            'raw_matches':sum(passed(r) for r in rows),'visible_matches':sum(passed(r,'visible_comparison') for r in rows),
            'raw_rate_pct':round(100*sum(passed(r) for r in rows)/expected,2) if len(rows)==expected else None,
            'visible_rate_pct':round(100*sum(passed(r,'visible_comparison') for r in rows)/expected,2) if len(rows)==expected else None,
            'nonempty_matches':sum(passed(r) for r in nonempty),'nonempty_trials':len(nonempty),
            'trials':trials,'noise_span_pp':round(max(rates)-min(rates),2) if len(rates)==plan['repeats'] else None,
            'median_pipeline_ms':median([r.get('pipeline_ms') for r in rows if r.get('completed')]),
            'median_pipeline_ms_by_concurrency':latency_groups,
            'latency_population':'Matched case/repeat pairs where both arms completed SQL, within equal concurrency group; excludes early non-SQL exits.',
            'trials_by_concurrency':dict(Counter(str(r.get('concurrency',1)) for r in rows)),
            'median_initial_prompt_chars':median([r.get('generation_prompt_chars',[None])[0] for r in rows if r.get('generation_prompt_chars')]),
            'median_selected_tables':median([len(r.get('selected_tables',[])) for r in rows]),
            'median_chat_calls':median([r.get('chat_calls') for r in rows]),
            'critic_verdicts':dict(Counter(r.get('critic') or 'none' for r in rows)),
            'raw_outcomes':dict(outcomes),'model_usage_final_attempts':dict(usage),
            'model_usage_all_recorded_attempts':dict(all_attempt_usage),
            'sql_execution_errors_by_preceding_critic_verdict':dict(execution_error_reviews),
            'actual_generator_models':sorted({m for r in rows for m in r.get('generator_models',[])}),
            'first_attempt_completed':sum(r.get('completed',False) for r in first),
            'first_attempt_strict_matches':sum(passed(r) for r in first),
            'first_attempt_failure_types':dict(Counter(
                'requirements_blocked' if 'verified question requirements' in str(r.get('error_message',''))
                else r.get('error_type','pipeline_error') for r in first if not r.get('completed'))),
            'total_attempts':len(attempts),'failed_attempts':sum(not r.get('completed') for r in attempts),
            'masked_output_trials':sum(bool(r.get('masked_cells')) for r in rows),
            'mean_reference_table_recall':round(statistics.mean(r['retrieval']['selected_recall'] for r in rows if r.get('retrieval',{}).get('selected_recall') is not None),4) if any(r.get('retrieval',{}).get('selected_recall') is not None for r in rows) else None,
            'mean_reference_column_coverage':round(statistics.mean(r['retrieval']['column_recall'] for r in rows if r.get('retrieval',{}).get('column_recall') is not None),4) if any(r.get('retrieval',{}).get('column_recall') is not None for r in rows) else None}
    complete=len(records)==2*expected
    changes=[]
    for c in plan['cases']:
        values={arm:[records.get((arm,c['id'],rep)) for rep in range(1,plan['repeats']+1)] for arm in ARMS}
        complete_case=all(all(v is not None for v in values[arm]) for arm in ARMS)
        counts={arm:sum(passed(r) for r in values[arm]) for arm in ARMS}
        majority={arm:counts[arm]>plan['repeats']/2 for arm in ARMS}
        changes.append({'case_id':c['id'],'question':c['question'],'category':c['category'],
            'exact_example_overlap':c['exact_positive_example_overlap'],'reference_cautions':c['reference_cautions'],
            'exact_negative_example_overlap':' '.join(c['question'].casefold().split()) in negative_questions,
            'empty_reference':not c['reference_rows'],'complete':complete_case,**counts,
            'change':('gain' if majority['current'] and not majority['baseline'] else 'regression' if majority['baseline'] and not majority['current'] else 'stable pass' if majority['current'] else 'stable fail') if complete_case else 'pending'})
    strata={}
    for name,predicate in {
        'without_reference_cautions':lambda c:not c['reference_cautions'],
        'with_reference_cautions':lambda c:bool(c['reference_cautions']),
        'exact_positive_example_overlap':lambda c:bool(c['exact_example_overlap']),
        'no_exact_positive_example_overlap':lambda c:not c['exact_example_overlap'],
        'exact_negative_example_overlap':lambda c:bool(c['exact_negative_example_overlap']),
        'no_exact_negative_example_overlap':lambda c:not c['exact_negative_example_overlap'],
    }.items():
        group=[c for c in changes if predicate(c)]
        strata[name]={'cases':len(group),'planned_trials_per_arm':len(group)*plan['repeats'],
            **{arm:sum(c[arm] for c in group) for arm in ARMS}}
    effect=None
    if complete:
        gains=sum(c['change']=='gain' for c in changes);losses=sum(c['change']=='regression' for c in changes)
        # Compute from counts rather than subtracting already-rounded rates.
        delta=100*(stats['current']['raw_matches']-stats['baseline']['raw_matches'])/expected
        ci=cluster_interval([(c['current']-c['baseline'])/plan['repeats'] for c in changes])
        span=max(stats[a]['noise_span_pp'] for a in ARMS)
        effect={'mean_delta_pp':round(delta,2),'cluster_bootstrap_95pct_ci_pp':ci,
                'case_majority_gains':gains,'case_majority_regressions':losses,
                'case_majority_exact_p':exact_p(gains,losses),'within_observed_repeat_span':abs(delta)<=span,
                'interpretation':'No resolved improvement: the interval includes zero or the delta is within the observed repeat span.' if ci[0]<=0<=ci[1] or abs(delta)<=span else 'Directional change beyond the observed repeat span; this selected development cohort does not establish production generalization.'}
    return records,{'complete':complete,'arms':stats,'case_changes':changes,'descriptive_strata':strata,'effect':effect}


def render_case(root,case,records,plan):
    cid=case['id'];body=section('Frozen reference',pre(case['golden_sql'])+detail('Reference facts and predeclared warnings',
        {k:case.get(k) for k in ('category','tags','reference_cautions','reference_rows','exact_positive_example_overlap','reference_execution_input')})
        +f'<p><a href="references/{cid}.json">Actual reference rows</a></p>')
    for repeat in range(1,plan['repeats']+1):
        pair=''
        for arm in ARMS:
            record=records.get((arm,cid,repeat))
            if not record:pair+=f'<div><h3>{arm}</h3><p>Pending</p></div>';continue
            directory=root/'arms'/arm/f'{cid}-r{repeat}'
            pair+=f'<div><h3>{arm}</h3>'+pre(record.get('generated_sql') or 'No accepted SQL')+detail('Outcome and measured context',
                {k:v for k,v in record.items() if k not in ('generated_sql','model_usage')})
            for attempt in sorted(directory.glob('attempt-*')):
                relative=attempt.relative_to(root).as_posix()
                pair+=f'<details><summary>{arm} · {attempt.name}: original messages and events</summary>'
                if (attempt/'events.jsonl').exists():
                    events=[json.loads(line) for line in (attempt/'events.jsonl').read_text(encoding='utf-8').splitlines()]
                    responses={e['call_id']:e for e in events if e['event'] in ('chat_response','chat_error')}
                    generation_index=0
                    for call_index,event in enumerate([e for e in events if e['event']=='chat_request'],1):
                        if event.get('node')=='sql_generator':
                            generation_index+=1
                            prefix=f'generation-{generation_index:02d}'
                        else:prefix=f'call-{call_index:02d}'
                        reader=message_reader(event['messages'],attempt,prefix)
                        old=f'{attempt.parent.name}/{attempt.name}/'
                        pair+='<h4>'+escape(str(event.get('node'))+' · '+str(event.get('model')))+'</h4>'
                        pair+=reader.replace('href="'+old,'href="'+relative+'/')+detail('Actual response / usage',responses.get(event['call_id']))
                    pair+=f'<p><a href="{relative}/events.jsonl">Actual model/component/node events</a></p>'
                pair+=f'<p><a href="{relative}/attempt.json">Attempt record</a></p></details>'
            pair+='</div>'
        body+=section(f'Repeat {repeat} · before and after','<div class="pair">'+pair+'</div>')
    (root/f'{cid}.html').write_text(document(cid+' · '+case['question'],'Frozen reference and every recorded trial',body),encoding='utf-8')


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--out',required=True);ap.add_argument('--full',action='store_true')
    args=ap.parse_args();root=Path(args.out).resolve();plan=read(root/'plan.json')
    records,summary=collect(root,plan);write(root/'summary.json',summary)
    if args.full:
        for case in plan['cases']:render_case(root,case,records,plan)
        context_diagnostics(root,records)
    protocol=plan.get('execution_protocol') or {}
    execution_note=(f'The first {protocol.get("serial_trials_already_recorded",0)//2} pairs ran serially. Remaining pairs use one isolated worker per arm concurrently, with the scheduling amendment recorded.'
                    if protocol.get('serial_trials_already_recorded') else
                    f'Configured worker concurrency: {protocol.get("remaining_pair_concurrency","see run command")}. Each worker handles only one question at a time.')
    if plan.get('scheduling_amendments'):
        execution_note+=' Subsequent dispatch uses three isolated pairs (six workers), retaining the in-flight prefix; see the recorded scheduling amendments. The test worker runs concurrently, so latency is not an isolated measurement.'
    body=section('Paired live benchmark',
        '<p>Thirty pre-existing ORBHRM benchmark questions × three repeats × two frozen application versions. Case order is seeded and arm order balanced within each repeat. Same tenant model configuration, schema metadata, code domains, examples, query rules and datasource. No application tuning during measurement.</p>'
        +('<p>Baseline: the previous benchmark current-arm application and configuration. Current: the newly modified frozen application and configuration. Both use common live v11 metadata; lightweight routing and answer-verification changes are part of the package, not isolated factors.</p>' if plan.get('baseline_from') else '<p>Baseline: HEAD before the context repairs, original flags and archived v10 dialect/freshness, replayed only in its worker. Current: frozen repaired source, adopted flags and live v11 dialect. This measures the combined package; it does not isolate prompt ordering or any single component.</p>')
        +'<p>'+escape(execution_note)+' Latency groups distinguish serial and paired-load execution; neither is a production throughput estimate.</p>'
        '<p class="note">'+('All scheduled trials have records.' if summary['complete'] else 'IN PROGRESS: totals and latencies are provisional; do not interpret an accuracy delta yet.')+'</p>'
        +'<p>Primary score requires strict full-reference row/column agreement after re-executing accepted SQL with the same raw executor as the reference. Production-visible masked results are scored separately. Column subsets and partial numeric matches are not upgraded. References and their quality/ambiguity warnings are frozen before model calls.</p>')
    columns=['Arm','Recorded / planned','SQL completed','Raw matches','Nonempty-reference matches / trials','Visible matches','Median seconds by configured worker count','Median initial prompt chars','Median tables','Failed attempts']
    body+=section('Measured outcomes',table(columns,[[arm,f'{s["recorded"]}/{s["expected"]}',str(s['sql_completed']),str(s['raw_matches']),
        f'{s["nonempty_matches"]}/{s["nonempty_trials"]}',str(s['visible_matches']),
        pre({k:round(v/1000,2) if v is not None else None for k,v in s['median_pipeline_ms_by_concurrency'].items()}),str(s['median_initial_prompt_chars']),str(s['median_selected_tables']),str(s['failed_attempts'])] for arm,s in summary['arms'].items()])
        +detail('Repeat scores, noise, usage, retrieval and availability',summary['arms']))
    body+=section('Effect and uncertainty',pre(summary['effect'] or 'Awaiting all scheduled measurements.'))
    if plan.get('scheduling_amendments'):
        body+=section('Scheduling amendments',pre(plan['scheduling_amendments']))
    body+=section('Reference and example exposure checks',
        '<p>Descriptive breakdowns of the same frozen trials, without changing the primary score. These small overlapping groups do not establish generalization or resolve reference ambiguity.</p>'
        +detail('Strict matches by reference caution and exact example overlap',summary['descriptive_strata']))
    if (root/'postmeasurement-observations.json').exists():
        body+=section('Qualitative checks after measurement',
            '<p>These observations explain score limitations; they do not modify references, trial outcomes or the primary score.</p>'
            +detail('Observed output differences',read(root/'postmeasurement-observations.json')))
    body+=section('Per-question results',table(['Case / question','Baseline matches / 3','Current matches / 3','Majority change','Exact positive / negative overlap','Reference cautions'],[
        [f'<a href="{r["case_id"]}.html">{r["case_id"]} · {escape(r["question"])}</a>' if args.full or (root/f'{r["case_id"]}.html').exists() else escape(r['case_id']+' · '+r['question']),str(r['baseline']),str(r['current']),r['change'],f'{r["exact_example_overlap"]} / {r["exact_negative_example_overlap"]}',escape('; '.join(r['reference_cautions']+(['empty reference result'] if r['empty_reference'] else [])))] for r in summary['case_changes']]))
    body+=section('Evidence and limits','<p>These are selected, previously measured development questions, including exact example overlaps and questionable references. This is not an unseen held-out or production accuracy estimate. Reference-formulation table/column coverage does not establish semantic correctness. Upstream provider routing can still vary despite the same model configuration.</p>'
        '<p>Accepted mismatches are never rerun to obtain a preferred answer. Interrupted/erroring pipelines receive bounded fresh-session retries; first-attempt availability and all failures are retained. Reference data drift or metadata/model drift invalidates the affected comparison; see verification.</p>'
        '<p><a href="plan.json">Frozen plan, source hashes, settings and schedule</a> · <a href="summary.json">Machine-readable scorecard</a> · <a href="metadata-before.json">Context metadata snapshot</a> · <a href="progress.jsonl">Live progress ledger</a></p>'
        +('<p><a href="trials.csv">Trial comparison table (CSV)</a> · <a href="context-diagnostics.json">Actual initial-prompt sections and retrieved example questions</a></p>' if (root/'trials.csv').exists() else '')
        +('<p><a href="verification.json">Final source, prompt and score verification</a> · <a href="reference-recheck.json">Final live reference recheck</a> · <a href="README.md">Protocol and reading guide</a></p>' if (root/'verification.json').exists() and (root/'reference-recheck.json').exists() else '')
        +detail('Experiment boundary and comparator contract',{'boundary':plan['boundary'],'comparison':plan['comparison'],'execution_protocol':plan.get('execution_protocol')}))
    title='Latest-code paired benchmark' if plan.get('baseline_from') else 'Context changes: paired live benchmark'
    subtitle='25 October 2026 · ERA HR DB / ORBHRM' if plan.get('baseline_from') else '24 October 2026 · ERA HR DB / ORBHRM'
    (root/'index.html').write_text(document(title,subtitle,body),encoding='utf-8')
    print(json.dumps({'complete':summary['complete'],'recorded':len(records),'effect':summary['effect']},indent=2))


if __name__=='__main__':main()
