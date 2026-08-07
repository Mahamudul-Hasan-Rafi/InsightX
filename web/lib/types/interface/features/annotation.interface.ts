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

// ---------------------------------------------------------------------------
// Copy Annotations — cross-datasource carryover
// Mirrors api/app/modules/annotations/schemas.py.
// ---------------------------------------------------------------------------

export interface AnnotatedTableInfo {
  table_name: string;
  column_annotation_count: number;
  has_table_description: boolean;
}

export interface AnnotationSource {
  datasource_id: string;
  datasource_name: string;
  engine: string;
  schema_name: string;
  tables: AnnotatedTableInfo[];
  total_columns: number;
}

export interface AnnotationSourceListResult {
  sources: AnnotationSource[];
  count: number;
}

export interface CopyAnnotationsPayload {
  source_datasource_id: string;
  source_schema: string;
  destination_datasource_id: string;
  destination_schema: string;
  overwrite?: boolean;
  table_name_map?: Record<string, string> | null;
  only_tables?: string[] | null;
}

export interface CopiedTableSummary {
  source_table: string;
  destination_table: string;
  table_description_copied: boolean;
  columns_written: number;
  columns_skipped: number;
  columns_unmatched: number;
}

export interface UnmatchedColumn {
  table: string;
  column: string;   // "*" means the whole destination table was missing
  reason: string;
}

export interface CopyAnnotationsResult {
  source_datasource_id: string;
  source_schema: string;
  destination_datasource_id: string;
  destination_schema: string;
  overwrite: boolean;
  tables_copied: number;
  tables_skipped: number;
  total_columns_written: number;
  total_columns_skipped: number;
  total_columns_unmatched: number;
  tables: CopiedTableSummary[];
  unmatched_columns: UnmatchedColumn[];
}
