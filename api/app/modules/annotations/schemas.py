# api/app/modules/annotations/schemas.py

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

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
    # Columns whose PRIMARY KEY / FOREIGN KEY flags were refreshed from the
    # live schema during this reconcile — see refresh_key_flags().
    key_flags_updated:            int = 0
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


# ─────────────────────────────────────────────────────────────────────────────
# Annotation portability — export / import
# ─────────────────────────────────────────────────────────────────────────────
#
# The envelope a schema's data dictionary travels in. The whole point of these
# models is what they DON'T carry: only human-authored content crosses, never
# machine-derived tracking state.
#
# `last_verified_at` is the one to understand. deviation_detector.
# baselined_table_names() calls it "the ONLY field whose sole writer is
# reconcile_deviations" — it is the drift BASELINE. An import that wrote it
# would manufacture a baseline the target never earned, and the next scan would
# then report every column the file happened to omit as genuine drift. That is
# exactly the incident that once flagged 485 of 494 EKYC columns. Creating rows
# WITHOUT it is the correct neutral outcome: no baseline is created, none is
# destroyed.
#
# `is_stale` / `needs_review` are reconciler-owned and meaningless in another
# environment; `data_type` and the key flags are introspected from the SOURCE
# database and would be wrong about the target; ids, tenant_id and the
# `*_table_annotation_id` soft links are identity, rebuilt on import. Matching
# is on the natural keys the unique constraints already enforce.

ANNOTATION_EXPORT_FORMAT = "insightx.annotations"
ANNOTATION_EXPORT_VERSION = 1

# Versions this server can READ. A file from the future is refused outright
# rather than best-effort parsed — a hypothetical v2 that renamed `annotation`
# to `text` would otherwise import several hundred blank columns and report
# success, which is the one failure mode this feature must not have.
SUPPORTED_IMPORT_VERSIONS = frozenset({1})

# Structural caps — see AnnotationExport._within_structural_limits.
MAX_EXPORT_TABLES = 5_000
MAX_EXPORT_COLUMNS = 200_000
MAX_EXPORT_RELATIONSHIPS = 20_000


# Only these two provenances may cross. `fk_constraint` is deliberately NOT
# importable: such a row would assert a foreign key the target database does not
# have, and the target's next Sync would silently delete it again (that DELETE is
# scoped to discovery_method = 'fk_constraint'), producing a relationship that
# appears and disappears with no visible cause.
ImportableDiscoveryMethod = Literal["manual", "value_overlap_verified"]


class ExportedColumn(BaseModel):
    column_name:     str = Field(min_length=1, max_length=255)
    annotation:      Optional[str] = None
    pii_flag:        bool = False
    # Typed as the Literal, not a bare str, so a hand-edited file with a typo
    # fails at parse with a readable 422 naming the exact JSON path. The DB
    # CHECK would otherwise catch it as an opaque IntegrityError at flush —
    # inside the handler's try, reported as a 502, after a `replace` DELETE has
    # already run in the same transaction.
    sensitivity_tag: Optional[SensitivityTag] = None


class ExportedTable(BaseModel):
    table_name:  str = Field(min_length=1, max_length=255)
    description: Optional[str] = None
    columns:     list[ExportedColumn] = Field(default_factory=list)

    @field_validator("columns")
    @classmethod
    def _no_duplicate_columns(cls, v: list[ExportedColumn]) -> list[ExportedColumn]:
        # Two entries for one column would become two INSERTs violating
        # uq_column_annotation — an IntegrityError at flush, surfaced as a 502.
        # Entirely reachable in a hand-edited file.
        seen: set[str] = set()
        for col in v:
            if col.column_name in seen:
                raise ValueError(f"duplicate column {col.column_name!r}")
            seen.add(col.column_name)
        return v


class ExportedRelationship(BaseModel):
    from_table:        str = Field(min_length=1, max_length=255)
    from_column:       str = Field(min_length=1, max_length=255)
    to_table:          str = Field(min_length=1, max_length=255)
    to_column:         str = Field(min_length=1, max_length=255)
    relationship_type: RelationshipType = "many-to-one"
    # Provenance, preserved verbatim across the move. Not decoration: keeping an
    # imported row's own method is what stops the target's next FK Sync deleting
    # it, since that DELETE is scoped to discovery_method = 'fk_constraint'.
    discovery_method:  ImportableDiscoveryMethod = "manual"


class ExportSource(BaseModel):
    """Where the file came from. Provenance for a human reading it — never used
    to route the import, which always targets the URL's datasource+schema."""
    datasource_name: Optional[str] = None
    engine:          Optional[str] = None
    schema_name:     Optional[str] = None


class ExportCounts(BaseModel):
    tables:        int = 0
    columns:       int = 0
    relationships: int = 0


class AnnotationExport(BaseModel):
    """
    The file itself. Also the INPUT model for import — the same shape both ways
    is what makes "export, then import" a genuine round trip rather than two
    formats that happen to resemble each other.

    Unknown extra keys are ignored (pydantic's default), so a file written by a
    newer server stays readable here as long as the major shape holds. A wrong
    `format`, or a `format_version` from the future, is rejected outright in
    service.parse_annotation_export() rather than half-parsed.
    """
    format:         str = ANNOTATION_EXPORT_FORMAT
    format_version: int = ANNOTATION_EXPORT_VERSION
    exported_at:    Optional[str] = None
    source:         ExportSource = Field(default_factory=ExportSource)
    counts:         ExportCounts = Field(default_factory=ExportCounts)
    tables:         list[ExportedTable] = Field(default_factory=list)
    relationships:  list[ExportedRelationship] = Field(default_factory=list)

    @field_validator("tables")
    @classmethod
    def _no_duplicate_tables(cls, v: list[ExportedTable]) -> list[ExportedTable]:
        seen: set[str] = set()
        for tbl in v:
            if tbl.table_name in seen:
                raise ValueError(f"duplicate table {tbl.table_name!r}")
            seen.add(tbl.table_name)
        return v

    @model_validator(mode="after")
    def _within_structural_limits(self) -> "AnnotationExport":
        """
        A floor against a pathological upload, not a real product limit.

        The byte cap alone is not enough: 5 MB of minimal `{"column_name":"a"}`
        objects is a few hundred thousand rows, and every one becomes an INSERT
        in a single transaction. Measured real scale is 118 tables / 2,095
        columns / 16 relationships, so these sit roughly 40x above anything
        legitimate.
        """
        if len(self.tables) > MAX_EXPORT_TABLES:
            raise ValueError(
                f"{len(self.tables)} tables exceeds the {MAX_EXPORT_TABLES} limit"
            )
        total_columns = sum(len(t.columns) for t in self.tables)
        if total_columns > MAX_EXPORT_COLUMNS:
            raise ValueError(
                f"{total_columns} columns exceeds the {MAX_EXPORT_COLUMNS} limit"
            )
        if len(self.relationships) > MAX_EXPORT_RELATIONSHIPS:
            raise ValueError(
                f"{len(self.relationships)} relationships exceeds the "
                f"{MAX_EXPORT_RELATIONSHIPS} limit"
            )
        return self


ImportMode = Literal["merge", "replace"]


class ImportAnnotationsResponse(BaseModel):
    datasource_id: str
    schema_name:   str
    mode:          ImportMode

    tables_created:  int = 0
    tables_updated:  int = 0
    columns_created: int = 0
    columns_updated: int = 0
    relationships_created: int = 0

    # Non-zero only in `replace` mode, so the response states its own blast
    # radius rather than leaving the caller to infer it.
    tables_deleted:        int = 0
    columns_deleted:       int = 0
    relationships_deleted: int = 0

    # What the import REFUSED, reported rather than swallowed. A silent skip is
    # how an operator ends up believing a dictionary transferred when half of it
    # did not.
    skipped_unknown_tables:           list[str] = Field(default_factory=list)
    skipped_unknown_columns:          int = 0
    skipped_unauthorized_tables:      list[str] = Field(default_factory=list)
    skipped_relationships_duplicate:  int = 0
    # An endpoint is missing here AND the edge was machine-derived, so there is
    # no human intent to honour and its value-overlap evidence does not apply to
    # this database.
    skipped_relationships_unresolved: list[str] = Field(default_factory=list)
    # An endpoint is outside the caller's table grants. Kept separate from the
    # line above because it is a security refusal, not a missing table — telling
    # the user "not present here" when they simply may not see it is a lie, and
    # one that leaks whether the table exists.
    skipped_relationships_unauthorized: list[str] = Field(default_factory=list)

    # Written, but with an endpoint this database does not appear to have. Only
    # `manual` edges reach this list: service.create_relationship accepts any
    # four names with no existence check, so refusing them on import would make
    # restoring your own backup stricter than typing it in by hand.
    imported_unverified_relationships: list[str] = Field(default_factory=list)
    # True when a name list above was capped. The COUNTS stay exact — a
    # 2,000-column mismatch must not produce a megabyte of JSON.
    skipped_truncated: bool = False

    # False when the target database could not be introspected. The import still
    # ran — a good file should not be blocked by an unreachable database — but
    # nothing was checked against the live schema, so phantom tables are possible
    # and `warnings` says so.
    validated_against_live_schema: bool = False
    warnings: list[str] = Field(default_factory=list)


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

