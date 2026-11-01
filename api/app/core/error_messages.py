"""
app/core/error_messages.py
──────────────────────────
Turn an exception (or an already-stringified error) into ONE short sentence a
user can read.

Why this exists
───────────────
The OpenAI SDK — which every OpenRouter call goes through — formats a non-2xx
response as

    Error code: 403 - {'error': {'message': 'Key limit exceeded (total limit).
    Manage it using https://openrouter.ai/workspaces/default/keys/<hash> ...',
    'code': 403, 'metadata': {'limit_source': ..., 'remedy_hint': ...}}}

and `str(exc)` of that went straight to the chat transcript, the SSE stream
of AI annotation generation, and the persisted chat_messages.error_message.
Users saw a Python dict repr, the provider's internal key hash and a URL that
overflowed every container it landed in.

What it does
────────────
* Provider errors (OpenAI SDK / OpenRouter, Ollama) → a plain lead sentence
  chosen by HTTP status, plus the provider's own message with any sentence
  carrying a URL removed (that is where key hashes and account links live).
  "Key limit exceeded (total limit)." survives; the management link does not.
* Text that already IS a stringified provider error (it was stored or
  re-wrapped before reaching us) is parsed back the same way.
* Anything else is returned unchanged apart from whitespace — a database
  error ("ORA-00942 …") is already a meaningful message and is not ours to
  rewrite.

The frontend mirrors this parser in web/lib/utils/error.utils.ts as a safety
net for rows persisted before this module existed and for REST error paths
that interpolate `{exc}` into an HTTPException detail. Keep the two in step.

Pure functions, no provider imports — the duck-typed attribute checks below
work for the real SDK classes and for test fakes alike.
"""

from __future__ import annotations

import ast
import re
from typing import Any, Iterator

# A user-facing message longer than this is a dump, not a message.
_MAX_CHARS = 400

# Wrappers (LangChain, LangGraph) chain the original provider error as
# __cause__/__context__; a few levels are plenty (same bound as
# provider_errors.py).
_CHAIN_LIMIT = 6

# "Error code: 403 - {...}" — the OpenAI SDK's str() of an APIStatusError.
# DOTALL because a provider message may contain newlines. The dict part is
# optional and need not be closed: a persisted copy may have been cut short.
_SDK_ERROR_RE = re.compile(r"Error code:\s*(\d{3})\s*-\s*(\{.*)?", re.DOTALL)

# Fallback when the dict repr does not survive ast.literal_eval (e.g. it was
# truncated by a column limit): pull out the first 'message': '...' value.
# Handles both quote styles Python's repr may pick.
_MESSAGE_FIELD_RE = re.compile(r"""['"]message['"]\s*:\s*(['"])((?:\\.|(?!\1).)*)\1""", re.DOTALL)
# Last resort for a dump cut off INSIDE the message string: take what is there.
_MESSAGE_OPEN_RE = re.compile(r"""['"]message['"]\s*:\s*['"]([^'"]+)""")

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

# Lead sentence per HTTP status. Written for the person in the chat, not for
# an operator — the operator has the full exception in the server log.
_STATUS_LEADS: dict[int, str] = {
    400: "The AI model provider rejected the request.",
    401: "The AI model provider rejected the configured API key.",
    402: "The AI model provider account has run out of credits.",
    403: "The AI model provider refused the request.",
    404: "The configured AI model was not found at the provider.",
    408: "The AI model provider timed out.",
    413: "The request was too large for the AI model.",
    429: "The AI model provider is rate-limiting requests. Please try again shortly.",
}
_SERVER_ERROR_LEAD = "The AI model provider is temporarily unavailable. Please try again shortly."
_GENERIC_LEAD = "The AI model provider returned an error."

# Statuses an end user cannot fix by retrying — only an admin changing the
# model configuration (key, credits, model id) can.
_ADMIN_FIXABLE = frozenset({401, 402, 403, 404})
_ADMIN_HINT = "Ask an administrator to check the model configuration in Settings."


def _exception_chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(seen) < _CHAIN_LIMIT:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _as_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _message_from_body(body: Any) -> str | None:
    """The provider's message from a parsed error body, whichever nesting it uses."""
    if isinstance(body, dict):
        # OpenAI SDK usually hands us the inner {'message': ...} already, but a
        # raw response body still has the outer {'error': {...}} wrapper.
        inner = body.get("error")
        if isinstance(inner, dict):
            return _message_from_body(inner)
        if isinstance(inner, str) and inner.strip():
            return inner
        msg = body.get("message")
        if isinstance(msg, str) and msg.strip():
            return msg
    return None


def _clean_provider_message(msg: str) -> str:
    """
    Drop every sentence that carries a URL — on OpenRouter that is where the
    account link and key hash live — and collapse whitespace. If every
    sentence had a URL, keep the text with the URLs cut out instead of
    returning nothing.
    """
    text = " ".join(msg.split())
    kept = [s for s in _SENTENCE_SPLIT_RE.split(text) if not _URL_RE.search(s)]
    cleaned = " ".join(kept).strip() or " ".join(_URL_RE.sub("", text).split())
    return cleaned


def _compose(status: int | None, provider_msg: str | None) -> str:
    """Lead sentence for the status + the cleaned provider detail (+ admin hint)."""
    if status is not None and status >= 500:
        lead = _SERVER_ERROR_LEAD
    else:
        lead = _STATUS_LEADS.get(status or 0, _GENERIC_LEAD)

    parts = [lead]
    detail = _clean_provider_message(provider_msg) if provider_msg else ""
    if detail:
        parts.append(detail if detail.endswith((".", "!", "?")) else detail + ".")
    if status in _ADMIN_FIXABLE:
        parts.append(_ADMIN_HINT)
    return _truncate(" ".join(parts))


def _truncate(text: str) -> str:
    return text if len(text) <= _MAX_CHARS else text[: _MAX_CHARS - 1].rstrip() + "…"


def _from_exception(exc: BaseException) -> str | None:
    """A composed message when the exception chain holds a provider error, else None."""
    for e in _exception_chain(exc):
        status = _as_int(getattr(e, "status_code", None)) or _as_int(
            getattr(getattr(e, "response", None), "status_code", None)
        )
        # OpenAI SDK APIStatusError: `.body` is the parsed error object.
        body_msg = _message_from_body(getattr(e, "body", None))
        if body_msg is not None:
            return _compose(status, body_msg)
        # Ollama ResponseError: `.error` is the server's message string.
        ollama_msg = getattr(e, "error", None)
        if isinstance(ollama_msg, str) and ollama_msg.strip() and status is not None:
            return _compose(status, ollama_msg)
    return None


def _from_text(text: str) -> str | None:
    """A composed message when `text` embeds a stringified SDK error, else None."""
    match = _SDK_ERROR_RE.search(text)
    if not match:
        return None
    status = _as_int(match.group(1))
    dump = match.group(2) or ""
    provider_msg: str | None = None
    try:
        provider_msg = _message_from_body(ast.literal_eval(dump))
    except (ValueError, SyntaxError, MemoryError, RecursionError, TypeError):
        provider_msg = None
    if provider_msg is None:
        field = _MESSAGE_FIELD_RE.search(dump)
        if field:
            provider_msg = field.group(2)
        else:
            partial = _MESSAGE_OPEN_RE.search(dump)
            provider_msg = partial.group(1) if partial else None
    return _compose(status, provider_msg)


def user_facing_error(error: BaseException | str | None, default: str = "The request failed.") -> str:
    """
    One readable sentence for `error`. Never raises, never returns "".

    Use this wherever an exception's text is about to reach a user — a socket
    `error` event, an SSE `error` event, or a persisted chat error. Keep
    logging the raw exception separately; this is a presentation helper.
    """
    try:
        if error is None:
            return default
        if isinstance(error, BaseException):
            composed = _from_exception(error)
            if composed:
                return composed
            text = str(error)
        else:
            text = str(error)
        composed = _from_text(text)
        if composed:
            return composed
        # Not a provider error: the text is already the message (a database
        # error, a validation error). Left as-is so multi-line detail keeps
        # its line breaks.
        return text.strip() or default
    except Exception:  # a presentation helper must never mask the real error
        return default
