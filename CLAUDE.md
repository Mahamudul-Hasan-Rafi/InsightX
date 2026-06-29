# CLAUDE.md

AI assistant guide for the InsightX repository. Read this before touching any file.

## What Is InsightX

InsightX is a full-stack agentic reporting platform. Users register enterprise databases,
browse permission-scoped schema metadata, and later query data in natural language to build
shareable insights.

Havily comment the generated code for explainability.

Only `web/` and `api/` are active today. `infra/`, `job/`, and `mcp/` are placeholders.

---

## Dev Commands

### Frontend (`web/`)

```bash
cd web
npm install
npm run dev       # :8091, hot reload
npm run build     # type-check + compile
npm run lint      # ESLint with Next.js/TS configs
```

### Frontend `web/.env` (required before first run)

```
NEXT_PUBLIC_BASE_URL=http://localhost:8091
```

This is the only required frontend env var. It is read **only** in `web/config/url.config.ts`. All auth and API endpoints are derived from it — no Keycloak env vars are needed on the frontend (the backend handles all Keycloak communication).

### Backend (`api/`)

```bash
cd api
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS / Linux
pip install -r requirements.txt
cp .env.example .env            # fill in values
uvicorn app.main:app --reload --port 8000
```

Interactive API docs: http://localhost:8000/docs

### Backend `.env`

`CREDENTIAL_ENCRYPTION_KEY` is required. `DATABASE_URL` defaults to PostgreSQL in code;
SQLite is only an explicit local/test fallback.

```env
DATABASE_URL=postgresql+asyncpg://insightx:your_password@localhost:5432/insightx_meta
CREDENTIAL_ENCRYPTION_KEY=<64 hex chars — generate: python -c "import secrets; print(secrets.token_hex(32))">
SECURE_FILES_DIR=./secure-uploads
MAX_UPLOAD_SIZE_MB=5

DATABASE_POOL_SIZE=10
DATABASE_MAX_OVERFLOW=20

# M10 auth — backend routes still use a dev user placeholder today
KEYCLOAK_URL=
KEYCLOAK_REALM=InsightX
KEYCLOAK_CLIENT_ID=InsightX
KEYCLOAK_CLIENT_SECRET=

# BFF OAuth redirect — must be registered in Keycloak as a valid Redirect URI
REDIRECT_URI=http://localhost:8091/api/auth/callback
FRONTEND_URL=http://localhost:8091

INTROSPECT_CACHE_TTL_SECONDS=30
```

---

## Architecture

```
Browser (Next.js :8091)
  └─ /api/* rewritten → FastAPI :8000 (next.config.ts proxy)
        ├─ /api/auth/*     BFF OAuth (Keycloak PKCE S256 flow, HttpOnly cookies)
        ├─ /api/v1/*       Feature APIs (datasources, future modules)
        ├─ Metadata DB (SQLite in dev, PostgreSQL in prod)
        │    └─ datasources table — configs + AES-256-GCM encrypted creds
        └─ Target DBs (runtime connections from user registrations)
              ├─ PostgreSQL via asyncpg
              ├─ Oracle via python-oracledb
              └─ MSSQL via pyodbc
```

**Two distinct database concepts — never confuse them:**

|                | Metadata DB                            | Target Datasource              |
| -------------- | -------------------------------------- | ------------------------------ |
| Purpose        | Stores registrations + encrypted creds | The user's Oracle / PG / MSSQL |
| How configured | `DATABASE_URL` env var                 | Runtime user input             |
| Sensitive?     | No                                     | Yes — encrypted at rest        |

---

## Frontend (`web/`)

**Stack:** Next.js 16 (App Router) · React 19 · TypeScript 5 · Tailwind CSS 4 · Redux Toolkit

**Important:** This is Next.js 16, which has breaking changes from earlier versions. Read `node_modules/next/dist/docs/` before writing any Next.js-specific code. This is a hard rule from `web/AGENTS.md`.

**Key patterns:**

- All routes live under `web/app/` (App Router — not Pages Router).
- **URL config** — every backend endpoint string lives in `web/config/url.config.ts`. Never hardcode a host or read `process.env` for an API URL anywhere else. Only `NEXT_PUBLIC_BASE_URL` is required.
- **HTTP layer** — all API calls go through `web/lib/utils/fetch.utils.ts` (`get`, `post`, `put`, `del`, `patch`). It wraps `authFetch` from `web/lib/utils/auth-fetch.utils.ts`, which adds `credentials: 'include'` (sends HttpOnly auth cookies) and redirects to `/api/auth/login` on 401.
- **TypeScript types** live in `web/lib/types/interface/features/` (e.g. `datasource.interface.ts`, `auth.interface.ts`). These mirror the backend Pydantic models — keep them in sync when changing schemas.
- **Engine metadata** (`web/config/engines.ts`) is mirrored in `api/app/config/engines_config.py` — update **both** when adding a new engine.

## Backend (`api/`)

**Stack:** FastAPI · SQLAlchemy 2.0 async ORM · Pydantic v2 · asyncpg · python-oracledb · pyodbc · Cryptography (AES-256-GCM) · httpx · PyJWT

**Feature-module layout** — every module owns its own slice:

```
api/app/modules/<module>/
  router.py      ← FastAPI APIRouter (HTTP only, no logic)
  schemas.py     ← Pydantic v2 request/response models
  service.py     ← all business logic
  drivers/       ← per-engine adapters (datasources only)
```

**Authentication:** `get_current_user()` in `api/app/core/security.py` resolves the caller from the `access_token` HttpOnly cookie (BFF flow) or an `Authorization: Bearer` header (service-to-service). When `KEYCLOAK_URL` is empty it returns a hardcoded dev user so all endpoints work locally without Keycloak.

**Authorization:** `require_role(role)` in `api/app/core/guards.py` is a dependency factory. `insightx-admin` (realm role) bypasses all checks; other callers must hold the matching client role. Wrap any endpoint: `Depends(require_role("feat:datasource:create"))`.

**Credential security:** credentials are encrypted with AES-256-GCM in `credential_encryptor.py` before any DB write, and decrypted only at connection-test time. The format stored in the DB is `iv:tag:ciphertext` (all hex).

## Auth — BFF Authorization Code + PKCE Flow

The backend drives the full OAuth dance so JavaScript never touches raw tokens.

**Endpoints** (mounted at `/api/auth`, no version prefix):

| Method | Path        | Purpose                                                               |
| ------ | ----------- | --------------------------------------------------------------------- |
| GET    | `/login`    | Redirect browser to Keycloak (generates state + PKCE S256 cookies)    |
| GET    | `/callback` | Exchange code + PKCE verifier for tokens; set HttpOnly cookies        |
| GET    | `/me`       | Return caller identity decoded from cookies                           |
| POST   | `/refresh`  | Rotate access_token using refresh_token cookie                        |
| GET    | `/logout`   | Revoke Keycloak session, clear all auth cookies, redirect to `/login` |

**Key files:**

- `api/app/modules/auth/router.py` — all five endpoints, PKCE generation, cookie management
- `api/app/core/security.py` — `get_current_user` dependency (JWKS cache, RS256/ES256 verification via PyJWT)
- `api/app/core/guards.py` — `require_role(role)` factory
- `api/app/core/config.py` — `redirect_uri`, `frontend_url`, `cookie_secure`, `cookie_samesite`
- `web/app/component/AuthProvider.tsx` — calls `/api/auth/me` on mount; redirects to `/api/auth/login` on 401
- `web/lib/utils/auth-fetch.utils.ts` — adds `credentials: 'include'`; on 401 redirects to `getAuthLogin`

**Dev mode:** set `KEYCLOAK_URL=` (empty) — `/login` skips Keycloak and sets a placeholder cookie; `/me` returns a hardcoded dev identity; `require_role` passes all requests through.

**Cookie path scoping:** `oauth_state` and `pkce_verifier` are scoped to `path="/api/auth"` so they are not sent with every API request — only to the `/api/auth/callback` endpoint where they are needed.

**Keycloak registration requirement:** `REDIRECT_URI` must be added to the Keycloak client's valid Redirect URIs. Default dev value: `http://localhost:8091/api/auth/callback`.

## Module 1 — Datasource Onboarding (complete)

Six REST endpoints under `/api/v1/datasources`:

| Method | Path           | Purpose                                                   |
| ------ | -------------- | --------------------------------------------------------- |
| POST   | `/test`        | Pre-save connection test (plaintext creds, not persisted) |
| POST   | `/upload`      | Upload TLS cert / Oracle Wallet / Kerberos keytab         |
| POST   | `/`            | Create and persist datasource (encrypts creds)            |
| GET    | `/`            | List all datasources (creds stripped from response)       |
| POST   | `/{id}/test`   | Re-test a saved datasource (decrypts creds at runtime)    |
| GET    | `/{id}/schema` | Discover accessible schema objects                        |

The frontend is a single consolidated page at `web/app/datasource/page.tsx`. It uses SWR for data fetching and includes the credential modal, schema browser, and pagination inline.

FastAPI is started with `redirect_slashes=False` (set in `main.py`) so trailing-slash mismatches return 404 instead of a 307 redirect. Endpoints that must respond to both forms register dual-path decorators (`""` and `"/"`) — the datasource collection routes do this so `/api/v1/datasources` and `/api/v1/datasources/` both work without a redirect round-trip.

## Adding a New Module (M2+)

1. Create `api/app/modules/<name>/` with `router.py`, `schemas.py`, `service.py`.
2. Register the router in `api/app/main.py`.
3. Add a migration under `api/database/migrations/`.
4. Add frontend types in `web/lib/types/interface/features/<name>.interface.ts`, add all endpoint URLs to `web/config/url.config.ts`, and create the route under `web/app/<name>/`. Use `get`/`post`/`del` from `web/lib/utils/fetch.utils.ts` for all API calls.
