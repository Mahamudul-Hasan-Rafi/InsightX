# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

AI assistant guide for the InsightX repository. Read this before touching any file.

## What Is InsightX

InsightX is a full-stack agentic reporting platform. Users register enterprise databases,
browse permission-scoped schema metadata, and later query data in natural language to build
shareable insights.

Heavily comment the generated code for explainability.

Only `web/` and `api/` are active today. `infra/`, `job/`, and `mcp/` are placeholders.

---

## Dev Commands

### Frontend (`web/`)

```bash
cd web
npm install
npm run dev       # :3000, hot reload
npm run build     # type-check + compile
npm run lint      # ESLint with Next.js/TS configs
```

### Frontend `web/.env` (required before first run)

```
NEXT_PUBLIC_BASE_URL=http://localhost:8091
NEXT_PUBLIC_KEYCLOAK_URL=http://10.11.200.99:8083
NEXT_PUBLIC_KEYCLOAK_REALM=InsightX
NEXT_PUBLIC_KEYCLOAK_CLIENT_ID=InsightX
```

`NEXT_PUBLIC_BASE_URL` is the var that actually matters at runtime — it is read in `web/config/url.config.ts` and drives both the `/api/*` rewrite proxy (`web/next.config.ts`) and every endpoint URL. Auth flows entirely through the BFF (`AuthProvider.tsx` calls only `/api/auth/*`); the backend handles all Keycloak communication server-side. The `NEXT_PUBLIC_KEYCLOAK_*` vars and the `keycloak-js` dependency are present in the repo but not wired into any auth path today — don't assume browser-side Keycloak calls exist without checking.

### Backend (`api/`)

```bash
cd api
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS / Linux
pip install -r requirements.txt
cp .env.example .env            # fill in values
uvicorn app.main:app --reload --port 8091
```

Interactive API docs: http://localhost:8091/docs

`app.main:app` is a Socket.IO ASGI app wrapping the FastAPI app (`socketio.ASGIApp(sio, other_asgi_app=fastapi_app)`), not the FastAPI instance directly — this is why it still works as a single `uvicorn` target despite chat now running over WebSockets (see Module 3 below).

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

# Leave KEYCLOAK_URL empty for dev mode (no Keycloak required — hardcoded dev user is returned)
KEYCLOAK_URL=
KEYCLOAK_REALM=InsightX
KEYCLOAK_CLIENT_ID=InsightX
KEYCLOAK_CLIENT_SECRET=

# BFF OAuth redirect — must be registered in Keycloak as a valid Redirect URI
REDIRECT_URI=http://localhost:8091/api/auth/callback
FRONTEND_URL=http://localhost:8091

INTROSPECT_CACHE_TTL_SECONDS=30

# M3 NL-to-SQL — Ollama local LLM (must be running and models pulled before using M3)
# Pull: ollama pull nomic-embed-text && ollama pull sqlcoder:7b && ollama pull llama3.1:8b
OLLAMA_BASE_URL=http://10.11.200.99:11434
OLLAMA_EMBED_MODEL=nomic-embed-text
OLLAMA_SQL_MODEL=sqlcoder:7b
OLLAMA_NARRATIVE_MODEL=llama3.1:8b
OLLAMA_TIMEOUT_SECONDS=120
```

---

## Architecture

```
Browser (Next.js :3000)
  └─ /api/* rewritten → FastAPI :8091 (next.config.ts proxy)
        ├─ /api/auth/*           BFF OAuth (Keycloak PKCE S256 flow, HttpOnly cookies)
        ├─ /api/v1/datasources   M1 — register + test database connections
        ├─ /api/v1/annotations   M2 — table/column annotations + FK relationships
        ├─ /api/v1/nl-query      M3 — NL-to-SQL via local Ollama LLM (+ LangGraph agent)
        ├─ /api/v1/chat          M3 — chat session CRUD (REST); live messaging over Socket.IO
        ├─ /api/v1/insights      M4 — export a chat conversation as a saved, shareable PDF
        ├─ /api/v1/artifacts     M4 — "Shared files" drawer (chart images, exports; MinIO-backed)
        ├─ /api/v1/glossary      M8 — business-term glossary, referenced from chat via glossary_term_ids
        ├─ Socket.IO (same ASGI app, see Module 3) — realtime chat send_message event
        ├─ Metadata DB (PostgreSQL — datasources, annotations, query history, conversations, insights, glossary)
        └─ Target DBs (runtime connections from user registrations)
              ├─ PostgreSQL via asyncpg
              ├─ Oracle via python-oracledb
              └─ MSSQL via pyodbc
```

Docker Compose maps the frontend to host port `5500` (container listens on `5500` in production, see `web/Dockerfile`) and the backend to `8091`; local `npm run dev` / `uvicorn` use `3000` / `8091` respectively. Don't assume the port a given command binds to without checking which of these two contexts you're in.

**Two distinct database concepts — never confuse them:**

|                | Metadata DB                                       | Target Datasource              |
| -------------- | ------------------------------------------------- | ------------------------------ |
| Purpose        | Stores registrations, annotations, chat history   | The user's Oracle / PG / MSSQL |
| How configured | `DATABASE_URL` env var                            | Runtime user input             |
| Sensitive?     | No                                                | Yes — encrypted at rest        |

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

---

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

**Authorization:** two layers, both in `api/app/core/guards.py`. `insightx-admin` (realm role) bypasses both.

- `require_role(role)` — coarse, all-or-nothing dependency factory for a single named client role (e.g. `Depends(require_role("feat:datasource:create"))`). 403s the whole request if the caller lacks it.
- `get_allowed_datasources(current_user)` / `get_allowed_tables(current_user, ds_id)` — fine-grained, derive the *set* of resource names a user may see from `feat:{datasource_name}:read` / `table:{table_name}:read` client roles, and are threaded into service-layer functions to filter results (list datasources, chat/insight queries) rather than reject the request outright. `None` return means "unrestricted" (the admin-bypass sentinel) — an empty set would incorrectly mean "no access to anything."

These per-resource roles aren't hand-provisioned in Keycloak — `api/app/core/keycloak_roles.py` derives and syncs them automatically by live-introspecting each registered datasource's `default_schema` (not gated on M2 annotations). It runs on every backend startup (`main.py`'s `lifespan()`), right after a new datasource is created, and via `api/scripts/publish_keycloak_roles.py` for a manual dry-run/apply. It authenticates to Keycloak's Admin REST API with a separate realm-admin service account (`settings.keycloak_admin_*`), not the InsightX client's own OAuth credentials.

New modules that need mutation-gating but don't have a role provisioned yet (e.g. glossary) currently fall back to plain `Depends(get_current_user)` for writes — see the module docstring in `api/app/modules/glossary/router.py` before tightening this.

**Credential security:** credentials are encrypted with AES-256-GCM in `credential_encryptor.py` before any DB write, and decrypted only at connection-test time. The format stored in the DB is `iv:tag:ciphertext` (all hex).

**Startup:** `redirect_slashes=False` is set on the FastAPI app — trailing-slash mismatches return 404 instead of 307. Routes that must accept both forms register dual-path decorators (`""` and `"/"`).

---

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

Key files: `api/app/modules/auth/router.py`, `api/app/core/security.py`, `api/app/core/guards.py`, `api/app/core/config.py`, `web/app/component/AuthProvider.tsx`, `web/lib/utils/auth-fetch.utils.ts`.

**Dev mode:** set `KEYCLOAK_URL=` (empty) — `/login` skips Keycloak and sets a placeholder cookie; `/me` returns a hardcoded dev identity; `require_role` passes all requests through.

**Cookie path scoping:** `oauth_state` and `pkce_verifier` are scoped to `path="/api/auth"` so they are not sent with every API request — only to `/api/auth/callback` where they are needed.

**Keycloak registration requirement:** `REDIRECT_URI` must be added to the Keycloak client's valid Redirect URIs. Default dev value: `http://localhost:8091/api/auth/callback`.

---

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

The frontend is a single consolidated page at `web/app/datasource/page.tsx` using SWR.

---

## Module 2 — Annotations (complete)

Five REST endpoints under `/api/v1/annotations`:

| Method | Path                                       | Purpose                                              |
| ------ | ------------------------------------------ | ---------------------------------------------------- |
| GET    | `/{ds_id}/{schema}/{table}`                | Get table + column annotations                       |
| PUT    | `/{ds_id}/{schema}/{table}`                | Save annotations (triggers background M3 re-embed)   |
| GET    | `/{ds_id}/{schema}/relationships`          | List FK relationships for a schema                   |
| POST   | `/{ds_id}/{schema}/relationships`          | Create a relationship                                |
| DELETE | `/{ds_id}/{schema}/relationships/{rel_id}` | Delete a relationship                                |

**Route order matters:** `/relationships` routes are registered before `/{table_name}` routes in the router to prevent FastAPI matching the literal string "relationships" as a table name.

**Auto-reindex:** `PUT` on a table annotation fires a `BackgroundTask` after the 200 response that re-embeds only that table into the M3 pgvector index. It uses `AsyncSessionLocal()` directly because the request DB session closes before background tasks execute.

**PII / sensitivity governance:** each column annotation carries a `pii_flag` (boolean) and a `sensitivity_tag` (`public` / `internal` / `confidential` / `restricted`, nullable — unset means "not yet classified"). These are independent: a column can be `confidential` business data without being PII. The M3 prompt-context builder uses `idx_cannot_pii` (indexed on `datasource_id, pii_flag`) to cheaply exclude flagged columns when assembling LLM context.

---

## Module 3 — NL-to-SQL + Chat (complete)

### NL-to-SQL  (`/api/v1/nl-query`)

| Method | Path                      | Purpose                                                  |
| ------ | ------------------------- | -------------------------------------------------------- |
| POST   | `/{ds_id}/query`          | Combined generate + execute (main flow)                  |
| POST   | `/{ds_id}/generate`       | Generate SQL preview only (no execution)                 |
| POST   | `/{ds_id}/execute`        | Execute a previously-generated (optionally edited) SQL   |
| POST   | `/{ds_id}/index`          | Build pgvector embeddings + Apache AGE graph for schema  |
| GET    | `/{ds_id}/history`        | List recent NL queries                                   |
| POST   | `/{ds_id}/feedback/{qid}` | Record thumbs-up/down on a result                        |
| GET    | `/health`                 | Check Ollama connectivity and model availability         |

**Pipeline:** question → pgvector semantic table selection (M2 annotations) → Ollama LLM SQL generation → sqlglot validation → target DB execution → Ollama narrative. The same pipeline logic backs both `/nl-query` and chat, implemented as a LangGraph agent under `api/app/modules/nl_query/agent/` (`graph.py`, `edges.py`, `state.py`, `nodes/`) — check there before changing generation/execution behavior in either surface.

**Report export (agent tool-calling loop):** after `intent_classifier`, `export_detector_node` (`agent/nodes/export_detector.py`) deterministically checks whether the message also asks for a PDF/Excel export — either combined with a fresh data question ("show district-wise accounts and then a pdf report") or as a standalone follow-up referencing the previous turn ("now export that as excel", which pre-loads that prior turn's stored result from `ChatMessage`/`NLQueryHistory` and skips the SQL pipeline entirely). If requested, `export_tool_node` (`agent/nodes/export_tool_node.py`) runs a genuine ReAct tool-calling sub-agent (`langgraph.prebuilt.create_react_agent`, bound to `generate_pdf_report` / `generate_excel_export`) that decides which tool(s) to invoke — falling back to a deterministic call keyed off `export_detector_node`'s regex hint if Ollama tool-calling itself fails. The tools' underlying document generation is 100% deterministic Python (`agent/tools/pdf_tool.py`, `agent/tools/excel_tool.py`) — the LLM only ever picks which tool to call, never touches the actual rows/SQL. The PDF is insight-only (narrative + a server-side matplotlib-rendered chart, see `chart_renderer.py` — no SQL shown, unlike `insights/pdf_generator.py`'s conversation-transcript export); the Excel export is the raw tabular result. Generated files are archived to the SAME `chat_artifacts` table/MinIO bucket as CSV/chart-spec artifacts (`artifact_type` `pdf_report` / `excel_export` — see `012_add_report_artifact_types.sql`), best-effort, in `chat/service.py` right before the `export_ready` socket event fires — the frontend shows an inline Download button immediately AND the file is already in the "Shared files" drawer, rather than blocking on a yes/no follow-up question.

**Prerequisite:** run `POST /{ds_id}/index` at least once per schema before using `/query`. Re-run after bulk annotation changes (single-table saves auto-reindex via M2 background task).

**Ollama models required** (pull before using M3):
```bash
ollama pull nomic-embed-text   # embeddings
ollama pull sqlcoder:7b        # SQL generation
ollama pull llama3.1:8b        # narrative generation
```

### Chat Sessions  (`/api/v1/chat` REST + Socket.IO)

Session/message CRUD is plain REST; actually *sending* a message and streaming the response happens over Socket.IO, not SSE.

| Method | Path                   | Purpose                             |
| ------ | ---------------------- | ------------------------------------|
| POST   | `/conversations`       | Create a new chat session           |
| GET    | `/conversations`       | List the caller's conversations     |
| GET    | `/conversations/{id}`  | Fetch conversation + all messages   |
| DELETE | `/conversations/{id}`  | Delete a conversation               |

**Realtime messaging:** `api/app/modules/chat/socket_handlers.py` registers Socket.IO event handlers on the `sio` server created in `main.py`. The client (`web/lib/utils/socket.utils.ts`) authenticates via the same `access_token` HttpOnly cookie (parsed out of the raw ASGI `environ` on `connect`), tries WebSocket first and falls back to HTTP long-polling. The client emits `send_message` with `{conversation_id, question, glossary_term_ids?}`; the server validates conversation ownership, applies `get_allowed_tables` scoping, runs the LangGraph pipeline as an independent task, and emits each `(event_name, data)` tuple back to that socket as the pipeline progresses — so a client disconnect mid-run doesn't kill the in-flight query. `glossary_term_ids` lets the frontend inject selected M8 glossary terms as extra context for that message. An `export_ready` event (`{artifacts: [...]}`) fires before `done` whenever the report-export tool loop (see above) generated a PDF/Excel for that turn.

**Socket.IO mounting (`main.py`):** `sio = socketio.AsyncServer(...)`; `app = socketio.ASGIApp(sio, other_asgi_app=fastapi_app)` — the module-level `app` that uvicorn points at is this wrapper, not the FastAPI instance. One ASGI callable serves both Socket.IO's own paths and every FastAPI route, so no separate process or port is needed.

---

## Module 4 — Insights & Shared Artifacts (complete)

### Insights (`/api/v1/insights`)

| Method | Path                     | Purpose                                                         |
| ------ | ------------------------ | ---------------------------------------------------------------- |
| POST   | `/`                      | Render a conversation to PDF and save it as a named insight       |
| GET    | `/`                      | List the caller's insights                                       |
| GET    | `/{insight_id}`          | Fetch one insight's metadata                                     |
| GET    | `/{insight_id}/download` | Get a short-lived pre-signed MinIO download URL for the PDF       |
| DELETE | `/{insight_id}`          | Delete a saved insight (removes both the DB row and the MinIO object) |

An insight is a saved, server-generated PDF export of an entire chat conversation (`api/app/modules/insights/pdf_generator.py` renders each turn's question, narrative, SQL, and a capped result preview via ReportLab — pure-Python, no native rendering dependency), not a per-query SQL/chart/result snapshot; see `api/database/migrations/011_insights_pdf_export.sql` for the migration that made this shift (dropped `nl_query`/`sql`/`chart_type`/`result_schema`, renamed `source_conversation_id` → `conversation_id` with a real FK). The PDF bytes live in MinIO alongside chat artifacts (`pdf_object_key` mirrors `chat_artifacts.object_key`). Auth is plain `Depends(get_current_user)` (personal per-user resource, like a conversation), but any endpoint touching a specific datasource's insight additionally computes `get_allowed_datasources(current_user)` and passes it into `service.py`, which raises `PermissionError` if that insight's datasource isn't in the caller's allowed set — the same access boundary `socket_handlers.py` applies to live chat queries via `get_allowed_tables`.

### Shared Artifacts (`/api/v1/artifacts`)

Backs the "Shared files" sidebar drawer — CSV exports and rendered chart images generated during a chat/insight flow, stored in MinIO (see `minio` in `api/requirements.txt`) with metadata in the Metadata DB.

| Method | Path                       | Purpose                                                            |
| ------ | -------------------------- | -------------------------------------------------------------------- |
| GET    | `/`                        | List the caller's shared artifacts                                   |
| GET    | `/{artifact_id}/download`  | Get a short-lived pre-signed MinIO download URL                      |
| DELETE | `/{artifact_id}`           | Delete an artifact (removes both the DB row and the MinIO object)    |
| POST   | `/chart-image`             | Upload a client-rendered chart PNG (multipart/form-data)             |

"Shared" describes the sidebar UI panel, not cross-user visibility — artifacts are a personal, per-user listing, same auth pattern as insights and chat.

---

## Module 8 — Tools Glossary (complete)

Five REST endpoints under `/api/v1/glossary` (standard CRUD on business-term definitions). All endpoints — reads *and* writes — currently use plain `Depends(get_current_user)`; there's no `feat:glossary:manage`-style role provisioned yet (see Authorization above), so don't gate mutations behind `require_role` until that role exists and is assigned in the target Keycloak realm. Glossary terms feed into chat: the frontend lets a user attach `glossary_term_ids` to a message (see Chat Sessions above) so the LangGraph pipeline gets the term definitions as extra context.

---

## Adding a New Module (M9+)

1. Create `api/app/modules/<name>/` with `router.py`, `schemas.py`, `service.py`.
2. Register the router in `api/app/main.py`.
3. Add a migration under `api/database/migrations/`.
4. Add frontend types in `web/lib/types/interface/features/<name>.interface.ts`, add all endpoint URLs to `web/config/url.config.ts`, and create the route under `web/app/<name>/`. Use `get`/`post`/`del` from `web/lib/utils/fetch.utils.ts` for all API calls.
