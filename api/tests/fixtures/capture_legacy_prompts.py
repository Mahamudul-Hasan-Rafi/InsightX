"""
tests/fixtures/capture_legacy_prompts.py
─────────────────────────────────────────
Snapshot the CURRENT (pre-refactor) output of `build_sql_prompt` so the
layout refactor can be proved byte-identical for the `legacy` layout.

    cd api && python -m tests.fixtures.capture_legacy_prompts

Run this ONCE, BEFORE the refactor, and commit the generated JSON. Re-running
it after the refactor would defeat its only purpose: it would capture whatever
the new code produces and the test would then compare new against new.

The fixture deliberately varies the blocks that the refactor moves — history,
retry text, datasource rules, dialect syntax — across all five model templates,
because each template interleaves them with DIFFERENT separators ("\\n" here,
"\\n\\n" there). A generic join would reproduce none of them, which is exactly
the regression this guards against.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.modules.nl_query import context_builder

OUT = Path(__file__).resolve().parent / "legacy_prompts.json"

# Every model family build_sql_prompt branches on, plus the generic fallback.
# "openai/gpt-oss-120b" is what this deployment actually resolves to and it
# matches no branch, so it exercises the GENERIC path that is live today.
_MODELS = [
    "sqlcoder:15b",
    "codellama:13b",
    "llama3.1:8b",
    "qwen3-coder:30b",
    "openai/gpt-oss-120b",
]

_SCHEMA = 'CREATE TABLE ORBHRM."PYEMPMAS" (\n  "PYEMPCDE" VARCHAR2(6)  -- code\n);\n'
_JOINS = [
    {"from_table": "PYEMPMAS", "from_column": "PYDIVCDE",
     "to_table": "PYCODMAS", "to_column": "PYSOFCDE",
     "join_condition": "ORBHRM.PYCODMAS.PYHDRCDE || ORBHRM.PYCODMAS.PYSOFCDE "
                       "= ORBHRM.PYEMPMAS.PYDIVCDE AND ORBHRM.PYCODMAS.PYCOMCDE = '999'"},
]

# Each case toggles the optional blocks independently. The names describe what
# is PRESENT, so a failing test says which combination broke.
_CASES = {
    "bare": dict(join_paths=[], conversation_history="",
                 dialect_syntax="", dialect_rules=""),
    "joins_only": dict(join_paths=_JOINS, conversation_history="",
                       dialect_syntax="", dialect_rules=""),
    "dialect_both": dict(join_paths=_JOINS, conversation_history="",
                         dialect_syntax="  - ORBHRM identifiers are UPPERCASE.",
                         dialect_rules="HEADCOUNT\nFilter PYSTATUS = 'ST001'."),
    "history": dict(join_paths=_JOINS, conversation_history="User: how many?\nAssistant: 164",
                    dialect_syntax="  - ORBHRM identifiers are UPPERCASE.",
                    dialect_rules="HEADCOUNT\nFilter PYSTATUS = 'ST001'."),
    # The measure-hint path (task_focus) only fires for this question shape.
    "task_focus": dict(join_paths=_JOINS, conversation_history="",
                       dialect_syntax="", dialect_rules="",
                       question="Who took the most leave in 2023?"),
}


def main() -> int:
    snapshot: dict[str, str] = {}
    for model in _MODELS:
        for name, kw in _CASES.items():
            kw = dict(kw)
            question = kw.pop("question", "How many employees are there?")
            snapshot[f"{model}|{name}"] = context_builder.build_sql_prompt(
                question=question,
                schema_name="ORBHRM",
                schema_context=_SCHEMA,
                sql_model=model,
                engine="oracle",
                **kw,
            )
    OUT.write_text(json.dumps(snapshot, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"captured {len(snapshot)} prompts -> {OUT}")
    print(f"total chars: {sum(len(v) for v in snapshot.values()):,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
