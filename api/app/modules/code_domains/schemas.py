"""
app/modules/code_domains/schemas.py — Pydantic models for value grounding.

Phase B1 introduced discriminated lookup tables (ORBHRM `PYCODMAS`). 0026
generalised the declaration: a lookup table is declared ON ITS OWN and every
structure hint is optional —

  * nothing      -> a FLAT table: browsed and annotated row by row
  * key_columns  -> how a row is identified (composite keys, PK-less tables)
  * code/label   -> which columns are the code and its human label
  * category     -> discriminator_column splits rows into domains (+ code + label)
  * hierarchy    -> parent_column points at a parent row's code (+ code),
                    root_markers say which parent values mean "top level"
  * row_filters  -> AND-ed column = value conditions selecting the lookup rows

The validators mirror the CHECK constraints added by 0026, so a request the
database would reject is refused here with a readable message instead.
"""
from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#]{0,127}$")
# Filter values become SQL literals (indexer.build_lookup_sql) — anything more
# exotic than a short code is refused rather than escaped.
_FILTER_VALUE_RE = re.compile(r"^[A-Za-z0-9 _\-./]{1,100}$")
# Root markers are only ever compared in Python, never spliced into SQL, so
# they may contain the punctuation real schemas use ('***', '#', '-').
_ROOT_MARKER_MAX = 100
MAX_KEY_COLUMNS = 8
MAX_ROW_FILTERS = 8
MAX_ROOT_MARKERS = 10
MAX_ANNOTATION_CHARS = 2000
MAX_SYNONYMS = 20
MAX_SYNONYM_CHARS = 100


def _ident(v: Optional[str]) -> Optional[str]:
    if v is None:
        return v
    v = v.strip()
    if not v:
        return None
    if not _IDENT_RE.match(v):
        raise ValueError(f"{v!r} is not a valid table/column identifier")
    return v


class RowFilter(BaseModel):
    """One `column = value` condition on the lookup table's rows."""
    column: str
    value:  str

    @field_validator("column")
    @classmethod
    def _v_column(cls, v: str) -> str:
        out = _ident(v)
        if not out:
            raise ValueError("A row filter needs a column.")
        return out

    @field_validator("value")
    @classmethod
    def _v_value(cls, v: str) -> str:
        v = (v or "").strip()
        if not _FILTER_VALUE_RE.match(v):
            raise ValueError("A row filter value may contain only letters, digits, space, _ - . /")
        return v


class CodeLookupStructure(BaseModel):
    """
    The OPTIONAL structure of a declared lookup table. Sent whole on create
    and on edit (PATCH replaces it), so the form never has to reason about
    partial updates of interdependent fields.
    """
    key_columns:          Optional[list[str]] = None
    code_column:          Optional[str] = None
    label_column:         Optional[str] = None
    discriminator_column: Optional[str] = None
    parent_column:        Optional[str] = None
    # JSON null = "parent IS NULL marks a top-level row".
    root_markers:         Optional[list[Optional[str]]] = None
    row_filters:          Optional[list[RowFilter]] = None
    reference_format:     Literal["concatenated", "code_only", "parts"] = "code_only"
    # LEGACY single filter (pre-0026 clients). Folded into row_filters.
    filter_column:        Optional[str] = None
    filter_value:         Optional[str] = None

    _v_ident = field_validator(
        "code_column", "label_column", "discriminator_column", "parent_column", "filter_column",
    )(lambda cls, v: _ident(v))

    @field_validator("key_columns")
    @classmethod
    def _v_keys(cls, v: Optional[list[str]]) -> Optional[list[str]]:
        if not v:
            return None
        out = [c for c in (_ident(x) for x in v) if c]
        if len(out) > MAX_KEY_COLUMNS:
            raise ValueError(f"At most {MAX_KEY_COLUMNS} key columns.")
        if len({c.upper() for c in out}) != len(out):
            raise ValueError("Key columns must be distinct.")
        return out or None

    @field_validator("root_markers")
    @classmethod
    def _v_markers(cls, v: Optional[list[Optional[str]]]) -> Optional[list[Optional[str]]]:
        if v is None:
            return None
        out: list[Optional[str]] = []
        for m in v:
            m = None if m is None else str(m).strip()
            m = m or None  # "" and None both mean "parent IS NULL"
            if m is not None and len(m) > _ROOT_MARKER_MAX:
                raise ValueError("Root markers are at most 100 characters.")
            if m not in out:
                out.append(m)
        if len(out) > MAX_ROOT_MARKERS:
            raise ValueError(f"At most {MAX_ROOT_MARKERS} root markers.")
        return out

    @model_validator(mode="after")
    def _structure(self) -> "CodeLookupStructure":
        # Legacy pair -> row_filters. Half a filter would silently read the
        # wrong rows, so it is refused exactly as before.
        if bool(self.filter_column) != bool(self.filter_value):
            raise ValueError("filter_column and filter_value must be provided together")
        if self.filter_column:
            legacy = RowFilter(column=self.filter_column, value=self.filter_value or "")
            self.row_filters = [*(self.row_filters or []), legacy]
            self.filter_column = self.filter_value = None
        if self.row_filters is not None:
            if len(self.row_filters) > MAX_ROW_FILTERS:
                raise ValueError(f"At most {MAX_ROW_FILTERS} row filters.")
            self.row_filters = self.row_filters or None

        # Mirrors chk_m3_code_src_* (migration 0026).
        if self.discriminator_column and self.parent_column:
            raise ValueError("Choose either a category column or a parent/child hierarchy, not both.")
        if self.discriminator_column and not (self.code_column and self.label_column):
            raise ValueError("A category column needs a code column and a label column.")
        if self.parent_column and not self.code_column:
            raise ValueError("A parent/child hierarchy needs a code column.")
        if self.parent_column and self.root_markers is None:
            # The most common convention: a top-level row has no parent.
            self.root_markers = [None]
        if not self.parent_column:
            self.root_markers = None
        if self.reference_format == "parts" and len(self.key_columns or []) < 2:
            raise ValueError("'Stored as separate parts' needs at least two key columns.")
        if self.reference_format == "concatenated" and not self.discriminator_column:
            # Concatenation means discriminator || code — meaningless without one.
            self.reference_format = "code_only"
        return self

    def structure_kind(self) -> str:
        return "category" if self.discriminator_column else "hierarchy" if self.parent_column else "flat"


class CodeLookupSourceCreate(CodeLookupStructure):
    """
    Declare a lookup table. ORBHRM's PYCODMAS, for example:
      table_name=PYCODMAS, discriminator_column=PYHDRCDE, code_column=PYSOFCDE,
      label_column=PYCODDES, row_filters=[{column: PYCOMCDE, value: 999}],
      reference_format=concatenated
    A flat table needs nothing but schema_name + table_name.
    """
    schema_name: str = Field(..., min_length=1, max_length=255)
    table_name:  str

    @field_validator("table_name")
    @classmethod
    def _v_table(cls, v: str) -> str:
        out = _ident(v)
        if not out:
            raise ValueError("Pick a lookup table.")
        return out


class CodeLookupSourceUpdate(CodeLookupStructure):
    """Replace a declaration's structure (the table itself cannot change)."""


class CodeLookupSourceResponse(BaseModel):
    id:                   str
    schema_name:          str
    table_name:           str
    structure:            Literal["flat", "category", "hierarchy"]
    key_columns:          Optional[list[str]] = None
    code_column:          Optional[str] = None
    label_column:         Optional[str] = None
    discriminator_column: Optional[str] = None
    parent_column:        Optional[str] = None
    root_markers:         Optional[list[Optional[str]]] = None
    row_filters:          list[RowFilter] = Field(default_factory=list)
    reference_format:     str
    domain_count:         int = 0
    annotated_rows:       int = 0
    stale_rows:           int = 0
    created_by:           str
    created_at:           str


class TableOption(BaseModel):
    name:         str
    column_count: int


class TableOptionsResponse(BaseModel):
    tables: list[TableOption]


class CodeValue(BaseModel):
    code:  str
    label: str
    # 0026: the annotation of the value's source row, when one exists.
    note:  Optional[str] = None


class CodeDomainItem(BaseModel):
    id:                   str
    source_id:            str
    domain_kind:          str = "category"
    table_name:           str
    discriminator_column: str
    discriminator_value:  str
    code_column:          str
    label_column:         Optional[str] = None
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
    # Row annotations (0026): checked against the live table on every index.
    rows_checked:  int = 0
    rows_stale:    int = 0
    rows_embedded: int = 0
    truncated:     list[str] = Field(default_factory=list)
    errors:        list[str] = Field(default_factory=list)


class ApproveLabelRequest(BaseModel):
    """`label` lets the reviewer correct the proposal while approving it."""
    label: Optional[str] = Field(None, min_length=1, max_length=255)


# ── Row data + row annotations (0026) ────────────────────────────────────────

class RowAnnotationUpsert(BaseModel):
    """
    Annotate one row. `row_key` is exactly what the data grid returned for
    that row; the server re-reads the row live before storing anything.
    """
    row_key:    dict[str, Optional[str]]
    annotation: str = Field(..., min_length=1, max_length=MAX_ANNOTATION_CHARS)
    synonyms:   Optional[list[str]] = None

    @field_validator("annotation")
    @classmethod
    def _v_annotation(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("The annotation is empty.")
        return v

    @field_validator("synonyms")
    @classmethod
    def _v_synonyms(cls, v: Optional[list[str]]) -> Optional[list[str]]:
        if not v:
            return None
        out: list[str] = []
        for s in v:
            s = (s or "").strip()
            if not s:
                continue
            if len(s) > MAX_SYNONYM_CHARS:
                raise ValueError(f"A synonym is at most {MAX_SYNONYM_CHARS} characters.")
            if s.lower() not in {x.lower() for x in out}:
                out.append(s)
        if len(out) > MAX_SYNONYMS:
            raise ValueError(f"At most {MAX_SYNONYMS} synonyms.")
        return out or None

    @field_validator("row_key")
    @classmethod
    def _v_key(cls, v: dict[str, Optional[str]]) -> dict[str, Optional[str]]:
        if not v:
            raise ValueError("row_key is empty.")
        out = {}
        for k, val in v.items():
            col = _ident(k)
            if not col:
                raise ValueError("row_key has an empty column name.")
            out[col] = None if val is None else str(val)
        return out


class GenerateRowAnnotationsRequest(BaseModel):
    """
    "Generate with AI" over a declared table's rows (row_generation.py).
    Suggestions only — nothing is stored. Rows that already carry a live
    annotation are skipped unless `overwrite`.
    """
    overwrite:     bool = False
    # Mirrors the grid's "Declared row filters" checkbox.
    apply_filters: bool = True


class RowAnnotationItem(BaseModel):
    id:           str
    source_id:    str
    table_name:   str
    row_key:      dict[str, Optional[str]]
    row_key_hash: str
    key_kind:     str
    row_snapshot: dict[str, Optional[str]]
    annotation:   str
    synonyms:     Optional[list[str]] = None
    is_stale:     bool
    updated_by:   str
    updated_at:   str


class DataColumn(BaseModel):
    name:   str
    type:   str
    is_key: bool
    # Values are shown as ••• for this caller (confidential / PII).
    masked: bool


class DataRow(BaseModel):
    values:       list
    row_key:      dict[str, Optional[str]]
    row_key_hash: str
    annotation:   Optional[RowAnnotationItem] = None


class DataPageResponse(BaseModel):
    table_name:      str
    key_kind:        str
    key_columns:     list[str]
    columns:         list[DataColumn]
    # Restricted for this caller — not selected at all, named so the grid can
    # say "N columns hidden" instead of pretending they don't exist.
    hidden_columns:  list[str]
    rows:            list[DataRow]
    offset:          int
    limit:           int
    has_more:        bool
    total:           Optional[int] = None
    filters_applied: list[RowFilter] = Field(default_factory=list)
