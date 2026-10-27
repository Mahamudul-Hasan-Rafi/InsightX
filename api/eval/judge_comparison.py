"""Replay captured judge inputs against Qwen; no SQL generation or execution.

The original judge's response is retained beside the second model's real review.
Inputs, including prior-review context, stay byte-identical. This measures review
agreement on development evidence, not correctness or unbiasedness.
"""
import argparse
import asyncio
import json
from pathlib import Path
import re
import time

from langchain_core.messages import HumanMessage, SystemMessage

from app.core.config import settings
from app.core.llm_factory import get_chat
from app.db.session import AsyncSessionLocal, engine
from app.modules.nl_query.agent.nodes.result_judge import Judgement
from eval.context_benchmark import TENANT, now, sha, write


async def replay(source, out):
    if (out / 'summary.json').exists() or (out / 'manifest.json').exists():
        raise ValueError('Choose a new output folder; retained reviews are immutable.')
    out.mkdir(parents=True, exist_ok=True)
    model = settings.result_judge_model_override
    if not model:
        raise ValueError('Set a separate RESULT_JUDGE_MODEL_OVERRIDE first.')
    write(out / 'manifest.json', {
        'at': now(), 'model_override': model, 'source': str(source),
        'boundary': 'Real factory/model replay of saved governed samples; no target SQL execution.',
        'threshold': settings.result_judge_threshold,
        'timeout_seconds': settings.result_judge_timeout_seconds,
    })
    results = []
    try:
        for path in sorted(source.glob('H*/attempt-*/events.jsonl')):
            events = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
            responses = {e['call_id']: e for e in events if e['event'] in ('chat_response', 'chat_error')}
            requests = [e for e in events if e['event'] == 'chat_request' and e.get('node') == 'result_judge']
            for index, original in enumerate(requests, 1):
                name = f'{path.parent.parent.name}-review-{index:02d}'
                target = out / name
                target.mkdir()
                write(target / 'original-request.json', original)
                write(target / 'original-response.json', responses.get(original['call_id']))
                assert len(original['messages']) == 1
                batch = original['messages'][0]
                payload = json.loads(batch[-1]['content'])
                assert len(payload['result']['rows']) <= 20
                request = {'model': model, 'messages': original['messages'],
                           'format': Judgement.model_json_schema()}
                write(target / 'request.json', request)
                record = {'case_review': name, 'source_model': original.get('model'),
                          'question': payload['question'], 'model': model,
                          'source_events_sha256': sha(path.read_bytes()),
                          'input_sha256': sha(json.dumps(original['messages'], ensure_ascii=False).encode()),
                          'sample_rows': len(payload['result']['rows'])}
                prior = responses.get(original['call_id']) or {}
                if prior.get('outputs'):
                    record['source_review'] = json.loads(re.sub(r'^```(?:json)?\s*|\s*```$', '', prior['outputs'][0].strip()))
                started = time.perf_counter()
                try:
                    async with AsyncSessionLocal() as db:
                        async with asyncio.timeout(settings.result_judge_timeout_seconds):
                            llm = await get_chat(purpose='sql', tenant_id=TENANT, db=db,
                                model_override=model, temperature=0,
                                timeout_seconds=settings.result_judge_timeout_seconds,
                                num_predict=settings.result_judge_max_tokens,
                                format=Judgement.model_json_schema(), extra_kwargs={'max_retries': 0})
                            # Retain exact system/user content, including the historical clock.
                            messages = [(SystemMessage if m['role'] == 'system' else HumanMessage)(content=m['content']) for m in batch]
                            response = await llm.ainvoke(messages)
                    write(target / 'response.json', {'content': response.content,
                        'response_metadata': response.response_metadata,
                        'usage_metadata': response.usage_metadata})
                    content = response.content
                    if not isinstance(content, str) or len(content) > 16000:
                        raise ValueError('Invalid judge output')
                    review = Judgement.model_validate_json(re.sub(r'^```(?:json)?\s*|\s*```$', '', content.strip()))
                    if review.score < settings.result_judge_threshold and not review.issues:
                        raise ValueError('Low score without supported issues')
                    record.update(review=review.model_dump(), verdict='accepted' if review.score >= settings.result_judge_threshold else 'would_request_revision')
                except Exception as exc:
                    # No blind replay or preferred-score substitution on unavailable reviews.
                    record.update(verdict='unavailable', error_type=type(exc).__name__)
                record['elapsed_ms'] = round((time.perf_counter() - started) * 1000)
                write(target / 'summary.json', record)
                results.append(record)
                write(out / 'summary.json', results)
                print(name, record['verdict'], (record.get('review') or {}).get('score'), flush=True)
    finally:
        await engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    asyncio.run(replay(Path(args.source).resolve(), Path(args.out).resolve()))
