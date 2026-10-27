"""Verify recorded agent judgements and render the comparable 27-case scorecard."""
from __future__ import annotations

import argparse
from collections import Counter
from html import escape
import hashlib
import json
from pathlib import Path
from urllib.parse import unquote,urlsplit

from eval.context_adjudication import (aggregate_names_evidence,date_list_evidence,
    decoded_code_evidence,digest,explicit_no_hold_evidence,historical_digest_checks,projection_evidence,
    ranking_evidence,restore_null)
from eval.context_audit_report import document,section,table,pre,detail
from eval.context_benchmark import read,result_digest,write
from eval.context_benchmark_report import cluster_interval,exact_p
from eval.verify_context_audit import Links


def inputs(root,trial,contracts):
    cid=trial['case_id'];ref=read(root/'references'/f'{cid}.json')
    if trial['arm']=='historical':
        base=root/'historical'/cid
        ref=read(base/'reference-result.json')
        gen=read(base/'generated-result.json');sql=read(base/'replay.json')['original_sql']
    else:
        base=root/'evidence'/trial['arm']/f'{cid}-r{trial["repeat"]}'
        path=base/'raw-generated-result.json';gen=read(path) if path.exists() else None
        sql=read(base/'original-result.json').get('generated_sql')
    return {'reference':ref,'generated':gen,'sql':sql,
            'required':contracts['required_reference_columns'][cid],'question':trial['question']},base


def verify(root,decisions,trials):
    manifest=read(root/'manifest.json');contracts=read(root/'contracts.json')
    errors=[]
    if hashlib.sha256((root/'contracts.json').read_bytes()).hexdigest()!=manifest['contract_sha256']:
        errors.append('Question contract changed after evidence preparation')
    source=Path(manifest['source'])
    for name,expected in manifest['source_sha256'].items():
        if hashlib.sha256((source/name).read_bytes()).hexdigest()!=expected:errors.append('Changed source '+name)
    for item in manifest.get('historical_source_files',[]):
        if hashlib.sha256(Path(item['source']).read_bytes()).hexdigest()!=item['sha256']:
            errors.append('Historical source changed: '+item['source'])
        if hashlib.sha256((root/item['copy']).read_bytes()).hexdigest()!=item['sha256']:
            errors.append('Historical source copy changed: '+item['copy'])
        if item['copy'].endswith('examples_final.jsonl'):
            archived={r['example_id']:r for r in map(json.loads,(root/item['copy']).read_text(encoding='utf-8').splitlines())}
            if archived!=read(root/'historical-original-records.json'):errors.append('Historical record adapter changed source data')
    if len(decisions)!=189 or len({(d['arm'],d['case_id'],d['repeat']) for d in decisions})!=189:
        errors.append('Judgement coverage is not exactly 162 current/control trials plus 27 historical queries')
    bykey={(t['arm'],t['case_id'],t['repeat']):t for t in trials}
    for decision in decisions:
        key=(decision['arm'],decision['case_id'],decision['repeat'])
        t=bykey[key];p,_=inputs(root,t,contracts)
        if digest(p)!=decision['input_digest']:errors.append(str(key)+': stale judgement evidence');continue
        cid=t['case_id'];ref=p['reference'];gen=p['generated']
        evidence=projection_evidence(ref,gen,p['required'],cutoff=cid=='H06') if gen is not None else {'matches':False,'outcome':'NO_SQL'}
        if evidence!=decision['required_projection_evidence']:errors.append(str(key)+': projection proof changed')
        if decision['continuity_correct']:
            if decision['method']=='joint_requested_projection':ok=evidence['matches']
            elif decision['method']=='reviewed_date_list_and_count':ok=cid=='H45' and date_list_evidence(ref,gen)['matches']
            else:ok=False
            if not ok:errors.append(str(key)+': unsupported continuity credit')
            if cid in ('H09','H46','H73'):
                measure='approved_leaves' if cid=='H09' else 'late_days'
                if not ranking_evidence(gen,evidence['column_candidates'],measure):errors.append(str(key)+': wrong ranking order')
        elif evidence['matches']:errors.append(str(key)+': unaccounted matching projection')
        if decision['optional_representation_correct'] and not decision['continuity_correct']:
            ok=(cid=='H64' and explicit_no_hold_evidence(ref,gen,read(root/'references/H44.json'),p['sql'])) or (
                cid=='H68' and decoded_code_evidence(ref,gen,read(root/'verified-leave-labels.json' if (root/'verified-leave-labels.json').exists() else root/'evidence/baseline/H68-r1/raw-generated-result.json'),p['sql'])) or (
                cid=='H56' and aggregate_names_evidence(ref,gen))
            if not ok:errors.append(str(key)+': unsupported optional representation credit')
    history=read(root/'historical-replay.json')
    if len(history)!=27 or not all(h['reference_unchanged'] and h['canonical_reference_sql_equal'] for h in history):
        errors.append('Historical reference replay did not validate all 27 unchanged SQL/results')
    historical_values=historical_digest_checks(root)
    if historical_values!=read(root/'historical-digest-recheck.json')['columns']:
        errors.append('Archived digest check is not reproducible')
    if not all(v['matched'] for v in historical_values):errors.append('Historical output value digest changed')
    result={'failures':errors,'source_files_checked':len(manifest['source_sha256'])+len(manifest.get('historical_source_files',[])),
            'judgements_checked':len(decisions),'live_historical_queries_replayed':len(history),
            'live_references_rechecked':len(history),'new_model_generations':0,
            'historical_value_column_digests_checked':len(historical_values),
            'reviewer':'Codex agent evidence review, not independent blinded human review or owner approval.'}
    if manifest.get('historical_replay_reused_from'):
        reused_root=Path(manifest['historical_replay_reused_from'])
        for name,expected in manifest['historical_reuse_sha256'].items():
            if hashlib.sha256((reused_root/name).read_bytes()).hexdigest()!=expected:
                errors.append('Reused historical source changed: '+name)
            if name!='review-decisions.json' and hashlib.sha256((root/name).read_bytes()).hexdigest()!=expected:
                errors.append('Reused historical copy changed: '+name)
        old_decisions=read(reused_root/'review-decisions.json')['decisions']
        if [d for d in decisions if d['arm']=='historical']!=[d for d in old_decisions if d['arm']=='historical']:
            errors.append('Reused historical decisions changed')
        if manifest['prior_current_summary']!=read(reused_root/'summary.json'):
            errors.append('Earlier published current summary changed')
        reference_recheck=read(source/'reference-recheck.json')
        benchmark_verification=read(source/'verification.json')
        if (len(reference_recheck)!=30 or not all(r['unchanged'] for r in reference_recheck)
                or not set(manifest['cases']).issubset({r['case_id'] for r in reference_recheck})
                or benchmark_verification['failures'] or not benchmark_verification['reference_data_unchanged']):
            errors.append('New benchmark final live reference check is incomplete')
        result['historical_replay_reused_from']=manifest['historical_replay_reused_from']
        result['historical_queries_reexecuted_this_adjudication']=0
        result['live_historical_queries_replayed']=0
        result['live_references_rechecked']=0
        result['reference_check_source']='New benchmark final live recheck; copied historical references verified identical.'
        for cid in manifest['cases']:
            if result_digest(read(root/'references'/f'{cid}.json'))!=result_digest(read(root/'historical'/cid/'reference-result.json')):
                errors.append('Reused historical reference differs: '+cid)
        if hashlib.sha256((root/'verified-leave-labels.json').read_bytes()).hexdigest()!=manifest['verified_leave_labels_sha256']:
            errors.append('Verified leave-label evidence changed')
    write(root/'verification.json',result)
    if errors:raise ValueError(json.dumps(result,indent=2))
    return result


def score(decisions,cases):
    result={}
    for view,field in [('continuity','continuity_correct'),('optional_representation','optional_representation_correct')]:
        groups={arm:[d for d in decisions if d['arm']==arm] for arm in ('historical','baseline','current')}
        stats={}
        for arm,rows in groups.items():
            rates=[sum(d[field] for d in rows if d['repeat']==rep) for rep in ([0] if arm=='historical' else [1,2,3])]
            fractions=[sum(d[field] for d in rows if d['case_id']==cid)/(1 if arm=='historical' else 3) for cid in cases]
            stats[arm]={'matches':sum(rates),'trials':len(rows),'rate_pct':round(100*sum(rates)/len(rows),2),
                'matches_by_repeat':rates,'case_cluster_95pct_ci':cluster_interval(fractions),
                'majority_correct_case_ids':[cid for cid,f in zip(cases,fractions) if f>.5]}
        def paired(control):
            fractions={arm:{cid:sum(d[field] for d in groups[arm] if d['case_id']==cid)/(1 if arm=='historical' else 3) for cid in cases} for arm in (control,'current')}
            delta=[fractions['current'][cid]-fractions[control][cid] for cid in cases]
            gains=[cid for cid in cases if fractions['current'][cid]>.5 and fractions[control][cid]<=.5]
            losses=[cid for cid in cases if fractions[control][cid]>.5 and fractions['current'][cid]<=.5]
            return {'delta_pp':round(100*sum(delta)/len(delta),2),'case_cluster_95pct_ci_pp':cluster_interval(delta),
                'majority_gains':gains,'majority_losses':losses,'exact_majority_pair_p':exact_p(len(gains),len(losses))}
        result[view]={'arms':stats,'current_vs_historical':paired('historical'),'current_vs_contemporaneous_control':paired('baseline')}
    return result


def render(root,trials,decisions,summary,verification):
    manifest=read(root/'manifest.json');contracts=read(root/'contracts.json')
    lookup={(d['arm'],d['case_id'],d['repeat']):d for d in decisions}
    table_rows=[]
    for cid,case in sorted(manifest['cases'].items()):
        body=section('Question and unchanged reference',pre(case['question'])+pre(case['golden_sql'])
            +detail('Required fields and judgement rationale',{'fields':contracts['required_reference_columns'][cid],'note':contracts.get('notes',{}).get(cid)})
            +f'<p><a href="references/{cid}.json">Actual raw reference rows</a></p>')
        case_trials=[t for t in trials if t['case_id']==cid]
        for t in sorted(case_trials,key=lambda t:(t['repeat'],t['arm'])):
            p,base=inputs(root,t,contracts);decision=lookup[(t['arm'],cid,t['repeat'])]
            label=f'{t["arm"]} · '+('historical accepted query' if t['arm']=='historical' else f'repeat {t["repeat"]}')
            relative=base.relative_to(root).as_posix()
            data_name='generated-result.json' if t['arm']=='historical' else 'raw-generated-result.json'
            body+=section(label,table(['Historical automatic','Continuity judgement','Optional representation judgement'],[[escape(str(t.get('historical_automatic_verdict'))),str(decision['continuity_correct']),str(decision['optional_representation_correct'])]])
                +'<p>'+escape(decision['review_note'])+'</p>'+pre(p['sql'] or 'No accepted SQL; clarification retained as a failure')
                +detail('Current-output evidence and exact decision input hash',decision)
                +(f'<p><a href="{relative}/{data_name}">Actual raw generated rows</a></p>' if p['generated'] is not None else ''))
        (root/f'{cid}.html').write_bytes(document(cid+' · adjudication',case['question'],body).encode())
        counts={arm:sum(d['continuity_correct'] for d in decisions if d['case_id']==cid and d['arm']==arm) for arm in ('historical','baseline','current')}
        old=read(root/'historical-original-records.json')[cid]
        table_rows.append([f'<a href="{cid}.html">{cid} · {escape(case["question"])}</a>',old['final_verdict'],str(counts['historical']),str(counts['baseline'])+'/3',str(counts['current'])+'/3'])
    primary=summary['continuity'];optional=summary['optional_representation']
    reused=bool(manifest.get('historical_replay_reused_from'))
    body=section('Comparable 27-question adjudication',
        ('<p>Re-adjudication of the same 27 questions: original three exclusions retained, unchanged reference SQL, and all three saved live repeats for each fresh arm. No model generations were rerun. Historical SQL replay evidence is reused from the prior adjudication; its references match the new benchmark final live rechecks.</p>' if reused else '<p>Re-adjudication of the same 27 questions: original three exclusions retained, unchanged reference SQL, and all three saved live repeats for each fresh arm. No model generations were rerun. The 27 archived accepted SQL statements and their references were also actually re-executed live.</p>')
        +'<p>The main continuity score follows the earlier question-essence contract while preserving joint row sets. Required values must agree; unasked helper columns, date/clock formatting and a count conveyed by a complete list may differ. Optional new output representations are reported separately.</p>'
        +table(['Version','Continuity correct','Rate','Repeat counts / 27'],[
            ['23 October published accepted score','18/27','66.67%','18'],
            *([['Previous measured current application','56/81','69.14%','19, 18, 19']] if reused else []),
            *[[arm,f'{s["matches"]}/{s["trials"]}',str(s['rate_pct'])+'%',', '.join(map(str,s['matches_by_repeat']))] for arm,s in primary['arms'].items()]])
        +('<p>Historical means the saved accepted pruning configuration. Baseline here is the freshly rerun previous-current application, not the old legacy control. Current is the newly modified application. The previous measured 56/81 row is retained separately from its fresh rerun.</p>' if reused else '<p>Historical means the saved accepted pruning configuration; baseline means the reconstructed legacy control in the fresh paired experiment. They are different controls.</p>'))
    body+=section('Effect and uncertainty',detail('Main continuity comparisons',{'historical':primary['current_vs_historical'],'fresh_control':primary['current_vs_contemporaneous_control']},True)
        +'<p>Cases, not the 81 repeated outputs, are the independent sampling units. The historical comparison is not a controlled context-only ablation: the older run recorded a GPT-OSS critic and provider pin; current captured critic requests use GLM and the fresh experiment did not pin upstream routing.</p>')
    body+=section('Historical adjudication corrections',
        '<p>The historical total remains 18/27 under the continuity review, but two decisions change. H06 was incorrectly upgraded: the archived digest and live replay show 09:41, while the reference is 09:11. H44 was incorrectly rejected: both requested figures, 84 late days and 83.76 late hours, match; the missing average was not requested. Original files and published decisions remain unchanged.</p>')
    body+=section('Optional representation sensitivity',
        '<p>This supplementary view accepts an explicit no-hold answer versus an empty reference (H64), a verified LV suffix with matching decoded labels (H68), and a complete count-plus-name LISTAGG instead of employee rows (historical H56). These decisions are applied to all versions where applicable and do not silently replace the main score.</p>'
        +detail('Optional representation scores and paired uncertainty',optional))
    body+=section('Every question',table(['Question','Published historical verdict','Re-audited historical pass','Fresh control passes','Current passes'],table_rows))
    body+=section('Evidence and limits',
        '<p>These are previously exposed development questions. Agent-reviewed judgements are not independent blinded human review, database-owner approval, or production accuracy. No new exclusions, golden edits or pipeline tuning were made. No visual browser QA is claimed.</p>'
        '<p><a href="summary.json">Scorecard JSON</a> · <a href="review-decisions.json">Every judgement and evidence hash</a> · <a href="contracts.json">Question contracts</a> · <a href="verification.json">Verification</a> · <a href="historical-replay.json">Actual historical SQL replay</a> · <a href="historical-original-records.json">Unmodified historical records</a> · <a href="historical-digest-recheck.json">Archived value-digest checks</a> · <a href="manifest.json">Frozen input manifest</a></p>'
        +detail('Verification evidence',verification))
    (root/'index.html').write_bytes(document('Context changes · comparable adjudication',('25 October 2026' if reused else '24 October 2026')+' · same 27 questions',body).encode())


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--out',required=True);args=ap.parse_args()
    root=Path(args.out).resolve();trials=read(root/'review-input.json');decisions=read(root/'review-decisions.json')['decisions']
    manifest=read(root/'manifest.json')
    for h in read(root/'historical-replay.json'):
        cid=h['case_id'];trials.append({'case_id':cid,'arm':'historical','repeat':0,'question':manifest['cases'][cid]['question'],
            'historical_automatic_verdict':h['replay_automatic_verdict']})
    verification=verify(root,decisions,trials)
    summary=score(decisions,sorted(manifest['cases']));write(root/'summary.json',summary)
    render(root,trials,decisions,summary,verification)
    links=0
    for page in root.glob('*.html'):
        parser=Links();parser.feed(page.read_text(encoding='utf-8'))
        for href in parser.links:
            url=urlsplit(href)
            if url.scheme or not url.path:continue
            links+=1;target=(page.parent/unquote(url.path)).resolve()
            if not target.is_relative_to(root) or not target.exists():verification['failures'].append(page.name+': invalid link '+href)
    verification['local_links_checked']=links
    write(root/'verification.json',verification)
    if verification['failures']:raise ValueError(json.dumps(verification,indent=2))
    print(json.dumps(summary,indent=2))


if __name__=='__main__':main()
