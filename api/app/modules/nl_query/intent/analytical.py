"""Cheap analytical labels after a SQL request has been made standalone.

These labels drive legacy presentation/narrative consumers, not SQL routing.
The SQL generator still reads the full effective question.
"""
from __future__ import annotations

import re


_PATTERNS = (
    ("anomaly", re.compile(r"\b(?:anomal\w*|outlier\w*|unusual|irregular|suspicious)\b", re.I)),
    ("trend", re.compile(r"\b(?:trend\w*|monthly|weekly|daily|over time|year.over.year|yoy)\b", re.I)),
    ("comparison", re.compile(r"\b(?:compar\w*|versus|vs\.?|difference between)\b", re.I)),
    ("aggregation", re.compile(r"\b(?:how many|count\w*|total\w*|average|avg|sum|distribution|breakdown|most|least|per)\b", re.I)),
)

_LEGACY = {
    "anomaly": "anomaly_detection", "trend": "trend_analysis",
    "comparison": "comparison", "aggregation": "aggregation", "retrieval": "data_retrieval",
}


def analytical_label(question: str) -> tuple[list[str], str]:
    """Return a conservative legacy label; never decide route or SQL semantics."""
    for operation, pattern in _PATTERNS:
        if pattern.search(question):
            return [operation], _LEGACY[operation]
    return ["retrieval"], _LEGACY["retrieval"]
