/**
 * lib/types/interface/features/codeDomain.interface.ts
 *
 * Value grounding (ORBHRM accuracy plan, Phase B1), generalised by migration
 * 0026: a lookup table is declared ON ITS OWN and every structure hint is
 * optional. Mirrors api/app/modules/code_domains/schemas.py.
 */

/**
 * How OTHER tables reference a code in this lookup:
 *  - "concatenated": discriminator || code (ORBHRM stores 'CT002') — category only
 *  - "code_only":    just the code ('002')
 *  - "parts":        a composite key stored column by column
 */
export type CodeReferenceFormat = "concatenated" | "code_only" | "parts";

/** What structure a declaration has — "flat" means no hint at all. */
export type LookupStructureKind = "flat" | "category" | "hierarchy";

export interface RowFilter {
  column: string;
  value: string;
}

/**
 * The OPTIONAL structure of a declared lookup table. Sent whole on create and
 * on edit (PATCH replaces it). Every field may be null.
 */
export interface CodeLookupStructure {
  /** Row identity for composite / PK-less tables. Null = primary key, else fingerprint. */
  key_columns: string[] | null;
  code_column: string | null;
  label_column: string | null;
  /** Category hint: a column splitting rows into domains (needs code + label). */
  discriminator_column: string | null;
  /** Hierarchy hint: the column holding a row's PARENT code (needs code). */
  parent_column: string | null;
  /** Parent values meaning "top-level row"; null in the list = parent IS NULL. */
  root_markers: (string | null)[] | null;
  /** AND-ed column = value conditions selecting the lookup's rows. */
  row_filters: RowFilter[] | null;
  reference_format: CodeReferenceFormat;
}

export interface CodeLookupSourceCreatePayload extends CodeLookupStructure {
  schema_name: string;
  table_name: string;
}

export interface CodeLookupSource extends CodeLookupStructure {
  id: string;
  schema_name: string;
  table_name: string;
  structure: LookupStructureKind;
  row_filters: RowFilter[];
  domain_count: number;
  /** Rows with a human annotation (0026). */
  annotated_rows: number;
  /** Annotated rows not found in the database on the last index. */
  stale_rows: number;
  created_by: string;
  created_at: string;
}

/** A live table a lookup may be declared on (the declare dropdown). */
export interface TableOption {
  name: string;
  column_count: number;
}

export interface TableOptionsResult {
  tables: TableOption[];
}

export interface CodeValue {
  code: string;
  label: string;
  /** The annotation of the value's source row, when one exists (0026). */
  note?: string | null;
}

/** Only `approved` labels ever reach retrieval or the SQL prompt. */
export type DomainLabelStatus = "unlabelled" | "proposed" | "approved" | "rejected";

/** category = one discriminator value; hierarchy = one parent and its children. */
export type DomainKind = "category" | "hierarchy";

export interface CodeDomainItem {
  id: string;
  source_id: string;
  domain_kind: DomainKind;
  table_name: string;
  /** The discriminator column — or, for a hierarchy group, the parent column. */
  discriminator_column: string;
  /** The discriminator value — or, for a hierarchy group, the parent code. */
  discriminator_value: string;
  code_column: string;
  label_column: string | null;
  proposed_label: string | null;
  label_status: DomainLabelStatus;
  domain_label: string | null;
  value_count: number;
  values: CodeValue[];
  /** True when `values` is a preview of a larger domain. */
  values_truncated: boolean;
  indexed_at: string;
}

export interface CodeDomainListResult {
  items: CodeDomainItem[];
  total: number;
}

export interface IndexCodeDomainsResult {
  sources: number;
  domains_total: number;
  embedded: number;
  unchanged: number;
  deleted: number;
  rows_checked: number;
  rows_stale: number;
  rows_embedded: number;
  truncated: string[];
  errors: string[];
}

export interface ApproveLabelPayload {
  /** Optional reviewer edit of the proposed label. */
  label?: string | null;
}

// ── Row data + row annotations (0026) ────────────────────────────────────────

export type RowKeyKind = "pk" | "declared" | "fingerprint";

export interface CodeRowAnnotation {
  id: string;
  source_id: string;
  table_name: string;
  row_key: Record<string, string | null>;
  row_key_hash: string;
  key_kind: RowKeyKind;
  /** Ungoverned column values of the row when it was last seen. */
  row_snapshot: Record<string, string | null>;
  annotation: string;
  synonyms: string[] | null;
  is_stale: boolean;
  updated_by: string;
  updated_at: string;
}

export interface RowAnnotationPayload {
  row_key: Record<string, string | null>;
  annotation: string;
  synonyms?: string[] | null;
}

/** One AI-suggested row annotation ("Generate with AI" on the data grid). A
 *  draft until the steward saves it through the ordinary row PUT. */
export interface GeneratedRowSuggestion {
  row_key: Record<string, string | null>;
  row_key_hash: string;
  /** Strictly ungoverned columns only — exactly what the model was shown. */
  values: Record<string, string | null>;
  annotation: string;
  synonyms: string[] | null;
  /** The row's current note, when Overwrite replaced one. */
  existing: string | null;
}

/** The `start` event of a row-generation run. */
export interface RowGenerationStart {
  table_name: string;
  key_kind: string;
  key_columns: string[];
  columns: string[];
  /** Governed columns never read or sent to the model. */
  withheld_columns: string[];
  rows_read: number;
  to_generate: number;
  skipped_annotated: number;
  /** More rows exist than one run reads. */
  truncated: boolean;
}

export interface DataColumn {
  name: string;
  type: string;
  is_key: boolean;
  /** Values are shown as ••• for this viewer (confidential / PII). */
  masked: boolean;
}

export interface DataRow {
  values: unknown[];
  row_key: Record<string, string | null>;
  row_key_hash: string;
  annotation: CodeRowAnnotation | null;
}

export interface DataPageResult {
  table_name: string;
  key_kind: RowKeyKind;
  key_columns: string[];
  columns: DataColumn[];
  /** Restricted for this viewer — not read at all. */
  hidden_columns: string[];
  rows: DataRow[];
  offset: number;
  limit: number;
  has_more: boolean;
  /** Total matching rows (first page only; null when unavailable). */
  total: number | null;
  filters_applied: RowFilter[];
}
