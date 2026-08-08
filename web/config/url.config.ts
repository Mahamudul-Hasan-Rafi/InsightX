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
 * this runs once when the module is first imported. In the Docker image, the
 * value inlined at build time is a fixed placeholder token, not a real URL —
 * scripts/inject-runtime-env.ts swaps it for the real one from the running
 * container's environment before the server starts, so this check still
 * reflects the real deployment's config, just resolved at container start
 * instead of image build. See that script for why.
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

/**
 * Where the Socket.IO client connects (see lib/utils/socket.utils.ts) —
 * deliberately separate from `baseURL`. `baseURL` may point at the
 * FRONTEND's own origin (e.g. in Docker, where Next.js's rewrites() proxy
 * /api/* server-side to the real backend) — that's fine for plain HTTP, but
 * Next's rewrites do NOT reliably proxy a WebSocket Upgrade handshake, so
 * routing the socket through the same path leaves it stuck reconnecting
 * forever in exactly that setup. The socket instead always connects
 * DIRECTLY to the backend's own publicly-reachable address. Defaults to
 * `baseURL` when unset, which is correct for local dev (baseURL already IS
 * the backend's own address there) — only a proxied deployment like Docker
 * needs to set this explicitly to the backend's real host:port.
 */
export const socketURL = (
  process.env.NEXT_PUBLIC_SOCKET_URL || baseURL
).replace(/\/+$/, "");

// ---------------------------------------------------------------------------
// Auth BFF — browser redirects and identity endpoints
// All served by the backend; tokens live in HttpOnly cookies only.
// ---------------------------------------------------------------------------

/** GET — redirects browser to Keycloak login (PKCE S256). */
export const getAuthLogin = `${baseURL}/api/auth/login`;

/** GET — returns the current user's identity decoded from token cookies. */
export const getAuthMe = `${baseURL}/api/auth/me`;

/** GET — clears auth cookies and redirects browser to /login. */
export const getAuthLogout = `${baseURL}/api/auth/logout`;

/** POST — exchanges the refresh_token cookie for a fresh access_token. */
export const postAuthRefresh = `${baseURL}/api/auth/refresh`;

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
export const getDatasourceSearch = (
  id: string,
  schemaName: string,
  query: string,
) =>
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
export const getDatasourceColumns = (
  id: string,
  schemaName: string,
  tableName: string,
) =>
  `${baseURL}/api/v1/datasources/${id}/columns` +
  `?schema_name=${encodeURIComponent(schemaName)}&table_name=${encodeURIComponent(tableName)}`;

/** GET existing annotations for a table (description + per-column text). */
export const getTableAnnotations = (
  id: string,
  schemaName: string,
  tableName: string,
) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/${encodeURIComponent(tableName)}`;

/** PUT save annotations for a table (upserts description + column annotations). */
export const putTableAnnotations = (
  id: string,
  schemaName: string,
  tableName: string,
) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/${encodeURIComponent(tableName)}`;

/** GET all relationships defined for a schema. */
export const getSchemaRelationships = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/relationships`;

/** POST create a new relationship within a schema. */
export const postSchemaRelationship = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/relationships`;

/** DELETE a specific relationship by id. */
export const deleteSchemaRelationship = (
  id: string,
  schemaName: string,
  relId: string,
) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/relationships/${relId}`;

/**
 * POST AI-generate a table's description + column annotations (SSE stream).
 * Body: { datasource_id, schema_name, table_name, overwrite }
 */
export const postGenerateAnnotations = `${baseURL}/api/v1/annotations/generate`;

/**
 * GET all (datasource, schema) pairs that have any annotations — the
 * source picklist for the Copy Annotations modal. Optionally exclude a
 * datasource (typically the current destination) so the picker cannot
 * offer to copy a datasource to itself.
 */
export const getCopyAnnotationSources = (excludeDatasourceId?: string) => {
  const base = `${baseURL}/api/v1/annotations/copy-sources`;
  return excludeDatasourceId
    ? `${base}?exclude_datasource_id=${encodeURIComponent(excludeDatasourceId)}`
    : base;
};

/**
 * POST copy table + column annotations from one datasource to another.
 * Body: CopyAnnotationsPayload (see lib/types/interface/features/annotation.interface.ts).
 * Response: CopyAnnotationsResult with per-table + unmatched-column details.
 */
export const postCopyAnnotations = `${baseURL}/api/v1/annotations/copy`;

// ---------------------------------------------------------------------------
// NL-to-SQL (M3) — natural language querying
// ---------------------------------------------------------------------------
/**
 * POST run a full NL-to-SQL pipeline (generate + execute) in one request.
 * Body: { schema_name: string, question: string }
 * Response: NLQueryResponse (sql, columns, rows, narrative, ...)
 */
export const postNLQuery = (datasourceId: string) =>
  `${baseURL}/api/v1/nl-query/${datasourceId}/query`;

/**
 * POST generate SQL from a question WITHOUT executing it (preview step).
 * Body: { schema_name: string, question: string }
 * Response: GenerateSQLResponse (query_id, sql, tables_used, ...)
 */
export const postGenerateSQL = (datasourceId: string) =>
  `${baseURL}/api/v1/nl-query/${datasourceId}/generate`;

/**
 * POST execute a previously-generated (and optionally user-edited) SQL.
 * Body: { query_id: string, sql: string }
 * Response: ExecuteSQLResponse (columns, rows, row_count, exec_ms, narrative)
 */
export const postExecuteSQL = (datasourceId: string) =>
  `${baseURL}/api/v1/nl-query/${datasourceId}/execute`;

/**
 * POST build pgvector embeddings + AGE graph for a schema.
 * Body: { schema_name: string }
 * Must be called once per schema before /query will work.
 * Response: IndexSchemaResponse (indexed_tables, age_graph)
 */
export const postIndexSchema = (datasourceId: string) =>
  `${baseURL}/api/v1/nl-query/${datasourceId}/index`;

/**
 * GET list recent NL query history for a datasource.
 * Query params: limit (1-100, default 20)
 */
export const getNLQueryHistory = (datasourceId: string, limit = 20) =>
  `${baseURL}/api/v1/nl-query/${datasourceId}/history?limit=${limit}`;

/**
 * GET distinct, previously thumbs-up'd questions for a datasource/schema —
 * for populating the chat empty-state "suggested prompt" cards with real,
 * validated queries instead of hardcoded examples.
 * Query params: schema_name (required), limit (1-20, default 4)
 */
export const getNLQuerySuggestions = (
  datasourceId: string,
  schemaName: string,
  limit = 4,
) =>
  `${baseURL}/api/v1/nl-query/${datasourceId}/suggestions?schema_name=${encodeURIComponent(schemaName)}&limit=${limit}`;

/**
 * POST record thumbs-up/thumbs-down on a query result.
 * Body: { is_correct: boolean }
 */
export const postNLQueryFeedback = (datasourceId: string, queryId: string) =>
  `${baseURL}/api/v1/nl-query/${datasourceId}/feedback/${queryId}`;

/**
 * GET Ollama health check — shows which models are available.
 * No auth required.
 */
export const getNLQueryHealth = () => `${baseURL}/api/v1/nl-query/health`;

// ---------------------------------------------------------------------------
// Chat (M3) — conversation CRUD (plain REST). Sending a message is NOT here —
// it goes over Socket.IO instead (see web/lib/utils/socket.utils.ts) for
// realtime delivery with automatic long-polling → WebSocket upgrade.
// ---------------------------------------------------------------------------

/** POST create a new conversation. Body: { datasource_id, schema_name } */
export const postConversation = `${baseURL}/api/v1/chat/conversations`;

/** GET list the caller's conversations, newest first. */
export const getConversations = `${baseURL}/api/v1/chat/conversations`;

/**
 * GET a single conversation.
 * Pass `limit` to fetch only the most recent N messages instead of the full
 * thread — used by reconnect reconciliation, which only needs to check
 * whether one stranded turn resolved, not replay the whole conversation.
 */
export const getConversation = (id: string, limit?: number) =>
  `${baseURL}/api/v1/chat/conversations/${id}` +
  (limit ? `?limit=${limit}` : "");
export const deleteConversation = (id: string) =>
  `${baseURL}/api/v1/chat/conversations/${id}`;

// ---------------------------------------------------------------------------
// Insights (M4) — "Save as Insight" generates a whole-conversation PDF report.
// ---------------------------------------------------------------------------

/**
 * GET list / POST generate share the collection URL.
 *
 * `conversationId` (optional): restricts the list to insights whose CURRENT
 * head version was produced by that conversation — used by SaveInsightModal's
 * "update existing" picker so it isn't bounded by a fixed page size (see
 * `matchesInsightsList` below for why revalidation targets this whole family
 * of keys rather than one specific limit/offset/conversationId combination).
 */
export const getInsights = (
  limit = 20,
  offset = 0,
  conversationId?: string | null,
) => {
  const base = `${baseURL}/api/v1/insights/?limit=${limit}&offset=${offset}`;
  return conversationId
    ? `${base}&conversation_id=${encodeURIComponent(conversationId)}`
    : base;
};

/**
 * SWR global-mutate matcher for every getInsights(...) cache entry,
 * regardless of its limit/offset/conversationId — use via
 * `mutate(matchesInsightsList)`. A single hardcoded `mutate(getInsights(10,
 * 0))` only invalidates that ONE literal key and silently misses any other
 * limit/offset/conversationId variant reading the same underlying
 * collection (e.g. SaveInsightModal's conversation-scoped list).
 */
export const matchesInsightsList = (key: unknown): boolean =>
  typeof key === "string" && key.startsWith(`${baseURL}/api/v1/insights/?`);

/** POST { conversation_id, title } — creates a NEW report (v1). */
export const postInsight = `${baseURL}/api/v1/insights/`;

/** GET one saved insight — includes a fresh pre-signed PDF download URL for the head version. */
export const getInsight = (id: string) => `${baseURL}/api/v1/insights/${id}`;

/** PATCH { title } — rename only (does not bump the version; M5). */
export const patchInsight = (id: string) => `${baseURL}/api/v1/insights/${id}`;

/** DELETE a saved insight (and every version's PDF). */
export const deleteInsight = (id: string) => `${baseURL}/api/v1/insights/${id}`;

/** GET a short-lived, pre-signed download URL for the insight's current head PDF. */
export const getInsightDownloadUrl = (id: string) =>
  `${baseURL}/api/v1/insights/${id}/download`;

// ---------------------------------------------------------------------------
// Insight History & Versioning (M5) — Feature 107129.
// Every save-as-new-version appends a row; restore appends another rather
// than deleting. Rename (PATCH) does NOT bump the version.
// ---------------------------------------------------------------------------

/** POST { conversation_id } — add another version to an existing report by regenerating its PDF. */
export const postInsightVersion = (id: string) =>
  `${baseURL}/api/v1/insights/${id}/versions`;

/** GET the version timeline, newest first. Defaults to the 20/page the UI paginates at. */
export const getInsightVersions = (id: string, limit = 20, offset = 0) =>
  `${baseURL}/api/v1/insights/${id}/versions?limit=${limit}&offset=${offset}`;

/** GET a pre-signed download URL for ONE specific version's PDF (History tab per-row button). */
export const getInsightVersionDownloadUrl = (
  id: string,
  versionNumber: number,
) => `${baseURL}/api/v1/insights/${id}/versions/${versionNumber}/download`;

/** POST — restore to a previous version. Appends a NEW version; never destructive. */
export const postInsightVersionRestore = (id: string, versionNumber: number) =>
  `${baseURL}/api/v1/insights/${id}/versions/${versionNumber}/restore`;

/** GET the full audit trail (create/update/new_version/restore/share/export/delete). */
export const getInsightAuditLog = (id: string, limit = 50, offset = 0) =>
  `${baseURL}/api/v1/insights/${id}/audit-log?limit=${limit}&offset=${offset}`;

// ---------------------------------------------------------------------------
// Insight Export & Share (M6) — Feature 107130.
// Export is PDF-only; a report has no other exportable form. Returns the FILE
// itself with a Content-Disposition filename following Story 115258's pattern.
// ---------------------------------------------------------------------------

/** GET the insight as a PDF download with the Story 115258 filename. Navigate to trigger. */
export const getInsightExport = (id: string) =>
  `${baseURL}/api/v1/insights/${id}/export?format=pdf`;

/** POST { visibility, allowed_emails?, expires_at?, watermark? }. */
export const postInsightShare = (id: string) =>
  `${baseURL}/api/v1/insights/${id}/share`;

/** GET every share link for an insight — including revoked and expired ones. */
export const getInsightShares = (id: string) =>
  `${baseURL}/api/v1/insights/${id}/shares`;

/** DELETE — soft-revokes a share link immediately. Returns the updated share. */
export const deleteInsightShare = (id: string, token: string) =>
  `${baseURL}/api/v1/insights/${id}/share/${encodeURIComponent(token)}`;

// ---------------------------------------------------------------------------
// Public share surface (M6) — NO AUTHENTICATION.
// Backs /share/{token} and /embed/{token}. Fetch with publicGet from
// lib/utils/public-fetch.utils.ts, NOT the authFetch-backed get() helper —
// that one redirects anonymous callers to Keycloak, defeating the whole point.
// ---------------------------------------------------------------------------

/** GET the shared report (narrow public shape — title, watermark, PDF URL only). */
export const getPublicInsight = (token: string) =>
  `${baseURL}/api/v1/public/insights/${encodeURIComponent(token)}`;

// ---------------------------------------------------------------------------
// Shared chat artifacts (M4) — the "Shared files" sidebar drawer.
// Backed by MinIO; see docs/MINIO_SETUP.md.
// ---------------------------------------------------------------------------

/**
 * GET list the current user's shared artifacts (CSV exports, chart specs).
 *
 * `conversationId` (optional): scopes the listing to a single chat.
 * Used by the Insight page's Shared Files drawer so opening it while
 * chat A is active shows only chat A's artifacts, not chat B's. Omit
 * for a global "all my artifacts" listing.
 */
export const getArtifacts = (
  limit = 30,
  offset = 0,
  conversationId?: string | null,
) => {
  const base = `${baseURL}/api/v1/artifacts/?limit=${limit}&offset=${offset}`;
  return conversationId
    ? `${base}&conversation_id=${encodeURIComponent(conversationId)}`
    : base;
};

/** GET a short-lived pre-signed download URL for one artifact. */
export const getArtifactDownloadUrl = (id: string) =>
  `${baseURL}/api/v1/artifacts/${id}/download`;

/** DELETE one shared artifact (removes both the DB row and the MinIO object). */
export const deleteArtifact = (id: string) =>
  `${baseURL}/api/v1/artifacts/${id}`;

/** POST a client-rendered chart PNG (multipart/form-data) as a shared artifact. */
export const postChartImageArtifact = () =>
  `${baseURL}/api/v1/artifacts/chart-image`;

/** POST { title, columns, rows, message_id, conversation_id } — saves a result table as a CSV artifact. */
export const postCsvArtifact = () => `${baseURL}/api/v1/artifacts/csv`;

// ---------------------------------------------------------------------------
// Glossary (M8) — shared vocabulary + composer "@" mentions.
// ---------------------------------------------------------------------------

/** GET list, optionally scoped to one datasource (used by the "@" picker). */
export const getGlossaryTerms = (datasourceId?: string) =>
  `${baseURL}/api/v1/glossary/` +
  (datasourceId ? `?datasource_id=${datasourceId}` : "");
/** POST create shares the collection URL (unfiltered). */
export const postGlossaryTerm = `${baseURL}/api/v1/glossary/`;

/** GET one term. */
export const getGlossaryTerm = (id: string) =>
  `${baseURL}/api/v1/glossary/${id}`;

/** PUT edit a term. */
export const putGlossaryTerm = (id: string) =>
  `${baseURL}/api/v1/glossary/${id}`;

/** DELETE a term. */
export const deleteGlossaryTerm = (id: string) =>
  `${baseURL}/api/v1/glossary/${id}`;

// ---------------------------------------------------------------------------
// Model Configuration (M9) — per-tenant Ollama/OpenRouter picks.
// Reads are open to any authenticated user; writes are gated on the
// `insightx-admin` realm role (see api/app/modules/model_config/router.py).
// ---------------------------------------------------------------------------

/** GET the tenant's effective config — includes has_api_key: bool, never the raw key. */
export const getModelConfig = `${baseURL}/api/v1/model-config`;

/** PUT partial update. Admin-only. */
export const putModelConfig = `${baseURL}/api/v1/model-config`;

/** DELETE the saved OpenRouter API key (and force use_cloud=false). Admin-only. */
export const deleteOpenrouterKey = `${baseURL}/api/v1/model-config/openrouter-key`;

/** GET installed local Ollama models (from the tenant's ollama_base_url). */
export const getModelConfigAvailableLocal = `${baseURL}/api/v1/model-config/available/local`;

/** GET OpenRouter catalog for this tenant's saved key. */
export const getModelConfigAvailableCloud = `${baseURL}/api/v1/model-config/available/cloud`;

/** POST validate a candidate OpenRouter key without persisting it. Admin-only. */
export const postModelConfigTestOpenrouter = `${baseURL}/api/v1/model-config/test-openrouter`;

// ---------------------------------------------------------------------------
// Knowledge Graph — Schema-Matching Discovery
// ---------------------------------------------------------------------------
// Offline pipeline that discovers implicit relationships between columns
// (no FK constraint required) via vector similarity + live-data
// containment verification. Approved candidates are written into
// `table_relationships` — the same table the live SQL-generation pipeline
// reads — with discovery_method='value_overlap_verified'.
//
// See api/app/modules/knowledge_graph/ and the "Schema Discovery" tab
// inside a datasource's browser view (web/app/datasource/page.tsx).

/** GET Neo4j connectivity check. Public — no auth required. */
export const getKGHealth = `${baseURL}/api/v1/knowledge-graph/health`;

/**
 * GET the entire current Apache AGE graph for a datasource — every table
 * node and JOINS_ON edge, not scoped to any query. This is the LIVE
 * join-path graph M3 SQL generation reads (api/app/modules/nl_query/
 * schema_graph.py), distinct from the offline Neo4j discovery pipeline
 * every other endpoint on this page belongs to. Powers the chat "View
 * knowledge graph" affordance — rendered as the backdrop with a specific
 * message's join_paths highlighted on top.
 */
export const getKGFullGraph = (datasourceId: string) =>
  `${baseURL}/api/v1/knowledge-graph/${datasourceId}/graph`;

/**
 * POST run the discovery pipeline for a schema. Body: { schema_name: string }.
 * Long-running (batch embedding + per-candidate live-data verification) —
 * expect several minutes on a large schema.
 */
export const postKGDiscover = (datasourceId: string) =>
  `${baseURL}/api/v1/knowledge-graph/${datasourceId}/discover`;

/**
 * GET one page of the human review queue — value-overlap-verified candidates
 * awaiting a decision. Server-paginated (`limit`/`offset` map to Cypher
 * SKIP/LIMIT on the backend) so a schema with hundreds of verified
 * candidates doesn't transfer the full queue on every SWR re-fetch.
 */
export const getKGCandidates = (
  datasourceId: string,
  schemaName: string,
  limit: number,
  offset: number,
) =>
  `${baseURL}/api/v1/knowledge-graph/${datasourceId}/candidates` +
  `?schema_name=${encodeURIComponent(schemaName)}&limit=${limit}&offset=${offset}`;

/** POST approve a candidate — writes it into table_relationships. */
export const postKGApproveCandidate = (
  datasourceId: string,
  candidateId: string,
  schemaName: string,
) =>
  `${baseURL}/api/v1/knowledge-graph/${datasourceId}/candidates/${encodeURIComponent(candidateId)}/approve` +
  `?schema_name=${encodeURIComponent(schemaName)}`;

/**
 * POST reject a candidate — never reaches table_relationships. `schemaName`
 * is required so the backend can verify the candidate actually belongs to
 * this datasource+schema before discarding it.
 */
export const postKGRejectCandidate = (
  datasourceId: string,
  candidateId: string,
  schemaName: string,
) =>
  `${baseURL}/api/v1/knowledge-graph/${datasourceId}/candidates/${encodeURIComponent(candidateId)}/reject` +
  `?schema_name=${encodeURIComponent(schemaName)}`;
/**
 * GET aggregated LLM token usage & estimated cost for the caller's tenant
 * (M9 Story 115263). Any authenticated user can read.
 * `period` defaults to 'month' — same window the budget banner uses.
 */
export const getModelConfigUsage = (
  period: "today" | "week" | "month" = "month",
) => `${baseURL}/api/v1/model-config/usage?period=${period}`;
