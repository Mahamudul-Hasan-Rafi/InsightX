"""
tests/test_intent_deterministic.py
───────────────────────────────────
Deterministic decisions and clarification text. A false positive here silently
misroutes a real question, so the "must NOT match" cases matter most.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.intent.clarification import (
    AMBIGUOUS_RESPONSE,
    TEMPLATES,
    clarification_text,
    is_usable_question,
)
from app.modules.nl_query.intent.deterministic import deterministic_conversational, is_pure_reference


@pytest.mark.parametrize("msg, kind", [
    ("hello", "greeting"), ("Hi!", "greeting"), ("good morning", "greeting"),
    ("thanks", "acknowledgement"), ("Thank you so much!", "acknowledgement"),
    ("ok", "acknowledgement"), ("got it", "acknowledgement"),
    ("Hello, who are you?", "platform_introduction"),
    ("who are you?", "platform_introduction"),
    ("Hi! What is your name?", "platform_introduction"),
    ("What's your name?", "platform_introduction"),
    ("Hey — introduce yourself.", "platform_introduction"),
    ("Good morning, how can you help me?", "platform_introduction"),
    ("What can you do?", "platform_introduction"),
    ("What can you help me with?", "platform_introduction"),
])
def test_whole_message_greetings_and_acks(msg, kind):
    assert deterministic_conversational(msg) == kind


@pytest.mark.parametrize("msg", [
    "hi, how many loans were disbursed?",
    "thanks, now show deposits by branch",
    "ok show me accounts opened today",
    "hello world table",
    "Hello, who are you? Also show payroll totals.",
    "Who are you and how many employees are there?",
    "What can you do with last month's payroll?",
    "Who is employee 41?",
    "What is your name column used for?",
])
def test_greeting_words_inside_a_real_question_do_not_match(msg):
    assert deterministic_conversational(msg) is None


@pytest.mark.parametrize("msg", ["do the same", "show that again", "same again please", "can you repeat that"])
def test_pure_references(msg):
    assert is_pure_reference(msg) is True


@pytest.mark.parametrize("msg", [
    "same for last year",                 # names a period
    "show accounts opened this month",    # "this" but real content
    "export that to excel",               # names an action handled elsewhere
    "how many applicants?",               # no reference at all
    "",
])
def test_messages_with_content_are_not_pure_references(msg):
    assert is_pure_reference(msg) is False


# ── Clarification text ───────────────────────────────────────────────────────
def test_specific_model_question_is_preferred():
    q = "Do you mean accounts opened, or accounts closed?"
    assert clarification_text(q, "ambiguous") == q


@pytest.mark.parametrize("bad", [
    None, "", "Which?", "No question mark here at all in this sentence",
    "```sql SELECT * FROM x``` which one?", "<script>alert(1)</script> which?",
    "Should I run select name from applicant for you?",
])
def test_unsafe_or_unusable_questions_fall_back_to_templates(bad):
    assert not is_usable_question(bad)
    assert clarification_text(bad, "no_previous_result") == TEMPLATES["no_previous_result"]


def test_unknown_reason_falls_back_to_the_legacy_ambiguous_text():
    assert clarification_text(None, "") == AMBIGUOUS_RESPONSE
    assert clarification_text(None, "nonexistent") == AMBIGUOUS_RESPONSE


def test_legacy_ambiguous_text_is_unchanged():
    """Legacy mode must restore the old behaviour verbatim."""
    assert AMBIGUOUS_RESPONSE.startswith("Your question is a bit unclear for me to generate a database query.")
