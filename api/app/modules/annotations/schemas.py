# api/app/modules/annotations/schemas.py

import logging
import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator
from app.modules.annotations.normalized import TableMetadata, ColumnMetadata

logger = logging.getLogger(__name__)

RelationshipType = Literal["many-to-one", "one-to-one", "many-to-many"]

# Data-classification levels for a column. Mirrors the CHECK constraint on
# ColumnAnnotation.sensitivity_tag in app/db/models/annotation.py — keep the
# two in sync if this list ever changes.
#
# Only the two levels that DO something remain (2026-11-02, migration 0033).
# 'public' and 'internal' were removed: both behaved exactly like an unset tag
# (no role needed, nothing masked), so they were labels without behaviour.
SensitivityTag = Literal["confidential", "restricted"]

# Levels removed in 0033. An annotation export written before then may still
# carry them; ExportedColumn reads them as "not classified" (None) so such a
# file keeps importing. Everything else outside SensitivityTag is still a 422.
RETIRED_SENSITIVITY_TAGS = frozenset({"public", "internal"})

# Data-quality flags (ORBHRM accuracy plan, Phase C1). Mirrors
# app/db/models/annotation.py::DATA_QUALITY_FLAGS and the CHECK constraints in
# migration 0014 — keep all three in sync.
DataQualityFlag = Literal["masked_constant", "stale", "deprecated"]


class ColumnAnnotationItem(ColumnMetadata):
    column_name: str
    annotation:  Optional[str] = None
    # PII / sensitivity governance fields (US 111857 extension). Optional on
    # the way IN (an update that only touches the description doesn't have
    # to resend them) but always populated on the way OUT — see
    # get_table_annotations()/put_table_annotations() in service.py, which
    # always serialise a concrete bool + Optional[str] for every column.
    pii_flag:        Optional[bool]           = False
    sensitivity_tag: Optional[SensitivityTag] = None
    # Data-quality guard rail (Phase C1). PRESENCE-AWARE on the way in: a
    # payload that omits these keys leaves the stored values untouched (so an
    # older client, or the AI-generate path, can never silently clear a
    # masking flag); sending them — including null — sets them.
    data_quality_flag: Optional[DataQualityFlag] = None
    coverage_note:     Optional[str]             = Field(default=None, max_length=2000)
    # Schema deviation tracking (US 116892) — response-only, same "optional
    # in, always populated out" convention as the governance fields above.
    # put_table_annotations() never reads these from an incoming payload —
    # they're owned exclusively by the deviation detector/reconcile flow.
    data_type:        Optional[str]      = None
    last_verified_at: Optional[datetime] = None
    needs_review:     Optional[bool]     = False
    is_stale:         Optional[bool]     = False


class TableAnnotationPutPayload(TableMetadata):
    description: Optional[str] = None
    annotations: list[ColumnAnnotationItem] = Field(default_factory=list)
    # Table-level data-quality flag (Phase C1) — e.g. a table that stopped
    # receiving data (ORBHRM PYLATDTL) or was superseded (PYLEVPRO). Same
    # presence-aware rule as the column fields.
    data_quality_flag: Optional[DataQualityFlag] = None
    coverage_note:     Optional[str]             = Field(default=None, max_length=2000)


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
    # Phase C2 — optional transformed-join condition, rendered into the SQL
    # prompt in place of the plain column equality. Metadata only; never
    # executed. Column name is `join_condition` (shared with migration 025,
    # built independently on another branch for the identical need — the two
    # were consolidated onto this one name rather than kept as duplicates).
    join_condition:    Optional[str] = Field(default=None, max_length=4000)


class RelationshipJoinRulePatch(BaseModel):
    """PATCH body — set (or clear, with null/blank) one relationship's join condition."""
    join_condition: Optional[str] = Field(default=None, max_length=4000)


class TableAnnotationResponse(TableMetadata):
    datasource_id:      str
    schema_name:        str
    table_name:         str
    description:        Optional[str]
    column_annotations: list[ColumnAnnotationItem]
    # Schema deviation tracking (US 116892).
    needs_review: bool = False
    is_stale:     bool = False
    # Phase C1 — table-level data-quality flag.
    data_quality_flag: Optional[str] = None
    coverage_note:     Optional[str] = None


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
# v2 (ORBHRM accuracy plan, Phases C1/C2) ADDS three optional human-authored
# fields — `data_quality_flag` + `coverage_note` on tables and columns, and
# `join_condition` on relationships — and renames nothing, so a v1 file is a
# valid v2 file with those fields absent and stays importable.
# v3 added the normalized D1 metadata (business description, synonyms, …).
# v4 (2026-10-14) added a per-table `companion_tables` list. That feature was
# WITHDRAWN on 2026-10-17 (CLAUDE.md, "Companion tables — withdrawn"), and it
# was the ONLY thing v4 changed. v4 stays in SUPPORTED_IMPORT_VERSIONS so a
# file exported while the feature existed still imports; its
# `companion_tables` keys are dropped, with one info log line, by
# AnnotationExport._drop_withdrawn_keys.
# v5 (2026-10-17) ADDS the top-level `query_rules` array (datasource query
# rules, app/modules/query_rules/) and renames nothing. It is v5, not a reused
# v4, because files stamped v4 already exist with a different meaning; a
# distinct number keeps "which feature wrote this file" answerable. An older
# server refuses a v5 file instead of silently importing it without its rules.
# v6 (2026-10-18) ADDS the optional per-rule `required_tables` list and renames
# nothing. Bumped under the same contract as v5: unknown keys are ignored by
# pydantic, so an OLDER (v5) server would otherwise accept a v6 file and
# silently drop every rule's required tables — the version check makes it
# refuse instead. v1-v5 stay importable; a v5 file's rules simply carry no
# required_tables key (merge keeps the stored list, create stores none).
# v7 (2026-10-26) ADDS the top-level `code_lookups` array: declared lookup
# tables (structure hints) with their ROW annotations, keyed by row_key — never
# ids, snapshots or vectors, which are rebuilt from the TARGET on its next
# "Index code domains". Same contract as v5/v6: an older server refuses the
# file rather than silently dropping the lookups. v1-v6 stay importable.
ANNOTATION_EXPORT_VERSION = 7

# Versions this server can READ. A file from the future is refused outright
# rather than best-effort parsed — a hypothetical v3 that renamed `annotation`
# to `text` would otherwise import several hundred blank columns and report
# success, which is the one failure mode this feature must not have.
SUPPORTED_IMPORT_VERSIONS = frozenset({1, 2, 3, 4, 5, 6, 7})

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


class ExportedColumn(ColumnMetadata):
    column_name:     str = Field(min_length=1, max_length=255)
    annotation:      Optional[str] = None
    pii_flag:        bool = False
    # Typed as the Literal, not a bare str, so a hand-edited file with a typo
    # fails at parse with a readable 422 naming the exact JSON path. The DB
    # CHECK would otherwise catch it as an opaque IntegrityError at flush —
    # inside the handler's try, reported as a 502, after a `replace` DELETE has
    # already run in the same transaction.
    sensitivity_tag: Optional[SensitivityTag] = None

    @field_validator("sensitivity_tag", mode="before")
    @classmethod
    def _retired_tag_means_unclassified(cls, value):
        # A pre-0033 file may say 'public' or 'internal'. Both meant "no
        # restriction", which is exactly what an unset tag means now, so the
        # file imports with the tag cleared instead of failing as a 422.
        if isinstance(value, str) and value.strip().lower() in RETIRED_SENSITIVITY_TAGS:
            return None
        return value

    # Format v2 (Phase C1) — human-authored, so portable. Absent in v1 files.
    data_quality_flag: Optional[DataQualityFlag] = None
    coverage_note:     Optional[str] = None


class ExportedTable(TableMetadata):
    table_name:  str = Field(min_length=1, max_length=255)
    description: Optional[str] = None
    # Format v2 (Phase C1).
    data_quality_flag: Optional[DataQualityFlag] = None
    coverage_note:     Optional[str] = None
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
    # Format v2 (Phase C2) — human-authored join condition.
    join_condition:    Optional[str] = None


class ExportSource(BaseModel):
    """Where the file came from. Provenance for a human reading it — never used
    to route the import, which always targets the URL's datasource+schema."""
    datasource_name: Optional[str] = None
    engine:          Optional[str] = None
    schema_name:     Optional[str] = None
    # Set on a single-table export (2026-10-27). Provenance only, like the rest
    # of this block: a table import targets the URL's table, never this name.
    table_name:      Optional[str] = None


class ExportedQueryRule(BaseModel):
    """
    One datasource query rule (format v5). Only the user-authored fields:
    ids, tenant, scope and audit columns are identity, rebuilt on import, and
    the target's own datasource/schema always come from the request path.
    Full validation (lengths, scope/trigger consistency, trigger existence in
    the TARGET) runs at import time with the API's own validator, so one bad
    rule is skipped and reported instead of failing the whole file.
    """
    title:          str
    rule_text:      str
    example_sql:    Optional[str] = None
    scope:          str = "always"
    trigger_tables: Optional[list[str]] = None
    # Format v6 (2026-10-18). Absent (v1-v5) = keep the target's stored list
    # on merge / none on create; distinguished via model_fields_set.
    required_tables: Optional[list[str]] = None
    enabled:        bool = True
    priority:       int = 100


class ExportedRowAnnotation(BaseModel):
    """One annotated lookup row (format v7) — identity + human content only."""
    row_key:    dict[str, Optional[str]]
    key_kind:   Literal["pk", "declared", "fingerprint"] = "pk"
    annotation: str = Field(min_length=1, max_length=2000)
    synonyms:   Optional[list[str]] = None


class ExportedCodeLookup(BaseModel):
    """
    One declared lookup table (format v7). Every structure field is optional,
    exactly as in the Code Domains tab; full validation (identifiers, hint
    consistency, columns existing in the TARGET) runs at import time with the
    API's own schema, so one bad declaration is skipped and reported.
    """
    table_name:           str = Field(min_length=1, max_length=255)
    key_columns:          Optional[list[str]] = None
    code_column:          Optional[str] = None
    label_column:         Optional[str] = None
    discriminator_column: Optional[str] = None
    parent_column:        Optional[str] = None
    root_markers:         Optional[list[Optional[str]]] = None
    row_filters:          Optional[list[dict[str, str]]] = None
    reference_format:     str = "code_only"
    row_annotations:      list[ExportedRowAnnotation] = Field(default_factory=list)


class ExportCounts(BaseModel):
    tables:        int = 0
    columns:       int = 0
    relationships: int = 0
    query_rules:   int = 0
    code_lookups:  int = 0
    code_row_annotations: int = 0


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
    # Format v5. None (key absent — every v1-v4 file) is DIFFERENT from []:
    # absent means "this file says nothing about rules", so even `replace`
    # leaves the target's rules alone; [] means "the source had none", so
    # `replace` clears the target's rules for the schema.
    query_rules:    Optional[list[ExportedQueryRule]] = None
    # Format v7. Same None-vs-[] contract as query_rules: absent (v1-v6) means
    # "this file says nothing about lookup tables", so `replace` leaves the
    # target's declarations alone; [] means "the source declared none".
    code_lookups:   Optional[list[ExportedCodeLookup]] = None

    @model_validator(mode="before")
    @classmethod
    def _drop_withdrawn_keys(cls, data):
        """
        Silently drop `companion_tables` from v4 files exported while that
        (now withdrawn) feature existed, logging ONE info line per file.

        Pydantic would already ignore the unknown key; doing it explicitly
        makes the drop visible in the log (an operator restoring an old backup
        can see why their companion lists did not come back) and keeps the
        rule in one place instead of relying on a model default nobody reads.
        Never an error: refusing a valid backup over a withdrawn field would be
        worse than losing that field.
        """
        if isinstance(data, dict) and isinstance(data.get("tables"), list):
            dropped = sum(1 for t in data["tables"] if isinstance(t, dict) and "companion_tables" in t)
            if dropped:
                # Copy rather than mutate the caller's parsed JSON.
                data = {**data, "tables": [
                    {k: v for k, v in t.items() if k != "companion_tables"} if isinstance(t, dict) else t
                    for t in data["tables"]
                ]}
                logger.info(
                    "Annotation import: ignored the withdrawn companion_tables "
                    "field on %d table(s).", dropped,
                )
        return data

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

    # Datasource query rules (format v5). Upserted by title in `merge`;
    # `replace` clears the schema's rules first — only when the file carries a
    # `query_rules` key, so an older file never wipes rules it knew nothing of.
    query_rules_created: int = 0
    query_rules_updated: int = 0
    query_rules_deleted: int = 0
    # "Title (reason)" for every rule NOT imported — most often a trigger
    # table this database does not have, reported the same way skipped
    # tables are, rather than writing a rule that could never fire.
    skipped_query_rules: list[str] = Field(default_factory=list)
    # "Title: T1, T2" for rule-required tables this database does not have —
    # removed from that rule's list; the rule itself is kept (format v6).
    skipped_rule_required_tables: list[str] = Field(default_factory=list)
    # Declared lookup tables + their row annotations (format v7).
    code_lookups_created:          int = 0
    code_lookups_updated:          int = 0
    code_lookups_deleted:          int = 0
    code_row_annotations_imported: int = 0
    # "TABLE (reason)" for every lookup declaration NOT imported.
    skipped_code_lookups:          list[str] = Field(default_factory=list)
    # True when a name list above was capped. The COUNTS stay exact — a
    # 2,000-column mismatch must not produce a megabyte of JSON.
    skipped_truncated: bool = False

    # False when the target database could not be introspected. The import still
    # ran — a good file should not be blocked by an unreachable database — but
    # nothing was checked against the live schema, so phantom tables are possible
    # and `warnings` says so.
    validated_against_live_schema: bool = False
    warnings: list[str] = Field(default_factory=list)


class TableColumnChange(BaseModel):
    """One column of a single-table import diff."""
    column_name: str
    # new       — no stored annotation row; the file's content creates one
    # changed   — `fields` lists what the import alters
    # unchanged — the file adds nothing the column does not already have
    # cleared   — replace mode only: annotated here, absent from the file
    status: Literal["new", "changed", "unchanged", "cleared"]
    fields: list[str] = Field(default_factory=list)


class TableColumnDiff(BaseModel):
    """
    Single-table import: how the file's columns line up with the target table.
    Extra and missing columns are the normal case when moving annotations
    between two versions of a table, so they are reported, never fatal.
    """
    matched:           int = 0
    # File columns the target table does not have — skipped, never written.
    extra_in_file:     list[str] = Field(default_factory=list)
    # Target columns the file says nothing about — left alone in merge,
    # cleared in replace (those appear in `changes` with status "cleared").
    missing_from_file: list[str] = Field(default_factory=list)
    # "FILE_NAME -> LIVE_NAME": matched case-insensitively (e.g. an Oracle
    # export imported into PostgreSQL) and written under the live casing.
    case_remapped:     list[str] = Field(default_factory=list)
    # File columns matching several live columns case-insensitively — skipped
    # rather than guessed at.
    ambiguous:         list[str] = Field(default_factory=list)
    new:       int = 0
    changed:   int = 0
    unchanged: int = 0
    cleared:   int = 0
    changes:   list[TableColumnChange] = Field(default_factory=list)
    # The table's own description / data-quality / structured metadata.
    table_fields_changed: list[str] = Field(default_factory=list)
    truncated: bool = False


class ImportTableAnnotationsResponse(ImportAnnotationsResponse):
    """
    A single-table import. Same counts as a schema import (relationships and the
    table's lookup declaration travel too) plus the column diff.
    """
    table_name:        str
    # The table the FILE describes. Differs from table_name when a one-table
    # file is applied to a renamed table (PYEMPMAS_TEST -> PYEMPMAS).
    source_table_name: str
    renamed:           bool = False
    # True for the preview: everything below was computed by running the real
    # import inside a savepoint that was then rolled back.
    dry_run:           bool = False
    column_diff:       TableColumnDiff = Field(default_factory=TableColumnDiff)


# ── Import from column comments (2026-10-27) ─────────────────────────────────

CommentImportMode = Literal["fill_empty", "overwrite"]


class ColumnCommentPreviewRequest(BaseModel):
    # None = the whole schema. A list scopes the run (the table view sends one
    # name); names are matched case-insensitively against the dictionary.
    table_names: Optional[list[str]] = Field(default=None, max_length=5000)


class ColumnCommentKey(BaseModel):
    table_name:  str = Field(min_length=1, max_length=255)
    column_name: str = Field(min_length=1, max_length=255)


class ColumnCommentImportRequest(ColumnCommentPreviewRequest):
    mode: CommentImportMode = "fill_empty"
    # "Choose columns" (2026-10-27): when present, exactly these columns are
    # written (a listed conflict is overwritten) and `mode` is ignored.
    columns: Optional[list[ColumnCommentKey]] = Field(default=None, max_length=5000)


class ColumnCommentItem(BaseModel):
    table_name:  str
    column_name: str
    status:      Literal["fill", "conflict", "same", "stale"]
    comment:     str
    current:     Optional[str] = None


class ColumnCommentTableCount(BaseModel):
    table_name: str
    fill:     int = 0
    conflict: int = 0
    same:     int = 0
    stale:    int = 0


class ColumnCommentPreviewResponse(BaseModel):
    datasource_id: str
    schema_name:   str
    comments_found: int = 0
    fill:     int = 0
    conflict: int = 0
    same:     int = 0
    stale:    int = 0
    # None when the live column list could not be read alongside the comments.
    live_columns:            Optional[int] = None
    columns_without_comment: Optional[int] = None
    tables: list[ColumnCommentTableCount] = Field(default_factory=list)
    # Tables outside the NL-to-SQL index today that a fill would bring in.
    tables_newly_indexable: list[str] = Field(default_factory=list)
    # Conflicts first, then fills, capped (counts above stay exact).
    items: list[ColumnCommentItem] = Field(default_factory=list)
    items_truncated: bool = False


class ColumnCommentImportResponse(BaseModel):
    datasource_id: str
    schema_name:   str
    # "selected" when the request listed columns.
    mode:          Literal["fill_empty", "overwrite", "selected"]
    columns_created: int = 0
    columns_updated: int = 0
    # fill_empty: conflicts where the human-written text was kept.
    conflicts_kept:  int = 0
    unchanged:       int = 0
    skipped_stale:   int = 0
    # Ticked columns that were no longer writable when the plan was recomputed.
    skipped_selection: list[str] = Field(default_factory=list)
    tables_touched:  list[str] = Field(default_factory=list)
    tables_newly_indexable: list[str] = Field(default_factory=list)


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
    join_condition:    Optional[str] = None
    created_at:        str
    updated_at:        str


class RelationshipListResponse(BaseModel):
    datasource_id: str
    schema_name:   str
    relationships: list[RelationshipResponse]
    count:         int

