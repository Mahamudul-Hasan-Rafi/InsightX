"""
tests/test_export_only_heuristic.py
────────────────────────────────────
"Is this message asking to export a result we already have, or is it a new
question that happens to mention an export?"

WHERE THIS RUNS
───────────────
In production the decision is an LLM call (`_classify_export_only`); this
heuristic is the FALLBACK when that call fails, times out or returns something
unparseable. eval/intent_runner deliberately uses the heuristic instead of the
LLM so replays are reproducible — which is how the gap below surfaced, and also
why a failure here is a degraded-path failure rather than an everyday one.

THE BUG (intent gold C045)
──────────────────────────
"download that as csv" returned export_only=False, so a pure export request was
treated as a fresh question. The cause was a plain omission: "csv" was absent
from the filler set while pdf / excel / xlsx / xls / spreadsheet / workbook were
all present. "send" was missing on the same footing, with give / get / make /
create / generate / export / download / save already there.

THE BIAS IS THE POINT
─────────────────────
The heuristic is deliberately biased toward False. A false True silently reuses a
possibly-unrelated earlier result — a wrong answer with no error. A false False
costs one redundant but correct SQL re-run. So the negative cases below matter
more than the positive ones, and any future addition to the filler set has to
leave them untouched.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.agent.nodes.export_detector import (
    _REFERENCE_FILLER_WORDS,
    _heuristic_export_only,
    detect_export_format,
)


@pytest.mark.parametrize("q", [
    "download that as csv",          # C045
    "send me a pdf of that",
    "make that a csv",
    "that as csv",
    "email me that as excel",
    "attach that as a csv file",
    "save that as a document",
    "give me both formats",          # named as a true case in the LLM prompt
    "export that to excel",
    "save that as excel",
    "now export that as excel",
    "generate a pdf of this",
    "download it",
])
def test_a_pure_export_request_is_recognised(q):
    assert _heuristic_export_only(q) is True


@pytest.mark.parametrize("q", [
    "gender wise account opening ratio and then generate a report",
    "show total loans by branch as a pdf",
    "district wise account count, make it an excel file",
    "List each division name with the number of employees and give me a pdf report",
    "export all employees to excel",
    "send me the late arrivals by division as csv",
    "how many employees joined in 2023?",
    "show me leave balances and email it as a csv",
])
def test_a_new_question_carrying_an_export_is_not_export_only(q):
    """
    These must stay False. Each leaves a real metric or dimension word behind
    after filler stripping, which is exactly the signal the heuristic is built
    on — and a false True here reuses an unrelated result silently.
    """
    assert _heuristic_export_only(q) is False


def test_every_format_word_the_detector_knows_is_also_filler():
    """
    The invariant the C045 bug broke: if detect_export_format() recognises a
    format name, that name carries no metric meaning and must not keep a message
    out of the export-only path. csv was recognised as a format and NOT listed as
    filler, which is precisely the asymmetry that produced the bug.
    """
    for word, _fmt in (("pdf", "pdf"), ("excel", "excel"), ("xlsx", "excel"),
                       ("csv", "csv"), ("spreadsheet", "excel")):
        assert detect_export_format(f"export that as {word}"), word
        assert word in _REFERENCE_FILLER_WORDS, (
            f"{word!r} is a recognised export format but not a filler word"
        )


def test_short_words_are_ignored_so_they_need_no_entry():
    """Words of 2 characters or fewer are dropped before the check, which is why
    "as", "of" and "me" need no entry and adding them would be noise."""
    assert _heuristic_export_only("as of me it") is True
