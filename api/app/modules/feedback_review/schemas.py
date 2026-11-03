"""
app/modules/feedback_review/schemas.py
──────────────────────────────────────
Request / response models for the thumbs-down review queue.

Limits mirror what each destination store accepts:
  diagnostic     -> m3_known_mistakes.issue (the prompt shows the first 400
                    characters of a diagnostic, so 2000 is ample)
  corrected_sql  -> nl_query_examples.example_sql (the critic's bad_sql cap)
"""

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator

# Mirrors FEEDBACK_REVIEW_STATUSES in app/db/models/nl_query.py.
ReviewAction = Literal["known_mistake", "query_rule", "dismissed"]
# Which part of the queue to list.
ReviewFilter = Literal["pending", "reviewed", "all"]


class FeedbackItem(BaseModel):
    """One thumbs-down as the reviewer sees it."""
    query_id: str
    created_at: Optional[datetime] = None
    user_id: Optional[str] = None
    question: str
    sql: Optional[str] = None                 # executed SQL, else generated
    row_count: Optional[int] = None
    error_message: Optional[str] = None
    reasons: list[str] = Field(default_factory=list)
    comment: Optional[str] = None
    feedback_at: Optional[datetime] = None
    # Review state (NULL review_status = still pending).
    review_status: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    review_note: Optional[str] = None
    review_refs: Optional[dict[str, Any]] = None


class FeedbackListResponse(BaseModel):
    items: list[FeedbackItem]
    pending_count: int
    # settings.reviewed_feedback_in_prompts_enabled — whether resolved known
    # mistakes and corrected examples currently reach SQL prompts, so the
    # reviewer is told the truth about what a decision does today.
    in_prompts: bool = False


class ResolveRequest(BaseModel):
    """
    known_mistake  `diagnostic` required — WHAT was wrong, in the curator's
                   words; optional `corrected_sql` becomes a reviewed example.
    query_rule     `query_rule_id` required — a rule already created through
                   the Query Rules API (its editor validates trigger tables).
    dismissed      optional `note` only.
    """
    action: ReviewAction
    diagnostic: Optional[str] = Field(default=None, max_length=2000)
    corrected_sql: Optional[str] = Field(default=None, max_length=8000)
    query_rule_id: Optional[str] = None
    note: Optional[str] = Field(default=None, max_length=1000)
    # The corrected SQL is checked for values tied to this one question (a
    # person's name, an employee number); the first save is refused with the
    # list, and the curator re-sends with this set to keep them on purpose.
    allow_specific_values: bool = False

    @model_validator(mode="after")
    def _fields_match_action(self) -> "ResolveRequest":
        # Blank text is no text.
        self.diagnostic = (self.diagnostic or "").strip() or None
        self.corrected_sql = (self.corrected_sql or "").strip() or None
        self.note = (self.note or "").strip() or None
        if self.action == "known_mistake" and not self.diagnostic:
            raise ValueError("A known mistake needs a diagnostic: what was wrong with the SQL.")
        if self.action == "query_rule" and not self.query_rule_id:
            raise ValueError("Create the query rule first, then resolve with its id.")
        if self.action != "known_mistake" and (self.diagnostic or self.corrected_sql):
            raise ValueError("A diagnostic or corrected SQL only belongs to a known mistake.")
        return self
