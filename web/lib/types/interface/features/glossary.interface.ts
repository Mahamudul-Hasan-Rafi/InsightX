/**
 * lib/types/interface/features/glossary.interface.ts
 *
 * M8 — Tools Glossary. Mirrors api/app/modules/glossary/schemas.py. Terms
 * are datasource-scoped — see api/app/db/models/glossary.py's module
 * docstring for why this replaced an earlier free-text related_tables hint.
 */

export interface GlossaryTermCreatePayload {
  keyword: string;
  description: string;
  long_form?: string | null;
  category?: string | null;
  /** Mandatory — which registered datasource (and its schema) this term belongs to. */
  datasource_id: string;
}

/** All fields optional — only send what changed. */
export interface GlossaryTermUpdatePayload {
  keyword?: string;
  description?: string;
  long_form?: string | null;
  category?: string | null;
  datasource_id?: string;
}

export interface GlossaryTerm {
  id: string;
  keyword: string;
  long_form: string | null;
  description: string;
  category: string | null;
  datasource_id: string;
  /** Derived via a JOIN on the backend — the datasource's name and default_schema. */
  datasource_name: string | null;
  schema_name: string | null;
  applied_in_chat: boolean;
  last_applied_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface GlossaryTermListResult {
  items: GlossaryTerm[];
  total: number;
}
