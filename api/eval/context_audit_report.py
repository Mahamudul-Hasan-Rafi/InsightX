"""Offline HTML reports over context_audit_live evidence. Makes no live calls."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime
from html import escape
import hashlib
import json
from pathlib import Path
import re
import zipfile

from eval.footprint import extract_footprint
from app.modules.nl_query.knowledge_base.few_shot import _tables_in
from app.modules.nl_query.knowledge_base.example_selection import structural_precedent
from app.modules.nl_query.knowledge_base.known_mistakes import _topic_terms, _has_diagnostic, is_learnable_mistake

CSS = """:root{color-scheme:light;--ink:#172c3d;--muted:#556677;--line:#d5dfe7;--blue:#155b91;--paper:#fff;--bg:#f0f4f7}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,sans-serif}
header{background:#122f45;color:white;padding:38px max(4vw,20px)}header p{max-width:1050px;color:#d8e6ef}
main{max-width:1560px;margin:auto;padding:22px}section{background:var(--paper);border:1px solid var(--line);border-radius:12px;padding:24px;margin-bottom:20px}
h1{font-size:32px;margin:4px 0 14px}h2{font-size:23px;margin:0 0 15px}h3{font-size:17px}a{color:var(--blue)}header a{color:#c5e3ff}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(270px,1fr));gap:16px}.pair{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.metric{padding:16px;background:#edf4f8;border-radius:8px}.metric b{display:block;font-size:23px}.muted{color:var(--muted)}
.note{padding:12px 16px;background:#fff5da;border-left:4px solid #b88410;margin:12px 0}.good{background:#eaf7ef}.bad{background:#fff0ec}
pre{background:#f5f7f9;border:1px solid #dbe3ea;border-radius:7px;padding:14px;white-space:pre-wrap;overflow-wrap:anywhere;max-height:650px;overflow:auto;font:12px/1.6 Consolas,monospace}
details{border:1px solid var(--line);border-radius:7px;margin:9px 0;padding:10px 13px}summary{cursor:pointer;font-weight:600}
table{width:100%;border-collapse:collapse;font-size:13px}th,td{border:1px solid var(--line);padding:9px;vertical-align:top;text-align:left;overflow-wrap:anywhere}th{background:#edf3f7;position:sticky;top:0}
.scroll{overflow:auto;max-height:640px}td pre{margin:0;max-height:240px}.pill{display:inline-block;border:1px solid var(--line);padding:3px 9px;border-radius:20px;margin:3px;font-size:12px}
nav{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}.small{font-size:12px}button,input{font:inherit;padding:9px;border:1px solid var(--line);border-radius:6px}
.prompt-reader{border:2px solid #b9cddb;border-radius:10px;padding:18px;margin:18px 0}.prompt-reader pre{max-height:none;font-size:13px}
.prompt-reader>details>summary{padding:8px}.prompt-reader .source-meta{color:var(--muted);font-size:12px;margin:8px 0}
.prompt-map{columns:2;column-gap:30px;padding-left:24px}.prompt-map li{break-inside:avoid;margin:5px 0}.example-card{border-left:3px solid #8aadc6;padding:12px 16px;background:#f6f9fb;margin:10px 0}
.example-card h4{margin:0 0 8px}.message-role{font-size:12px;text-transform:uppercase;letter-spacing:1px;color:var(--blue);font-weight:700}
.message-content{white-space:pre-wrap;overflow-wrap:anywhere}.prompt-reader details:target{outline:3px solid #9cbfd8}
@media(max-width:850px){.pair{grid-template-columns:1fr}main{padding:10px}section{padding:16px}}
@media print{pre,.scroll{max-height:none;overflow:visible}details{break-inside:avoid}header{background:white;color:#172c3d}header p{color:#556677}}
"""


def j(v):
    return json.dumps(v, ensure_ascii=False, indent=2, default=str)


def pre(v):
    return '<pre>' + escape(v if isinstance(v, str) else j(v)) + '</pre>'


def detail(title, v, opened=False):
    return f'<details {"open" if opened else ""}><summary>{escape(title)}</summary>{pre(v)}</details>'


def prompt_slices(text):
    """Lossless display boundaries; never reorder or manufacture prompt text."""
    pattern = re.compile(r'(?m)^(?:#{1,4}[^\S\n]+[^\n]+|DATABASE SCHEMA[^\n]*|You are[^\n]*|'
                         r'(?:FOREIGN KEY RELATIONSHIPS|JOIN RELATIONSHIPS|JOIN PATHS|RELATIONSHIPS|'
                         r'RULES)\b[^\n]*|(?:QUESTION|USER QUESTION|SQL QUERY):[^\n]*)$')
    starts=[m.start() for m in pattern.finditer(text)]
    starts=sorted(set([0,*starts,len(text)]))
    chunks=[]
    for start,end in zip(starts,starts[1:]):
        value=text[start:end]
        if not value:continue
        title=next((line.strip().lstrip('#').strip() for line in value.splitlines() if line.strip()),'Whitespace')
        chunks.append({'title':title[:150],'start':start,'end':end,'text':value})
    assert ''.join(c['text'] for c in chunks)==text
    return chunks


def readable_section(text):
    """Use source boundaries for schema tables and examples, preserving order."""
    if re.search(r'(?m)^-- Table:',text):
        cuts=[0,*[m.start() for m in re.finditer(r'(?m)^-- Table:[^\n]*',text)],len(text)]
        cuts=sorted(set(cuts));body=''
        for start,end in zip(cuts,cuts[1:]):
            value=text[start:end]
            title=value.splitlines()[0] if value.startswith('-- Table:') else 'Schema manifest and instructions'
            body+=detail(title,value)
        return body
    if '### Reference Examples' in text and re.search(r'(?m)^-- Question:',text):
        cuts=[m.start() for m in re.finditer(r'(?m)^-- Question:',text)]
        body=pre(text[:cuts[0]])
        for i,(start,end) in enumerate(zip(cuts,cuts[1:]+[len(text)]),1):
            value=text[start:end];question=value.splitlines()[0].removeprefix('-- Question:').strip()
            body+=f'<article class="example-card"><h4>Example {i} · {escape(question)}</h4>{pre(value)}</article>'
        return body
    if '### Known Mistakes' in text:
        cuts=[m.start() for m in re.finditer(r'(?m)^-- (?:Question:|Recurring reviewer finding)',text)]
        if cuts:
            body=pre(text[:cuts[0]])
            for i,(start,end) in enumerate(zip(cuts,cuts[1:]+[len(text)]),1):
                body+=f'<article class="example-card"><h4>Recorded finding {i}</h4>{pre(text[start:end])}</article>'
            return body
    return pre(text)


def message_reader(messages, directory, prefix, organized=True):
    """Human view plus exact UTF-8 files. Roles and batch boundaries survive."""
    body='';manifest=[]
    for b,batch in enumerate(messages,1):
        for n,message in enumerate(batch,1):
            role=str(message.get('role','unknown'));value=message.get('content','')
            # Text parts remain separate from non-text content; no JSON escapes
            # are introduced into ordinary captured strings.
            if not isinstance(value,str):
                value='\n'.join(part.get('text','') if isinstance(part,dict) and part.get('type')=='text' else j(part) for part in value) if isinstance(value,list) else j(value)
            name=f'{prefix}-batch-{b:02d}-message-{n:02d}.txt'
            (directory/name).write_bytes(value.encode('utf-8'))
            href=f'{directory.parent.name}/{directory.name}/{name}'
            digest=hashlib.sha256(value.encode('utf-8')).hexdigest()
            chunks=prompt_slices(value) if organized else [{'title':'Complete message','start':0,'end':len(value),'text':value}]
            manifest.append({'file':name,'batch':b,'message':n,'role':role,'characters':len(value),'sha256':digest,
                             'sections':[{k:v for k,v in c.items() if k!='text'} for c in chunks]})
            body+=f'<div class="prompt-reader"><div class="message-role">Batch {b} · Message {n} · {escape(role)}</div>'
            body+=f'<p class="source-meta">{len(value):,} characters · <a href="{href}">Open exact plain-text message</a> · SHA-256 {digest[:16]}…</p>'
            if len(chunks)>1:
                body+='<p>Read in the original order below. Section titles come from captured text; expanding sections does not change the prompt.</p><ol class="prompt-map">'
                body+=''.join(f'<li>{escape(c["title"])} <span class="muted">({len(c["text"]):,} chars)</span></li>' for c in chunks)+'</ol>'
            for i,c in enumerate(chunks,1):
                content=readable_section(c['text']) if organized else pre(c['text'])
                opened='open' if len(c['text'])<1800 and i<=3 else ''
                body+=f'<details {opened}><summary>{i:02d} · {escape(c["title"])} · {len(c["text"]):,} characters</summary>'
                body+=f'<p class="source-meta">Original character range [{c["start"]:,}, {c["end"]:,})</p>{content}</details>'
            body+='</div>'
    (directory/(prefix+'-display-map.json')).write_text(j(manifest),encoding='utf-8')
    return body


def table(headers, rows):
    return '<div class="scroll"><table><thead><tr>' + ''.join('<th>'+escape(str(h))+'</th>' for h in headers) + \
        '</tr></thead><tbody>' + ''.join('<tr>'+''.join('<td>'+str(c)+'</td>' for c in row)+'</tr>' for row in rows) + '</tbody></table></div>'


def section(title, content, anchor=None):
    attribute = f' id="{anchor}"' if anchor else ''
    return f'<section{attribute}><h2>{escape(title)}</h2>{content}</section>'


def document(title, subtitle, body):
    return '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' + \
        f'<title>{escape(title)}</title><style>{CSS}</style></head><body><header><a href="index.html">InsightX · live context audit</a>' + \
        f'<h1>{escape(title)}</h1><p>{escape(subtitle)}</p></header><main>{body}</main></body></html>'


def load(path, default=None):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default


def events_for(directory):
    p = directory/'events.jsonl'
    return [json.loads(line) for line in p.read_text(encoding='utf-8').splitlines() if line.strip()] if p.exists() else []


def comp(events, suffix):
    return [e for e in events if e['event'] == 'component' and e.get('component','').endswith(suffix)]


def norm(v):
    return ' '.join(str(v).split())


def schema_parts(schema):
    parts = re.split(r'(?m)^-- Table: (?:\w+)\."?([^"\s]+)"?\s*$',schema)
    result = {}
    for i in range(1,len(parts),2):
        name, block = parts[i].upper(),parts[i+1]
        columns = {}
        for line in block.splitlines():
            hit = re.match(r'^\s{4}"([^\"]+)"\s+(.*)',line)
            if hit:
                columns[hit[1].upper()] = line
        result[name] = {'block':block,'columns':columns}
    return result


def field_evidence(value, rendered):
    if value is None or value == '' or value == [] or value == {}:
        return 'not populated'
    if isinstance(value,list):
        return f'{sum(norm(x) in norm(rendered) for x in value)}/{len(value)} values found'
    if isinstance(value,dict):
        return 'found' if norm(json.dumps(value,ensure_ascii=False,sort_keys=True)) in norm(rendered) else 'not found verbatim'
    return 'found' if norm(value) in norm(rendered) else 'not found verbatim'


def annotation_audit(meta, schema, selected):
    parts = schema_parts(schema)
    selected = {t.upper() for t in selected}
    out = []
    fields_table = ['description','business_description','synonyms','grain','semantic_role','business_domains','extended_annotation']
    fields_column = ['annotation','business_description','synonyms','semantic_role','unit','temporal_role','value_semantics','extended_annotation']
    for kind, fields in [('table_annotations',fields_table),('column_annotations',fields_column)]:
        for row in meta.get(kind,[]):
            name = row['table_name'].upper()
            if name not in selected:
                continue
            column = row.get('column_name','').upper()
            block = parts.get(name,{})
            rendered = block.get('columns',{}).get(column,'') if column else block.get('block','').split('CREATE TABLE')[0]
            item = {'table':name,'column':column,'visible':bool(rendered),'stale':row.get('is_stale'),
                    'sensitivity':row.get('sensitivity_tag'),'data_type':row.get('data_type'),
                    'field_evidence':{f:field_evidence(row.get(f),rendered) for f in fields},
                    'stored':{f:row.get(f) for f in fields},'actual_rendered_text':rendered}
            out.append(item)
    return out


def few_shot_audit(meta, inputs, selected_examples, *, compact_policy=False):
    q = inputs.get('question','')
    allowed = {t.upper() for t in inputs.get('selected_tables') or []}
    selected_keys = {(norm(r.get('question','')).casefold(),r.get('executed_sql','').strip(),r.get('_example_source',''))
                     for r in selected_examples}
    candidates=[]
    for source,key in [('curated','nl_query_examples'),('positive feedback','nl_query_history')]:
        rows = meta.get(key,[])
        if source=='positive feedback':
            rows=[r for r in rows if r.get('is_correct') is True and r.get('executed_sql') and r.get('question')]
        rows=sorted(rows,key=lambda r:(r.get('created_at') or '',r.get('id') or ''),reverse=True)[:60]
        for r in rows:
            sql=r.get('example_sql') or r.get('executed_sql') or ''
            reasons=[]
            try:
                tables=_tables_in(sql,'oracle')
                if not tables:reasons.append('no physical tables')
                if not tables<=allowed:reasons.append('outside selected manifest: '+','.join(sorted(tables-allowed)))
            except Exception:
                tables=set();reasons.append('SQL parse failed')
            if norm(q).casefold()!=norm(r.get('question','')).casefold() and not (_topic_terms(q)&_topic_terms(r.get('question',''))) and not (compact_policy and structural_precedent(q,r.get('question',''))):
                reasons.append('no specific topic overlap')
            candidates.append({'source':source,'id':r.get('id'),'question':r.get('question'), 'sql':sql,
                'tables':sorted(tables),'eligibility':'eligible before dedup/ranking' if not reasons else '; '.join(reasons),
                'shared_specific_terms':sorted(_topic_terms(q)&_topic_terms(r.get('question',''))),
                'oracle_dual_scope_issue':tables-allowed=={'DUAL'} and len(reasons)==1,
                'actually_selected':(norm(r.get('question','')).casefold(),sql.strip(),
                    'curated example' if source=='curated' else 'positive user feedback') in selected_keys})
    return candidates


def attempt_log(root, record):
    """Slice the original log by the actual host-local timestamps it uses."""
    path=root/'pipeline.log'
    if not path.exists() or not record.get('started_utc') or not record.get('finished_utc'):
        return ''
    start=datetime.fromisoformat(record['started_utc']).astimezone().replace(tzinfo=None)
    end=datetime.fromisoformat(record['finished_utc']).astimezone().replace(tzinfo=None)
    output=[]; include=False
    for line in path.read_text(encoding='utf-8').splitlines():
        if re.match(r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}',line):
            stamp=datetime.strptime(line[:23],'%Y-%m-%d %H:%M:%S,%f')
            include=start<=stamp<=end
        if include:output.append(line)
    return '\n'.join(output)


def known_audit(selection):
    inputs=selection.get('inputs',{})
    question=inputs.get('question','')
    selected=selection.get('output',[])
    allowed={t.upper() for t in inputs.get('selected_tables') or []}
    rows=[]
    for row in inputs.get('candidates',[]):
        reasons=[]
        if not is_learnable_mistake(row):reasons.append('not a learnable failure')
        if not _has_diagnostic(row):reasons.append('no usable diagnostic')
        if norm(question).casefold()!=norm(row.get('question','')).casefold() and not (_topic_terms(question)&_topic_terms(row.get('question',''))):
            reasons.append('no specific topic overlap')
        try:
            tables=_tables_in(row.get('executed_sql') or row.get('generated_sql') or '',inputs.get('engine','oracle'))
            if not tables:reasons.append('no physical tables')
            if not tables<=allowed:reasons.append('outside selected manifest: '+','.join(sorted(tables-allowed)))
        except ValueError:reasons.append('unparseable SQL')
        rows.append([escape(row.get('question') or ''),escape('; '.join(reasons) if reasons else 'eligible before dedup/ranking'),
                     str(row in selected),escape(', '.join(sorted(_topic_terms(question)&_topic_terms(row.get('question','')))))])
    return table(['Fetched failure question','Eligibility (offline check)','Actually selected','Shared specific topic terms'],rows)


def render_attempt(root, directory, meta, manifest):
    record=load(directory/'attempt.json',{})
    state=load(directory/'state.json',{})
    events=events_for(directory)
    rid=record.get('report_id',directory.parent.name)
    body=[]
    logs=attempt_log(root,record)
    (directory/'application.log').write_text(logs,encoding='utf-8')
    comparison=record.get('comparison') or {}
    matched=comparison.get('outcome','not compared')
    body.append(section('Run outcome',f'<div class="grid"><div class="metric"><b>{"Completed" if record.get("completed") else "Incomplete"}</b>Pipeline completion</div>'
        f'<div class="metric"><b>{escape(matched)}</b>Strict reference result comparison</div><div class="metric"><b>{record.get("duration_ms",0)/1000:.1f}s</b>Whole attempt including reference execution</div>'
        f'<div class="metric"><b>{escape(str(state.get("critic_verdict","unavailable")))}</b>Semantic critic</div></div>'
        +pre({k:record.get(k) for k in ['question','gold_id','arm','overrides','started_utc','finished_utc','error','error_message']})
        +'<p class="muted">Completion means the real executor and result analyzer finished. It does not establish semantic correctness. A strict mismatch is retained and is not retried to obtain a preferred answer.</p>'
        +detail('Complete comparison and result fingerprints',{'comparison':comparison,'reference':record.get('reference_result'),'generated':record.get('generated_result')}),'outcome'))
    observations=[]
    current_policy=record.get('settings',{}).get('sql_prompt_layout')=='context_v3'
    options=state.get('retrieval_options') or {}
    if not options.get('selective_context'):
        observations.append('Selective structured context is off. Inspect legacy annotation rendering rather than assuming the newly populated semantic fields were injected.')
    if not record.get('settings',{}).get('ddl_column_pruning_enabled'):
        observations.append('Column pruning is disabled for this attempt. A full-column selector return is expected.')
    if state.get('critic_verdict')=='skipped_error':
        reason=next((line.split('Semantic critic unavailable',1)[-1].strip() for line in logs.splitlines() if 'Semantic critic unavailable' in line),None)
        observations.append('Critic review unavailable'+(': '+reason if reason else '; inspect captured logs and node results')+'.')
    if state.get('code_domain_context') and not record.get('settings',{}).get('code_domain_grounding_enabled'):
        observations.append('Integrated code-domain context is present even though the separate legacy grounding flag is off.')
    if options.get('plan_mode')=='off':
        observations.append('The optional grounded SQL semantic contract is inactive (planner mode off); the routing intent contract still exists.')
    if matched!='PASS':
        observations.append('The run completed but did not strictly reproduce the reference result. Compare SQL, output grain, filters, codes and result fingerprints; completion is not correctness.')
    if any(value == '•••' for row in (state.get('rows') or []) for value in (row.values() if isinstance(row,dict) else row)):
        observations.append('Generated results contain governance-masked cells. The reference is a raw evaluator execution; masked values cannot strictly match its numeric/text values. Clearance was not elevated to obtain a passing comparison.')
    body.append(section('Inspection findings for this attempt',''.join('<p class="note">'+escape(x)+'</p>' for x in observations)))

    body.append(section('Reference SQL beside generated SQL','<div class="pair"><div><h3>Dataset reference · '+escape(record.get('gold_id',''))+'</h3>'+pre(record.get('reference_sql',''))+'</div>'
        +'<div><h3>Accepted final generated SQL</h3>'+pre(record.get('generated_sql') or state.get('generated_sql') or 'No accepted SQL')+'</div></div>'
        +detail('Reference provenance, limitations and actual executor input',{'tags':record.get('reference_tags'),'note':record.get('reference_note'),
            'reference_execution_input':record.get('reference_execution_input','Original reference sent to legacy executor; see pipeline.log for transformed SQL')})
        +detail('Recorded pipeline answer',{'narrative':state.get('narrative'),'summary':state.get('narrative_summary'),
                                           'caveats':state.get('review_caveats'),'data_quality':state.get('data_quality_caveats')})
        +detail('Reference and generated result preview (first 10 rows)',{'reference':(load(directory/'reference-result.json',{}).get('rows') or [])[:10],
                                           'generated':(state.get('rows') or [])[:10]})
        +'<p>Reference execution and generated execution use the same registered target. The reference is supplied only to the evaluator after selection of cases; it is never added to the query prompt by this runner. Existing stored examples can overlap these questions and are shown below.</p>','sql'))

    trace=[e for e in events if e['event'] in ('node_start','node_end','node_error')]
    body.append(section('Live pipeline chronology',table(['#','Node','Event','Duration','Output signal'],[
        [str(i),escape(e.get('node','')),escape(e['event']),str(e.get('duration_ms',''))+' ms',escape(str({k:(e.get('output') or {}).get(k) for k in ('route','critic_verdict','retry_count','exec_retry_count','error_message','row_count') if k in (e.get('output') or {})}))]
        for i,e in enumerate(trace,1)])+detail('Complete node outputs and retry inputs',trace),'timeline'))

    reference_fp=extract_footprint(record.get('reference_sql',''))
    final_fp=extract_footprint(record.get('generated_sql') or '')
    selected=state.get('selected_tables') or []
    body.append(section('Table retrieval and structural completion',table(['Reference tables','Selected context','Final SQL tables','Reference tables missing from selection'],[[
        pre(sorted(reference_fp.tables)),pre(selected),pre(sorted(final_fp.tables)),pre(sorted(reference_fp.tables-{t.upper() for t in selected}))]])
        +detail('Retrieval options, views and evidence', {k:state.get(k) for k in ('retrieval_options','retrieval_views','retrieval_trace','retrieval_status',
            'reranker_diagnostics','column_evidence','graph_diagnostics','trusted_join_paths','join_context_tables','rule_required_tables','protected_tables','retrieval_diagnostics')})
        +'<p>Table recall is measured against this reference formulation. Equivalent queries may legitimately use different tables. Presence does not prove correct column, code, population or grain choices.</p>','retrieval'))

    schemas=comp(events,'context_builder.build_schema_context')
    formats=comp(events,'few_shot._format_examples')
    few=comp(events,'few_shot.fetch_few_shot_examples')
    mistakes=comp(events,'known_mistakes.fetch_known_mistakes')
    dialects=comp(events,'dialect.load_dialect')
    gen_nodes=[e for e in events if e['event']=='node_end' and e.get('node')=='sql_generator']
    prompts=[]
    # Actual generator messages are authoritative; diagnostic context is useful
    # even if generation fails before a model is returned from the factory.
    for e in events:
        if e['event']=='chat_request' and e.get('node')=='sql_generator':
            prompts.append(e)
    content='<p>Every message below is captured at the application model callback. Message roles are preserved. Positions are literal substring checks against the actual prompt, not estimates from component counters.</p>'
    for i,e in enumerate(prompts,1):
        prompt='\n'.join(str(m.get('content','')) for batch in e['messages'] for m in batch)
        node=gen_nodes[min(i-1,len(gen_nodes)-1)].get('output',{}) if gen_nodes else {}
        pieces={'schema':node.get('schema_context') or '', 'few-shot':few[min(i-1,len(few)-1)]['output'] if few else '',
            'known mistakes':mistakes[min(i-1,len(mistakes)-1)]['output'] if mistakes else '',
            'query rules':state.get('query_rules_context') or '', 'code domains':state.get('code_domain_context') or '',
            'resolved business terms':state.get('resolved_terms_context') or '',
            'glossary':state.get('glossary_context') or ''}
        dialect=dialects[min(i-1,len(dialects)-1)]['output'] if dialects else {}
        pieces.update({'dialect syntax':dialect.get('syntax',''),'dialect business rules':dialect.get('business_rules','')})
        rows=[]
        for label,value in pieces.items():
            # v3 removes the old standalone heading when nesting rule text in
            # Datasource Guidance. Check the unchanged payload explicitly.
            if current_policy and label=='query rules' and value:
                value=re.sub(r'^### DATA SOURCE RULES[^\n]*\n?', '', value, count=1)
                label='query rules (payload; heading unified)'
            pos=prompt.find(value) if value else -1
            rows.append([escape(label),str(len(value)),str(pos) if pos>=0 else '—','present exactly' if pos>=0 else ('empty / inactive' if not value else 'not found as one contiguous block')])
        content+=f'<h3>Generation {i} · {len(prompt):,} characters · {escape(str(e.get("model")))}</h3>'+table(['Component','Characters','Zero-based prompt position','Check'],rows)
        content+=detail('Recorded composition counters',node.get('prompt_composition',{}))
        content+=message_reader(e['messages'],directory,f'generation-{i:02d}')
        content+=detail('Original message envelope (machine-readable JSON)',e['messages'])
        content+=detail('Draft and retry feedback',{'draft':node.get('generated_sql'),'input':next((x.get('inputs') for x in trace if x['event']=='node_start' and x.get('node')=='sql_generator' and x.get('inputs',{}).get('generated_sql')==node.get('critic_prior_sql')),{}),
                                                    'context_metrics':node.get('context_metrics')})
    body.append(section('Prompt assembly: exact content and component placement',content,'assembly'))

    content='<p>The raw stored fields are compared with the actual rendered schema, per table and per column line. “Not found verbatim” means the stored value is not present in that location; it can reflect selective detail, legacy rendering, compaction, governance or pruning. It is not automatically a defect. Shared short values may match incidentally.</p>'
    audits=[]
    for i,e in enumerate(schemas,1):
        output=e['output']
        schema=output[0] if isinstance(output,list) else str(output)
        audit=annotation_audit(meta,schema,e['inputs'].get('table_names') or selected)
        parts=schema_parts(schema)
        required=sorted(reference_fp.columns)
        visible_pairs={(t,c) for t,part in parts.items() for c in part['columns']}
        audits.append(audit)
        path=directory/f'annotation-audit-{i:02d}.json'
        path.write_text(j(audit),encoding='utf-8')
        populated=Counter();found=Counter()
        for item in audit:
            for field,status in item['field_evidence'].items():
                if status!='not populated':populated[field]+=1
                if status=='found' or (status.endswith('values found') and not status.startswith('0/')):found[field]+=1
        content+=f'<h3>Schema build {i} · renderer mode {escape(str(e["inputs"].get("context_mode") or "legacy (default argument)"))}</h3>'
        content+=table(['Field','Populated on selected table/column records','Found in owning rendered location'],[[escape(k),str(v),str(found[k])] for k,v in populated.items()])
        content+=detail('Reference column footprint versus actual shown DDL',{
            'parsed_reference_pairs':required,'shown':sorted(set(reference_fp.columns)&visible_pairs),
            'not_shown':sorted(set(reference_fp.columns)-visible_pairs),
            'limit':'Reference parser footprint only; unresolvable unqualified/derived expressions are not complete column lineage. Equivalent SQL can use different columns.'})
        content+=f'<p><a href="{rid}/{directory.name}/{path.name}">Complete field-level annotation audit JSON</a></p>'
        content+=detail('Every table annotation: raw fields and actual rendering',[x for x in audit if not x['column']])
        content+=detail('Every column annotation: raw fields, visibility and actual DDL line',[x for x in audit if x['column']])
    body.append(section('Structured annotations: stored metadata → rendered prompt evidence',content,'annotations'))
    rich=comp(events,'context_builder._deep_column_annotation')
    if rich:
        body.append(section('Observed structured annotation renderer calls',
            detail('Actual detail-column target selection',comp(events,'context_builder._column_detail_targets'))
            +detail('Actual stored column fields and the rendered semantic annotation for each rich column',rich)))

    pruning=comp(events,'column_pruner.select_ddl_columns')
    content='<p>These are returns from the actual production pruning function during this run, including schema rendering and validation calls. A null return means the selector did not restrict columns. Schema detail selection and column omission are distinct mechanisms.</p>'
    for i,e in enumerate(pruning,1):
        keep=e['output']; inputs=e['inputs']; names={t.upper() for t in inputs.get('table_names',[])}
        schema_event=next((s for s in schemas if s['timestamp']>=e['timestamp']),schemas[-1] if schemas else None)
        actual_parts=schema_parts(schema_event['output'][0]) if schema_event else {}
        rows=[]
        for name in sorted(names):
            allcols={c['column_name'].upper() for c in meta['column_annotations'] if c['table_name'].upper()==name and not c.get('is_stale')}
            kept=set(keep.get(name,[])) if isinstance(keep,dict) else allcols
            actual=set(actual_parts.get(name,{}).get('columns',{}))
            rows.append([escape(name),str(len(allcols)),str(len(kept)),str(len(actual)),pre(sorted(allcols-kept))])
        content+=f'<h3>Pruner invocation {i}: {"no pruning restriction" if keep is None else "column subset selected"}</h3>'
        content+=detail('Actual selector inputs and return',e)+table(['Table','Current annotated columns','Selector allowed','Shown in corresponding DDL','Selector dropped'],rows)
    if not pruning:content+='<p>No pruner call was reached.</p>'
    body.append(section('Column pruning and retry restoration',content,'pruning'))

    content='<p>Selected examples are the exact objects passed to the production formatter. The candidate eligibility audit uses the saved metadata snapshot and the same physical-table/topic helpers, offline; it does not claim to reconstruct embedding ranks. Actual embedding inputs and selected order are retained in model calls.</p>'
    content+='<p class="note">Loading and relevance are separate checks. A block can reach the model intact while containing weak precedents. Current few-shot eligibility accepts an exact question or a shared specific topic token, then ranks eligible candidates by embeddings. That does not verify an identical measure, population or output grain.</p>'
    for i,e in enumerate(few,1):
        chosen=formats[min(i-1,len(formats)-1)]['inputs'].get('examples',[]) if formats else []
        audit=few_shot_audit(meta,e['inputs'],chosen,compact_policy=current_policy)
        content+=f'<h3>Fetch {i}: {len(chosen)} selected examples</h3>'
        if not chosen:
            eligible=[r for r in audit if r['eligibility']=='eligible before dedup/ranking']
            exact=[r for r in audit if norm(r.get('question') or '').casefold()==norm(e['inputs'].get('question') or '').casefold()]
            reason='No candidate passed the captured question/table-scope filters.' if not eligible else 'Candidates appear eligible in the snapshot; inspect actual embedding/fetch logs before attributing this to ranking.'
            if exact:reason+=' Exact-question stored candidates: '+'; '.join(r['eligibility'] for r in exact)+'.'
            elif not eligible:reason+=' No exact-question precedent was present in the saved candidate pool.'
            content+='<p class="note">'+escape(reason)+'</p>'
        dual=[r for r in audit if r.get('oracle_dual_scope_issue')]
        if dual:
            content+='<p class="note">Confirmed filter defect: '+str(len(dual))+' stored candidate(s) were excluded solely because Oracle DUAL was treated as an ordinary out-of-manifest table. DUAL is Oracle’s built-in one-row source; these exclusions are a retrieval issue, not evidence that the examples were unavailable in storage.</p>'
        for k,example in enumerate(chosen,1):
            content+=f'<article class="example-card"><h4>{k}. {escape(example.get("question",""))}</h4><p>{escape(example.get("_example_source",""))} · '
            content+=('predates datasource rules' if example.get('_predates_rules') else 'not flagged as predating datasource rules')+'</p>'+pre(example.get('executed_sql',''))+'</article>'
        content+=detail('Exact selected example records (JSON)',chosen)+detail('Exact injected few-shot text',e['output'])
        content+=table(['Source','Candidate question','Eligibility before ranking','Shared specific terms','Actually selected'],[[escape(r['source']),escape(r.get('question') or ''),escape(r['eligibility']),escape(', '.join(r['shared_specific_terms'])),str(r['actually_selected'])] for r in audit])
        content+=detail('Full candidate audit including SQL',audit)
    history_selection=comp(events,'known_mistakes._select_for_prompt')
    content+='<h3>Known historical failures</h3>'
    history_reads=[e for e in history_selection if not any('bad_sql' in r for r in e['inputs'].get('candidates',[]))]
    if history_reads and all(not e['inputs'].get('candidates') for e in history_reads):
        content+='<p class="note">The actual historical-failure query returned zero candidates. The saved datasource history contains '
        content+=str(sum(bool(r.get('error_message')) for r in meta.get('nl_query_history',[])))+' rows with a nonempty diagnostic. The recurring reviewer findings below are a separate source, not fetched failed-query examples.</p>'
    for e in history_selection:
        content+=known_audit(e)
        content+=detail('Actual fetched candidates, question/table scope and selected failures',e)
    content+='<h3>Confirmed reviewer findings: separate retrieval path</h3>'
    content+=('<p>Confirmed findings pass question-topic, diagnostic and parsed complete-SQL-manifest filtering. Each returned record includes its original question, rejected SQL and recorded finding. No approved correction is inferred.</p>' if current_policy else '<p>This path retrieves findings through any shared table, ordered by recurrence. It does not apply the same question-topic and complete SQL-manifest filtering as historical failures. A finding being fetched does not prove it is relevant to this question.</p>')
    for e in comp(events,'known_mistakes._fetch_confirmed_findings'):
        for k,row in enumerate(e['output'],1):
            content+=f'<article class="example-card"><h4>Recurring finding {k} · confirmed {row.get("occurrences",0)} times</h4>'
            if current_policy:
                content+='<p>'+escape(row.get('question',''))+'</p>'+pre(row.get('bad_sql',''))
            content+=f'<p class="message-content">{escape(row.get("issue",""))}</p></article>'
            overlap=_topic_terms(state.get('effective_question') or record.get('question',''))&_topic_terms(row.get('issue') or '')
            if not overlap and not current_policy:
                content+='<p class="note">No specific question-topic token overlaps this finding. The current retrieval path can still include it through shared-table overlap; this is a relevance warning, not a new model verdict.</p>'
        content+=detail('Actual confirmed findings returned',e)
        issues={r.get('issue') for r in e['output']}
        scoped=[]
        for row in meta.get('m3_known_mistakes',[]):
            if row.get('issue') in issues:
                scoped.append({**row,'shared_selected_tables':sorted({t.upper() for t in row.get('tables') or []}&{t.upper() for t in selected}),
                               'specific_topic_overlap':sorted(_topic_terms(state.get('effective_question') or record.get('question',''))&_topic_terms(row.get('issue') or ''))})
        content+=detail('Saved provenance of returned recurring findings; topic overlap is diagnostic only',scoped)
    for e in mistakes:content+=detail('Exact known-mistake block injected into generation',e['output'])
    body.append(section('Few-shot and known-failure retrieval: actual selections and omissions',content,'examples'))

    domains=[{k:v for k,v in d.items() if 'embedding' not in k} for d in meta.get('m3_code_domains',[])]
    content=pre({'catalog_rows':len(domains),'label_statuses':dict(Counter(d.get('label_status') for d in domains)),
        'legacy_grounding_enabled':record.get('settings',{}).get('code_domain_grounding_enabled'),
        'integrated_code_domain_hits':state.get('code_domain_hits'),'resolved_terms':state.get('resolved_terms')})
    content+='<p>The legacy grounding flag and the integrated code-domain block are separate. Inspect actual populated state and prompt positions above rather than interpreting the flag as “all code-domain context off”. Catalog contents are read-only snapshots; this diagnostic does not generate or approve domain labels.</p>'
    content+=detail('Integrated code-domain context actually supplied',state.get('code_domain_context'))+detail('Resolved-term context actually supplied',state.get('resolved_terms_context'))
    for suffix in ['code_domains.retrieval.ground_question','code_domains.rendering.select_values_for_prompt',
                   'code_domains.rendering.render_code_domain_block','code_domains.rendering.render_resolved_terms_block']:
        for e in comp(events,suffix):content+=detail('Actual integrated '+suffix+' call',e)
    for suffix in ['code_grounding.select_domains','code_grounding.build_grounding_block','code_grounding.grounding_for_question']:
        for e in comp(events,suffix):content+=detail('Actual '+suffix+' call',e)
    content+=detail('Approved/proposed/rejected catalog metadata and values',domains)
    body.append(section('Code domains and value grounding',content,'domains'))

    content=detail('Applied rules, dropped rules and required tables',{k:state.get(k) for k in ('query_rules_applied','query_rules_dropped','query_rules_omitted','rule_required_tables','query_rules_context')},True)
    for e in dialects:content+=detail('Actual dialect loader output',e)
    content+=detail('Trusted join paths actually available',state.get('join_paths'))
    body.append(section('Datasource dialect, business rules and joins',content,'rules'))

    critics=[e for e in events if e.get('node')=='semantic_critic' and e['event']=='node_end']
    content=pre({k:state.get(k) for k in ('critic_verdict','critic_issues','critic_feedback','critic_retry_count','critic_verify_count',
        'critic_prior_issues','critic_prior_sql','review_caveats','grounded_semantic_contract','retrieval_plan','retrieval_sufficiency','retrieval_options')})
    content+='<p>The structured intent contract controls routing; it is distinct from an optional grounded SQL semantic contract. Planner mode/plan critic must be active for that contract to constrain review. The sufficiency node is absent from the current compiled graph. Deterministic critic checks, the hard-query gate, LLM review and one-revision/reverification handling can operate independently. A skipped or unavailable reviewer is not a pass.</p>'
    content+=detail('Actual semantic critic node returns, in order',critics)
    content+=detail('Actual assembled critic prompt (when captured), including contract and dropped tables',
                    [e for e in events if e['event']=='critic_assembled_review'])
    for i,e in enumerate([e for e in events if e['event']=='critic_assembled_review' and e.get('prompt')],1):
        content+='<h3>Assembled review prompt · not sent to a model when resolution failed</h3>'
        content+=message_reader([[{'role':'assembled prompt (not a captured sent message)','content':e['prompt']}]],directory,f'critic-assembled-{i:02d}')
    content+=detail('Critic log messages from this attempt','\n'.join(line for line in logs.splitlines() if 'critic' in line.lower()))
    content+=detail('Contract configuration',{k:v for k,v in record.get('settings',{}).items() if 'critic' in k or 'plan' in k or 'sufficiency' in k})
    body.append(section('Semantic critic, contracts and revision behavior',content,'critic'))

    requests=[e for e in events if e['event']=='chat_request']
    responses={e['call_id']:e for e in events if e['event'] in ('chat_response','chat_error')}
    content='<p>Visible model output, prompts, roles and application parameters only. Hidden reasoning, provider-internal prompts and SDK-internal HTTP retries are not captured. Callback errors may be recovered by the pipeline, for example a lightweight classifier falling back to the verifier.</p>'
    for i,e in enumerate(requests,1):
        end=responses.get(e['call_id'],{'event':'no terminal callback recorded'})
        title=f'{i:02d} · {e.get("node")} · {e.get("purpose")} · {e.get("model")} · {end["event"]}'
        inner='<h3>Request</h3>'+detail('Invocation parameters and attribution',{k:v for k,v in e.items() if k!='messages'})
        inner+=message_reader(e['messages'],directory,f'model-call-{i:02d}')
        inner+='<h3>Actual visible response</h3>'
        for output in end.get('outputs',[]):inner+=pre(output)
        if end.get('event')=='chat_error':inner+=pre(end.get('error_message') or end)
        inner+=detail('Raw request/response metadata (JSON)',{'request':{k:v for k,v in e.items() if k!='messages'},'response':{k:v for k,v in end.items() if k!='outputs'}})
        content+=f'<details><summary>{escape(title)}</summary>{inner}</details>'
    content+=detail('All embedding calls: actual texts and response dimensions',[e for e in events if e['event'].startswith('embedding_')])
    content+=detail('Model resolution requests/errors before a model callback could start',
                    [e for e in events if e['event'].startswith('model_resolution_')])
    body.append(section('Every live model call',content,'models'))
    body.append(section('Configuration and reproducible evidence',detail('Effective whitelisted settings',record.get('settings'))
        +pre({'boundary':manifest.get('boundary'),'commit':manifest.get('commit'),'diagnostic_id':record.get('diagnostic_id'),
              'event_count':len(events),'chat_requests':len(requests),'chat_errors':sum(e['event']=='chat_error' for e in events)})
        +f'<p><a href="{rid}/{directory.name}/events.jsonl">Raw component/model/node events</a> · '
         + (f'<a href="{rid}/{directory.name}/state.json">Credential-free final state</a> · ' if (directory/'state.json').exists()
            else '<span>No final state: attempt aborted; inspect node events</span> · ')
         + f'<a href="{rid}/{directory.name}/attempt.json">Attempt record</a> · '
         f'<a href="{rid}/{directory.name}/application.log">This attempt’s application log and executed SQL</a> · '
         '<a href="manifest.json">Manifest and source hashes</a> · <a href="pipeline.log">Application log and executed SQL</a></p>','evidence'))
    summary={'report_id':rid,'gold_id':record.get('gold_id'),'attempt':record.get('attempt'),'completed':record.get('completed'),
        'comparison':matched,'critic':state.get('critic_verdict'),'model_calls':len(requests),
        'model_errors':sum(e['event']=='chat_error' for e in events),'duration_ms':record.get('duration_ms'),
        'question':record.get('question'),'overrides':record.get('overrides'),
        'reference_rows':record.get('reference_result',{}).get('row_count'),'generated_rows':record.get('generated_result',{}).get('row_count')}
    summary.update(selected_table_count=len(selected),generation_attempts=len(prompts),schema_chars=len(state.get('schema_context') or ''),
        prompt_chars=state.get('prompt_chars'),visible_columns=sum(len(x['columns']) for x in schema_parts(state.get('schema_context') or '').values()),
        deep_columns=(state.get('context_metrics') or {}).get('deep_column_count'),code_domain_hit_count=len(state.get('code_domain_hits') or []),
        applied_rule_count=len(state.get('query_rules_applied') or []),
        selected_few_shot_count=len(formats[-1]['inputs'].get('examples',[])) if formats else 0,
        selected_history_failure_count=len(history_reads[-1]['output']) if history_reads else 0,
        selected_confirmed_finding_count=len(comp(events,'known_mistakes._fetch_confirmed_findings')[-1]['output']) if comp(events,'known_mistakes._fetch_confirmed_findings') else 0,
        selective_context=(state.get('retrieval_options') or {}).get('selective_context'))
    return ''.join(body),summary


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out',required=True)
    ap.add_argument('--zip',action='store_true')
    args=ap.parse_args()
    root=Path(args.out).resolve()
    manifest=load(root/'manifest.json',{})
    meta=load(root/'metadata-before.json',{})
    summaries=[]
    cards=[]
    for directory in sorted(root.glob('E[0-9][0-9]')):
        final=load(directory/'result.json',{})
        attempts=[]
        for attempt_dir in sorted(directory.glob('attempt-*')):
            if not (attempt_dir/'attempt.json').exists():continue
            body,summary=render_attempt(root,attempt_dir,meta,manifest)
            summaries.append(summary)
            attempts.append((attempt_dir,body,summary))
        if not attempts:continue
        nav='<nav>'+''.join(f'<a href="#attempt-{s["attempt"]}">Attempt {s["attempt"]} · {escape(s["comparison"])}</a>' for _,_,s in attempts)+'</nav>'
        latest=attempts[-1][2]['attempt']
        nav+='<nav>'+''.join(f'<a href="#a{latest}-{anchor}">{label}</a>' for anchor,label in (
            ('sql','SQL comparison'),('assembly','Prompt assembly'),('annotations','Annotations'),
            ('pruning','Pruning'),('examples','Examples and failures'),('domains','Code domains'),
            ('rules','Dialect and rules'),('critic','Critic and contracts'),('models','All model calls')))+'</nav>'
        nav+='<p class="note">All full-pipeline attempts are retained. Internal generator retries are shown inside each attempt. Feature-probe reruns are labelled with their exact overrides; their results are not an accuracy A/B claim.</p>'
        content=nav+''.join(f'<div id="attempt-{s["attempt"]}"><h2>Full pipeline attempt {s["attempt"]}</h2>'
                          +re.sub(r'id="(\w+)"',lambda m:f'id="a{s["attempt"]}-{m[1]}"',body)+'</div>' for _,body,s in attempts)
        (root/(directory.name+'.html')).write_text(document(directory.name+' · '+final.get('question',attempts[-1][2]['question']),
            f'Live ERA HR DB · {final.get("gold_id")} · {len(attempts)} recorded full-pipeline attempt(s)',content),encoding='utf-8')
        cards.append([f'<a href="{directory.name}.html">{directory.name}</a>',escape(final.get('gold_id','')),escape(final.get('question','')),
                      str(final.get('completed')),escape((final.get('comparison') or {}).get('outcome','—')),escape(str(final.get('critic_verdict','—'))),str(len(attempts))])
    (root/'summary.json').write_text(j(summaries),encoding='utf-8')
    fields=['report_id','gold_id','attempt','completed','comparison','critic','model_calls','model_errors','duration_ms','reference_rows','generated_rows','question','overrides']
    fields+=['selected_table_count','generation_attempts','schema_chars','prompt_chars','visible_columns','deep_columns',
             'code_domain_hit_count','applied_rule_count','selected_few_shot_count','selected_history_failure_count','selected_confirmed_finding_count','selective_context']
    with (root/'summary.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(summaries)
    before=load(root/'metadata-before.json',{})
    after=load(root/'metadata-after.json',{})
    stability={k:{'before_count':len(v),'after_count':len(after.get(k,[])),
        'equal':sorted((j(x) for x in v))==sorted(j(x) for x in after.get(k,[]))} for k,v in before.items() if isinstance(v,list)}
    (root/'metadata-stability.json').write_text(j(stability),encoding='utf-8')
    body=section('Reports',table(['Report','Reference','Question','Completed','Strict comparison','Critic','Attempts'],cards))
    current_policy=manifest.get('settings',{}).get('sql_prompt_layout')=='context_v3'
    if current_policy:
        body+=section('Context-management changes under live inspection',
            '<p>The generation callback captures a system contract followed by datasource evidence and the resolved question. Current datasource conventions and applicable query rules appear under one Datasource Guidance umbrella.</p>'
            '<p>Compact selection reranks candidate tables, then completes trusted paths among retained endpoints. Exact identifiers, authorized lookups and rule-required tables can exceed the soft ranking budget. Columns are selected using semantic annotations with key, join and rule safeguards; retry attempts restore full column detail.</p>'
            '<p>Few-shot cards contain concise question/SQL patterns with source provenance. Known-failure cards show original questions, rejected SQL and diagnostics. Candidate checks and actual selections are recorded separately; no minimum example count is forced.</p>'
            '<p class="note">Pipeline completion and a critic pass do not establish semantic correctness. Strict reference mismatches, reviewer failures and all retries remain visible. Several older golden definitions conflict with newer datasource rules; inspect the actual SQL and current rule text.</p>')
    else:
        body+=historical_findings()
    body+=section('What these reports establish','<p>These are fresh real compiled-graph executions against live tenant models, metadata and Oracle, with captured prompts and component returns. Reference SQL is shown beside generated SQL. These are diagnostics on selected cases, not an unbiased production accuracy estimate or an authenticated HTTP/UI test.</p>'
        +'<p>Each attempt records its own effective flags and model calls. Feature overrides are process-local and are listed in the manifest.</p>'
        +detail('Effective baseline configuration',manifest.get('settings'))+detail('Metadata before/after consistency',stability))
    links=[('summary.csv','Summary CSV'),('summary.json','Summary JSON'),('manifest.json','Manifest and source hashes'),
           ('metadata-before.json','Metadata snapshot'),('metadata-stability.json','Metadata stability'),
           ('source-verification.json','Application-source verification'),('verification.json','Evidence verification'),
           ('readability-verification.json','Readable-message verification'),('raw-evidence-integrity.json','Raw evidence integrity'),
           ('pipeline.log','Application log')]
    body+=section('Evidence bundle','<p>'+' · '.join(f'<a href="{name}">{label}</a>' for name,label in links if (root/name).exists())+'</p>'
        +'<p>Each report links its raw events, attempt records, final state and annotation audits. UTC timestamps are preserved in raw files.</p>')
    date=manifest.get('created_utc','')[:10]
    (root/'index.html').write_text(document('Context assembly under the microscope',f'{len(cards)} reports · {len(summaries)} recorded pipeline attempts · {date}',body),encoding='utf-8')
    if args.zip:
        zip_path=root.parent/(root.name+'.zip')
        with zipfile.ZipFile(zip_path,'w',zipfile.ZIP_DEFLATED) as bundle:
            for p in root.rglob('*'):
                if p.is_file():bundle.write(p,root.name+'/'+str(p.relative_to(root)))
        print(zip_path)
    print(f'Rendered {len(cards)} reports / {len(summaries)} attempts at {root}')


def historical_findings():
    """Only applicable to the retained 23 October baseline capture."""
    body=section('Findings visible in the live evidence',
        '<p class="note">Loaded runtime configuration disables pruning, hierarchical fusion, graph-first retrieval and selective schema context. Structured annotation fields are populated in metadata; the explicitly enabled probes show their distinct rich rendering.</p>'
        '<p class="note">The LLM semantic critic cannot resolve its model on hard-path reviews: the caller supplies <code>timeout=</code>, while the factory accepts <code>timeout_seconds=</code>. Review is unavailable and SQL proceeds through the existing fail-open route. Deterministic checks can still request a revision.</p>'
        '<p class="note">Integrated code-domain context is injected even with the separate legacy grounding flag off. E04 shows both LT and LV in retrieved domain evidence, followed by generated LT/PYOTALIM SQL versus the reference LV/PYYRLORG SQL.</p>'
        '<p class="note">E14 retains an observed pruning-to-full-DDL transition after a critic revision. The grounded SQL semantic contract remains inactive with planner mode off; the routing intent contract does not establish SQL semantic validation.</p>'
        '<p>Inspect each attempt’s configuration and actual prompt before attributing behavior to a feature. Strict reference mismatches can include output-contract or reference-definition disputes; they are not silently upgraded.</p>')
    body+=section('Example retrieval: missing, rejected and weakly relevant are different',
        '<p><a href="E01.html">E01</a> actually loaded its exact Officer-category precedent. Its known-mistake block instead contained recurring findings about other questions, admitted through common-table overlap.</p>'
        '<p><a href="E03.html">E03</a> had no exact joining-year precedent in the saved candidate pool; the eligible few-shot set was empty. This is not evidence of a prompt-injection/display failure.</p>'
        '<p><a href="E11.html">E11</a> had an exact stored attendance-rate example, but the current table-scope helper counted Oracle DUAL as a physical table outside the selected manifest and rejected it. The report identifies this filter defect.</p>'
        '<p><a href="E04.html">E04</a> loaded several leave-related examples, but shared leave vocabulary does not establish a match to leave-type entitlement semantics. Selected cards and candidate reasons make that distinction inspectable.</p>'
        '<p class="muted">Readability was updated offline on 24 October 2026. These observations describe the original captured executions and metadata snapshot. Application retrieval behavior and historical prompts have not been rewritten.</p>')
    return body


if __name__=='__main__':
    main()
