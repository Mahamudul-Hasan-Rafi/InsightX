"""
app/modules/query_rules/schemas.py
──────────────────────────────────
Request/response models for /api/v1/query-rules.

Create runs the shared validator (rendering.validate_rule_fields) as a model
validator, so a malformed create is a normal FastAPI 422 before the route
runs. PATCH is presence-aware (only `model_fields_set` is applied), so its
consistency check — e.g. scope flipped to 'tables' without sending triggers —
can only be judged after merging with the stored row; the service does that
with the SAME validator. Trigger EXISTENCE needs the database and is checked
in the service for both.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

from app.modules.query_rules.rendering import QueryRuleInvalid, validate_rule_fields

RuleScope = Literal["always", "tables"]


class QueryRuleCreate(BaseModel):
    title: str
    rule_text: str
    example_sql: Optional[str] = None
    scope: RuleScope = "always"
    trigger_tables: Optional[list[str]] = None
    # Tables the rule's conditions need (2026-10-18) — appended to the
    # selection when the rule applies. Both scopes; at most 8.
    required_tables: Optional[list[str]] = None
    enabled: bool = True
    priority: int = 100

    @model_validator(mode="after")
    def _validate(self) -> "QueryRuleCreate":
        # QueryRuleInvalid is a ValueError, which pydantic turns into a 422.
        clean = validate_rule_fields(self.model_dump())
        for key, value in clean.items():
            setattr(self, key, value)
        return self


class QueryRuleUpdate(BaseModel):
    """Every field optional; only the fields actually sent are applied."""
    title: Optional[str] = None
    rule_text: Optional[str] = None
    example_sql: Optional[str] = None
    scope: Optional[RuleScope] = None
    trigger_tables: Optional[list[str]] = None
    required_tables: Optional[list[str]] = None
    enabled: Optional[bool] = None
    priority: Optional[int] = None


class QueryRuleResponse(BaseModel):
    id: str
    datasource_id: str
    schema_name: str
    title: str
    rule_text: str
    example_sql: Optional[str] = None
    scope: RuleScope
    trigger_tables: list[str] = Field(default_factory=list)
    required_tables: list[str] = Field(default_factory=list)
    enabled: bool
    priority: int
    # Rendered length of this rule — what it costs against the budget.
    chars: int
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class QueryRuleListResponse(BaseModel):
    rules: list[QueryRuleResponse]
    # settings.query_rules_max_chars — the per-prompt character budget.
    budget_chars: int
    # Characters of the ENABLED 'always' rules: they reach every prompt, so
    # they are the part of the budget that is always spent. The tab's meter.
    always_chars: int
    # The scope's current tables (hierarchical_retrieval.current_tables) —
    # the only names the trigger validator accepts, so the tab offers exactly
    # these rather than every live table (some of which would be rejected).
    trigger_table_options: list[str]


class QueryRulePreviewRequest(BaseModel):
    # Accepted for debugging context only; preview performs NO table selection
    # — the caller supplies the tables, exactly as table_selector would.
    question: Optional[str] = None
    selected_tables: list[str] = Field(default_factory=list)


class AppliedRule(BaseModel):
    id: str
    title: str
    required_tables: list[str] = Field(default_factory=list)


class QueryRulePreviewResponse(BaseModel):
    applied: list[AppliedRule]
    dropped: list[AppliedRule]
    # The exact block the SQL prompt (and the critic) would receive.
    block: str
    chars: int
    budget_chars: int
    # Tables the applied rules' required_tables would add to the selection
    # (curated list — no permission filtering in a preview).
    rule_required_tables: list[str] = Field(default_factory=list)


__all__ = [
    "QueryRuleCreate", "QueryRuleUpdate", "QueryRuleResponse", "QueryRuleListResponse",
    "QueryRulePreviewRequest", "QueryRulePreviewResponse", "AppliedRule", "QueryRuleInvalid",
]
