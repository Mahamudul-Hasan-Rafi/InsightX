"""
api/app/modules/nl_query/schemas.py
────────────────────────────────────
Pydantic request and response models for M3 — NL-to-SQL.
"""

import re
from typing import Any, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator, model_validator

_ORACLE_IDENTIFIER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,29}$")


def _validate_schema_name(value: str) -> str:
    """Validate a schema/owner name against Oracle's safe identifier rules."""
    if not isinstance(value, str):
        raise TypeError("schema_name must be a string.")

    value = value.strip()
    if not value:
        raise ValueError("schema_name must not be empty.")

    if not _ORACLE_IDENTIFIER_RE.fullmatch(value):
        raise ValueError(
            "schema_name must be a valid Oracle identifier: "
            "letters, digits, _, $, or # only; it must start with a letter."
        )

    return value


# ──────────────────────────────────────────────────────────────────────────────
# Requests
# ──────────────────────────────────────────────────────────────────────────────

class NLQueryRequest(BaseModel):
    """
    Combined generate + execute request.
    The most common case: user asks a question and wants results immediately.
    """
    schema_name: str = Field(..., min_length=1, max_length=30, description="Target schema/owner name.")
    question:    str = Field(..., min_length=3, description="Natural language question about the data.")

    @field_validator("schema_name")
    @classmethod
    def validate_schema_name(cls, value: str) -> str:
        return _validate_schema_name(value)

    model_config = {
        "json_schema_extra": {
            "example": {
                "schema_name": "banking",
                "question":    "What were the top 5 branches by loan disbursements last month?"
            }
        }
    }


class GenerateSQLRequest(BaseModel):
    """
    Generate SQL only (no execution).  Used for the SQL preview step.
    """
    schema_name: str = Field(..., min_length=1, max_length=30)
    question:    str = Field(..., min_length=3)

    @field_validator("schema_name")
    @classmethod
    def validate_schema_name(cls, value: str) -> str:
        return _validate_schema_name(value)


class ExecuteSQLRequest(BaseModel):
    """
    Execute a previously generated (and optionally user-edited) SQL.
    """
    query_id: str = Field(..., description="ID from the prior /generate call.")
    sql:      str = Field(..., min_length=10, description="SQL to execute (may be user-edited).")


class IndexSchemaRequest(BaseModel):
    """
    Trigger embedding indexing for a schema.
    """
    schema_name: str = Field(..., min_length=1, max_length=30)
    # Re-embed every table even if its document is unchanged. Indexing is
    # incremental by default; this is the escape hatch for the case where the
    # stored vectors are suspect rather than the documents (an embedding model
    # change, a partially-failed run), which no document comparison can see.
    force: bool = False

    @field_validator("schema_name")
    @classmethod
    def validate_schema_name(cls, value: str) -> str:
        return _validate_schema_name(value)


class ColumnRetrievalRequest(BaseModel):
    """Read-only experimental retrieval; grants/tenant are server-derived."""
    schema_name: str = Field(min_length=1, max_length=30)
    question: str = Field(min_length=1, max_length=10000)
    top_k: int = Field(default=20, ge=1, le=100)
    include_details: bool = False
    model_config = {"extra": "forbid"}
    _schema_valid = field_validator("schema_name")(_validate_schema_name)


FeedbackReason = Literal[
    "wrong_numbers", "wrong_records", "wrong_period", "misunderstood",
    "wrong_visual", "error_or_slow", "other",
]   # mirrors app/db/models/nl_query.py FEEDBACK_REASONS (test-enforced)


class FeedbackRequest(BaseModel):
    """
    Record whether a query result was correct and, for a thumbs-down, why.

    `reasons` and `comment` are optional, so an older client sending only
    `is_correct` keeps working. They are refused on a thumbs-UP: "correct,
    because the numbers were wrong" is a contradiction, not a rating.
    """
    is_correct: bool = Field(..., description="True = result was correct, False = incorrect.")
    reasons: list[FeedbackReason] = Field(
        default_factory=list, max_length=7,
        description="Why the result was wrong (thumbs-down only); several may apply.",
    )
    comment: Optional[str] = Field(
        default=None, max_length=1000,
        description="Optional free text: what the answer should have been.",
    )

    @model_validator(mode="after")
    def _reasons_only_for_thumbs_down(self) -> "FeedbackRequest":
        # Normalise first: duplicate codes collapse (order kept) and a blank
        # comment means no comment, so "   " can never count as a diagnostic.
        self.reasons = list(dict.fromkeys(self.reasons))
        self.comment = (self.comment or "").strip() or None
        if self.is_correct and (self.reasons or self.comment):
            raise ValueError("reasons and comment can only accompany a thumbs-down (is_correct=false).")
        return self


# ──────────────────────────────────────────────────────────────────────────────
# Responses
# ──────────────────────────────────────────────────────────────────────────────

class NLQueryResponse(BaseModel):
    """
    Full pipeline response: SQL + results + narrative.
    """
    query_id:    str
    question:    str
    sql:         str
    columns:     List[str]
    rows:        List[List[Any]]
    row_count:   int
    exec_ms:     int
    narrative:   str
    tables_used: List[str]
    model_used:  Optional[str] = None
    visualization: Optional[dict] = None   # envelope per VISUALIZATION_SPEC.md
    # Set only for a `@schema-exploration` question: the validated structured
    # answer (nl_query/schema_exploration/schemas.py). `sql` is "" and
    # `rows` is [] on such a turn — no query runs.
    schema_exploration: Optional[dict] = None


class GenerateSQLResponse(BaseModel):
    """
    SQL generation-only response (no execution).
    """
    query_id:    str
    sql:         str
    tables_used: List[str]
    model_used:  Optional[str] = None
    warning:     Optional[str] = None  # set if SQL validation had issues


class ExecuteSQLResponse(BaseModel):
    """
    SQL execution-only response.
    """
    query_id:  str
    sql:       str
    columns:   List[str]
    rows:      List[List[Any]]
    row_count: int
    exec_ms:   int
    narrative: str
    visualization: Optional[dict] = None   # envelope per VISUALIZATION_SPEC.md


class IndexSchemaResponse(BaseModel):
    """
    Response from the schema indexing operation.
    """
    datasource_id:  str
    schema_name:    str
    indexed_tables: int
    column_index: dict | None = None
    # US 116892 — embedding rows removed because their table is no longer
    # indexable (soft-deleted by schema-drift reconciliation, or its
    # annotations were deleted). Surfaced so a reindex that CLEANED UP is
    # distinguishable from one that merely found nothing new.
    evicted_tables: int = 0
    # Incremental indexing. `indexed_tables` is how much of the schema is
    # queryable AFTER this run; these two say what the run actually did.
    # A healthy no-op looks like indexed_tables=39, reembedded_tables=0.
    # Additive with defaults, so older clients are unaffected.
    reembedded_tables: int = 0
    skipped_unchanged: int = 0
    age_graph:      str   # "ok (N edges)" | "skipped (...)" | error message


class HistoryItem(BaseModel):
    id:              str
    question:        str
    generated_sql:   Optional[str]
    executed_sql:    Optional[str]
    tables_selected: List[str]
    model_used:      Optional[str]
    row_count:       Optional[int]
    exec_ms:         Optional[int]
    is_correct:      Optional[bool]
    error_message:   Optional[str]
    created_at:      Optional[str]


class HistoryResponse(BaseModel):
    items: List[HistoryItem]
    count: int


class SuggestedQuestion(BaseModel):
    id:       str
    question: str


class SuggestedQuestionsResponse(BaseModel):
    items: List[SuggestedQuestion]


class OllamaHealthResponse(BaseModel):
    ollama_reachable:   bool
    available_models:   List[str]
    sql_model:          str
    embed_model:        str
    narrative_model:    str
    sql_model_ready:    bool
    embed_model_ready:  bool
