/**
 * lib/types/interface/features/codeDomain.interface.ts
 *
 * Value grounding (ORBHRM accuracy plan, Phase B1). Mirrors
 * api/app/modules/code_domains/schemas.py.
 */

/**
 * How OTHER tables reference a code in this lookup:
 *  - "concatenated": discriminator || code (ORBHRM stores 'CT002')
 *  - "code_only":    just the code ('002')
 */
export type CodeReferenceFormat = "concatenated" | "code_only";

export interface CodeLookupSourceCreatePayload {
  schema_name: string;
  table_name: string;
  discriminator_column: string;
  code_column: string;
  label_column: string;
  /** Optional structured row filter — both or neither. */
  filter_column?: string | null;
  filter_value?: string | null;
  reference_format: CodeReferenceFormat;
}

export interface CodeLookupSource extends CodeLookupSourceCreatePayload {
  id: string;
  domain_count: number;
  created_by: string;
  created_at: string;
}

export interface CodeValue {
  code: string;
  label: string;
}

/** Only `approved` labels ever reach retrieval or the SQL prompt. */
export type DomainLabelStatus = "unlabelled" | "proposed" | "approved" | "rejected";

export interface CodeDomainItem {
  id: string;
  source_id: string;
  table_name: string;
  discriminator_column: string;
  discriminator_value: string;
  code_column: string;
  label_column: string;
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
  truncated: string[];
  errors: string[];
}

export interface ApproveLabelPayload {
  /** Optional reviewer edit of the proposed label. */
  label?: string | null;
}
