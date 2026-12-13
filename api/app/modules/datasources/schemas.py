# api/app/modules/datasources/schemas.py
#
# PURPOSE:
#   Pydantic v2 models for all datasource request and response shapes.
#   FastAPI uses these to:
#     - Parse and validate incoming request bodies (HTTP 422 on failure)
#     - Serialize outgoing responses
#     - Auto-generate OpenAPI documentation (/docs, /redoc)
#
# CROSS-FIELD VALIDATION:
#   model_validator(mode='after') runs AFTER individual field validators.
#   Rules enforced:
#     1. oracle_connection_type is required for Oracle, forbidden for others
#     2. auth_method must be valid for the selected engine
#     3. credentials must match the auth_method discriminated union shape

from typing import Annotated, Any, Literal, Optional, Union
from enum import Enum

from pydantic import BaseModel, Field, model_validator, ConfigDict

from app.core.engines_config import ENGINES


# =============================================================================
# Enums
# =============================================================================

class EngineType(str, Enum):
    """Supported database engine identifiers."""
    postgresql = "postgresql"
    mssql      = "mssql"
    oracle     = "oracle"
    delta_lakehouse = "delta_lakehouse"   # Delta Lake tables behind Spark Connect


class AuthMethod(str, Enum):
    """All supported authentication methods across all engines."""
    password = "password"   # All engines
    ldap     = "ldap"       # PostgreSQL
    wallet   = "wallet"     # Oracle
    kerberos = "kerberos"   # Oracle (Thick Mode required)
    windows  = "windows"    # MSSQL
    azure_ad = "azure_ad"   # MSSQL
    spark_connect = "spark_connect"   # Delta Lakehouse


class OracleConnectionType(str, Enum):
    """Oracle-specific: how the database is identified."""
    sid          = "sid"           # Legacy, for Oracle 11g and older setups
    service_name = "service_name"  # Recommended for Oracle 12c+


# =============================================================================
# TLS Sub-model
# =============================================================================

class TLSConfig(BaseModel):
    """
    TLS/SSL configuration block.
    File paths here are server-side paths returned by POST /upload.
    They are NEVER sent back to the client in response bodies.
    """
    enabled:            bool = False
    verify_server_cert: bool = True   # Default ON — secure by default

    # Engine-aware TLS mode:
    #   PostgreSQL: 'require' | 'verify-ca' | 'verify-full' | 'disable' etc.
    #   MSSQL:      'encrypt'
    #   Oracle:     'ssl'
    mode: Optional[str] = None

    # Server-side file paths — stored in DB, never returned to client
    ca_cert_path:     Optional[str] = None
    client_cert_path: Optional[str] = None
    client_key_path:  Optional[str] = None

    @model_validator(mode="after")
    def validate_tls(self) -> "TLSConfig":
        """Ensures mode is provided when TLS is enabled."""
        if self.enabled and not self.mode:
            raise ValueError("tls.mode is required when tls.enabled is true")
        return self


# =============================================================================
# Credential Models
# =============================================================================

class PasswordCredentials(BaseModel):
    method: Literal["password"]
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class LdapCredentials(BaseModel):
    method: Literal["ldap"]
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class WalletCredentials(BaseModel):
    method: Literal["wallet"]
    wallet_location: str = Field(min_length=1)
    wallet_password: Optional[str] = None
    username: Optional[str] = None


class KerberosCredentials(BaseModel):
    method: Literal["kerberos"]
    principal: str = Field(min_length=1)
    keytab_path: str = Field(min_length=1)


class WindowsCredentials(BaseModel):
    method: Literal["windows"]
    domain: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None


class AzureAdCredentials(BaseModel):
    method: Literal["azure_ad"]
    access_token: str = Field(min_length=1)


class SparkConnectCredentials(BaseModel):
    """
    Delta Lakehouse credentials. Two connection modes:

    - direct (default): the payload's host/port build `sc://host:port`.
    - gcp_iap: the API runs and health-checks a `gcloud compute
      start-iap-tunnel` subprocess (app/core/iap_tunnel_manager.py) to the
      Dataproc cluster's Spark Connect port. The payload's host/port are ignored.

    `token` is an optional bearer token. Setting one makes pyspark use TLS, so
    it must stay empty for a plaintext Spark Connect server.
    """
    method: Literal["spark_connect"]
    token: Optional[str] = None
    connection_mode: Literal["direct", "gcp_iap"] = "direct"
    gcp_project:     Optional[str] = None
    gcp_zone:        Optional[str] = None
    gcp_instance:    Optional[str] = None
    gcp_remote_port: Optional[int] = 15002

    @model_validator(mode="after")
    def _validate_iap_fields(self) -> "SparkConnectCredentials":
        if self.connection_mode == "gcp_iap":
            missing = [n for n in ("gcp_project", "gcp_zone", "gcp_instance")
                       if not (getattr(self, n) or "").strip()]
            if missing:
                raise ValueError("gcp_iap connection_mode requires: " + ", ".join(missing))
        return self


Credentials = Annotated[
    Union[
        PasswordCredentials,
        LdapCredentials,
        WalletCredentials,
        KerberosCredentials,
        WindowsCredentials,
        AzureAdCredentials,
        SparkConnectCredentials,
    ],
    Field(discriminator="method"),
]


# ── Update-only credential variants ──────────────────────────────────────────
#
# WHY THESE EXIST — they fix a bug that silently blocked a shipped feature.
#
# Editing a Wallet- or Kerberos-authenticated datasource ALWAYS returned 422.
# The file-backed credentials store only a server-side PATH, and the UI
# deliberately lets you keep the stored file rather than re-uploading it when
# you are only changing (say) a port — `credentialsReady()` in
# ConnectionModal.tsx treats an already-stored file as sufficient, and
# `resolveUploads()` only sets `wallet_location` when a NEW File was picked.
# So the request body legitimately omits the path.
#
# But `WalletCredentials.wallet_location` is required with no default, and
# FastAPI validates the body BEFORE the route body runs — so
# `_merge_retained_file_credentials()`, which exists precisely to supply that
# path from the stored credentials, never got the chance to execute.
#
# The path fields are genuinely optional ON UPDATE and genuinely required ON
# CREATE (a brand-new wallet datasource must actually upload a wallet), which
# is why this is a separate union rather than relaxing the models globally.
# Presence is enforced AFTER the merge, in
# service._merge_retained_file_credentials — the one place that knows whether
# a stored path exists to fall back on.
#
# The `method` literals MUST stay identical to the strict models above:
# DatasourceConnectionBase.validate_engine_and_auth asserts
# `credentials.method == auth_method`.

class WalletCredentialsUpdate(BaseModel):
    method: Literal["wallet"]
    # Optional ONLY here — omitted means "keep the wallet already stored".
    wallet_location: Optional[str] = None
    wallet_password: Optional[str] = None
    username: Optional[str] = None


class KerberosCredentialsUpdate(BaseModel):
    method: Literal["kerberos"]
    principal: str = Field(min_length=1)
    # Optional ONLY here — omitted means "keep the keytab already stored".
    keytab_path: Optional[str] = None


CredentialsUpdate = Annotated[
    Union[
        PasswordCredentials,
        LdapCredentials,
        WalletCredentialsUpdate,
        KerberosCredentialsUpdate,
        WindowsCredentials,
        AzureAdCredentials,
        SparkConnectCredentials,
    ],
    Field(discriminator="method"),
]


# =============================================================================
# Request Models
# =============================================================================
class DatasourceConnectionBase(BaseModel):
    """
    Every CONNECTION field of a datasource, minus its name.

    Split out of DatasourcePayload so the create path and the
    update-connection path (PUT /{id}/connection) share ONE definition of the
    fields and, more importantly, ONE copy of the two cross-field validators
    below. Duplicating them would let create and update drift apart — e.g.
    update silently accepting an auth method the engine doesn't support.

    `name` deliberately lives on DatasourcePayload, not here: it is immutable
    after creation because Keycloak roles are derived from it as
    `feat:{name}:read` and the role sync is create-only (never renames), so a
    rename would silently orphan every existing grant.
    """


    engine:   EngineType
    host:     str       = Field(min_length=1, description="Hostname or IP address")
    port:     int       = Field(ge=1, le=65535, description="Database port number")
    database: str       = Field(min_length=1, description="DB name, SID, or Service Name")

    # Oracle-only — required when engine='oracle', must be absent for other engines
    oracle_connection_type: Optional[OracleConnectionType] = None

    # The schema to browse in the object browser — mandatory, user cannot change it after save
    default_schema: str = Field(min_length=1, description="Schema/owner name to browse in the object browser")

    auth_method:  AuthMethod
    credentials:  Credentials
    tls:          Optional[TLSConfig] = None

    @model_validator(mode="before")
    @classmethod
    def inject_credential_method(cls, data: Any) -> Any:
        """
        Preserve the public API shape while enabling a discriminated union.
        Clients send auth_method separately; credentials.method is filled in
        before Pydantic validates the credential subtype.
        """
        if not isinstance(data, dict):
            return data

        auth_method = data.get("auth_method")
        credentials = data.get("credentials")
        if auth_method and isinstance(credentials, dict) and "method" not in credentials:
            data = {**data, "credentials": {**credentials, "method": auth_method}}

        return data

    @model_validator(mode="after")
    def validate_engine_and_auth(self) -> "DatasourceConnectionBase":
        """
        Runs after all individual field validators succeed.
        Raises ValueError (→ HTTP 422) for rule violations.
        """
        # --- Rule 1: oracle_connection_type ---
        if self.engine == EngineType.oracle:
            if self.oracle_connection_type is None:
                raise ValueError(
                    "oracle_connection_type ('sid' or 'service_name') is required when engine is 'oracle'"
                )
        else:
            if self.oracle_connection_type is not None:
                raise ValueError(
                    "oracle_connection_type must not be set for non-Oracle engines"
                )

        # --- Rule 2: auth_method compatibility ---
        valid_methods = ENGINES[self.engine.value]["supported_auth_methods"]
        if self.auth_method.value not in valid_methods:
            raise ValueError(
                f"'{self.auth_method.value}' is not a valid auth method for '{self.engine.value}'. "
                f"Valid methods: {valid_methods}"
            )

        # --- Rule 3: credentials discriminator must match auth_method ---
        if self.credentials.method != self.auth_method.value:
            raise ValueError("credentials.method must match auth_method")

        return self



class DatasourcePayload(DatasourceConnectionBase):
    """
    Input model for:
      POST /api/v1/datasources        (create and save)
      POST /api/v1/datasources/test   (test without saving)

    The test endpoint uses the same payload shape — it just doesn't persist anything.
    Adds `name` on top of the shared connection fields.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "name":                   "Finance Oracle Prod",
                "engine":                 "oracle",
                "host":                   "oracle.company.com",
                "port":                   1521,
                "database":               "ORCL",
                "oracle_connection_type": "service_name",
                "default_schema":         "FINANCE",
                "auth_method":            "password",
                "credentials":            {"username": "analytics_user", "password": "secret"},
                "tls":                    {"enabled": True, "mode": "ssl", "verify_server_cert": True},
            }
        }
    )

    name: str = Field(min_length=1, max_length=100, description="Human-readable connection name")


class DatasourceConnectionUpdate(DatasourceConnectionBase):
    """
    Body for POST /{id}/connection-preview and PUT /{id}/connection.

    Identical to DatasourcePayload minus `name` — you are repointing an
    EXISTING datasource at a different database (typically swapping a partial
    test DB for the live one), not creating a new one.

    File-backed credentials (Oracle wallet, Kerberos keytab) may omit their
    path field to keep whatever is already stored; see
    service._merge_retained_file_credentials.
    """

    # Narrows the inherited `credentials: Credentials` to the update variants,
    # where the wallet/keytab PATH is optional. Without this override, editing
    # a wallet datasource without re-uploading the .sso file was rejected with
    # a 422 before any of the retention logic could run — see the
    # CredentialsUpdate block above for the full explanation.
    credentials: CredentialsUpdate


# =============================================================================
# Response Models
# =============================================================================

class TestConnectionResponse(BaseModel):
    """
    Response from POST /datasources/test and POST /datasources/{id}/test.
    Always HTTP 200 — a failed DB connection is NOT an HTTP error.
    success/failure is encoded in the body.
    """
    success:    bool
    latency_ms: int
    category:   Optional[str] = None   # AUTH_FAILED | HOST_UNREACHABLE | TLS_HANDSHAKE_FAILED | etc.
    message:    Optional[str] = None   # Human-readable explanation of failure


class DatasourceResponse(BaseModel):
    """
    Safe datasource record for API responses.
    Sensitive fields are completely stripped.
    Boolean presence flags indicate what is configured without revealing values.
    """
    id:                     str
    name:                   str
    tenant_id:              str
    engine:                 str
    host:                   str
    port:                   int
    database_name:          str
    oracle_connection_type: Optional[str] = None
    auth_method:            str
    tls_enabled:            bool
    tls_mode:               Optional[str] = None
    created_at:             str
    updated_at:             str
    created_by:             Optional[str] = None
    last_tested_at:         Optional[str] = None
    last_test_status:       Optional[str] = None

    default_schema: Optional[str] = None

    is_active: bool = True

    # Presence flags — indicate "something is configured" without revealing what
    has_credentials: bool = False
    has_ca_cert:     bool = False
    has_client_cert: bool = False


class DatasourceListResponse(BaseModel):
    data:  list[DatasourceResponse]
    count: int


class FileUploadResponse(BaseModel):
    """Response from POST /datasources/upload."""
    path:     str   # Server-side absolute path — embed in datasource payload
    filename: str
    type:     str   # 'ca_cert' | 'client_cert' | 'client_key' | 'wallet' | 'keytab'


# =============================================================================
# Connection update — preview (dry run) then apply
# =============================================================================

class ConnectionOverlap(BaseModel):
    """
    How much of the CURRENT annotation set survives a repoint.

    `matched` compares the existing annotations (stored under the OLD schema
    name) against the live tables found in the NEW schema — so a pure schema
    rename, e.g. EKYC_TEST -> EKYC, reports ~100% matched rather than 0%.
    """
    matched:       list[str] = Field(default_factory=list, description="Annotated tables present in the new database")
    missing:       list[str] = Field(default_factory=list, description="Annotated tables absent from the new database")
    added:         list[str] = Field(default_factory=list, description="Live tables with no annotation yet")
    matched_count: int = 0
    missing_count: int = 0
    added_count:   int = 0
    # matched / annotated_total, 0.0 when nothing is annotated yet.
    matched_pct:   float = 0.0


class ConnectionSchemaInfo(BaseModel):
    schema_name:            str
    annotated_table_count:  int = 0
    live_table_count:       int = 0


class ConnectionPreviewResponse(BaseModel):
    """
    Result of POST /{id}/connection-preview — a DRY RUN. Nothing is written,
    no live connection pool is disturbed.

    `verdict` drives the UI:
      safe    — apply freely
      warn    — apply allowed, but annotations will take a real hit; show why
      blocked — apply is refused (the API re-checks and 409s independently,
                so a client that ignores this gets rejected anyway)
    """
    verdict:         Literal["safe", "warn", "blocked"]
    reason:          str
    connection:      TestConnectionResponse
    current:         ConnectionSchemaInfo
    incoming:        ConnectionSchemaInfo
    overlap:         ConnectionOverlap
    schema_renamed:  bool = False
    engine_changed:  bool = False


# =============================================================================
# Schema Discovery Response (US 107151)
# =============================================================================

class SchemaObject(BaseModel):
    """A single table or view in the schema."""
    name:         str
    type:         str             # 'TABLE' or 'VIEW'
    column_count: int = 0
    row_count:    int = 0          # Approximate count from system tables (not COUNT*)


class SchemaNamespace(BaseModel):
    """A single schema/namespace containing tables and views."""
    name:    str
    tables:  list[SchemaObject] = []
    views:   list[SchemaObject] = []


class SchemaDiscoveryResponse(BaseModel):
    """
    Response from GET /datasources/{id}/schema.
    Returns the schema objects visible to the datasource's authenticated user.
    """
    datasource_id:  str
    datasource_name: str
    engine:         str
    namespaces:     list[SchemaNamespace]
    summary: dict = {}   # { total_schemas, total_tables, total_views, total_sequences }


# =============================================================================
# Paginated Table Browser Response (new — replaces full schema discovery for
# the object browser, one schema at a time with pagination)
# =============================================================================

class TableBrowseResponse(BaseModel):
    """
    Response from GET /datasources/{id}/tables?schema_name=X&offset=0&limit=10.
    Returns a single page of tables/views for one schema.
    """
    datasource_id:   str
    datasource_name: str
    engine:          str
    schema_name:     str
    objects:         list[SchemaObject]   # Flat list: tables + views for this page
    total_tables:    int                  # Total tables in this schema (all pages)
    total_views:     int                  # Total views in this schema (all pages)
    offset:          int
    limit:           int
    has_more:        bool


class SearchTableResponse(BaseModel):
    """
    Response from GET /datasources/{id}/search?schema_name=X&query=Y.
    Returns all matching tables/views for a schema (no pagination needed for search).
    """
    datasource_id:   str
    datasource_name: str
    engine:          str
    schema_name:     str
    objects:         list[SchemaObject]
    total:           int


class ColumnMetaResponse(BaseModel):
    """Single column's metadata, returned as part of ColumnMetaListResponse."""
    name:           str
    type:           str
    nullable:       bool
    is_primary_key: bool
    is_foreign_key: bool
    fk_table:       Optional[str] = None
    fk_column:      Optional[str] = None


class ColumnMetaListResponse(BaseModel):
    """Response from GET /datasources/{id}/columns?schema_name=X&table_name=Y."""
    datasource_id:   str
    datasource_name: str
    engine:          str
    schema_name:     str
    table_name:      str
    columns:         list[ColumnMetaResponse]


class AnnotationSummaryResponse(BaseModel):
    """
    Response from GET /datasources/{id}/annotation-summary. Powers the
    delete-confirmation dialog with real counts instead of a generic
    "this cannot be undone" — see service.get_annotation_summary.
    """
    table_count:  int
    column_count: int
