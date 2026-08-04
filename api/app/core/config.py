# PURPOSE:
#   Typed application settings loaded from environment variables (or .env file).
#   pydantic-settings validates types and raises clear errors at startup if
#   required variables are missing — much better than bare os.getenv().
#
# USAGE IN OTHER MODULES:
#   from app.core.config import settings
#   print(settings.database_url)
#
# REQUIRED .env variables:
#   CREDENTIAL_ENCRYPTION_KEY — 64-character hex string
#
# OPTIONAL .env variables (defaults shown):
#   DATABASE_URL              — postgresql+asyncpg://insightx:insightx@localhost:5432/insightx_meta
#   SECURE_FILES_DIR          — ./secure-uploads
#   MAX_UPLOAD_SIZE_MB        — 5

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    # --- InsightX metadata database ---
    # This is the INTERNAL database that stores datasource registrations.
    # It is NOT the same as the target databases users register through the UI.
    #
    # PostgreSQL is the expected metadata database. SQLite remains supported by
    # session.py only for explicit local/test DATABASE_URL overrides.
    database_url: str = "postgresql+asyncpg://insightx:insightx@localhost:5432/insightx_meta"

    # --- AES-256-GCM credential encryption key ---
    # 64 hex characters = 32 bytes = 256 bits.
    # REQUIRED — no default. The app will refuse to start without this.
    # Store in a secrets manager in production; never commit to version control.
    # Generate: python -c "import secrets; print(secrets.token_hex(32))"
    credential_encryption_key: str

    # --- Secure file storage ---
    # Stores TLS certs, Oracle Wallets, and Kerberos keytabs.
    # Must be outside the webroot and writable by the app process.
    # In Docker, mount this as a named persistent volume.
    secure_files_dir: str = "./secure-uploads"

    # --- Upload limits ---
    max_upload_size_mb: int = 5

    # --- Metadata DB pool settings ---
    # --- SQLAlchemy connection pooling ---
    # pool_size:
    #   Number of persistent metadata DB connections.
    # max_overflow:
    #   Temporary extra connections allowed during traffic spikes.
    # Total possible connections:
    #   pool_size + max_overflow
    database_pool_size: int = 10
    database_max_overflow: int = 20

    # --- Keycloak / token introspection ---
    keycloak_url: str = ""
    keycloak_realm: str = "InsigthX"
    keycloak_client_id: str = "InsightX"
    keycloak_client_secret: str = ""
    # --- Token Introspection Cache ---
    # Prevents excessive calls to Keycloak by caching token validation results for a short period.
    # Units: seconds
    introspect_cache_ttl_seconds: int = 30

    # --- Keycloak admin API (role provisioning) ---
    # Separate from the InsightX client's own OAuth credentials above — a
    # realm-admin account used to call the Admin REST API and create client
    # roles. Used both by app startup's automatic role sync (see
    # keycloak_role_sync_* below) and by scripts/publish_keycloak_roles.py.
    keycloak_admin_realm:      str = "master"
    keycloak_admin_client_id:  str = "admin-cli"
    keycloak_admin_username:   str = ""
    keycloak_admin_password:   str = ""

    # --- Keycloak role auto-sync (runs on every app startup) ---
    # Ensures feat:{datasource_name}:read and table:{table_name}:read exist
    # on the InsightX client for every currently registered datasource's
    # annotated tables (see app/core/keycloak_roles.py). Runs as a
    # non-blocking background task in main.py's lifespan() — never delays
    # startup or crashes it if Keycloak/admin credentials aren't available
    # (expected in dev mode).
    keycloak_role_sync_enabled: bool = True
    # Comma-separated datasource names to leave out entirely — e.g. the
    # InsightX metadata DB itself, if it's registered as a datasource for
    # testing and its internal tables (user, role, datasources, ...)
    # shouldn't get read roles.
    keycloak_role_sync_exclude_datasources: str = ""

    # --- BFF OAuth / session cookies ---
    # redirect_uri must be registered in Keycloak as a valid Redirect URI.
    redirect_uri: str = "http://10.11.200.109:8091/api/auth/callback"
    frontend_url: str = "http://10.11.200.109:3000"

    # Set cookie_secure=True in production (requires HTTPS).
    # SameSite=lax allows the Keycloak redirect (GET) to carry the state cookie.
    cookie_secure: bool = False
    cookie_samesite: str = "lax"

    # pydantic-settings v2: reads from .env file automatically
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
    )


    # ── ─────────────────────────────────────────────────────────────────────
    #    M3 — Local Ollama LLM configuration (dev-mode defaults / bootstrap)
    # ── ─────────────────────────────────────────────────────────────────────
    #
    # NOTE: as of M9 (Model Configuration), these Ollama settings act as
    # the FALLBACK / initial-seed values for a tenant that has no row in
    # `tenant_model_config` yet. Once a tenant admin visits the Settings
    # modal and saves picks, the runtime resolves models per-request via
    # `app/core/llm_factory.py`, not directly from these env vars. See
    # `app/db/models/model_config.py` and `013_create_tenant_model_config.sql`.
    #
    # Pull the required models with:
    #   ollama pull snowflake-arctic-embed2:latest   # embeddings (1024-dim)
    #   ollama pull qwen3-coder:30b                  # SQL + annotation
    #   ollama pull llama3.1:8b                      # narrative
    #
    # DIM LOCK: `snowflake-arctic-embed2` produces 1024-dimensional vectors
    # and the `m3_table_embeddings.embedding` column is `vector(1024)`. If
    # you change to a model with different dimensions you MUST drop and
    # recreate the m3_table_embeddings table. The frontend picker (via M9)
    # only offers embed models from `app/core/model_allowlist.py`, and the
    # backend re-validates on save.
    # ─────────────────────────────────────────────────────────────────────────

    # URL of the local Ollama server.
    ollama_base_url: str = "http://10.11.200.99:11434"

    # Model for generating vector embeddings of table descriptions.
    # snowflake-arctic-embed2: 1024-dim, purpose-built for retrieval.
    ollama_embed_model: str = "snowflake-arctic-embed2:latest"

    # Model for SQL generation (text-to-SQL).
    # sqlcoder:7b is the best local SQL model available on Ollama.
    # Benchmarks: Spider 83.7%, WikiSQL 93.1% (defog/sqlcoder-7b-2).
    # Fallback: codellama:13b-instruct
    ollama_sql_model: str = "qwen3-coder:30b"

    # Model for generating plain-English narrative of query results.
    ollama_narrative_model: str = "llama3.1:8b"

    # Model for AI-generated table/column annotations (M2 "Generate with AI").
    # Deliberately a bigger, general-purpose model (not the SQL-specialised
    # ollama_sql_model) — this task requires writing precise prose that
    # explicitly disambiguates a table from OTHER similarly-named/related
    # tables already documented in the schema, which is a nuanced-reasoning
    # writing task, not a code-generation one.
    ollama_annotation_model: str = "qwen3-coder:30b"

    # HTTP timeout for Ollama calls (seconds).
    # Local 7B models on consumer GPUs take ~10-30s.
    # 13B models may need 60-120s on CPU.
    ollama_timeout_seconds: int = 120

    # ── M9 — OpenRouter (cloud provider) ─────────────────────────────────────
    #
    # Only the DEFAULT endpoint lives in env — the actual API key is stored
    # encrypted per-tenant on the `tenant_model_config` row (never in .env,
    # never returned in an API response). Individual tenants may override
    # this endpoint by setting `openrouter_endpoint` on their config row
    # (e.g. to point at a self-hosted OpenRouter-compatible proxy).
    openrouter_default_endpoint: str = "https://openrouter.ai/api/v1"

    # ── Neo4j (schema-matching knowledge graph) ──────────────────────────────
    #
    # DELIBERATELY SEPARATE from the Apache AGE graph used by the live
    # SQL-generation pipeline (`app/modules/nl_query/schema_graph.py`) — that
    # graph is co-located in the same PostgreSQL that stores everything else
    # and gets touched on every NL query. THIS Neo4j instance is an offline
    # discovery graph: column-level similarity + value-overlap verification,
    # only ever populated by the /api/v1/knowledge-graph pipeline, only ever
    # read by the review-queue UI. Kept separate so future GDS work
    # (community detection, centrality-based review prioritization) can grow
    # here without touching the live join-path graph.
    #
    # Password has no default — set in .env. URI uses the modern `neo4j://`
    # scheme (does bolt routing under the hood; works on single-node too).
    neo4j_uri:      str = "neo4j://10.11.200.99:7687"
    neo4j_user:     str = "neo4j"
    neo4j_password: str

    # ── M3 query execution safety limits ─────────────────────────────────────
    #
    # These protect production databases from runaway queries.

    # Max rows returned to the frontend from any single NL query.
    nl_query_max_result_rows: int = 2000

    # PostgreSQL statement_timeout for NL query execution (seconds).
    nl_query_statement_timeout_seconds: int = 30

    # asyncpg connection timeout (seconds).
    nl_query_connection_timeout_seconds: int = 10

    # ── MCP server (mcp/server.py) — exposes the NL-to-SQL pipeline as an ────
    # ── "ask_database" tool for external MCP clients (Claude Desktop, Claude ─
    # ── Code, partner systems). Runs as its own standalone process, but      ─
    # ── imports this same Settings object rather than maintaining a second   ─
    # ── config system.                                                       ─

    # Port the standalone MCP server listens on (streamable-http transport).
    mcp_port: int = 8100

    # Public URL of the MCP server itself — used as the OAuth resource
    # identifier (RFC 8707) so tokens can be bound to this specific resource.
    mcp_resource_server_url: str = "http://localhost:8100"

    # OAuth scope required to call ask_database. Must match a client scope
    # configured on the Keycloak confidential client registered for MCP callers.
    mcp_required_scope: str = "insightx:ask_database"

    # Timeout for Spark-backed MCP/database operations.
    spark_connection_timeout_seconds: int = 90

    # ── Target-datasource connection pooling (app/core/datasource_pool.py) ──
    # Applies to Oracle/PostgreSQL/MSSQL pools opened against USER datasources
    # (the databases being queried) — separate from database_pool_size/
    # database_max_overflow above, which size the pool to InsightX's OWN
    # metadata database.
    datasource_pool_min_size: int = 1
    datasource_pool_max_size: int = 10
    # How long a pool may sit completely unused before the background reaper
    # (started in app/main.py's lifespan) closes it.
    datasource_pool_idle_seconds: int = 600
    # How often the reaper checks for idle pools.
    datasource_pool_reaper_interval_seconds: int = 120
    # How long a caller will wait for a free connection before giving up when
    # a pool is fully saturated (max_size connections all checked out).
    datasource_pool_acquire_timeout_seconds: int = 15

    # ── Object storage (MinIO) — chat artifact storage ──────────────────────
    # MinIO speaks the S3
    # API, so `minio_endpoint` is host:port with NO scheme prefix (the client
    # library adds it based on `minio_secure`).
    minio_endpoint: str = "localhost:9000"
    minio_access_key: str = ""
    minio_secret_key: str = ""
    minio_secure: bool = False
    minio_bucket: str = "insightx"
    # How long a presigned download URL handed to the frontend stays valid.
    minio_presigned_url_expiry_seconds: int = 3600

    # ── Rate limiting — public/unauthenticated endpoints ─────────────────────
    # See app/core/rate_limiter.py. In-process only (no Redis) — correct for
    # today's single-worker deployment (api/Dockerfile's CMD has no
    # --workers), not a hard global limit if that ever changes.
    public_share_rate_limit_max_requests: int = 30
    public_share_rate_limit_window_seconds: int = 60

@lru_cache()
def get_settings() -> Settings:
    """
    Returns a cached Settings instance.
    lru_cache ensures the .env file is only read once per process lifecycle.
    Cached — calling this function 100 times is as fast as calling it once.
    """
    return Settings()


# Module-level alias — other modules do: `from app.core.config import settings`
settings = get_settings()

