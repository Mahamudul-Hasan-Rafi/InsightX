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
 * deliberately separate from `baseURL`. Kept as its own setting rather than
 * always deriving from `baseURL` because a WebSocket Upgrade handshake is a
 * different beast from a plain HTTP proxy, and if this app ever grows a
 * `rewrites()`-based `/api/*` proxy in front of `baseURL`, that proxy would
 * NOT reliably carry a WebSocket Upgrade the same way — routing the socket
 * through it would leave it stuck reconnecting forever. Today `next.config.ts`
 * has no `rewrites()` at all: `baseURL` (`NEXT_PUBLIC_BASE_URL`) is the
 * backend's real host:port even in the Docker Compose setup, set directly via
 * `web/.env` / `inject-runtime-env.ts`, so the socket and every other API
 * call already point at the same real address with no proxy layer involved.
 * `socketURL` defaults to `baseURL` when unset, which is correct here —
 * only set it explicitly if a future deployment ever DOES put a proxy in
 * front of `baseURL` and the socket needs to bypass it.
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

/**
 * POST dry-run a connection change on an EXISTING datasource.
 * Body: DatasourcePayload minus `name`. Writes nothing; returns an overlap
 * report saying how much annotation work would survive the repoint.
 */
export const postConnectionPreview = (id: string) =>
  `${baseURL}/api/v1/datasources/${id}/connection-preview`;

/**
 * PUT apply a connection change. Same body as the preview. Preserves existing
 * annotations (they are keyed by datasource + schema, not by host) and 409s
 * if the change would orphan all of them.
 */
export const putDatasourceConnection = (id: string) =>
  `${baseURL}/api/v1/datasources/${id}/connection`;

/** PATCH deactivate a saved datasource (sets is_active=false without deleting). */
export const patchDatasourceDeactivate = (id: string) =>
  `${baseURL}/api/v1/datasources/${id}/deactivate`;

/** DELETE a saved datasource and its encrypted credentials. */
export const deleteDatasourceUrl = (id: string) =>
  `${baseURL}/api/v1/datasources/${id}`;

/**
 * GET table/column annotation counts for a datasource — metadata-DB only, no
 * live connection needed. Powers the delete-confirmation dialog so it can
 * say how much would be lost instead of a generic "cannot be undone".
 */
export const getDatasourceAnnotationSummary = (id: string) =>
  `${baseURL}/api/v1/datasources/${id}/annotation-summary`;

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

/**
 * PATCH set or clear one relationship's join rule (ORBHRM accuracy plan C2).
 * Same path as DELETE; body `{ join_condition: string | null }`.
 */
export const patchSchemaRelationshipJoinRule = (
  id: string,
  schemaName: string,
  relId: string,
) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/relationships/${relId}`;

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

// ── Data Deviation Detection (US 116892) ────────────────────────────────────

/** POST detect schema drift for a schema (read-only). No request body. */
export const postDetectDeviations = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/detect-deviations`;

/** POST re-detect and apply all schema deviations for a schema. No request body. */
export const postReconcileDeviations = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/reconcile`;

/**
 * GET per-table drift flags for a schema.
 *
 * The table grid is built from a LIVE schema browse, so stale tables aren't in
 * it — this is how the grid learns they still exist as annotations, and which
 * live tables have review-pending changes.
 */
export const getDriftSummary = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/drift-summary`;

/**
 * POST clear pending "needs review" flags for a schema.
 *
 * Body: { table_names?: string[] | null, include_tables?: boolean }
 * Omit `table_names` to clear the whole schema; pass a single name for a
 * per-row dismissal.
 *
 * Acknowledges review state only. It does NOT re-scan, reconcile or re-index,
 * and it never touches annotation text, PII/sensitivity tags, `is_stale` or
 * the drift baseline.
 */
export const postMarkReviewed = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/mark-reviewed`;

/**
 * GET this schema's annotations as a portable JSON file.
 *
 * Returns the file BODY (not a pre-signed URL), so call it with
 * `{ responseFormat: "blob" }`. Carries human-authored content only —
 * descriptions, column annotations, PII/sensitivity tags, and manually-created
 * or human-approved relationships. Drift-tracking state and introspected
 * physical metadata are deliberately excluded.
 */
export const getAnnotationExport = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/export`;

/**
 * POST an annotation export file into this schema — the same one it came from,
 * or a different one (carrying a dictionary from a test database to the live
 * one is the point).
 *
 * Body: FormData { file: File, mode: "merge" | "replace" }.
 * Tables and columns absent from the TARGET database are skipped and named in
 * the response rather than written.
 */
export const postAnnotationImport = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/import`;

/**
 * GET one table's annotations as a portable JSON file — the schema export's
 * format narrowed to a single table (its columns, the hand-curated
 * relationships touching it, its lookup declaration; no query rules).
 * Call with `{ responseFormat: "blob" }`.
 */
export const getTableAnnotationExport = (id: string, schemaName: string, tableName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/${encodeURIComponent(tableName)}/export`;

/**
 * POST an annotation file into ONE table.
 *
 * Body: FormData { file: File, mode: "merge" | "replace", dry_run: "true" | "false" }.
 * A one-table file applies even under a different table name; a schema file
 * is searched for this table. `dry_run=true` returns the exact diff without
 * writing anything.
 */
export const postTableAnnotationImport = (id: string, schemaName: string, tableName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/${encodeURIComponent(tableName)}/import`;

/**
 * POST — preview importing the database's own DDL column comments as
 * annotations. Body: { table_names?: string[] } (omit for the whole schema).
 * Writes nothing.
 */
export const postColumnCommentsPreview = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/column-comments/preview`;

/**
 * POST — copy the DDL column comments into column annotations.
 * Body: { mode: "fill_empty" | "overwrite", table_names?: string[] }.
 * The server re-reads the comments; a previous preview is never replayed.
 */
export const postColumnCommentsImport = (id: string, schemaName: string) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/column-comments/import`;

/** DELETE a dropped table's annotation metadata permanently (only valid while is_stale). */
export const deleteTableAnnotation = (
  id: string,
  schemaName: string,
  tableName: string,
) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/${encodeURIComponent(tableName)}`;

/** DELETE a dropped column's annotation metadata permanently (only valid while is_stale). */
export const deleteColumnAnnotation = (
  id: string,
  schemaName: string,
  tableName: string,
  columnName: string,
) =>
  `${baseURL}/api/v1/annotations/${id}/${encodeURIComponent(schemaName)}/${encodeURIComponent(tableName)}/columns/${encodeURIComponent(columnName)}`;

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

/**
 * GET list the caller's conversations, newest first.
 *
 * `limit` grows as the user clicks "Show more" in the sidebar rather than
 * the list being paged with an offset. That is deliberate: conversations are
 * ordered by `updated_at DESC` and EVERY message bumps a conversation back to
 * the top, so the ordering is unstable between two requests. Offset paging
 * over an unstable ordering silently duplicates some rows and skips others;
 * re-requesting a longer prefix always returns a self-consistent list.
 *
 * The endpoint returns a bare array with no total, so the sidebar asks for
 * one MORE row than it intends to render and treats "got the extra one" as
 * "there are more" — see `HISTORY_PAGE_SIZE` in component/layout/Sidebar.tsx.
 */
export const getConversations = (limit = 20) =>
  `${baseURL}/api/v1/chat/conversations?limit=${limit}`;

/**
 * SWR global-mutate matcher for every getConversations(...) cache entry,
 * regardless of its limit — use via `mutate(matchesConversationsList)`.
 *
 * Exists for the same reason `matchesInsightsList` does: once the key
 * carries a query string, a literal `mutate(getConversations(20))` only
 * invalidates that ONE key and silently misses whatever limit the sidebar
 * has actually grown to, so a deleted or renamed conversation would stay on
 * screen until the next full reload.
 */
export const matchesConversationsList = (key: unknown): boolean =>
  typeof key === "string" &&
  key.startsWith(`${baseURL}/api/v1/chat/conversations?`);

/**
 * GET a single conversation.
 * Pass `limit` to fetch only the most recent N messages instead of the full
 * thread — used by reconnect reconciliation, which only needs to check
 * whether one stranded turn resolved, not replay the whole conversation.
 */
export const getConversation = (id: string, limit?: number) =>
  `${baseURL}/api/v1/chat/conversations/${id}` +
  (limit ? `?limit=${limit}` : "");
/** PATCH { title } — rename only; does not touch the conversation's messages. */
export const patchConversation = (id: string) =>
  `${baseURL}/api/v1/chat/conversations/${id}`;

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
// Notifications & Alerts (M7) — the bell drawer + the admin activity trail.
// ---------------------------------------------------------------------------

/** GET the caller's notification feed (own rows + broadcasts, if admin). */
export const getNotifications = (limit = 30, offset = 0, unreadOnly = false) =>
  `${baseURL}/api/v1/notifications/?limit=${limit}&offset=${offset}` +
  (unreadOnly ? "&unread_only=true" : "");

/**
 * GET just the unread count. Separate from the list because the badge polls
 * and the drawer doesn't — no point transferring 30 rows to render one number.
 */
export const getNotificationsUnreadCount = `${baseURL}/api/v1/notifications/unread-count`;

/** PATCH mark one notification as read. */
export const patchNotificationRead = (id: string) =>
  `${baseURL}/api/v1/notifications/${encodeURIComponent(id)}/read`;

/** POST mark every notification the caller can see as read. */
export const postNotificationsReadAll = `${baseURL}/api/v1/notifications/read-all`;

/** GET the paginated, filterable activity trail (admin only). */
export const getActivityLog = (params: {
  limit?: number;
  offset?: number;
  userId?: string | null;
  action?: string | null;
  /**
   * 'user'   — product actions (the Activity Log page)
   * 'access' — sign-in/out events (the Users page's Access log)
   * 'all'    — both
   * Defaults to 'user' server-side; passed explicitly so the caller's
   * intent is visible at the call site rather than inherited silently.
   */
  category?: "user" | "access" | "all" | null;
  dateFrom?: string | null;
  dateTo?: string | null;
} = {}) => {
  const search = new URLSearchParams();
  search.set("limit", String(params.limit ?? 50));
  search.set("offset", String(params.offset ?? 0));
  if (params.userId) search.set("user_id", params.userId);
  if (params.action) search.set("action", params.action);
  if (params.category) search.set("category", params.category);
  if (params.dateFrom) search.set("date_from", params.dateFrom);
  if (params.dateTo) search.set("date_to", params.dateTo);
  return `${baseURL}/api/v1/activity-log/?${search.toString()}`;
};

/**
 * GET the action vocabulary for the filter dropdown (admin only), scoped to
 * one page's category — offering 'Login' in the Activity Log's dropdown would
 * let a user filter to a set that page never shows.
 */
export const getActivityLogActions = (
  category: "user" | "access" | "all" = "user",
) => `${baseURL}/api/v1/activity-log/actions?category=${category}`;

// ---------------------------------------------------------------------------
// User directory (M10) — the Users page's Directory tab. Read-only listing of
// Keycloak realm users; creation/role assignment stay in Keycloak's console.
// ---------------------------------------------------------------------------

/** GET the realm user directory (admin only). */
export const getUsers = (params: {
  search?: string | null;
  limit?: number;
  offset?: number;
} = {}) => {
  const qs = new URLSearchParams();
  qs.set("limit", String(params.limit ?? 50));
  qs.set("offset", String(params.offset ?? 0));
  if (params.search) qs.set("search", params.search);
  return `${baseURL}/api/v1/users/?${qs.toString()}`;
};

// ---------------------------------------------------------------------------
// External API & keys (M11) — the Developers page.
//
// Two different surfaces live here. The /admin/api-keys endpoints are ordinary
// Keycloak-protected admin calls the Developers page makes. The /external/**
// paths are NOT called by this app at all — they exist only so the page can
// display accurate copy-pasteable examples and link to the live reference.
// ---------------------------------------------------------------------------

/** GET list / POST create share the collection URL — named per HTTP verb. */
export const getApiKeys = `${baseURL}/api/v1/admin/api-keys`;
export const postApiKey = `${baseURL}/api/v1/admin/api-keys`;

/** GET the selectable scope vocabulary for the create-key form. */
export const getApiKeyScopes = `${baseURL}/api/v1/admin/api-keys/scopes`;

/** DELETE (soft-revoke) one key. */
export const deleteApiKey = (id: string) =>
  `${baseURL}/api/v1/admin/api-keys/${encodeURIComponent(id)}`;

/**
 * Public base for the third-party surface, shown in the API reference tab and
 * in the curl sample. Derived from baseURL so the examples are actually
 * runnable against this deployment instead of a placeholder host.
 */
export const externalApiBase = `${baseURL}/api/v1/external/nl-query`;

/** Interactive Swagger UI covering ONLY the external surface. */
export const externalApiDocs = `${baseURL}/external/docs`;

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

/**
 * GET OpenRouter EMBEDDING catalog for this tenant's saved key — a
 * separate endpoint from the one above (the chat catalog doesn't list
 * embedding models at all). Each entry reports its actual `dimensions`;
 * the Settings modal filters this list to 1024-dim entries.
 */
export const getModelConfigAvailableCloudEmbed = `${baseURL}/api/v1/model-config/available/cloud-embed`;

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

/** GET discovery-backend health (pgvector + kg_* tables). Public — no auth required. */
export const getKGHealth = `${baseURL}/api/v1/knowledge-graph/health`;

/**
 * POST run the discovery pipeline for a schema. Body: { schema_name: string }.
 * Returns 202 with a job id -- the run itself happens in a BackgroundTask.
 * Poll getKGDiscoverJob for progress and the final summary; see
 * web/lib/utils/job.utils.ts and api/app/core/async_jobs.py.
 */
export const postKGDiscover = (datasourceId: string) =>
  `${baseURL}/api/v1/knowledge-graph/${datasourceId}/discover`;

/**
 * GET the status of a discovery run started by postKGDiscover. Terminal when
 * `terminal` is true, at which point `result` holds the same summary the
 * endpoint used to return synchronously (or `error` holds the reason).
 */
export const getKGDiscoverJob = (datasourceId: string, jobId: string) =>
  `${baseURL}/api/v1/knowledge-graph/${datasourceId}/jobs/${encodeURIComponent(jobId)}`;

/**
 * GET one page of the human review queue — value-overlap-verified candidates
 * awaiting a decision. Server-paginated (`limit`/`offset` map to Cypher
 * SKIP/LIMIT on the backend) so a schema with hundreds of verified
 * candidates doesn't transfer the full queue on every SWR re-fetch.
 *
 * `search` is likewise server-side, for the same reason: only one page is ever
 * in memory, so filtering in the browser would silently miss every match on
 * pages 2..N while the pager kept reporting the unfiltered server total. The
 * param is OMITTED entirely when the term is empty, so the SWR cache key for
 * "no search" is byte-identical to what it was before search existed — an
 * always-present `&search=` would have orphaned every previously cached page.
 */
export const getKGCandidates = (
  datasourceId: string,
  schemaName: string,
  limit: number,
  offset: number,
  search?: string,
) =>
  `${baseURL}/api/v1/knowledge-graph/${datasourceId}/candidates` +
  `?schema_name=${encodeURIComponent(schemaName)}&limit=${limit}&offset=${offset}` +
  (search && search.trim() ? `&search=${encodeURIComponent(search.trim())}` : "");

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

/**
 * GET OpenRouter-style activity of the tenant's OpenRouter key over the last
 * `days` whole days (1 = today), counted in the IANA time zone `tz` —
 * calculated from the app's own call log. Any authenticated user can read.
 */
export const getModelConfigUsageActivity = (days: number, tz: string) =>
  `${baseURL}/api/v1/model-config/usage/activity?days=${days}&tz=${encodeURIComponent(tz)}`;

// ─────────────────────────────────────────────────────────────────────────────
// Value grounding — code annotations (ORBHRM accuracy plan, Phase B1)
// ─────────────────────────────────────────────────────────────────────────────
// Declared code-lookup tables (e.g. ORBHRM PYCODMAS), the embedded catalog of
// their code annotations, and the human review of each domain's label. See
// api/app/modules/code_domains/ and the "Code Annotations" tab.

/** GET list / POST declare lookup sources for a datasource. */
export const getCodeLookupSources = (datasourceId: string, schemaName: string) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/sources?schema_name=${encodeURIComponent(schemaName)}`;
export const postCodeLookupSource = (datasourceId: string) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/sources`;

/** DELETE a lookup source (its domains and row annotations cascade); PATCH its structure. */
export const deleteCodeLookupSource = (datasourceId: string, sourceId: string) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/sources/${encodeURIComponent(sourceId)}`;
export const patchCodeLookupSource = deleteCodeLookupSource;

/** GET live tables a lookup may be declared on (the declare dropdown). */
export const getCodeLookupTableOptions = (datasourceId: string, schemaName: string) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/table-options?schema_name=${encodeURIComponent(schemaName)}`;

/**
 * GET one page of a DECLARED lookup table's rows (TOAD-like grid), governed
 * for the viewer. Every argument is part of the SWR key.
 */
export const getCodeLookupData = (
  datasourceId: string,
  schemaName: string,
  table: string,
  opts: {
    offset: number;
    limit: number;
    sort?: string | null;
    order?: "asc" | "desc";
    filterColumn?: string | null;
    filterText?: string | null;
    applyFilters?: boolean;
  },
) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/data` +
  `?schema_name=${encodeURIComponent(schemaName)}&table=${encodeURIComponent(table)}` +
  `&offset=${opts.offset}&limit=${opts.limit}` +
  (opts.sort ? `&sort=${encodeURIComponent(opts.sort)}&order=${opts.order ?? "asc"}` : "") +
  (opts.filterColumn && opts.filterText
    ? `&filter_column=${encodeURIComponent(opts.filterColumn)}&filter_text=${encodeURIComponent(opts.filterText)}`
    : "") +
  (opts.applyFilters === false ? "&apply_filters=false" : "");

/** GET list / PUT upsert row annotations of one lookup source. */
export const codeLookupRowAnnotations = (datasourceId: string, sourceId: string) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/sources/${encodeURIComponent(sourceId)}/rows`;

/** POST (SSE) AI-suggested annotations for every row of a declared table — drafts only. */
export const postGenerateCodeLookupRows = (datasourceId: string, sourceId: string) =>
  `${codeLookupRowAnnotations(datasourceId, sourceId)}/generate`;

/** DELETE one row annotation by its key hash. */
export const deleteCodeLookupRowAnnotation = (datasourceId: string, sourceId: string, rowKeyHash: string) =>
  `${codeLookupRowAnnotations(datasourceId, sourceId)}/${encodeURIComponent(rowKeyHash)}`;

/**
 * POST read every declared source from the target DB and embed changed domains.
 * Returns 202 with a job id; poll getCodeDomainIndexJob for the outcome.
 */
export const postIndexCodeDomains = (datasourceId: string, schemaName: string) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/index?schema_name=${encodeURIComponent(schemaName)}`;

/** GET the status of an index run started by postIndexCodeDomains. */
export const getCodeDomainIndexJob = (datasourceId: string, jobId: string) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/jobs/${encodeURIComponent(jobId)}`;

/**
 * GET paginated domain catalog. `fullValues` returns every value of each
 * domain (used by the glossary binding picker); otherwise large domains are
 * previewed.
 */
export const getCodeDomains = (
  datasourceId: string,
  schemaName: string,
  limit: number,
  offset: number,
  search = "",
  fullValues = false,
  /** Restrict to one structure (0026): "category" or "hierarchy". */
  domainKind: "category" | "hierarchy" | null = null,
) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/domains` +
  `?schema_name=${encodeURIComponent(schemaName)}&limit=${limit}&offset=${offset}` +
  (search ? `&search=${encodeURIComponent(search)}` : "") +
  (fullValues ? "&full_values=true" : "") +
  (domainKind ? `&domain_kind=${domainKind}` : "");

/** POST label review actions for one domain. */
export const postProposeDomainLabel = (datasourceId: string, domainId: string) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/domains/${encodeURIComponent(domainId)}/propose-label`;
export const postApproveDomainLabel = (datasourceId: string, domainId: string) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/domains/${encodeURIComponent(domainId)}/approve-label`;
export const postRejectDomainLabel = (datasourceId: string, domainId: string) =>
  `${baseURL}/api/v1/code-domains/${datasourceId}/domains/${encodeURIComponent(domainId)}/reject-label`;

// ─────────────────────────────────────────────────────────────────────────────
// Datasource query rules
// ─────────────────────────────────────────────────────────────────────────────
// Short conventions the data team writes per datasource + schema, rendered
// into every SQL prompt they apply to. See api/app/modules/query_rules/ and
// the "Query Rules" tab.

/** GET list (+ budget figures) / POST create — scoped by schema_name. */
export const getQueryRules = (datasourceId: string, schemaName: string) =>
  `${baseURL}/api/v1/query-rules/${datasourceId}?schema_name=${encodeURIComponent(schemaName)}`;

/** PATCH (presence-aware update) / DELETE one rule. */
export const queryRuleUrl = (datasourceId: string, ruleId: string, schemaName: string) =>
  `${baseURL}/api/v1/query-rules/${datasourceId}/${encodeURIComponent(ruleId)}?schema_name=${encodeURIComponent(schemaName)}`;

/** POST which rules would apply to given tables, and the exact rendered block. */
export const postPreviewQueryRules = (datasourceId: string, schemaName: string) =>
  `${baseURL}/api/v1/query-rules/${datasourceId}/preview?schema_name=${encodeURIComponent(schemaName)}`;

// ─────────────────────────────────────────────────────────────────────────────
// Feedback review (thumbs-down queue)
// ─────────────────────────────────────────────────────────────────────────────
// A curator turns each thumbs-down into a known mistake, a query rule, or a
// dismissal. See api/app/modules/feedback_review/ and the "Feedback" tab.

/** GET the queue: status = pending | reviewed | all. One key per filter. */
export const getFeedbackReview = (datasourceId: string, schemaName: string, status: string) =>
  `${baseURL}/api/v1/feedback-review/${datasourceId}?schema_name=${encodeURIComponent(schemaName)}&status=${status}`;

/** Every filter variant of the queue key — for mutate() after a decision. */
export const matchesFeedbackReview = (datasourceId: string) => (key: unknown) =>
  typeof key === "string" && key.startsWith(`${baseURL}/api/v1/feedback-review/${datasourceId}?`);

/** POST resolve one thumbs-down. */
export const postResolveFeedback = (datasourceId: string, queryId: string, schemaName: string) =>
  `${baseURL}/api/v1/feedback-review/${datasourceId}/${encodeURIComponent(queryId)}/resolve?schema_name=${encodeURIComponent(schemaName)}`;

/** POST undo a resolution (removes the known mistake / example it created). */
export const postReopenFeedback = (datasourceId: string, queryId: string, schemaName: string) =>
  `${baseURL}/api/v1/feedback-review/${datasourceId}/${encodeURIComponent(queryId)}/reopen?schema_name=${encodeURIComponent(schemaName)}`;
