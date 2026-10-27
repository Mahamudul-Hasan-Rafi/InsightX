"""Verify captured audit evidence and rendered links without making live calls."""
from __future__ import annotations

import argparse
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
from urllib.parse import unquote, urlsplit


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key == 'href' and value:
                self.links.append(value)


def verify(root: Path) -> dict:
    manifest = json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    failures, attempts, message_count, checks = [], [], 0, 0
    for path in sorted(root.glob('E*/attempt-*/attempt.json')):
        record = json.loads(path.read_text(encoding='utf-8'))
        events = [json.loads(line) for line in (path.parent/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        completed_nodes = {e.get('node') for e in events if e['event']=='node_end'}
        if record.get('completed') and not {'sql_executor','result_analyzer'} <= completed_nodes:
            failures.append(f'{path.relative_to(root)}: completion missing terminal node evidence')
        generation = [e for e in events if e['event']=='chat_request' and e.get('node')=='sql_generator']
        for i, event in enumerate(generation, 1):
            for b, batch in enumerate(event['messages'], 1):
                if record['settings'].get('sql_prompt_layout')=='context_v3' and [m['role'] for m in batch] != ['system','user']:
                    failures.append(f'{path.relative_to(root)}: wrong generation roles')
                for n, message in enumerate(batch, 1):
                    value = message['content']
                    if not isinstance(value,str):
                        continue
                    text = path.parent/f'generation-{i:02d}-batch-{b:02d}-message-{n:02d}.txt'
                    if not text.exists() or text.read_bytes()!=value.encode('utf-8'):
                        failures.append(f'{text.relative_to(root)}: message byte mismatch')
                    message_count += 1
        attempts.append({'report':record['report_id'],'attempt':record['attempt'],
                         'completed':record.get('completed'), 'generations':len(generation)})
    for page in sorted(root.glob('*.html')):
        parser=Links();parser.feed(page.read_text(encoding='utf-8'))
        for link in parser.links:
            parts=urlsplit(link)
            if parts.scheme or parts.netloc or not parts.path:
                continue
            checks+=1
            target=(page.parent/unquote(parts.path)).resolve()
            if not target.is_relative_to(root) or not target.exists():
                failures.append(f'{page.name}: broken/outside evidence link {link}')
    repo=Path(__file__).resolve().parents[2]
    changed=[name for name,digest in manifest['source_hashes'].items()
             if not (repo/name).exists() or hashlib.sha256((repo/name).read_bytes()).hexdigest()!=digest]
    source={'comparison':'Capture-start manifest versus current working tree; later report/test/config edits are listed, never hidden.',
            'changed_files':changed,'application_changed_files':[n for n in changed if n.startswith('api/app/')]}
    (root/'source-verification.json').write_text(json.dumps(source,indent=2),encoding='utf-8')
    result={'attempts':attempts,'exact_generation_messages_checked':message_count,
            'local_links_checked':checks,'failures':failures,
            'scope':'Offline structural, link and exact-message verification; no browser visual QA or correctness adjudication.'}
    (root/'verification.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--out',required=True)
    args=ap.parse_args(); result=verify(Path(args.out).resolve())
    print(json.dumps(result,indent=2))
    if result['failures']:
        raise SystemExit(1)


if __name__=='__main__':
    main()
