"""
tests/test_degenerate_narrative.py
───────────────────────────────────
The narrative must never be a word that means nothing.

MEASURED, running the real pipeline end to end: the message "no I meant April
2023" was routed correctly (sql_query / correction, via the verifier), generated
correct SQL, and executed it against Oracle — and the narrative model returned the
literal four-character string "null". The user's screen said:

    null

WHY THE EXISTING GUARD MISSED IT
────────────────────────────────
result_analyzer already had `if not narrative: raise ValueError(...)`, which
catches "" and nothing else, plus a try/except around the whole call. Neither
fires here: the call SUCCEEDED and returned four characters. A model returning
garbage is not an exception, so the check has to be on the CONTENT.

This is the same shape as several other defects found this week — a guard that
tests whether something FAILED rather than whether the result is USABLE.

THE BIAS
────────
Rejecting a valid-but-terse narrative costs the user a generic fallback sentence.
Accepting a degenerate one puts the word `null` on their screen. So the length
rule is deliberately narrow: it fires only when the text is BOTH shorter than 20
characters AND fewer than three words.
"""
from __future__ import annotations

import inspect

import pytest

from app.modules.nl_query.agent.nodes import result_analyzer
from app.modules.nl_query.agent.nodes.result_analyzer import is_degenerate_narrative


# ── the measured failure ────────────────────────────────────────────────────

def test_the_literal_string_null_is_rejected():
    """The exact value observed reaching a user's screen."""
    assert is_degenerate_narrative("null") is True


@pytest.mark.parametrize("text", [
    "null", "NULL", "Null", "null.", '"null"', "'null'", " null ",
    "none", "None", "nil", "undefined", "n/a", "N/A", "na", "nan",
    "true", "false", "error", "empty", "no data", "no result", "no results",
])
def test_null_ish_tokens_are_rejected(text):
    assert is_degenerate_narrative(text) is True


@pytest.mark.parametrize("text", [
    "{}", "[]", "()", '{"narrative": ""}', "[1, 2, 3]",
])
def test_bare_json_is_rejected(text):
    """The prompt says 'no JSON'. When the model answers in JSON anyway, that is
    the wrong format rather than a summary."""
    assert is_degenerate_narrative(text) is True


@pytest.mark.parametrize("text", [
    "", "   ", "\n\t ", "...", "-", "--", "3", "1.0", "42",
])
def test_empty_punctuation_and_bare_numbers_are_rejected(text):
    assert is_degenerate_narrative(text) is True


# ── what must survive ───────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "The query returned a single row with holiday_count = 3.",
    "total_employees: 511 across the master table.",
    "There were three holidays in March 2023.",
    "Accounts Division has the most employees at 64.",
    "No rows matched the filter for April 2023.",
    "**511** employees are recorded in the master table.",
])
def test_real_narratives_are_accepted(text):
    assert is_degenerate_narrative(text) is False


def test_a_short_but_real_sentence_survives():
    """
    Three words is the boundary. "No holidays found." is terse and legitimate;
    rejecting it would replace a true statement with a vaguer one.
    """
    assert is_degenerate_narrative("No holidays found.") is False


def test_none_input_does_not_raise():
    assert is_degenerate_narrative(None) is True


# ── wiring ──────────────────────────────────────────────────────────────────

def test_the_node_checks_content_not_just_emptiness():
    """
    The bug was a guard that only asked whether the call failed. Assert the
    content check is the one actually wired in, so a future edit cannot quietly
    restore `if not narrative`.
    """
    src = inspect.getsource(result_analyzer.result_analyzer_node)
    assert "is_degenerate_narrative(narrative)" in src
    assert "if not narrative:" not in src


def test_the_fallback_states_a_scalar_value():
    """
    This path now fires for degenerate output as well as for errors, so it is
    seen far more often than before. "Query returned 1 rows." is a poor reply to
    a counting question when the answer is sitting in the single cell.
    """
    src = inspect.getsource(result_analyzer.result_analyzer_node)
    tail = src[src.index("except Exception as exc"):]
    assert "row_count == 1" in tail and "len(columns) == 1" in tail
    assert 'f"{columns[0]}: {value}"' in tail


def test_the_degenerate_path_still_returns_a_narrative():
    """
    The narrative is non-critical by design: a bad one must degrade to a usable
    sentence, never to an exception that fails the whole turn after the SQL has
    already run successfully.
    """
    src = inspect.getsource(result_analyzer.result_analyzer_node)
    tail = src[src.index("except Exception as exc"):]
    # `fallback` feeds `narrative` prefixed with caveat_text (ORBHRM Phase C1
    # — see test_data_quality_caveats.py), not a bare one-line return — the
    # literal checked here is the combined shape, not main's original.
    assert '"narrative": caveat_text + fallback' in tail
