export interface ColumnMeta {
  name: string;
  type: string;
  nullable: boolean;
  is_primary_key: boolean;
  is_foreign_key: boolean;
  fk_table?: string | null;
  fk_column?: string | null;
}

export interface ColumnMetaListResult {
  datasource_id: string;
  datasource_name: string;
  engine: string;
  schema_name: string;
  table_name: string;
  columns: ColumnMeta[];
}

/**
 * Mirrors the CHECK constraint on column_annotations.sensitivity_tag (backend).
 * 'public' and 'internal' were removed in migration 0033 — they behaved like an
 * unset tag. null means "Unclassified" (no role needed).
 */
export type SensitivityTag = 'confidential' | 'restricted';

/**
 * Data-quality flag (ORBHRM accuracy plan, Phase C1). Mirrors the CHECK
 * constraints added by migration 0014 on column_annotations/table_annotations.
 *  - masked_constant: values were masked to one constant for every row
 *  - stale:           the object stopped receiving data
 *  - deprecated:      superseded by another object
 * A flagged object gets an inline warning in the SQL prompt and a caveat on
 * any answer computed from it.
 */
export type DataQualityFlag = 'masked_constant' | 'stale' | 'deprecated';

/** Optional curated metadata; omitted properties preserve stored values. */
export interface NormalizedAnnotationMetadata {
  business_description?: string | null;
  synonyms?: string[] | null;
  semantic_role?: string | null;
  extended_annotation?: string | null;
}
export interface NormalizedTableMetadata extends NormalizedAnnotationMetadata {
  grain?: string | null;
  business_domains?: string[] | null;
}
export interface NormalizedColumnMetadata extends NormalizedAnnotationMetadata {
  unit?: string | null;
  temporal_role?: string | null;
  value_semantics?: Record<string, unknown> | null;
}

export interface ColumnAnnotationItem extends NormalizedColumnMetadata {
  column_name: string;
  annotation: string | null;
  /** True if this column contains personally identifiable information. */
  pii_flag: boolean;
  /** Data-classification level, or null if not yet classified. */
  sensitivity_tag: SensitivityTag | null;
  /** Phase C1. Presence-aware on the backend: omitting it keeps the stored value. */
  data_quality_flag?: DataQualityFlag | null;
  coverage_note?: string | null;
  // Schema deviation tracking (US 116892) — response-only; the backend
  // silently ignores these if sent in a PUT payload.
  /** Last known live column type string, captured by the deviation detector. */
  data_type?: string | null;
  /** When a scan last confirmed this column's live type. */
  last_verified_at?: string | null;
  /** True after reconciliation created/revived/retyped this column. */
  needs_review?: boolean;
  /** True if this column no longer exists on the live table (soft-deleted). */
  is_stale?: boolean;
}

export interface TableAnnotationPutPayload extends NormalizedTableMetadata {
  description?: string | null;
  annotations: (Pick<ColumnAnnotationItem, 'column_name'> & Partial<Omit<ColumnAnnotationItem, 'column_name'>>)[];
  /** Table-level data-quality flag (Phase C1) — omit to keep the stored value. */
  data_quality_flag?: DataQualityFlag | null;
  coverage_note?: string | null;
}

export interface TableAnnotationResult extends NormalizedTableMetadata {
  datasource_id: string;
  schema_name: string;
  table_name: string;
  description: string | null;
  column_annotations: ColumnAnnotationItem[];
  // Schema deviation tracking (US 116892).
  needs_review: boolean;
  is_stale: boolean;
  /** Table-level data-quality flag (Phase C1). */
  data_quality_flag?: DataQualityFlag | null;
  coverage_note?: string | null;
}

export type RelationshipType = 'many-to-one' | 'one-to-one' | 'many-to-many';

export interface Relationship {
  id: string;
  datasource_id: string;
  schema_name: string;
  from_table: string;
  from_column: string;
  to_table: string;
  to_column: string;
  relationship_type: RelationshipType;
  is_discovered: boolean;
  /**
   * Phase C2 — human-authored join condition for a transformed join
   * (composite code concatenation, padded codes, company-code traps).
   * Rendered into the SQL prompt instead of the plain column equality.
   * Backend column: table_relationships.join_condition (migration 0015 —
   * consolidated from a parallel `join_rule` column built independently for
   * the identical need; see that migration's docstring).
   */
  join_condition?: string | null;
  created_at: string;
  updated_at: string;
}

export interface RelationshipCreatePayload {
  from_table: string;
  from_column: string;
  to_table: string;
  to_column: string;
  relationship_type: RelationshipType;
  join_condition?: string | null;
}

export interface RelationshipJoinRulePatch {
  join_condition: string | null;
}

export interface RelationshipListResult {
  datasource_id: string;
  schema_name: string;
  relationships: Relationship[];
  count: number;
}

/** Component-local merged row — not a backend type */
export interface ColumnRow extends ColumnMeta {
  annotation: string;
}

// ─────────────────────────────────────────────────────────────────────────────
// Data Deviation Detection (US 116892)
// ─────────────────────────────────────────────────────────────────────────────

export type DeviationType = 'new_table' | 'dropped_table' | 'new_column' | 'dropped_column' | 'type_changed';

export interface DeviationItem {
  deviation_type: DeviationType;
  table_name: string;
  column_name: string | null;
  old_type: string | null;
  new_type: string | null;
}

export interface DeviationReport {
  datasource_id: string;
  schema_name: string;
  new_tables: DeviationItem[];
  dropped_tables: DeviationItem[];
  new_columns: DeviationItem[];
  dropped_columns: DeviationItem[];
  type_changed: DeviationItem[];
  total_count: number;
}

/** Per-table drift flags for the Data Source page's table grid. */
export interface DriftSummaryTable {
  table_name: string;
  needs_review: boolean;
  is_stale: boolean;
  stale_column_count: number;
  needs_review_column_count: number;
  /** Distinct from needs_review — a stub table with no description yet,
   *  not a confirmed schema change requiring re-verification. */
  is_undocumented: boolean;
}

export interface DriftSummaryResult {
  datasource_id: string;
  schema_name: string;
  tables: DriftSummaryTable[];
  /** Tables with anything pending — drives the page-level drift banner. */
  drift_table_count: number;
}

/**
 * Clear pending "needs review" flags. Mirrors MarkReviewedPayload.
 */
export interface MarkReviewedPayload {
  /** Omit or null to clear the whole schema; a list scopes it to those tables. */
  table_names?: string[] | null;
  /** Also clear table-level flags. Defaults to true server-side. */
  include_tables?: boolean;
}

export interface MarkReviewedResult {
  datasource_id: string;
  schema_name: string;
  tables_cleared: number;
  columns_cleared: number;
  /** Tables targeted after per-table read-grant filtering. */
  tables_targeted: number;
}

/**
 * Annotation portability — export / import.
 *
 * `merge` upserts and never deletes what the file omits; a blank field in the
 * file does not erase an existing value. `replace` wipes this schema's
 * annotations first, so the result matches the file exactly.
 */
export type AnnotationImportMode = 'merge' | 'replace';

export interface AnnotationImportResult {
  datasource_id: string;
  schema_name: string;
  mode: AnnotationImportMode;

  tables_created: number;
  tables_updated: number;
  tables_deleted: number;
  columns_created: number;
  columns_updated: number;
  columns_deleted: number;
  relationships_created: number;
  relationships_deleted: number;

  /** What the import refused, reported rather than swallowed. */
  skipped_unknown_tables: string[];
  skipped_unknown_columns: number;
  skipped_unauthorized_tables: string[];
  skipped_relationships_duplicate: number;
  /** Machine-derived edges whose endpoint is missing here. */
  skipped_relationships_unresolved: string[];
  /** Edges naming a table outside the caller's grants — a permission refusal,
   *  deliberately not reported as "not present here". */
  skipped_relationships_unauthorized: string[];
  /** Hand-authored edges that WERE written despite an endpoint not being found
   *  here — the relationships editor accepts the same names unchecked, so
   *  import does too, but says so. */
  imported_unverified_relationships: string[];
  /** Datasource query rules (export format v5). Upserted by title in merge;
   *  replace clears the schema's rules first, but only when the file carries
   *  rules at all (a pre-v5 file never wipes them). */
  query_rules_created: number;
  query_rules_updated: number;
  query_rules_deleted: number;
  /** "Title (reason)" for each rule not imported — e.g. a trigger table this
   *  database does not have. */
  skipped_query_rules: string[];
  /** "Title: T1, T2" — rule-required tables this database does not have,
   *  removed from that rule's list; the rule itself was kept (format v6). */
  skipped_rule_required_tables: string[];
  /** True when a name list was capped; the counts above stay exact. */
  skipped_truncated: boolean;

  /**
   * False when the target database could not be introspected. The import still
   * ran, but nothing was checked against the live schema — so the result must
   * be shown as a warning, never a plain success.
   */
  validated_against_live_schema: boolean;
  warnings: string[];

  /** Declared lookup tables + row notes (format v7). */
  code_lookups_created?: number;
  code_lookups_updated?: number;
  code_lookups_deleted?: number;
  code_row_annotations_imported?: number;
  skipped_code_lookups?: string[];
}

/** One column of a single-table import diff. */
export interface TableColumnChange {
  column_name: string;
  /** cleared = replace mode only: annotated here, absent from the file. */
  status: 'new' | 'changed' | 'unchanged' | 'cleared';
  /** For "changed": which fields the import alters. */
  fields: string[];
}

/** How a file's columns line up with the target table (single-table import). */
export interface TableColumnDiff {
  matched: number;
  /** In the file, not in the table — skipped. */
  extra_in_file: string[];
  /** In the table, not in the file — kept (merge) or cleared (replace). */
  missing_from_file: string[];
  /** "FILE_NAME -> LIVE_NAME", matched ignoring case. */
  case_remapped: string[];
  /** Match several live columns ignoring case — skipped. */
  ambiguous: string[];
  new: number;
  changed: number;
  unchanged: number;
  cleared: number;
  changes: TableColumnChange[];
  /** Table-level fields the import alters ("created" for a new table row). */
  table_fields_changed: string[];
  truncated: boolean;
}

export interface TableAnnotationImportResult extends AnnotationImportResult {
  table_name: string;
  /** The table the FILE describes — differs when applied to a renamed table. */
  source_table_name: string;
  renamed: boolean;
  /** True for the preview: computed by a rolled-back run of the real import. */
  dry_run: boolean;
  column_diff: TableColumnDiff;
}

/** Import from DDL column comments. */
export type CommentImportMode = 'fill_empty' | 'overwrite';

export interface ColumnCommentItem {
  table_name: string;
  column_name: string;
  /** fill = no text yet · conflict = differs from text already written ·
   *  same = identical · stale = column/table marked dropped (skipped). */
  status: 'fill' | 'conflict' | 'same' | 'stale';
  comment: string;
  current: string | null;
}

export interface ColumnCommentPreview {
  datasource_id: string;
  schema_name: string;
  comments_found: number;
  fill: number;
  conflict: number;
  same: number;
  stale: number;
  /** Null when the live column list could not be read. */
  live_columns: number | null;
  columns_without_comment: number | null;
  tables: { table_name: string; fill: number; conflict: number; same: number; stale: number }[];
  /** Tables outside the NL-to-SQL index today that a fill would bring in. */
  tables_newly_indexable: string[];
  /** Conflicts first, then fills; capped — the counts above stay exact. */
  items: ColumnCommentItem[];
  items_truncated: boolean;
}

export interface ColumnCommentImportResult {
  datasource_id: string;
  schema_name: string;
  /** "selected" when specific columns were ticked ("Choose columns"). */
  mode: CommentImportMode | 'selected';
  columns_created: number;
  columns_updated: number;
  conflicts_kept: number;
  unchanged: number;
  skipped_stale: number;
  /** Ticked columns no longer writable when the server re-planned. */
  skipped_selection?: string[];
  tables_touched: string[];
  tables_newly_indexable: string[];
}

export interface ReconcileResult {
  datasource_id: string;
  schema_name: string;
  /** The exact deviations just re-detected and applied — not necessarily
   * whatever was last previewed via detect-deviations. */
  applied: DeviationReport;
  new_tables_created: number;
  dropped_tables_marked_stale: number;
  new_columns_applied: number;
  dropped_columns_marked_stale: number;
  type_changes_applied: number;
  total_applied: number;
}
