// web/lib/types/datasource.ts
//
// PURPOSE:
//   Shared TypeScript type definitions for the datasource domain.
//   These mirror the Pydantic models in api/app/modules/datasources/schemas.py.
//   When the backend schema changes, update this file to match.

// ---------------------------------------------------------------------------
// Payload types (what we send TO the backend)
// ---------------------------------------------------------------------------

export type EngineType = "postgresql" | "oracle" | "mssql" | "delta_lakehouse";
export type AuthMethod = "password" | "ldap" | "wallet" | "kerberos" | "windows" | "azure_ad" | "spark_connect";
export type OracleConnectionType = "sid" | "service_name";

/** TLS configuration block sent in the datasource payload */
export interface TLSPayload {
  enabled:            boolean;
  verify_server_cert: boolean;
  mode:               string;
  ca_cert_path?:      string | null;
  client_cert_path?:  string | null;
  client_key_path?:   string | null;
}

/** Full datasource payload for POST / and POST /test */
export interface DatasourcePayload {
  name:                   string;
  engine:                 EngineType;
  host:                   string;
  port:                   number;
  database:               string;
  oracle_connection_type?: OracleConnectionType | null;
  default_schema:         string;
  auth_method:            AuthMethod;
  credentials:            Record<string, unknown>;
  tls:                    TLSPayload;
}

// ---------------------------------------------------------------------------
// Response types (what we receive FROM the backend)
// ---------------------------------------------------------------------------

/** Response from POST /test and POST /{id}/test */
export interface TestConnectionResult {
  success:    boolean;
  latency_ms: number;
  category?:  string;    // AUTH_FAILED | HOST_UNREACHABLE | SERVICE_NOT_FOUND | TLS_HANDSHAKE_FAILED | etc.
  message?:   string;    // Human-readable explanation for failures
}

/** A single datasource record — sensitive fields stripped by the backend */
export interface DatasourceRecord {
  id:                     string;
  name:                   string;
  tenant_id:              string;
  engine:                 EngineType;
  host:                   string;
  port:                   number;
  database_name:          string;
  oracle_connection_type?: OracleConnectionType | null;
  auth_method:            AuthMethod;
  tls_enabled:            boolean;
  tls_mode?:              string | null;
  created_at:             string;
  updated_at:             string;
  created_by?:            string | null;
  last_tested_at?:        string | null;
  last_test_status?:      "success" | "failed" | null;
  // Nullable on the RESPONSE (the column is nullable=True and the Pydantic
  // model declares Optional[str] = None). The create PAYLOAD above keeps a bare
  // `string` because the backend requires it there (min_length=1). Typing this
  // one as non-null let call sites pass it into URL builders unguarded,
  // producing `?schema_name=null`, an empty state reading "No objects in null",
  // and a drift-tab localStorage key ending in ".null". insight.interface.ts
  // already declared the same field correctly.
  default_schema:         string | null;
  is_active:              boolean;
  // Presence flags — indicate something is configured, not what it is
  has_credentials:        boolean;
  has_ca_cert:            boolean;
  has_client_cert:        boolean;
}

/** List response wrapper */
export interface DatasourceListResponse {
  data:  DatasourceRecord[];
  count: number;
}

/** Response from POST /upload */
export interface FileUploadResponse {
  path:     string;
  filename: string;
  type:     string;
}

// ---------------------------------------------------------------------------
// Schema discovery types (US 107151)
// ---------------------------------------------------------------------------

export interface SchemaObject {
  name:         string;
  type:         "TABLE" | "VIEW";
  column_count: number;
  row_count:    number;
}

export interface SchemaNamespace {
  name:   string;
  tables: SchemaObject[];
  views:  SchemaObject[];
}

export interface SchemaDiscoveryResult {
  datasource_id:    string;
  datasource_name:  string;
  engine:           EngineType;
  namespaces:       SchemaNamespace[];
  summary: {
    total_schemas: number;
    total_tables:  number;
    total_views:   number;
  };
}

/** Response from GET /{id}/tables — one paginated page of a single schema */
export interface TableBrowseResult {
  datasource_id:   string;
  datasource_name: string;
  engine:          EngineType;
  schema_name:     string;
  objects:         SchemaObject[];   // flat list: tables first, then views
  total_tables:    number;           // total across ALL pages for this schema
  total_views:     number;
  offset:          number;
  limit:           number;
  has_more:        boolean;
}

/** Response from GET /{id}/search — search results for table names */
export interface SearchTableResult {
  datasource_id:   string;
  datasource_name: string;
  engine:          EngineType;
  schema_name:     string;
  objects:         SchemaObject[];
  total:           number;
}

// ---------------------------------------------------------------------------
// Form state types (internal — used by hooks)
// ---------------------------------------------------------------------------

export interface ConnectionState {
  name:                 string;
  host:                 string;
  port:                 number | string;
  database:             string;
  oracleConnectionType: OracleConnectionType;
}

export interface AuthState {
  method:      AuthMethod | "";
  credentials: Record<string, unknown>;
}

export interface TLSState {
  enabled:          boolean;
  verifyServerCert: boolean;
  mode:             string;
  // File objects (before upload) — not JSON-serializable
  caCert?:          File | null;
  clientCert?:      File | null;
  clientKey?:       File | null;
  // Server-side paths (after upload) — embedded in the payload
  caCertPath?:      string | null;
  clientCertPath?:  string | null;
  clientKeyPath?:   string | null;
}

// ---------------------------------------------------------------------------
// Connection update (repoint an existing datasource at a different database)
// ---------------------------------------------------------------------------

/** Body for both the preview and the apply call — DatasourcePayload minus `name`. */
export type DatasourceConnectionUpdate = Omit<DatasourcePayload, "name">;

/**
 * How much of the CURRENT annotation set survives the repoint.
 * `matched` compares existing annotations (stored under the OLD schema name)
 * against live tables in the NEW schema, so a pure schema rename reports a
 * high match rather than zero.
 */
export interface ConnectionOverlap {
  matched: string[];
  missing: string[];
  added: string[];
  matched_count: number;
  missing_count: number;
  added_count: number;
  /** matched / annotated_total; 0 when nothing is annotated yet. */
  matched_pct: number;
}

export interface ConnectionSchemaInfo {
  schema_name: string;
  annotated_table_count: number;
  live_table_count: number;
}

/**
 * Result of POST /datasources/{id}/connection-preview — a dry run.
 *
 * `verdict` drives the UI: `blocked` disables Apply (and the server refuses it
 * independently with a 409, so the client cannot route around it).
 */
export interface ConnectionPreviewResult {
  verdict: "safe" | "warn" | "blocked";
  reason: string;
  connection: TestConnectionResult;
  current: ConnectionSchemaInfo;
  incoming: ConnectionSchemaInfo;
  overlap: ConnectionOverlap;
  schema_renamed: boolean;
  engine_changed: boolean;
}

/** Result of GET /datasources/{id}/annotation-summary. */
export interface AnnotationSummaryResult {
  table_count: number;
  column_count: number;
}
