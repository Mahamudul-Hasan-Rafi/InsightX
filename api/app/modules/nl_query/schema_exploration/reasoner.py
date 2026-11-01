"""
schema_exploration/reasoner.py
───────────────────────────────
The ONE language-model call of the pipeline — through the M9 seam
(app.core.llm_factory.get_chat), so whichever provider the tenant configured
for the purpose answers (local Ollama or OpenRouter). The purpose is
`cfg.llm_purpose` (settings.schema_exploration_llm_purpose): "narrative" by
default — a reading-comprehension judgement over metadata, not code
generation — or "sql" to use the tenant's strongest configured model.

Shape, copied from the intent classifier's proven pattern
(intent/classifier.py::run_lightweight): constrained JSON output via
`format=`, tolerant parsing (fences and prose stripped, the `{...}` substring
extracted, Pydantic validation), ONE repair retry that shows the model its
rejected output and the validation error, and a status word that tells the
caller honestly why there is no answer (timeout / unavailable / invalid)
rather than a guessed one.

The model's answer is never trusted as-is: validator.py rebuilds the response
from metadata and keeps only the judgement (which tables, why, which listed
relationships matter). This module therefore returns the raw `LLMOutput` and
nothing else.

One low-effort recovery attempt (2026-11-01). Every "language model was
unavailable" answer recorded from 27 October onward took 60-64 s, so the model
was not down: the call was running out of its 60 s budget. Long multi-table
questions were the ones affected, and the same question usually succeeded when
asked again. Measured on three of those questions, 24 calls per effort on
openai/gpt-oss-120b:

    effort   p50     p90     max      mean reasoning tokens   failed
    medium   18.5s   49.8s   106.4s   880                     1 (token limit)
    low      10.6s   13.0s   14.0s    108                     0

So nearly all the slow tail is reasoning spend. The first attempt is left
exactly as it was, so an answer that works today does not change. Only when it
would otherwise be thrown away does a second attempt run, at low effort, with
its own deadline. "low" has no answer-quality measurement here, which is why it
is the recovery path and not the new default.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import ValidationError

from app.core.llm_factory import get_chat
from app.core.provider_errors import is_transient_provider_error, provider_error_category
from app.modules.nl_query.schema_exploration.config import SchemaExplorationConfig
from app.modules.nl_query.schema_exploration.prompts import (
    EARLIER_QUESTION_BLOCK,
    EXPANSION_NOTE,
    REPAIR_INSTRUCTION,
    SYSTEM_PROMPT,
    USER_TEMPLATE,
)
from app.modules.nl_query.schema_exploration.schemas import LLMOutput, llm_output_json_schema

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)

GetChat = Callable[..., Awaitable[Any]]

# The first attempt's effort: the judgement is a reading task, and medium keeps a
# reasoning model from over-deliberating (OpenRouter only; Ollama ignores it).
_FIRST_EFFORT = "medium"
# The recovery attempt's effort: spends about an eighth of the reasoning tokens
# (see the module docstring), which is what removes the slow tail.
_RECOVERY_EFFORT = "low"


@dataclass
class ReasonResult:
    output:     Optional[LLMOutput]
    # valid | retried_valid | recovered | invalid | timeout | unavailable
    status:     str
    elapsed_ms: int
    error:      str = ""
    # Could a lower-effort attempt plausibly succeed? True for running out of time
    # or tokens and for a transient provider fault. False for a wrong API key or
    # a bad model id, which would only fail again after a longer wait.
    recoverable: bool = False


def parse_output(raw: str) -> tuple[Optional[LLMOutput], str]:
    """(output, '') on success, (None, short_error) otherwise. Tolerates fences and prose."""
    text = _FENCE_RE.sub("", (raw or "").strip()).strip()
    if not text:
        return None, "empty output"
    if not text.startswith("{"):
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None, "no JSON object in output"
        text = text[start:end + 1]
    try:
        output = LLMOutput.model_validate_json(text)
    except ValidationError as exc:
        parts = [
            f"{'.'.join(str(p) for p in e.get('loc', ())) or 'output'}: {e.get('msg', '')}"
            for e in exc.errors()[:3]
        ]
        return None, "; ".join(parts)[:300]
    except ValueError as exc:   # malformed JSON that is not a validation error
        return None, f"invalid JSON: {str(exc)[:120]}"
    # LLMOutput is lenient (every field defaulted), so a reply whose tables carry no
    # usable table_name still validates. Grounding then drops them all
    # and the user is told no table matches, although the model found some
    # (seen on 2 of the 57 calls replayed on 2026-11-01). The repair retry can fix
    # this; nothing later can.
    if output.tables and not any(t.table_name.strip() for t in output.tables):
        return None, "tables[].table_name is missing: name every table in that exact field"
    return output, ""


def _content_text(response: Any) -> str:
    content = getattr(response, "content", "")
    if isinstance(content, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return str(content or "")


async def reason(
    *,
    question: str,
    schema_name: str,
    context_text: str,
    table_count: int,
    tenant_id: str,
    db: Any,
    cfg: SchemaExplorationConfig,
    expansion_round: bool = False,
    previous_question: Optional[str] = None,
    budget_seconds: Optional[float] = None,
    get_chat_fn: GetChat = get_chat,
) -> ReasonResult:
    """
    One reasoning call with one repair retry inside `budget_seconds`, by default
    `cfg.llm_timeout_seconds`. The expansion round passes what is left of it.

    If that attempt runs out of time or tokens, or hits a transient provider
    fault, one more attempt runs at low effort within
    `cfg.llm_recovery_seconds`. The expansion round never does this: the caller
    already holds a valid answer and would only delay it.

    `previous_question` is set on a follow-up turn only; it is shown as
    context so a pronoun in the question can be resolved.
    """
    budget = float(cfg.llm_timeout_seconds) if budget_seconds is None else float(budget_seconds)
    started = time.perf_counter()

    def elapsed() -> int:
        return int((time.perf_counter() - started) * 1000)

    earlier = EARLIER_QUESTION_BLOCK.format(previous=previous_question.strip()) if previous_question else ""
    user = USER_TEMPLATE.format(
        earlier=earlier, question=question, schema_name=schema_name,
        table_count=table_count, context=context_text,
    )
    if expansion_round:
        user = EXPANSION_NOTE + "\n" + user
    messages: list[BaseMessage] = [
        SystemMessage(content=SYSTEM_PROMPT),
        HumanMessage(content=user),
    ]

    async def attempt(effort: str, seconds: float) -> ReasonResult:
        """One call, plus one repair retry of an unreadable reply, inside `seconds`."""
        attempt_started = time.perf_counter()
        try:
            llm = await get_chat_fn(
                purpose=cfg.llm_purpose if cfg.llm_purpose in ("narrative", "sql") else "narrative",
                tenant_id=tenant_id,
                db=db,
                temperature=0.0,
                num_predict=cfg.llm_max_tokens,
                format=llm_output_json_schema(),
                reasoning_effort=effort,
            )
            raw = _content_text(await asyncio.wait_for(llm.ainvoke(messages), timeout=seconds))
            output, error = parse_output(raw)
            if output is not None:
                return ReasonResult(output, "valid", elapsed())

            remaining = seconds - (time.perf_counter() - attempt_started)
            if remaining < 2.0:
                return ReasonResult(None, "invalid", elapsed(), error)
            logger.info("Schema exploration: model output rejected (%s) — one repair retry.", error)
            retry = messages + [
                AIMessage(content=raw[:1200]),
                HumanMessage(content=REPAIR_INSTRUCTION.format(error=error)),
            ]
            raw = _content_text(await asyncio.wait_for(llm.ainvoke(retry), timeout=remaining))
            output, error = parse_output(raw)
            if output is not None:
                return ReasonResult(output, "retried_valid", elapsed())
            return ReasonResult(None, "invalid", elapsed(), error)
        except asyncio.CancelledError:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            return ReasonResult(None, "timeout", elapsed(), "timeout", recoverable=True)
        except Exception as exc:
            # Matched by name so this stays provider-neutral: the OpenAI client
            # raises it when reasoning used the whole token ceiling and no answer
            # was written (measured: 10,192 tokens, no content, after 142 s).
            out_of_tokens = type(exc).__name__ == "LengthFinishReasonError"
            # Class and category only: a provider's message can carry request data
            # (see app/core/provider_errors.py).
            logger.warning("Schema exploration model call failed (%s, %s)",
                           type(exc).__name__, provider_error_category(exc))
            return ReasonResult(None, "unavailable", elapsed(), type(exc).__name__,
                                recoverable=out_of_tokens or is_transient_provider_error(exc))

    result = await attempt(_FIRST_EFFORT, budget)
    if result.output is not None or not result.recoverable:
        return result
    if expansion_round or cfg.llm_recovery_seconds <= 0:
        return result

    logger.warning("Schema exploration: first attempt failed after %d ms (%s) — retrying at %s effort.",
                   result.elapsed_ms, result.status, _RECOVERY_EFFORT)
    recovered = await attempt(_RECOVERY_EFFORT, float(cfg.llm_recovery_seconds))
    if recovered.output is not None:
        recovered.status = "recovered"
    return recovered
