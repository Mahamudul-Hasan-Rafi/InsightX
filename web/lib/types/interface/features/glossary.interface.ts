/**
 * lib/types/interface/features/glossary.interface.ts
 *
 * M8 — Tools Glossary. Mirrors api/app/modules/glossary/schemas.py. Terms
 * are datasource-scoped — see api/app/db/models/glossary.py's module
 * docstring for why this replaced an earlier free-text related_tables hint.
 */

/**
 * Phase B2 (ORBHRM accuracy plan) — binds a business term to EXACT lookup
 * codes, e.g. "sick leave" -> PYCODMAS PYHDRCDE='LV' PYSOFCDE IN ('003').
 * A bound term is matched automatically against every question for its
 * datasource and becomes a hard constraint in SQL generation, so it must be
 * set by someone who knows the organisation's convention.
 */
export interface ResolvesTo {
  table: string;
  discriminator: string;
  discriminator_value: string;
  code_column: string;
  codes: string[];
  note?: string | null;
}

export interface GlossaryTermCreatePayload {
  keyword: string;
  description: string;
  long_form?: string | null;
  category?: string | null;
  /** Mandatory — which registered datasource (and its schema) this term belongs to. */
  datasource_id: string;
  resolves_to?: ResolvesTo | null;
}

/** All fields optional — only send what changed. */
export interface GlossaryTermUpdatePayload {
  keyword?: string;
  description?: string;
  long_form?: string | null;
  category?: string | null;
  datasource_id?: string;
  /** Send `null` to CLEAR the binding; omit the key to keep it. */
  resolves_to?: ResolvesTo | null;
}

export interface GlossaryTerm {
  id: string;
  keyword: string;
  long_form: string | null;
  description: string;
  category: string | null;
  /** null only for a built-in (global) entry — see `is_builtin`. */
  datasource_id: string | null;
  /**
   * Code-defined, read-only, listed on every datasource — e.g. the
   * `@schema-exploration` mode switch (api/app/modules/glossary/builtin_terms.py).
   * Its id is not a UUID (`builtin:…`) and must never be sent as a
   * glossary_term_id; selecting it only inserts the `@keyword` text.
   */
  is_builtin?: boolean;
  /** Derived via a JOIN on the backend — the datasource's name and default_schema. */
  datasource_name: string | null;
  schema_name: string | null;
  applied_in_chat: boolean;
  last_applied_at: string | null;
  resolves_to: ResolvesTo | null;
  /** Advisory: codes not found in the indexed code catalog. Never blocks a save. */
  resolves_to_warnings?: string[];
  created_at: string;
  updated_at: string;
}

export interface GlossaryTermListResult {
  items: GlossaryTerm[];
  total: number;
}
