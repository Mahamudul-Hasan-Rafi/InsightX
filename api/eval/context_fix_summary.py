"""Create the evidence overview for the retained context-management iterations."""
import argparse
from html import escape
import json
from pathlib import Path

from eval.context_audit_report import document, section, table, detail


def read(path, default=None):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default


def latest(root, name):
    return {row['report_id']:row for row in read(root/name/'summary.json',[])}


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--out',required=True)
    root=Path(ap.parse_args().out).resolve()
    primary=latest(root,'compact-v3'); wide=latest(root,'wide-v3'); smoke=latest(root,'runtime-final')
    comparisons=[]
    for key, w in wide.items():
        c=primary[key]
        comparisons.append({'case':key,'wide_tables':w['selected_table_count'],
            'compact_tables':c['selected_table_count'],'wide_schema_chars':w['schema_chars'],
            'compact_schema_chars':c['schema_chars'],
            'schema_reduction_pct':round(100*(1-c['schema_chars']/w['schema_chars']),1),
            'wide_comparison':w['comparison'],'compact_comparison':c['comparison']})
    def failures(name):
        text=(root/name).read_text(encoding='utf-8')
        return {line[7:].split(' - ')[0] for line in text.splitlines() if line.startswith('FAILED ')}
    before=failures('baseline-broad-tests.txt'); after=failures('broad-final-tests.txt')
    regression={'baseline_failures':len(before),'current_failures':len(after),
        'new_failure_ids':sorted(after-before),'remaining_baseline_failure_ids':sorted(after),
        'excluded_modules':['test_data_modeling.py','test_hierarchical_identity_postgres.py','test_hierarchical_retrieval_postgres.py'],
        'note':'Baseline is extracted HEAD using the same pre-adoption environment. Fixture/contract updates are included in the new tree; this is not a runtime accuracy score.'}
    (root/'broad-failure-comparison-final.json').write_text(json.dumps(regression,indent=2),encoding='utf-8')
    passed=sum(r['comparison']=='PASS' for r in primary.values())
    evidence={'primary_cases':len(primary),'completed_primary_cases':sum(r['completed'] for r in primary.values()),
        'strict_reference_matches':passed,'strict_disagreements':len(primary)-passed,
        'runtime_smoke_cases':len(smoke),'completed_runtime_smoke_cases':sum(r['completed'] for r in smoke.values()),
        'paired_context_comparisons':comparisons,'regression_comparison':regression}
    (root/'overview.json').write_text(json.dumps(evidence,indent=2),encoding='utf-8')
    body=section('Implemented and exercised',
        '<p>Original questions, real tenant models, live metadata and Oracle: the repaired twelve-case cohort completed, with failed attempts retained and restarted. Three additional smoke reports use the adopted local environment without experiment overrides.</p>'
        '<p>Changes cover explicit system-role instructions, concise diverse few-shots, original rejected SQL in known mistakes, compact table selection with trusted dependency completion, richer pruned column semantics, a registration-specific v11 Oracle HR dialect and one Datasource Guidance umbrella. The critic factory timeout mismatch is fixed, allowing actual review calls.</p>'
        f'<p class="note">Strict reference results: {passed}/{len(primary)} match; {len(primary)-passed} disagreements remain. Pipeline completion and critic approval do not establish correctness. These selected/repeated cases overlap stored examples and are not a production accuracy estimate.</p>')
    for folder,title,rows in [('compact-v3','Twelve repaired live examples',primary),('runtime-final','Three smoke runs under the adopted environment',smoke)]:
        body+=section(title,table(['Report / question','Tables','Visible / rich columns','Few-shots / known findings','Rules','Critic','Strict comparison'],[
            [f'<a href="{folder}/{key}.html">{key} · {escape(r["question"])}</a>',str(r['selected_table_count']),
             f'{r["visible_columns"]} / {r["deep_columns"]}',f'{r["selected_few_shot_count"]} / {r["selected_confirmed_finding_count"]}',
             str(r['applied_rule_count']),escape(str(r['critic'])),escape(r['comparison'])]
            for key,r in rows.items()])+f'<p><a href="{folder}/index.html">Open complete cohort evidence</a></p>')
    body+=section('Six is a soft ranking budget',
        '<p>Valid reranker choices are kept without filler, then trusted paths, grounded lookups and required rule sources are completed. Small employee/lookup questions need one to three tables; attendance can require eight to ten. Every retry restores full column detail. Comparisons below use the final rendered schema; exact model messages are linked in each report.</p>'
        +table(['Case','Wide → compact tables','Wide → compact schema characters','Schema reduction','Wide / compact strict outcome'],[
            [f'<a href="compact-v3/{r["case"]}.html">{r["case"]}</a>',f'{r["wide_tables"]} → {r["compact_tables"]}',
             f'{r["wide_schema_chars"]:,} → {r["compact_schema_chars"]:,}',f'{r["schema_reduction_pct"]}%',
             f'{r["wide_comparison"]} / {r["compact_comparison"]}'] for r in comparisons])
        +'<p><a href="wide-v3/index.html">Wide-budget controls</a>. This three-case comparison is evidence of context-size reduction, not accuracy neutrality: one comparison is affected by output masking.</p>')
    body+=section('Disagreements and limits retained for review',table(['Case','Concrete comparison boundary'],[
        ['E02','Reference decodes DG rank and PYDIVCDE/DV; current rules use NVL(FUN_DESIG_NAME, DG label) and PYGRDCDE/GR for designation/division.'],
        ['E04','Both use LV/PYYRLORG entitlement. Generated output supplies composite LV001 codes while the reference returns bare suffixes such as 001.'],
        ['E09','Current functional designation differs from the reference rank label; SQL also includes a decoded leave-type label.'],
        ['E10','Current approved status is APR/CLO and output uses decoded division labels; reference uses CLO and division codes.'],
        ['E11','Compact SQL follows the reference calculation, but two generated aggregate cells were masked by governance; evaluator reference execution is raw. Masking was preserved.']])
        +'<p>Goldens were not rewritten and no disagreement was upgraded to a pass. The grounded SQL semantic contract remains inactive with planner mode off. The separate routing contract is not proof of semantic enforcement. Lightweight intent model resolution still logs an invalid cloud model ID and takes its existing fallback; that issue predates this repair.</p>')
    body+=section('Verification',
        '<p>Focused active-profile tests: 468 passed. Broader tests: 2,641 passed, 20 failed, 5 skipped, excluding three live PostgreSQL/HTTP integration modules after observed hangs/network failures. All 20 remaining failure IDs also occur in the extracted HEAD baseline (64 failures); no new failure IDs remain in the matched broader comparison.</p>'
        +'<p>Offline verification checks actual system/user roles, exact UTF-8 message bytes and local links. It is not browser visual QA. Per-attempt flags and hashes distinguish later reruns from earlier captures; source archives retain the exercised implementation. The local .env now enables the compact profile; existing API processes need a configuration reload. Source fallback budget remains twelve for deployments without an explicit profile.</p>'
        +detail('Matched baseline/current failure IDs and exclusions',regression))
    body+=section('Iteration evidence and research',
        '<p><a href="live-6/index.html">Initial pilot: graph protection defeated six-table setting</a> · <a href="compact-v2/index.html">Second iteration: stale attendance source exposed</a> · <a href="wide-v3/index.html">Wide-budget controls</a></p>'
        '<p>Principles adapted from <a href="https://arxiv.org/abs/2308.15363">DAIL-SQL</a> (question/SQL demonstrations and structure-aware selection), <a href="https://proceedings.neurips.cc/paper_files/paper/2023/hash/72223cc66f63ca1aa59edaec1b3670e6-Abstract-Conference.html">DIN-SQL</a> (linking/planning/checking), and <a href="https://arxiv.org/abs/2405.16755">CHESS</a> (selective schema evidence). The lightweight task-shape heuristic is not a reproduction of their full algorithms or results.</p>'
        '<p>ERA dialect v10 → v11 was installed with a pre-update backup; code-domain mappings were preserved and context version became 97. No target HR records were changed. Metadata/query/model execution can perform ordinary index maintenance and usage accounting.</p>'
        '<p><a href="overview.json">Overview data</a> · <a href="focused-active-profile-tests.txt">Focused tests</a> · <a href="broad-final-tests.txt">Broader tests</a> · <a href="baseline-broad-tests.txt">Original HEAD baseline</a> · <a href="dialect-pre-apply.json">Dialect backup</a> · <a href="dialect-installation.json">Dialect installation</a> · <a href="source-executed-v3.zip">Executed v3 source snapshot</a></p>')
    (root/'index.html').write_text(document('Context-management fixes: live evidence','24 October 2026 · dev/context-issue-fixing · ERA HR DB / ORBHRM',body),encoding='utf-8')
    print(json.dumps(evidence,indent=2))


if __name__=='__main__':
    main()
