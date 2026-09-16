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

/** Mirrors the CHECK constraint on column_annotations.sensitivity_tag (backend). */
export type SensitivityTag = 'public' | 'internal' | 'confidential' | 'restricted';

export interface ColumnAnnotationItem {
  column_name: string;
  annotation: string | null;
  /** True if this column contains personally identifiable information. */
  pii_flag: boolean;
  /** Data-classification level, or null if not yet classified. */
  sensitivity_tag: SensitivityTag | null;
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

export interface TableAnnotationPutPayload {
  description?: string | null;
  annotations: ColumnAnnotationItem[];
}

export interface TableAnnotationResult {
  datasource_id: string;
  schema_name: string;
  table_name: string;
  description: string | null;
  column_annotations: ColumnAnnotationItem[];
  // Schema deviation tracking (US 116892).
  needs_review: boolean;
  is_stale: boolean;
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
  created_at: string;
  updated_at: string;
}

export interface RelationshipCreatePayload {
  from_table: string;
  from_column: string;
  to_table: string;
  to_column: string;
  relationship_type: RelationshipType;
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
  /** True when a name list was capped; the counts above stay exact. */
  skipped_truncated: boolean;

  /**
   * False when the target database could not be introspected. The import still
   * ran, but nothing was checked against the live schema — so the result must
   * be shown as a warning, never a plain success.
   */
  validated_against_live_schema: boolean;
  warnings: string[];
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
