"""Explicit displayed-row requests retain saved-result scope.

Ordinary follow-ups restore context and query the datasource. Exports and
charts are handled separately and retain their existing reuse behavior.
"""
from __future__ import annotations

import re

_DISPLAYED_SCOPE = re.compile(
    r"\b(?:among|out\s+of)\s+(?:only\s+)?(?:these|those)\b|"
    r"\b(?:from|in|within|among|of|over|using|out\s+of)\s+(?:only\s+)?"
    r"(?:(?:these|those|the\s+(?:displayed|shown|returned|previous|above))\s+"
    r"(?:\w+\s+){0,2}(?:rows|results|records|employees|divisions|accounts)|"
    r"(?:that|this|the\s+(?:previous|displayed|shown|above))\s+(?:result|table|list))\b|"
    r"\b(?:these|those)\s+(?:displayed\s+|shown\s+)?(?:rows|results|records)\b|"
    r"\b(?:result|rows|records)\s+(?:shown|displayed|returned)\b|"
    r"\b(?:how\s+many|number\s+of)\s+(?:rows|records|results)\s+"
    r"(?:did\s+(?:that|it|the\s+query)\s+return|(?:were\s+)?(?:returned|shown|displayed))\b",
    re.IGNORECASE,
)


def explicitly_scopes_saved_result(question: str) -> bool:
    return bool(_DISPLAYED_SCOPE.search(question or ""))
