// M11 — API Specifications, SDK & Widgets (Feature 107135, User Story 116901).
// Mirrors api/app/modules/external_api/schemas.py — keep the two in sync.

/** Mirrors API_KEY_PREFIXES in api/app/db/models/api_key.py. */
export type KeyEnvironment = 'live' | 'test';

export interface ApiKeyRecord {
  id: string;
  name: string;
  /** e.g. "ix_live_" — the environment marker. Safe to display. */
  key_prefix: string;
  /** Last 4 chars of the raw key, so operators can tell keys apart. */
  last_four: string;
  scopes: string[];
  created_by: string;
  created_by_name: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
  created_at: string;
  /** Derived server-side — the single definition of "usable right now". */
  is_active: boolean;
}

/**
 * The 201 response from creating a key, and the ONLY shape that ever carries
 * the secret. The backend does not store it; if it's lost the key must be
 * revoked and replaced.
 */
export interface ApiKeyCreatedRecord extends ApiKeyRecord {
  api_key: string;
}

export interface ApiKeyListResult {
  items: ApiKeyRecord[];
  total: number;
}

export interface ApiKeyCreatePayload {
  name: string;
  scopes: string[];
  environment: KeyEnvironment;
}

export interface ApiKeyScopeOption {
  scope: string;
  label: string;
}

export interface ApiKeyScopesResult {
  scopes: ApiKeyScopeOption[];
}
