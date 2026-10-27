"""Paired live intent prompt-format replay without changing production prompts.

Run from api/: .venv/Scripts/python.exe -m eval.intent_prompt_ab --case C001 --case C004
The same reviewed case is replayed through each format in rotating order. No SQL
or chat history is written; only model calls and ignored local scorecards occur.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import yaml

from eval import intent_runner
from app.modules.nl_query.intent import classifier, history, prompts
from app.modules.nl_query.intent.contract import PROMPT_VERSION


FORMATS = ("baseline", "markdown_xml", "markdown_json", "markdown_yaml")
HEADINGS = ("ROUTE", "ANSWERING THE ASSISTANT'S OWN QUESTION", "NAMED RECORDS",
            "DATA FOLLOW-UPS", "RESULT METADATA", "DETAIL ANSWERS", "RELATION",
            "OTHER FIELDS", "EXAMPLES", "Rules")


def markdown_policy(original: str, *, context_format: str) -> str:
    """Change section markup, not classification definitions or examples."""
    lines = []
    for line in original.splitlines():
        if any(line.startswith(name + (" " if name != "Rules" else ":"))
               or line == name + ":" for name in HEADINGS):
            lines.append("## " + line)
        else:
            lines.append(line)
    rendered = "\n".join(lines)
    if context_format != "xml":
        rendered = rendered.replace("Read the tagged input", "Read the structured input")
        rendered = rendered.replace('<previous_result available="true">',
                                    '`previous_result.available` is true')
        rendered = re.sub(
            r"<(previous_route|outcome)>([^<]+)</\1>",
            lambda match: f"`{match.group(1)}={match.group(2)}`",
            rendered,
        )
        for tag in ("conversation_history", "current_turn", "previous_result",
                    "attached_glossary_terms", "previous_route", "outcome"):
            rendered = rendered.replace(f"<{tag}>", f"`{tag}`")
            rendered = rendered.replace(f"</{tag}>", "")
    return rendered


def _structured_context(xml_text: str) -> dict:
    """Decode the existing clipped/escaped context; keep values and order."""
    root = ET.fromstring(f"<root>{xml_text}</root>")
    prior = root.find("conversation_history")
    result = root.find("previous_result")
    current = root.find("current_turn")
    glossary = root.find("attached_glossary_terms")
    assert prior is not None and result is not None and current is not None
    return {
        "conversation_history": [
            {child.tag: child.text or "" for child in turn}
            for turn in prior.findall("turn")
        ],
        "previous_result": {
            "available": result.get("available") == "true",
            **({"row_count": int(result.get("row_count", "0")),
                "columns": result.findtext("columns", default="")}
               if result.get("available") == "true" else {}),
        },
        **({"attached_glossary_terms": glossary.text or ""} if glossary is not None else {}),
        "current_turn": {"user": current.findtext("user", default="")},
    }


def context_as(question: str, messages, previous_result, glossary_terms=(),
               max_turns=3, user_chars=300, summary_chars=200, *, output_format: str) -> str:
    xml_text = history.build_classifier_input(
        question=question, messages=messages, previous_result=previous_result,
        glossary_terms=glossary_terms, max_turns=max_turns,
        user_chars=user_chars, summary_chars=summary_chars,
    )
    if output_format == "xml":
        return xml_text
    value = _structured_context(xml_text)
    if output_format == "json":
        return json.dumps(value, ensure_ascii=False, indent=2)
    return yaml.safe_dump(value, allow_unicode=True, sort_keys=False, width=120)


async def run_case(case: dict, name: str, tenant: str, db) -> dict:
    old_light = classifier.LIGHTWEIGHT_SYSTEM_PROMPT
    old_verifier = classifier.VERIFIER_SYSTEM_PROMPT
    old_context = classifier.build_classifier_input
    fmt = "xml" if name in ("baseline", "markdown_xml") else name.rsplit("_", 1)[1]
    if name != "baseline":
        classifier.LIGHTWEIGHT_SYSTEM_PROMPT = markdown_policy(prompts.LIGHTWEIGHT_SYSTEM_PROMPT, context_format=fmt)
        classifier.VERIFIER_SYSTEM_PROMPT = markdown_policy(prompts.VERIFIER_SYSTEM_PROMPT, context_format=fmt)
        classifier.build_classifier_input = lambda **kwargs: context_as(**kwargs, output_format=fmt)
    try:
        record = await intent_runner.replay(case, variant="structured", tenant_id=tenant, db=db)
        record["format"] = name
        return record
    finally:
        classifier.LIGHTWEIGHT_SYSTEM_PROMPT = old_light
        classifier.VERIFIER_SYSTEM_PROMPT = old_verifier
        classifier.build_classifier_input = old_context


async def amain(args) -> int:
    from app.core.config import settings
    from app.db.session import AsyncSessionLocal

    if args.intent_model:
        settings.intent_model = args.intent_model
    if args.cloud_intent:
        settings.intent_prefer_local = False

    cases = intent_runner.load_cases(Path(args.dataset))
    if args.case:
        wanted = set(args.case)
        cases = [case for case in cases if case["id"] in wanted]
        missing = wanted - {case["id"] for case in cases}
        if missing:
            raise ValueError(f"Unknown case IDs: {', '.join(sorted(missing))}")
    if not cases:
        raise ValueError("No cases selected")
    formats = args.format or list(FORMATS)
    records = []
    started = time.perf_counter()
    async with AsyncSessionLocal() as db:
        for index, case in enumerate(cases):
            # Rotate order so a warmed provider or transient outage does not
            # always advantage the same format. Calls remain sequential because
            # the in-process prompt swap is intentionally isolated per call.
            order = formats[index % len(formats):] + formats[:index % len(formats)]
            for name in order:
                record = await run_case(case, name, args.tenant, db)
                records.append(record)
                print(f"{case['id']} {name}: {record['predicted'].get('route', '-')}/"
                      f"{record['predicted'].get('relation', '-')} "
                      f"valid={record['valid']} {record['latency_ms']}ms", flush=True)

    scores = {name: intent_runner.score([r for r in records if r["format"] == name])
              for name in formats}
    metadata = {
        "ran_at": datetime.now(timezone.utc).isoformat(),
        "dataset": str(args.dataset), "case_ids": [case["id"] for case in cases],
        "tenant": args.tenant, "model": settings.intent_model,
        "intent_prefer_local": settings.intent_prefer_local,
        "prompt_version": PROMPT_VERSION, "formats": formats,
        "prompt_sha256": {
            name: hashlib.sha256((
                prompts.LIGHTWEIGHT_SYSTEM_PROMPT if name == "baseline" else
                markdown_policy(prompts.LIGHTWEIGHT_SYSTEM_PROMPT,
                                context_format="xml" if name == "markdown_xml" else name.rsplit("_", 1)[1])
            ).encode()).hexdigest() for name in formats
        },
        "elapsed_seconds": round(time.perf_counter() - started, 1),
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"meta": metadata, "scores": scores, "records": records},
                                 indent=2, ensure_ascii=False), encoding="utf-8")
    for name, score in scores.items():
        print(f"{name}: route={score['route_accuracy']:.1%} relation="
              f"{score['relation_accuracy']:.1%} valid={score['valid_output_rate']:.1%} "
              f"p50={score['latency_ms']['p50']:.0f}ms")
    print(f"Written: {output}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", default=str(intent_runner.DEFAULT_DATASET))
    parser.add_argument("--tenant", default="InsightX")
    parser.add_argument("--intent-model", help="Override only the intent model for this evaluation process")
    parser.add_argument("--cloud-intent", action="store_true",
                        help="Resolve the overridden intent model through the tenant cloud provider")
    parser.add_argument("--case", action="append")
    parser.add_argument("--format", action="append", choices=FORMATS)
    parser.add_argument("--output", default=str(intent_runner.RESULTS_DIR / "intent_prompt_ab.json"))
    return asyncio.run(amain(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
