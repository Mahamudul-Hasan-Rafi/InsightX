"""Offline readable evidence for separate-model judge probes."""
import argparse
from html import escape
import json
from pathlib import Path
import re

from eval.context_audit_report import document, section, table, pre, detail, message_reader
from eval.context_benchmark import read, write, now


def main(root):
    overview = []
    exact_messages = 0
    samples = 0

    def messages(batch, directory, prefix):
        nonlocal exact_messages
        rendered = message_reader(batch, directory, prefix)
        old = directory.parent.name + '/' + directory.name + '/'
        new = directory.relative_to(root).as_posix() + '/'
        for item in read(directory / f'{prefix}-display-map.json'):
            content = batch[item['batch'] - 1][item['message'] - 1]['content']
            assert (directory / item['file']).read_bytes() == content.encode('utf-8')
            exact_messages += 1
        return rendered.replace('href="' + old, 'href="' + new)

    for phase in ('replay', 'full-contract-replay'):
        for path in sorted((root / phase).glob('*/summary.json')):
            record = read(path)
            directory = path.parent
            request = read(directory / 'request.json')
            original = read(directory / 'original-request.json')
            assert request['messages'] == original['messages']
            payload = json.loads(request['messages'][-1][-1]['content'])
            assert len(payload['result']['rows']) <= 20
            samples += 1
            page = phase + '-' + directory.name + '.html'
            body = section('Actual comparison', pre(record))
            body += section('Exact shared system/user messages', messages(request['messages'], directory, 'review'))
            body += section('Original SQL-model response', detail('Actual response', read(directory / 'original-response.json')))
            if (directory / 'response.json').exists():
                body += section('Actual Qwen response', pre(read(directory / 'response.json')))
            body += section('Output schema used for Qwen', pre(request['format']))
            (root / page).write_bytes(document(directory.name + ' · ' + phase,
                'Frozen-input model replay; no SQL execution. Schema versions differ between phases.', body).encode('utf-8'))
            overview.append([phase, f'<a href="{page}">{directory.name}</a>',
                (record.get('source_review') or {}).get('score'),
                (record.get('review') or {}).get('score'), record['verdict'], '', ''])

    for phase in ('live', 'full-contract-live'):
        for path in sorted((root / phase).glob('H*/attempt-*/summary.json')):
            result = read(path)
            directory = path.parent
            events = [json.loads(s) for s in (directory / 'events.jsonl').read_text(encoding='utf-8').splitlines()]
            responses = {e['call_id']: e for e in events if e['event'] in ('chat_response', 'chat_error')}
            page = phase + '-' + result['case_id'] + '.html'
            body = section('Actual graph outcome', pre(result))
            body += section('Chronology', table(['Node', 'Event', 'Duration ms'], [
                (e.get('node', ''), e['event'], e.get('duration_ms', ''))
                for e in events if e['event'] in ('node_start', 'node_end', 'node_error')]))
            for n, event in enumerate([e for e in events if e['event'] == 'chat_request'], 1):
                body += section(f'Call {n}: {event.get("node")} · {event.get("model")}',
                    messages(event['messages'], directory, f'call-{n:02d}')
                    + detail('Actual response', responses.get(event['call_id'])))
                if event.get('node') == 'result_judge':
                    assert len(json.loads(event['messages'][-1][-1]['content'])['result']['rows']) <= 20
                    samples += 1
            rel = directory.relative_to(root).as_posix()
            body += section('Raw evidence', f'<a href="{rel}/events.jsonl">Events</a> · <a href="{rel}/state.json">State</a>')
            (root / page).write_bytes(document(result['case_id'] + ' · ' + phase,
                'Real graph/models/Oracle; iterative development evidence, not accuracy.', body).encode('utf-8'))
            overview.append([phase, f'<a href="{page}">{result["case_id"]}</a>', '',
                result.get('judge_score'), result.get('judge_verdict'), result.get('judge_retries'), result.get('row_count')])

    body = section('Interpretation',
        'Qwen reviews the SQL model output as a separate model. Different models can still share errors or introduce new ones; '
        'these scores do not establish correctness or reduced bias. The first phase allowed omitted findings and Qwen returned bare scores. '
        'The corrected contract requires issues plus at least one evidence limitation. Both phases and all unavailable outcomes remain visible. '
        'Replay preserves actual system/user bytes and samples; its stricter schema is disclosed. Prior-review context is retained, '
        'so a second review is not an independent blind judgment. Live runs also regenerate SQL and are not paired accuracy tests. '
        'The local judge override was restored after experimentation; Qwen remains selectable. Complete-contract live cases '
        'all completed with unresolved-review warnings after one judge revision. See the SQL-text assessment for concrete false objections.')
    body += section('All outcomes', table(['Phase', 'Example/review', 'Original score', 'Qwen score', 'Verdict', 'Revisions', 'Rows'], overview))
    body += section('Evidence', '<a href="catalog-models.json">Verified model catalog entry</a> · <a href="tests.log">Relevant tests</a> · <a href="review-assessment.json">SQL-text checks of false findings</a>')
    (root / 'index.html').write_bytes(document('Separate Qwen judge validation',
        'Original test-set grades remain unchanged.', body).encode('utf-8'))
    links = 0
    for page in root.glob('*.html'):
        for href in re.findall(r'href="([^"]+)"', page.read_text(encoding='utf-8')):
            assert (root / href).is_file(), href
            links += 1
    write(root / 'verification.json', {'at': now(), 'outcomes': len(overview),
        'exact_messages_verified': exact_messages, 'judge_samples_max_20': samples,
        'local_links_verified': links})
    print(json.dumps(read(root / 'verification.json'), indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', required=True)
    main(Path(parser.parse_args().out).resolve())
