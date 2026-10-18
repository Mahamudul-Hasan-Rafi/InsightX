"""app/modules/code_domains/schemas.py — Pydantic models for value grounding (Phase B1)."""
from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#]{0,127}$")
_FILTER_VALUE_RE = re.compile(r"^[A-Za-z0-9 _\-./]{1,100}$")


def _ident(v: Optional[str]) -> Optional[str]:
    if v is None:
        return v
    v = v.strip()
    if not _IDENT_RE.match(v):
        raise ValueError(f"{v!r} is not a valid table/column identifier")
    return v


class CodeLookupSourceCreate(BaseModel):
    """
    Declare a discriminated lookup table. For ORBHRM:
      table_name=PYCODMAS, discriminator_column=PYHDRCDE, code_column=PYSOFCDE,
      label_column=PYCODDES, filter_column=PYCOMCDE, filter_value=999,
      reference_format=concatenated
    """
    schema_name:          str = Field(..., min_length=1, max_length=255)
    table_name:           str
    discriminator_column: str
    code_column:          str
    label_column:         str
    filter_column:        Optional[str] = None
    filter_value:         Optional[str] = None
    reference_format:     Literal["concatenated", "code_only"] = "concatenated"

    _v_ident = field_validator(
        "table_name", "discriminator_column", "code_column", "label_column", "filter_column",
    )(lambda cls, v: _ident(v))

    @model_validator(mode="after")
    def _filter_pair(self) -> "CodeLookupSourceCreate":
        # The row filter is a PAIR: a column without a value (or vice versa)
        # would silently read the wrong rows, so reject half a filter.
        if bool(self.filter_column) != bool(self.filter_value):
            raise ValueError("filter_column and filter_value must be provided together")
        if self.filter_value is not None:
            self.filter_value = self.filter_value.strip()
            if not _FILTER_VALUE_RE.match(self.filter_value):
                raise ValueError("filter_value may contain only letters, digits, space, _ - . /")
        return self


class CodeLookupSourceResponse(BaseModel):
    id:                   str
    schema_name:          str
    table_name:           str
    discriminator_column: str
    code_column:          str
    label_column:         str
    filter_column:        Optional[str] = None
    filter_value:         Optional[str] = None
    reference_format:     str
    domain_count:         int = 0
    created_by:           str
    created_at:           str


class CodeValue(BaseModel):
    code:  str
    label: str


class CodeDomainItem(BaseModel):
    id:                   str
    source_id:            str
    table_name:           str
    discriminator_column: str
    discriminator_value:  str
    code_column:          str
    label_column:         str
    proposed_label:       Optional[str] = None
    label_status:         str
    domain_label:         Optional[str] = None
    value_count:          int
    # Full list for small domains; a preview for large ones (see service).
    values:               list[CodeValue]
    values_truncated:     bool = False
    indexed_at:           str


class CodeDomainListResponse(BaseModel):
    items: list[CodeDomainItem]
    total: int


class IndexCodeDomainsResponse(BaseModel):
    sources:       int
    domains_total: int
    embedded:      int
    unchanged:     int
    deleted:       int
    truncated:     list[str] = Field(default_factory=list)
    errors:        list[str] = Field(default_factory=list)


class ApproveLabelRequest(BaseModel):
    """`label` lets the reviewer correct the proposal while approving it."""
    label: Optional[str] = Field(None, min_length=1, max_length=255)
