# api/app/main.py
#
# PURPOSE:
#   FastAPI application factory. Creates the app instance, registers middleware,
#   and mounts all routers under versioned prefixes.
#
# USAGE:
#   Development:  uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
#   Production:   uvicorn app.main:app --workers 4 --host 0.0.0.0 --port 8000
#
# WHY AN APPLICATION FACTORY?
#   `create_app()` returns the FastAPI instance instead of defining it at
#   module level. This makes testing cleaner (call create_app() with mock
#   config) and keeps all startup logic explicit in one place.

import asyncio
import logging
from contextlib import asynccontextmanager

import socketio
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.db.session import engine
from app.db.base import Base
from app.core.config import settings
from app.core.engines_config import ENGINES
from app.core.keycloak_roles import sync_keycloak_roles
from app.core.datasource_pool import pool_manager, start_idle_reaper
from app.core.object_storage import ensure_bucket
from app.modules.auth.router import router as auth_router
from app.modules.datasources.router import router as datasources_router
from app.modules.datasources.schemas import EngineType
from app.modules.annotations.router import router as annotations_router
from app.modules.nl_query.router import router as nl_query_router
from app.modules.chat.router import router as chat_router
from app.modules.chat.socket_handlers import register_handlers as register_chat_socket_handlers
from app.modules.artifacts.router import router as artifacts_router
from app.modules.insights.router import router as insights_router
from app.modules.glossary.router import router as glossary_router
from app.modules.model_config.router import router as model_config_router
from app.modules.knowledge_graph.router import router as knowledge_graph_router
from app.modules.public_share.router import router as public_share_router

# Register all ORM models with Base.metadata (import side-effects)
import app.db.models.annotation  # noqa: F401 — registers models with Base.metadata
import app.db.models.nl_query    # noqa: F401  ← M3
import app.db.models.chat        # noqa: F401  ← M3 chat sessions
import app.db.models.artifact    # noqa: F401  ← "Shared files" chat artifacts (MinIO-backed)
import app.db.models.insight     # noqa: F401  ← M4 saved insights
import app.db.models.insight_version  # noqa: F401  ← M5 version snapshots
import app.db.models.insight_audit    # noqa: F401  ← M5 audit trail
import app.db.models.insight_share    # noqa: F401  ← M6 share/embed tokens
import app.db.models.glossary    # noqa: F401  ← M8 tools glossary
import app.db.models.model_config  # noqa: F401  ← M9 tenant model configuration
import app.db.models.token_usage   # noqa: F401  ← M9 Story 115263 per-call token log

logger = logging.getLogger(__name__)


async def _startup_keycloak_role_sync() -> None:
    """
    Fired as a background task (not awaited by lifespan) so a slow or
    unreachable Keycloak never delays app startup. Errors are logged, never
    raised — sync_keycloak_roles() itself already treats "not configured"
    (dev mode, no admin credentials) as a normal skip rather than a failure.
    """
    if not settings.keycloak_role_sync_enabled:
        return
    try:
        result = await sync_keycloak_roles(apply=True)
        if result.skipped_reason:
            logger.info("Keycloak role sync skipped: %s", result.skipped_reason)
        else:
            logger.info(
                "Keycloak role sync: %d role(s) wanted, %d already existed, %d created%s%s",
                result.wanted, result.already_existed, len(result.created),
                f" — collisions: {list(result.collisions)}" if result.collisions else "",
                f" — failed to introspect: {result.failures}" if result.failures else "",
            )
    except Exception:
        logger.exception("Keycloak role sync failed — continuing startup without it")


def _build_cors_origins() -> list[str]:
    """
    Origins allowed to send credentialed (cookie-carrying) requests.

    Shared by FastAPI's CORSMiddleware and the Socket.IO server so the two
    CORS configs can never drift apart — driven by FRONTEND_URL in .env so no
    code change is needed when the deployment address changes. Localhost
    variants are always included for local development regardless of the
    configured FRONTEND_URL.
    """
    return list({
        settings.frontend_url,          # e.g. http://10.11.200.109:3000
        "http://localhost:3000",        # Next.js dev (Next.js's own default port)
        "http://localhost:5500",        # Next.js dev (default port)
        "http://localhost:8091",        # Next.js dev (project-specific port)
    } - {""})                           # drop any empty string from unset vars


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Lifespan context manager — runs once on startup and once on shutdown.

    ON STARTUP:
      Creates all database tables if they do not already exist.
      Tables are normally created by the SQL migration; `create_all` is a safe
      no-op for existing tables and keeps local/test databases bootstrappable.

    ON SHUTDOWN:
      Disposes of the connection pool cleanly so no connections are leaked.
    """
    # --- Startup ---
    assert set(e.value for e in EngineType) == set(ENGINES), (
        "EngineType enum and ENGINES config are out of sync"
    )

    async with engine.begin() as conn:
        # create_all inspects existing tables and only adds missing ones.
        # It does NOT drop or modify existing columns — safe to run repeatedly.
        await conn.run_sync(Base.metadata.create_all)

    # Migration shims are run in isolated transactions. PostgreSQL aborts the
    # whole transaction after any statement error, so each shim gets its own
    # BEGIN/COMMIT block.
    _new_columns = [
        # M1 additions
        "ALTER TABLE datasources ADD COLUMN default_schema VARCHAR(255)",
        "ALTER TABLE datasources ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT TRUE",
        # M2 additions
        "ALTER TABLE table_relationships ADD COLUMN is_discovered BOOLEAN NOT NULL DEFAULT FALSE",
        # M3 additions
        "ALTER TABLE chat_messages ADD COLUMN narrative_summary TEXT",
        "ALTER TABLE chat_messages ADD COLUMN visualization JSONB",
        # M2 additions — PII flag / sensitivity tag governance columns (see
        # database/migrations/005_add_column_pii_sensitivity.sql for the
        # fully idempotent version, including the CHECK constraint and index
        # this shim does not attempt to add).
        "ALTER TABLE column_annotations ADD COLUMN pii_flag BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE column_annotations ADD COLUMN sensitivity_tag VARCHAR(20)",
    ]
    for stmt in _new_columns:
        try:
            async with engine.begin() as conn:
                await conn.execute(text(stmt))
        except Exception:
            pass  # Column already exists — expected on every run after the first

    # M3: ensure pgvector and AGE extensions + M3 tables exist.
    # The migration SQL handles this properly, but we add a safety net here
    # in case 003_create_nl_query.sql was not run manually.
    _m3_init = [
        "CREATE EXTENSION IF NOT EXISTS vector",
    ]
    for stmt in _m3_init:
        try:
            async with engine.begin() as conn:
                await conn.execute(text(stmt))
        except Exception:
            pass  # Extension already exists or insufficient privilege — non-fatal

    # Fire-and-forget: ensures Keycloak has feat:/table: read roles for every
    # currently registered datasource. Runs concurrently with the rest of
    # startup rather than being awaited here — see docstring above.
    asyncio.create_task(_startup_keycloak_role_sync())

    # Chat artifact storage (MinIO) — create the bucket if it doesn't exist
    # yet. Non-fatal on failure: see app/core/object_storage.py's
    # ensure_bucket() docstring for why chat itself must not depend on this.
    await ensure_bucket()

    # Target-datasource connection pools (app/core/datasource_pool.py) start
    # empty and are built lazily on first use — nothing to warm up here. The
    # idle-pool reaper, however, needs to be started explicitly as a
    # background task so pools for datasources nobody is querying anymore
    # eventually get closed.
    reaper_task = start_idle_reaper()

    yield
    # --- Shutdown ---
    reaper_task.cancel()
    await pool_manager.close_all()
    # Stop every managed IAP tunnel subprocess we spawned for Delta
    # Lakehouse datasources — otherwise `gcloud compute start-iap-tunnel`
    # children would outlive the API process. Local import so a Delta-free
    # deployment doesn't take a hard dep on the tunnel manager module.
    try:
        from app.core.iap_tunnel_manager import iap_tunnel_manager
        await iap_tunnel_manager.stop_all()
    except Exception:
        pass
    # Spark Delta driver: nothing to shut down explicitly — every pyspark
    # call runs on a fresh `threading.Thread(daemon=True)` per invocation
    # (see spark_delta_driver._run_bounded), so a stuck call cannot block
    # interpreter exit. Kept as a comment so the shutdown sequence stays
    # obvious.
    # Neo4j (knowledge-graph discovery pipeline) — close the shared async
    # driver so it doesn't leak connections at process exit. Local import
    # so a missing neo4j dep in an unusual dev environment doesn't stop
    # the rest of the shutdown sequence from running.
    try:
        from app.modules.knowledge_graph.neo4j_client import close_driver
        await close_driver()
    except Exception:
        logger.exception("Neo4j driver shutdown failed (non-fatal).")
    await engine.dispose()


def create_app() -> FastAPI:
    """
    Application factory function.

    Assembles middleware and routers in one place.
    Called once at module load time; the returned `app` is what uvicorn points at.
    """
    app = FastAPI(
        title="InsightX API",
        version="1.0.0",
        description=(
            "InsightX Agentic Reporting Platform\n\n"
            "M1: Data Source Onboarding — Register, test, and manage database connections.\n"
            "Interactive docs below. Use /redoc for ReDoc-style docs."
        ),
        lifespan=lifespan,
        redirect_slashes=False,
    )

    # -------------------------------------------------------------------------
    # CORS — origins that may send credentialed requests (cookies) to the API.
    # Shared with the Socket.IO server below (_build_cors_origins()) so the
    # two CORS configs can never drift apart.
    # -------------------------------------------------------------------------
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_build_cors_origins(),
        allow_credentials=True,   # Required: HttpOnly auth cookies must travel cross-origin
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # -------------------------------------------------------------------------
    # Routers
    # Each module mounts its own APIRouter at a versioned prefix.
    # -------------------------------------------------------------------------
    # Auth router mounted without a version prefix so /api/auth/* is reachable
    # through the Next.js proxy rewrite (/api/* → :8000/api/*).
    # The redirect_uri registered in Keycloak points at localhost:3000/api/auth/callback,
    # which Next.js proxies here — keeping all token cookies first-party.
    app.include_router(auth_router, prefix="/api/auth", tags=["Auth"])
    app.include_router(datasources_router, prefix="/api/v1/datasources", tags=["M1 — Data Sources"])
    app.include_router(annotations_router, prefix="/api/v1/annotations", tags=["M2 — Annotations"])
    app.include_router(nl_query_router, prefix="/api/v1/nl-query", tags=["M3 — NL to SQL"])
    app.include_router(chat_router,     prefix="/api/v1/chat",     tags=["M3 — Chat Sessions"])
    app.include_router(artifacts_router, prefix="/api/v1/artifacts", tags=["M4 — Shared Artifacts"])
    app.include_router(insights_router, prefix="/api/v1/insights", tags=["M4 — Insights"])
    # M6 share/embed viewing surface. Mounted as its own router (rather than
    # more paths on insights_router) because EVERY route under it is
    # deliberately unauthenticated — keeping that blast radius in one file with
    # a loud docstring is much safer than interleaving public and private
    # endpoints in the otherwise uniformly-authed insights router.
    app.include_router(public_share_router, prefix="/api/v1/public", tags=["M6 — Public Share"])
    app.include_router(glossary_router, prefix="/api/v1/glossary", tags=["M8 — Tools Glossary"])
    app.include_router(model_config_router, prefix="/api/v1/model-config", tags=["M9 — Model Configuration"])
    app.include_router(knowledge_graph_router, prefix="/api/v1/knowledge-graph", tags=["Knowledge Graph — Schema Matching"])

    return app


# -------------------------------------------------------------------------
# Socket.IO — realtime chat messaging. The client (web/lib/utils/socket.utils.ts)
# tries WebSocket first and falls back to HTTP long-polling only if the
# WebSocket upgrade can't be established; the server accepts either transport
# by default, so no transport restriction is needed here. Wrapped AROUND the
# FastAPI app rather than mounted as a Starlette sub-application, so
# `uvicorn app.main:app` (used in .vscode/launch.json and everywhere else)
# keeps working with no changes — `app` still refers to a single ASGI
# callable, just one that dispatches Socket.IO's own paths to `sio` and
# everything else through to FastAPI.
# -------------------------------------------------------------------------
sio = socketio.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins=_build_cors_origins(),
)
register_chat_socket_handlers(sio)

fastapi_app = create_app()

# Module-level app instance — uvicorn points at `app.main:app`
app = socketio.ASGIApp(sio, other_asgi_app=fastapi_app)









