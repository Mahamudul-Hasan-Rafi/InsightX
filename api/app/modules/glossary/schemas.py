"""app/modules/glossary/schemas.py — M8 Tools Glossary."""
from __future__ import annotations
import re
from typing import Optional
from pydantic import BaseModel, Field, field_validator

# Identifiers inside a code binding are interpolated into prompt text and into
# the critic's deterministic code check, so they are held to the same safe
# identifier shape the rest of the app uses for schema objects.
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#]{0,127}$")


class ResolvesTo(BaseModel):
    """
    Phase B2 — a structured binding of a business term to EXACT lookup codes.

    Example (ORBHRM):
        {"table": "PYCODMAS", "discriminator": "PYHDRCDE",
         "discriminator_value": "LV", "code_column": "PYSOFCDE",
         "codes": ["003"],
         "note": "Org convention: 'sick leave' means Medical Leave (003), NOT the
                  literally-named SICK LEAVE codes 004/005."}

    Exists because WHICH code a phrase means is organisational convention:
    every similarity metric prefers LV/004 "SICK LEAVE WITH HALF PAY" for
    "sick leave", and only a human knows the business means LV/003. A binding
    becomes a hard constraint in the SQL prompt and is verified by the critic,
    so it must be authored by a person — never auto-applied from an LLM.
    """
    table:               str = Field(..., min_length=1, max_length=128)
    discriminator:       str = Field(..., min_length=1, max_length=128)
    discriminator_value: str = Field(..., min_length=1, max_length=128)
    code_column:         str = Field(..., min_length=1, max_length=128)
    codes:               list[str] = Field(..., min_length=1, max_length=200)
    note:                Optional[str] = Field(None, max_length=1000)

    @field_validator("table", "discriminator", "code_column")
    @classmethod
    def _identifier(cls, v: str) -> str:
        v = v.strip()
        if not _IDENT_RE.match(v):
            raise ValueError(f"{v!r} is not a valid column/table identifier")
        return v

    @field_validator("discriminator_value")
    @classmethod
    def _strip_value(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("discriminator_value must not be blank")
        return v

    @field_validator("codes")
    @classmethod
    def _clean_codes(cls, v: list[str]) -> list[str]:
        cleaned: list[str] = []
        for c in v:
            c = str(c).strip()
            if c and c not in cleaned:
                cleaned.append(c)
        if not cleaned:
            raise ValueError("codes must contain at least one non-blank code")
        return cleaned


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
    # Optional structured code binding (Phase B2). Omit for an ordinary term.
    resolves_to:    Optional[ResolvesTo] = None


class GlossaryTermUpdate(BaseModel):
    """All fields optional — PUT sends only what changed; unset fields keep their current value."""
    keyword:        Optional[str] = Field(None, min_length=1, max_length=100)
    description:    Optional[str] = Field(None, min_length=1)
    long_form:      Optional[str] = Field(None, max_length=255)
    category:       Optional[str] = Field(None, max_length=50)
    datasource_id:  Optional[str] = None
    # Unlike the fields above, an explicit `null` here is meaningful — it
    # CLEARS the binding. service.update_term distinguishes "sent as null"
    # from "not sent" via model_fields_set, so omitting the key keeps the
    # current binding.
    resolves_to:    Optional[ResolvesTo] = None


class GlossaryTermResponse(BaseModel):
    id:               str
    keyword:          str
    long_form:        Optional[str] = None
    description:      str
    category:         Optional[str] = None
    # None for a built-in (global) term — see glossary/builtin_terms.py. Every
    # row-backed term always has one (the column is NOT NULL).
    datasource_id:    Optional[str] = None
    # True for the code-defined global entries (read-only; no DB row).
    is_builtin:       bool = False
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
    resolves_to:      Optional[dict] = None
    # Advisory only, never blocking: codes in `resolves_to` that do not exist
    # in the indexed code catalog (m3_code_domains) for that domain. Empty
    # when everything checks out.
    resolves_to_warnings: list[str] = Field(default_factory=list)
    created_at:       str
    updated_at:       str


class GlossaryTermListResponse(BaseModel):
    items: list[GlossaryTermResponse]
    total: int
