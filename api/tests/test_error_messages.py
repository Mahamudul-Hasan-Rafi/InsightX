"""
tests/test_error_messages.py — app/core/error_messages.user_facing_error.

Pins the one real-world case that motivated the module (an OpenRouter key-limit
403 shown raw in the chat transcript and the annotation page) plus the rule
that non-provider errors pass through untouched. Fakes stand in for the SDK
exception classes — the helper duck-types `.status_code` / `.body` / `.error`.
"""

from __future__ import annotations

from app.core.error_messages import user_facing_error

# The exact text a user saw (key hash shortened).
_RAW_403 = (
    "Error code: 403 - {'error': {'message': 'Key limit exceeded (total limit). "
    "Manage it using https://openrouter.ai/workspaces/default/keys/f9a236f8550 "
    "$30.18 of $30.00 used; does not reset.', 'code': 403, 'metadata': "
    "{'limit_source': 'openrouter_key_limit', 'remedy_hint': \"Raise or remove this "
    "API key's usage limit at https://openrouter.ai/settings/keys, or use a key "
    "without a limit.\", 'scope': 'key_limit', 'limit_usd': 30, "
    "'spend_usd': 30.181242925, 'resets_at': None}}}"
)


class _FakeAPIStatusError(Exception):
    """Shape of openai.APIStatusError: str() is the SDK's dump, .body the inner dict."""

    def __init__(self, status_code: int, body: dict):
        super().__init__(f"Error code: {status_code} - {body}")
        self.status_code = status_code
        self.body = body


class _FakeOllamaError(Exception):
    def __init__(self, error: str, status_code: int):
        super().__init__(error)
        self.error = error
        self.status_code = status_code


def _assert_clean(msg: str) -> None:
    assert "http" not in msg
    assert "{" not in msg and "Error code" not in msg
    assert "f9a236f8550" not in msg


def test_stringified_openrouter_403_becomes_one_sentence():
    msg = user_facing_error(_RAW_403)
    _assert_clean(msg)
    assert "Key limit exceeded (total limit)." in msg
    assert "administrator" in msg  # 403 is not fixable by retrying


def test_sdk_exception_uses_body_message():
    exc = _FakeAPIStatusError(403, {"message": "Key limit exceeded (total limit). "
                                               "Manage it using https://x.y/keys/abc", "code": 403})
    msg = user_facing_error(exc)
    _assert_clean(msg)
    assert msg.startswith("The AI model provider refused the request.")


def test_wrapped_exception_found_through_cause_chain():
    inner = _FakeAPIStatusError(429, {"message": "Rate limit exceeded"})
    try:
        try:
            raise inner
        except Exception as e:
            raise RuntimeError("graph node failed") from e
    except RuntimeError as outer:
        msg = user_facing_error(outer)
    assert "rate-limiting" in msg and "Rate limit exceeded." in msg
    assert "administrator" not in msg  # transient — retrying is the remedy


def test_server_error_and_ollama_shape():
    assert "temporarily unavailable" in user_facing_error(_FakeAPIStatusError(502, {"message": "Bad gateway"}))
    msg = user_facing_error(_FakeOllamaError('model "x" not found', 404))
    assert "not found at the provider" in msg


def test_truncated_dump_still_yields_message():
    # A column-limit cut leaves an unparseable dict; the regex fallback recovers the message.
    msg = user_facing_error(_RAW_403[:140])
    _assert_clean(msg)
    assert msg.startswith("The AI model provider refused the request.")
    assert "Key limit exceeded (total limit)." in msg


def test_non_provider_errors_pass_through():
    assert user_facing_error(ValueError("ORA-00942: table or view does not exist")) == \
        "ORA-00942: table or view does not exist"
    assert user_facing_error("Query timed out after 150s.") == "Query timed out after 150s."
    assert user_facing_error(None) == "The request failed."
    assert user_facing_error(Exception("")) == "The request failed."
