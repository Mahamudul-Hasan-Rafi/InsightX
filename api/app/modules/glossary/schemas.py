"""app/modules/glossary/schemas.py — M8 Tools Glossary."""
from __future__ import annotations
from typing import Optional
from pydantic import BaseModel, Field


class GlossaryTermCreate(BaseModel):
    keyword:        str = Field(..., min_length=1, max_length=100)
    description:    str = Field(..., min_length=1)
    long_form:      Optional[str] = Field(None, max_length=255)
    category:       Optional[str] = Field(None, max_length=50)
    # Mandatory — which registered datasource (and, via its default_schema,
    # which schema) this term belongs to. See app/db/models/glossary.py's
    # module docstring for why this replaced the earlier free-text
    # related_tables hint.
    datasource_id:  str = Field(..., min_length=1)


class GlossaryTermUpdate(BaseModel):
    """All fields optional — PUT sends only what changed; unset fields keep their current value."""
    keyword:        Optional[str] = Field(None, min_length=1, max_length=100)
    description:    Optional[str] = Field(None, min_length=1)
    long_form:      Optional[str] = Field(None, max_length=255)
    category:       Optional[str] = Field(None, max_length=50)
    datasource_id:  Optional[str] = None


class GlossaryTermResponse(BaseModel):
    id:               str
    keyword:          str
    long_form:        Optional[str] = None
    description:      str
    category:         Optional[str] = None
    datasource_id:    str
    # Both derived via a JOIN to Datasource in service.py — the schema shown
    # "in the bottom left of each card" IS the datasource's default_schema,
    # since this codebase treats one datasource as having exactly one
    # working schema everywhere else too (M1 registration, M2 annotations,
    # M3 chat all key off datasource.default_schema the same way).
    datasource_name:  Optional[str] = None
    schema_name:      Optional[str] = None
    # Derived from last_applied_at is not None — the frontend just needs a
    # boolean for the "Applied in chat" badge, not the raw timestamp.
    applied_in_chat:  bool
    last_applied_at:  Optional[str] = None
    created_at:       str
    updated_at:       str


class GlossaryTermListResponse(BaseModel):
    items: list[GlossaryTermResponse]
    total: int
