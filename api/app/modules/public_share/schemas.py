"""
app/modules/public_share/schemas.py

M6 — Export Insight (Feature 107130). Response model for the UNAUTHENTICATED
share/embed surface.

The single shape is defined in app/modules/insights/schemas.py alongside the
rest of the insight contract — re-exported here rather than duplicated so
there is exactly one definition of what an anonymous viewer receives.
Splitting them would make it far too easy to widen one copy without noticing
the other is the one actually serving public traffic.
"""
from __future__ import annotations

from app.modules.insights.schemas import PublicInsightView

__all__ = ["PublicInsightView"]
