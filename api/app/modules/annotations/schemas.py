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


# ─────────────────────────────────────────────────────────────────────────────
# Copy Annotations — cross-datasource carryover
# ─────────────────────────────────────────────────────────────────────────────
#
# An analyst who spent time annotating an Oracle EKYC datasource can now
# lift that work over to a newly-registered Delta Lakehouse datasource
# (mirroring the same physical tables through a different pipeline) without
# retyping every column description. Annotations remain stored per-
# (datasource_id, schema_name, table_name) in the metadata DB — this feature
# does not change the storage model, only adds a copy path on top of it.

class AnnotatedTableInfo(BaseModel):
    """A single annotated table on a source datasource, shown in the picker."""
    table_name:            str
    column_annotation_count: int
    has_table_description:   bool


class AnnotationSourceInfo(BaseModel):
    """One (datasource, schema) pair that has any annotations — a copy source."""
    datasource_id:   str
    datasource_name: str
    engine:          str
    schema_name:     str
    tables:          list[AnnotatedTableInfo]
    total_columns:   int   # sum of column_annotation_count across all tables


class AnnotationSourceListResponse(BaseModel):
    sources: list[AnnotationSourceInfo]
    count:   int


class CopyAnnotationsRequest(BaseModel):
    """
    Body for POST /annotations/copy. Copies TABLE and COLUMN annotations
    from (source_datasource_id, source_schema) to
    (destination_datasource_id, destination_schema).

    Matching rules — deliberately simple and stateless:
      * Table match: source table name == destination table name
        (case-insensitive, whitespace-trimmed). A `table_name_map` can
        override any specific pair.
      * Column match: source column name == destination column name
        (case-insensitive). Any source column with no matching destination
        column is reported in `unmatched_columns` and NOT written.
      * Existing destination annotations: skipped by default. Set
        `overwrite=True` to replace them.

    Deliberately NOT copied:
      * `TableRelationship` rows (FKs) — those live at a different
        granularity and are usually driver-discovered on the destination
        instead. If a user asks for it we can add later.
    """
    source_datasource_id:      str = Field(..., min_length=1)
    source_schema:             str = Field(..., min_length=1)
    destination_datasource_id: str = Field(..., min_length=1)
    destination_schema:        str = Field(..., min_length=1)
    overwrite:                 bool = False
    # Optional per-table name override — {source_table_name: destination_table_name}.
    # Useful when the migration renamed tables (rare here; the ekyc_db case
    # has identical table names). Lookup is case-insensitive on keys.
    table_name_map:            Optional[dict[str, str]] = None
    # Optional whitelist. Empty / None = copy every table found on the
    # source that has annotations. If set, only tables in this list (source
    # names) are copied.
    only_tables:               Optional[list[str]] = None


class UnmatchedColumn(BaseModel):
    table:  str
    column: str
    reason: str   # "no matching column on destination" | "destination table not found"


class CopiedTableSummary(BaseModel):
    source_table:      str
    destination_table: str
    table_description_copied: bool
    columns_written:   int
    columns_skipped:   int   # existing rows preserved (overwrite=False)
    columns_unmatched: int


class CopyAnnotationsResponse(BaseModel):
    source_datasource_id:      str
    source_schema:             str
    destination_datasource_id: str
    destination_schema:        str
    overwrite:                 bool
    tables_copied:             int
    tables_skipped:            int   # source table with no destination-side match
    total_columns_written:     int
    total_columns_skipped:     int
    total_columns_unmatched:   int
    tables:                    list[CopiedTableSummary]
    unmatched_columns:         list[UnmatchedColumn]

