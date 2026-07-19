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

