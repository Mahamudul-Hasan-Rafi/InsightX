# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What Is InsightX

InsightX is a full-stack agentic reporting platform: users connect enterprise databases, query them in natural language, and build shareable insights. Only `web/` and `api/` are currently active; `infra/`, `job/`, and `mcp/` are scaffolded placeholders.

## Dev Commands

### Frontend (`web/`)
```bash
cd web
npm install
npm run dev       # :3000, hot reload
npm run build     # type-check + compile
npm run lint      # ESLint with Next.js/TS configs
```

### Backend (`api/`)
```bash
cd api
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
cp .env.example .env            # then fill in values (see below)
uvicorn app.main:app --reload --port 8000
```

Interactive API docs: http://localhost:8000/docs

### Backend `.env` (required before first run)
```
DATABASE_URL=sqlite+aiosqlite:///./insightx_dev.db
CREDENTIAL_ENCRYPTION_KEY=<64 hex chars — generate with: python -c "import secrets; print(secrets.token_hex(32))">
SECURE_FILES_DIR=./secure-uploads
MAX_UPLOAD_SIZE_MB=5

# Leave KEYCLOAK_URL empty for dev mode (no Keycloak required — hardcoded dev user is returned)
KEYCLOAK_URL=
KEYCLOAK_REALM=insightx
KEYCLOAK_CLIENT_ID=insightx-backend
INTROSPECT_CACHE_TTL_SECONDS=30
```

## Architecture

```
Browser (Next.js :3000)
  └─ /api/* rewritten → FastAPI :8000 (next.config.ts proxy)
        ├─ Metadata DB (SQLite in dev, PostgreSQL in prod)
        │    └─ datasources table — configs + AES-256-GCM encrypted creds
        └─ Target DBs (runtime connections from user registrations)
              ├─ PostgreSQL via asyncpg
              ├─ Oracle via python-oracledb
              └─ MSSQL via pyodbc
```

**Two distinct DB connection types:** the Metadata DB (controlled by `DATABASE_URL`) stores registrations; target datasource connections are built at runtime from user-supplied credentials and never held in memory after use.

## Frontend (`web/`)

**Stack:** Next.js 16 (App Router) · React 19 · TypeScript 5 · Tailwind CSS 4 · Redux Toolkit · Keycloak.js

**Important:** This is Next.js 16, which has breaking changes from earlier versions. Read `node_modules/next/dist/docs/` before writing any Next.js-specific code. This is a hard rule from `web/AGENTS.md`.

**Key patterns:**
- All routes live under `web/app/` (App Router — not Pages Router).
- HTTP calls are centralised in `web/lib/api/datasource.api.ts`; never call `fetch` directly from components.
- TypeScript types in `web/lib/types/datasource.ts` mirror the backend Pydantic models — keep them in sync when changing schemas.
- `web/hooks/useDataSourceForm.ts` owns the 5-step wizard state machine; `web/hooks/useConnectionTest.ts` owns test/save lifecycle.
- Engine metadata (`web/config/engines.ts`) is mirrored in `api/app/config/engines_config.py` — update **both** when adding a new engine.

## Backend (`api/`)

**Stack:** FastAPI · SQLAlchemy 2.0 async ORM · Pydantic v2 · asyncpg · python-oracledb · pyodbc · Cryptography (AES-256-GCM)

**Feature-module layout** — every module owns its own slice:
```
api/app/modules/<module>/
  router.py      ← FastAPI APIRouter (HTTP only, no logic)
  schemas.py     ← Pydantic v2 request/response models
  service.py     ← all business logic
  drivers/       ← per-engine adapters (postgres, oracle, mssql)
```

**Authentication:** `get_current_user()` in `router.py` is currently hardcoded (dev placeholder). M10 will inject real JWT/RBAC via FastAPI dependency injection — existing endpoint signatures will not change.

**Credential security:** credentials are encrypted with AES-256-GCM in `credential_encryptor.py` before any DB write, and decrypted only at connection-test time. The format stored in the DB is `iv:tag:ciphertext` (all hex).

## Auth — Token Introspection

**Endpoint:** `POST /auth/introspect`  
**Purpose:** RFC 7662 proxy for API gateway / service-to-service token validation.

Key files:
- `api/app/modules/auth/service.py` — `keycloak_introspect()`, token-bucket rate limiter, sha256 cache
- `api/app/modules/auth/router.py` — the HTTP endpoint
- `api/app/core/security.py` — `get_current_user` FastAPI dependency (used by all route handlers)

**Dev mode:** set `KEYCLOAK_URL=` (empty) in `.env` — every route accepts requests without a token and injects a hardcoded dev user. Set `KEYCLOAK_URL` to a real Keycloak base URL to activate real auth.

**Rate limiter** lives in `service.py` (not middleware) so the 200 calls/sec cap applies to both the `/auth/introspect` endpoint and `get_current_user` dependency calls on all other routes.

**Cache invalidation on 403:** if a route performs a role check and needs to raise 403, import `invalidate_token` from `app.modules.auth.service` and call `await invalidate_token(token)` first to evict the cached introspection result and force a fresh Keycloak check on the next request.

## Module 1 — Datasource Onboarding (complete)

Six REST endpoints under `/api/v1/datasources`:

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/test` | Pre-save connection test (plaintext creds, not persisted) |
| POST | `/upload` | Upload TLS cert / Oracle Wallet / Kerberos keytab |
| POST | `/` | Create and persist datasource (encrypts creds) |
| GET | `/` | List all datasources (creds stripped from response) |
| POST | `/{id}/test` | Re-test a saved datasource (decrypts creds at runtime) |
| GET | `/{id}/schema` | Discover accessible schema objects |

The 5-step frontend wizard maps directly: EngineSelector → ConnectionDetailsForm → AuthConfigForm → TLSConfigForm → TestConnectionPanel.

## Adding a New Module (M2+)

Follow the datasources pattern:
1. Create `api/app/modules/<name>/` with `router.py`, `schemas.py`, `service.py`.
2. Register the router in `api/app/main.py`.
3. Add a migration under `api/database/migrations/`.
4. Add frontend routes under `web/app/<name>/` and API calls in `web/lib/api/<name>.api.ts`.