// web/config/url.config.ts
//
// PURPOSE:
//   The single source of truth for every backend URL the web app talks to.
//   Hostnames live ONLY here (read from env); no other file may hardcode a host
//   or read process.env for an API URL.
//
// CONVENTIONS:
//   - Static endpoints  → string constants.
//   - Parameterized URLs → functions returning a string.
//   - Names are verb-prefixed after the HTTP method (get… / post… / put… / delete…).
//
// Adding an endpoint = add ONE entry here, then a typed hook call. Nothing else.

/**
 * Reads a required NEXT_PUBLIC_ env var, throwing a clear error if it is missing.
 * `process.env.NEXT_PUBLIC_*` is statically inlined by Next.js at build time, so
 * this runs once when the module is first imported.
 */
function requireEnv(name: string, value: string | undefined): string {
  if (!value) {
    throw new Error(
      `Missing required environment variable ${name}. ` +
        `Add it to web/.env (see web/.env.example).`,
    );
  }
  // Strip a trailing slash so endpoint templates can always start with "/".
  return value.replace(/\/+$/, "");
}

export const baseURL = requireEnv(
  "NEXT_PUBLIC_BASE_URL",
  process.env.NEXT_PUBLIC_BASE_URL,
);

// ---------------------------------------------------------------------------
// Keycloak / OIDC — config + endpoints (the ONLY place these env vars are read)
// ---------------------------------------------------------------------------

export const keycloakURL = requireEnv(
  "NEXT_PUBLIC_KEYCLOAK_URL",
  process.env.NEXT_PUBLIC_KEYCLOAK_URL,
);
export const keycloakRealm = requireEnv(
  "NEXT_PUBLIC_KEYCLOAK_REALM",
  process.env.NEXT_PUBLIC_KEYCLOAK_REALM,
);
export const keycloakClientId = requireEnv(
  "NEXT_PUBLIC_KEYCLOAK_CLIENT_ID",
  process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID,
);

/** Base path for the realm's OpenID Connect endpoints. */
const keycloakOidcBase = `${keycloakURL}/realms/${keycloakRealm}/protocol/openid-connect`;

/** GET the authenticated user's profile claims (Bearer token required). */
export const getKeycloakUserInfo = `${keycloakOidcBase}/userinfo`;

/** POST RP-initiated (back-channel) logout — ends the SSO session. */
export const postKeycloakLogout = `${keycloakOidcBase}/logout`;

// ---------------------------------------------------------------------------
// Datasources (Module 1) — every endpoint under /api/v1/datasources
// ---------------------------------------------------------------------------

/** GET list / POST create share the collection URL — named per HTTP verb. */
export const getDatasources = `${baseURL}/api/v1/datasources`;
export const postDatasource = `${baseURL}/api/v1/datasources`;

/** POST pre-save connection test (plaintext creds, not persisted). */
export const postDatasourceTest = `${baseURL}/api/v1/datasources/test`;

/** POST upload a TLS cert / Oracle Wallet / Kerberos keytab (multipart). */
export const postDatasourceUpload = `${baseURL}/api/v1/datasources/upload`;

/** POST re-test a saved datasource using its stored credentials. */
export const postDatasourceRetest = (id: string) =>
  `${baseURL}/api/v1/datasources/${id}/test`;

/** GET discover schema objects for a saved datasource. */
export const getDatasourceSchema = (id: string) =>
  `${baseURL}/api/v1/datasources/${id}/schema`;

/** GET one paginated page of tables/views for a single schema. */
export const getDatasourceTables = (
  id: string,
  schemaName: string,
  offset = 0,
  limit = 10,
) =>
  `${baseURL}/api/v1/datasources/${id}/tables` +
  `?schema_name=${encodeURIComponent(schemaName)}&offset=${offset}&limit=${limit}`;

/** GET search tables/views by name within a schema. */
export const getDatasourceSearch = (id: string, schemaName: string, query: string) =>
  `${baseURL}/api/v1/datasources/${id}/search` +
  `?schema_name=${encodeURIComponent(schemaName)}&query=${encodeURIComponent(query)}`;

/** PATCH deactivate a saved datasource (sets is_active=false without deleting). */
export const patchDatasourceDeactivate = (id: string) =>
  `${baseURL}/api/v1/datasources/${id}/deactivate`;

/** DELETE a saved datasource and its encrypted credentials. */
export const deleteDatasourceUrl = (id: string) =>
  `${baseURL}/api/v1/datasources/${id}`;

// ---------------------------------------------------------------------------
// Annotations (Module 2) — every endpoint under /api/v1/annotations
// ---------------------------------------------------------------------------

/** POST trigger background FK relationship discovery for a schema (returns 202). */
export const postSyncRelationships = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/datasources/${id}/sync-relationships?schema_name=${encodeURIComponent(schemaName)}`;

/** GET column metadata (names, types, PK/FK flags) for a single table. */
export const getDatasourceColumns = (id: string, schemaName: string, tableName: string) =>
  `${baseURL}/api/v1/datasources/${id}/columns` +
  `?schema_name=${encodeURIComponent(schemaName)}&table_name=${encodeURIComponent(tableName)}`;

/** GET existing annotations for a table (description + per-column text). */
export const getTableAnnotations = (id: string, schemaName: string, tableName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/${encodeURIComponent(tableName)}`;

/** PUT save annotations for a table (upserts description + column annotations). */
export const putTableAnnotations = (id: string, schemaName: string, tableName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/${encodeURIComponent(tableName)}`;

/** GET all relationships defined for a schema. */
export const getSchemaRelationships = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/relationships`;

/** POST create a new relationship within a schema. */
export const postSchemaRelationship = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/relationships`;

/** DELETE a specific relationship by id. */
export const deleteSchemaRelationship = (id: string, schemaName: string, relId: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/relationships/${relId}`;
