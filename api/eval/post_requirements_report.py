"""Offline combined scorecard for latest-code benchmark and test remeasurement."""
import argparse
from collections import Counter
import json
from pathlib import Path

from eval.context_audit_report import document, section, table, pre, detail
from eval.context_benchmark import read, write, result_digest
from eval.context_benchmark_report import cluster_interval, exact_p


def main(parent):
    benchmark = parent / 'post-requirements-benchmark-2026-10-25'
    test = parent / 'post-requirements-test-2026-10-25'
    previous = parent / 'context-test-2026-10-24'
    out = parent / 'post-requirements-2026-10-25'
    out.mkdir(exist_ok=True)
    bench = read(benchmark / 'summary.json')
    current_test = read(test / 'summary.json')
    if not bench['complete'] or current_test['cases'] != 35:
        raise ValueError('Both evaluations must finish before rendering final scores.')
    old_plan, new_plan = read(previous / 'plan.json'), read(test / 'plan.json')
    if old_plan['dataset_sha256'] != new_plan['dataset_sha256']:
        raise ValueError('Test module changed.')
    old_cases = {c['id']: c for c in old_plan['cases']}
    prior = {r['case_id']: r for r in read(previous / 'graded-results.json')}
    current = {r['case_id']: r for r in read(test / 'graded-results.json')}
    rows = []
    deltas = []
    for case in new_plan['cases']:
        cid = case['id']
        if any(case[k] != old_cases[cid][k] for k in ('question', 'golden_sql')):
            raise ValueError('Test question/reference changed: ' + cid)
        if result_digest(read(test / 'references' / f'{cid}.json')) != result_digest(read(previous / 'references' / f'{cid}.json')):
            raise ValueError('Prior/current reference values changed: ' + cid)
        a = bool(prior[cid]['raw_comparison']['correct'])
        b = bool(current[cid]['raw_comparison']['correct'])
        deltas.append(int(b) - int(a))
        rows.append({'case_id': cid, 'previous_correct': a, 'current_correct': b,
                     'change': 'gain' if b and not a else 'loss' if a and not b else 'unchanged'})
    gains = [r['case_id'] for r in rows if r['change'] == 'gain']
    losses = [r['case_id'] for r in rows if r['change'] == 'loss']
    comparison = {'previous_matches': sum(r['previous_correct'] for r in rows),
        'current_matches': sum(r['current_correct'] for r in rows), 'cases': 35,
        'gains': gains, 'losses': losses,
        'paired_difference_percentage_points': 100 * sum(deltas) / 35,
        'case_bootstrap_95_interval': cluster_interval(deltas),
        'exact_paired_p': exact_p(len(gains), len(losses)), 'cases_detail': rows,
        'questions_references_and_reference_values_unchanged': True}
    judge_crosscheck={verdict:{'reference_matches':sum(bool(r['raw_comparison']['correct']) for r in current.values()
                           if (r.get('answer_checks') or {}).get('result_judge_verdict')==verdict),
                         'cases':sum((r.get('answer_checks') or {}).get('result_judge_verdict')==verdict for r in current.values())}
                     for verdict in sorted({str((r.get('answer_checks') or {}).get('result_judge_verdict')) for r in current.values()})}
    write(test / 'previous-current-comparison.json', comparison)
    write(out / 'summary.json', {'benchmark': bench, 'test_vs_previous_current': comparison,
        'judge_reference_crosscheck':judge_crosscheck,
        'test_additional_metrics': current_test})
    body = section('Measured reference agreement', table(
        ['Evaluation', 'Previous application', 'New application', 'Difference'], [
            ['Fresh paired benchmark: strict full-reference agreement',
             f"{bench['arms']['baseline']['raw_matches']}/90 ({bench['arms']['baseline']['raw_rate_pct']:.2f}%)",
             f"{bench['arms']['current']['raw_matches']}/90 ({bench['arms']['current']['raw_rate_pct']:.2f}%)",
             pre(bench['effect'])],
            ['Previously exposed test set: joint-verified question-essence agreement',
             f"{comparison['previous_matches']}/35 ({100*comparison['previous_matches']/35:.2f}%)",
             f"{comparison['current_matches']}/35 ({100*comparison['current_matches']/35:.2f}%)",
             f"{comparison['paired_difference_percentage_points']:+.2f} percentage points"],
        ]))
    body += section('How to read these results',
        'Benchmark and test use different established grading contracts and denominators; their percentages are not interchangeable. '
        'The benchmark freshly executes both previous-current and latest frozen applications on common current metadata. '
        'The test comparison uses the previous completed test outputs and new outputs, with identical question/reference SQL and '
        'rechecked reference values. Neither cohort is pristine unseen data. These scores measure reference agreement, not '
        'business-owner approval. Reference-definition conflicts remain visible; no goldens, exceptions or mismatches were tuned.')
    body += section('Test changes and uncertainty', pre(comparison))
    body += section('Actual answer checks', pre(current_test.get('answer_checks', {}))
        +detail('Judge approval versus frozen reference agreement',judge_crosscheck))
    if (test / 'answer-check-diagnostics.json').exists():
        actual=read(test / 'answer-check-diagnostics.json')
        body+=section('Coverage of enforceable requirements',
            pre({k:v for k,v in actual.items() if k!='cases'})
            +'<p><a href="../post-requirements-test-2026-10-25/answer-check-diagnostics.json">Per-case definitions, bindings and unresolved requirements</a></p>')
    body += section('Verification and traces',
        '<p><a href="../post-requirements-benchmark-2026-10-25/index.html">All 180 benchmark outcomes, prompts and SQL</a></p>'
        '<p><a href="../post-requirements-test-2026-10-25/index.html">All 35 test outcomes, reference SQL and generated SQL</a></p>'
        '<p><a href="../post-requirements-protocol-2026-10-25.json">Measurement protocol</a></p>'
        '<p><a href="summary.json">Combined machine-readable results</a></p>')
    body += section('Limits',
        'Live production graphs/services, tenant models, metadata and Oracle were used. Authenticated HTTP/UI and the full '
        'permission matrix were not exercised. Normal model-usage accounting occurred, but feedback/history inserts were disabled. '
        'The scheduling amendment increased paired workers and the test ran concurrently; latency is shared-load operational '
        'evidence. A judge score is not accuracy, and unresolved reviews are retained. Statistical uncertainty must be read '
        'with case overlap, reference conflicts and repeated prior exposure in mind.')
    (out / 'index.html').write_bytes(document('Latest-code benchmark and test results',
        '25 October 2026 · Frozen code/configuration · No test-driven application tuning', body).encode('utf-8'))
    print(json.dumps({'benchmark_complete': True, 'test': {k: v for k, v in comparison.items() if k != 'cases_detail'}}, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--artifacts', default='../artifacts')
    main(Path(parser.parse_args().artifacts).resolve())
