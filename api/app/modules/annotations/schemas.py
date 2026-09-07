# api/app/modules/annotations/schemas.py

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

RelationshipType = Literal["many-to-one", "one-to-one", "many-to-many"]

# Data-classification levels for a column. Mirrors the CHECK constraint on
# ColumnAnnotation.sensitivity_tag in app/db/models/annotation.py — keep the
# two in sync if this list ever changes.
SensitivityTag = Literal["public", "internal", "confidential", "restricted"]


class ColumnAnnotationItem(BaseModel):
    column_name: str
    annotation:  Optional[str] = None
    # PII / sensitivity governance fields (US 111857 extension). Optional on
    # the way IN (an update that only touches the description doesn't have
    # to resend them) but always populated on the way OUT — see
    # get_table_annotations()/put_table_annotations() in service.py, which
    # always serialise a concrete bool + Optional[str] for every column.
    pii_flag:        Optional[bool]           = False
    sensitivity_tag: Optional[SensitivityTag] = None
    # Schema deviation tracking (US 116892) — response-only, same "optional
    # in, always populated out" convention as the governance fields above.
    # put_table_annotations() never reads these from an incoming payload —
    # they're owned exclusively by the deviation detector/reconcile flow.
    data_type:        Optional[str]      = None
    last_verified_at: Optional[datetime] = None
    needs_review:     Optional[bool]     = False
    is_stale:         Optional[bool]     = False


class TableAnnotationPutPayload(BaseModel):
    description: Optional[str] = None
    annotations: list[ColumnAnnotationItem]


class GenerateAnnotationsRequest(BaseModel):
    """Body for POST /annotations/generate — AI-generate a table's annotations."""
    datasource_id: str
    schema_name:   str  = Field(..., min_length=1, max_length=255)
    table_name:    str  = Field(..., min_length=1, max_length=255)
    overwrite:     bool = False
    # When set, scopes generation to exactly this one column (the per-row
    # "regenerate" icon) instead of the whole table — always regenerates it
    # (the click itself is the overwrite signal) and never touches the table
    # description or any other column.
    column_name:   Optional[str] = Field(default=None, max_length=255)


class RelationshipCreatePayload(BaseModel):
    from_table:        str = Field(min_length=1)
    from_column:       str = Field(min_length=1)
    to_table:          str = Field(min_length=1)
    to_column:         str = Field(min_length=1)
    relationship_type: RelationshipType


class TableAnnotationResponse(BaseModel):
    datasource_id:      str
    schema_name:        str
    table_name:         str
    description:        Optional[str]
    column_annotations: list[ColumnAnnotationItem]
    # Schema deviation tracking (US 116892).
    needs_review: bool = False
    is_stale:     bool = False


# ─────────────────────────────────────────────────────────────────────────────
# Data Deviation Detection (US 116892)
# ─────────────────────────────────────────────────────────────────────────────

DeviationType = Literal["new_table", "dropped_table", "new_column", "dropped_column", "type_changed"]


class DeviationItem(BaseModel):
    deviation_type: DeviationType
    table_name:     str
    column_name:    Optional[str] = None
    old_type:       Optional[str] = None
    new_type:       Optional[str] = None


class DeviationReport(BaseModel):
    datasource_id:   str
    schema_name:     str
    new_tables:      list[DeviationItem] = Field(default_factory=list)
    dropped_tables:  list[DeviationItem] = Field(default_factory=list)
    new_columns:     list[DeviationItem] = Field(default_factory=list)
    dropped_columns: list[DeviationItem] = Field(default_factory=list)
    type_changed:    list[DeviationItem] = Field(default_factory=list)
    total_count:     int = 0


class DriftSummaryTable(BaseModel):
    """Per-table drift flags, for the Data Source page's table grid."""
    table_name:                str
    needs_review:              bool = False
    is_stale:                  bool = False
    stale_column_count:        int  = 0
    needs_review_column_count: int  = 0
    # Distinct from needs_review — a stub table/no description yet, not a
    # confirmed schema change requiring re-verification. See
    # service.py::get_schema_drift_summary for the exact derivation.
    is_undocumented:           bool = False


class DriftSummaryResponse(BaseModel):
    datasource_id: str
    schema_name:   str
    tables:        list[DriftSummaryTable] = Field(default_factory=list)
    # Tables with anything pending — drives the page-level "schema drift
    # detected" banner without the frontend re-deriving the rule.
    drift_table_count: int = 0


class ReconcileResponse(BaseModel):
    datasource_id: str
    schema_name:   str
    # The exact deviations just re-detected and applied — NOT necessarily
    # identical to whatever the caller last previewed via /detect-deviations,
    # since reconcile always re-scans fresh before applying.
    applied: DeviationReport
    new_tables_created:           int = 0
    dropped_tables_marked_stale:  int = 0
    new_columns_applied:          int = 0
    dropped_columns_marked_stale: int = 0
    type_changes_applied:         int = 0
    total_applied:                int = 0


class MarkReviewedPayload(BaseModel):
    """
    Clear pending "needs review" flags without opening every table.

    Until this existed the ONLY way to clear a flag was to open a table and
    press "Save annotations" (service.py's two clear sites), which is
    unworkable for the 485-flag flood the pre-baseline detector produced.
    """
    # None / omitted = every table in the schema. A non-empty list scopes the
    # clear to exactly those tables, so one endpoint serves both the
    # schema-wide button and a per-row "Mark reviewed" action.
    table_names:    Optional[list[str]] = None
    # Also clear table_annotations.needs_review. Default True because the
    # pending-review predicate ORs the table flag with the column count
    # (service.py::get_schema_drift_summary), so clearing only columns would
    # leave rows listed with no visible reason and no way to dismiss them.
    include_tables: bool = True


class MarkReviewedResponse(BaseModel):
    datasource_id:   str
    schema_name:     str
    tables_cleared:  int = 0
    columns_cleared: int = 0
    # Tables actually targeted after the per-table read-grant filter, so a
    # restricted reviewer can see their request was narrowed rather than
    # silently under-applied.
    tables_targeted: int = 0


class RelationshipResponse(BaseModel):
    id:                str
    datasource_id:     str
    schema_name:       str
    from_table:        str
    from_column:       str
    to_table:          str
    to_column:         str
    relationship_type: str
    is_discovered:     bool
    created_at:        str
    updated_at:        str


class RelationshipListResponse(BaseModel):
    datasource_id: str
    schema_name:   str
    relationships: list[RelationshipResponse]
    count:         int

