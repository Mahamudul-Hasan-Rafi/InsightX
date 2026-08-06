# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

AI assistant guide for the InsightX repository. Read this before touching any file.

> **Requirements, per-module progress, and design-decision rationale live in `CLAUDE.local.md`**
> (gitignored, not tracked in git — see `docs/local/requirements.md` for the full user-story
> traceability matrix). This file (`CLAUDE.md`) only covers what's stable enough to commit:
> dev commands, architecture, auth, and coding conventions. Read `CLAUDE.local.md` first in any
> new session for "what's done, what's not, what to watch out for."

## What Is InsightX

InsightX is a full-stack agentic reporting platform. Users register enterprise databases,
browse permission-scoped schema metadata, and query data in natural language to build
shareable insights.

Heavily comment the generated code for explainability.

Only `web/` and `api/` are active today. `infra/`, `job/`, and `mcp/` are placeholders.

**Module status at a glance** (`M5`–`M11` are effectively unstarted beyond what's noted; see
`CLAUDE.local.md` for the full gap analysis against `docs/local/requirements.md`):

| Module                             | Status             | Notes                                                                                                                                                                                                                                                  |
| ---------------------------------- | ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| M1 — Datasource Onboarding         | ✅ Complete        | Kerberos is wired but non-functional today — needs Oracle Thick Mode init, not called anywhere; always returns `UNSUPPORTED_CONFIG`                                                                                                                    |
| M2 — Data Dictionary / Annotations | ✅ Complete        | Includes AI-assisted description generation (SSE)                                                                                                                                                                                                      |
| M3 — NL-to-SQL + Chat              | ✅ Complete        | 9 of 12 `VISUALIZATION_SPEC.md` vizTypes are auto-detected; `waterfall_chart`/`sankey_diagram`/`gauge_chart` have frontend components but no backend producer yet                                                                                      |
| M4 — Insights & Shared Artifacts   | ✅ Complete        | An insight = a whole-conversation PDF REPORT. "Save as insight" from chat either creates a new report (v1) or bumps an existing report to a new version (v2, v3, …) by regenerating its PDF from the current conversation state                        |
| M5 — Insight History & Versioning  | ✅ Complete        | `insight_versions` + `insight_audit_log`; per-version PDF, timeline + narrative-diff UI, non-destructive restore (~50 ms)                                                                                                                              |
| M6 — Export Insight                | 🟡 Mostly complete | PDF-only export with the AC's filename pattern, public/private share links, embed widget with watermark. **No scheduled email export** (no scheduler/SMTP in the repo, and no user story written for it)                                               |
| M7 — Notifications & Alerts        | ⬜ Not started     | `NotificationsDrawer` in the frontend is a static mock fed from dummy data, no backend                                                                                                                                                                 |
| M8 — Tools Glossary                | 🟡 Partial         | CRUD + datasource scoping + chat "@" mention integration done; no full-text search, CSV/JSON import-export, or term versioning                                                                                                                         |
| M9 — Model Configuration           | 🟡 Partial         | Per-tenant Ollama + OpenRouter provider selection, encrypted OpenRouter API key, live re-config (no restart). Settings modal in the frontend is real. No LM Studio, no other cloud providers, no token usage tracking, no per-provider benchmarking UI |
| M10 — Auth & RBAC/ABAC             | 🟡 Partial         | Real Keycloak OIDC/PKCE + coarse RBAC + per-resource (datasource/table) scoping; no true ABAC (PII/sensitivity tags are captured but never enforced), no SAML, no MFA, no permission-matrix UI, no auth audit log                                      |
| M11 — API/SDK/Widgets              | ⬜ Not started     | Only FastAPI's default `/docs`; no SDK, GraphQL, widgets, rate limiting, or webhooks. `developers/page.tsx` is a non-functional mock                                                                                                                   |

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

**Always install from `requirements.txt` as a whole, never package-by-package.** The LangChain/LangGraph pins and the `starlette` pin are both deliberately exact (`==`, not `>=`) — the file's own comments explain two past incidents where installing individually (or pasting in a broader `pip freeze`) silently drifted the resolved versions into an incompatible state (`mcp`'s resolver wants a newer Starlette whose `Router` API breaks FastAPI 0.115.5).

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

`OLLAMA_*` values act as the **bootstrap defaults** for any tenant that has no `tenant_model_config` row yet (M9). Once an admin opens the Settings modal and saves picks, the runtime resolves the model per-request from that table via `app/core/llm_factory.py` — no restart needed. See the M9 section below for the full flow. `OPENROUTER_DEFAULT_ENDPOINT` is the only OpenRouter env var; API keys are stored encrypted per tenant, never in `.env`.

---

## Architecture

```
Browser (Next.js :3000)
  └─ /api/* rewritten → FastAPI :8091 (next.config.ts proxy)
        ├─ /api/auth/*           BFF OAuth (Keycloak PKCE S256 flow, HttpOnly cookies)
        ├─ /api/v1/datasources   M1 — register + test database connections
        ├─ /api/v1/annotations   M2 — table/column annotations + FK relationships + AI-assisted generation
        ├─ /api/v1/nl-query      M3 — NL-to-SQL via local Ollama LLM (+ LangGraph agent)
        ├─ /api/v1/chat          M3 — chat session CRUD (REST); live messaging over Socket.IO
        ├─ /api/v1/insights      M4 — saved insights (+ M5 versioning/audit, M6 export/share)
        ├─ /api/v1/public        M6 — UNAUTHENTICATED share/embed viewing surface
        ├─ /api/v1/artifacts     M4 — "Shared files" drawer (chart images, exports; MinIO-backed)
        ├─ /api/v1/glossary      M8 — business-term glossary, referenced from chat via glossary_term_ids
        ├─ Socket.IO (same ASGI app, see Module 3) — realtime chat send_message/cancel_message events
        ├─ Metadata DB (PostgreSQL — datasources, annotations, query history, conversations, insights, glossary)
        └─ Target DBs (runtime connections from user registrations)
              ├─ PostgreSQL via asyncpg
              ├─ Oracle via python-oracledb
              └─ MSSQL via pyodbc
```

Docker Compose maps the frontend to host port `5500` (container listens on `5500` in production, see `web/Dockerfile`) and the backend to `8091`; local `npm run dev` / `uvicorn` use `3000` / `8091` respectively. Don't assume the port a given command binds to without checking which of these two contexts you're in.

**Two distinct database concepts — never confuse them:**

|                | Metadata DB                                     | Target Datasource              |
| -------------- | ----------------------------------------------- | ------------------------------ |
| Purpose        | Stores registrations, annotations, chat history | The user's Oracle / PG / MSSQL |
| How configured | `DATABASE_URL` env var                          | Runtime user input             |
| Sensitive?     | No                                              | Yes — encrypted at rest        |

---

## Frontend (`web/`)

**Stack:** Next.js 16 (App Router) · React 19 · TypeScript 5 · Tailwind CSS 4 · Redux Toolkit

**Important:** This is Next.js 16, which has breaking changes from earlier versions. Read `node_modules/next/dist/docs/` before writing any Next.js-specific code. This is a hard rule from `web/AGENTS.md`.

**Key patterns:**

- All routes live under `web/app/` (App Router — not Pages Router) in a flat layout — no route groups. `web/app/layout.tsx` wraps everything in `Providers` (Redux → **AuthProvider** → toasts) and `AppShell` (Sidebar + Topbar), including the M6 public routes `/share/{token}` and `/embed/{token}`.
- **Public-path bypass** for those two routes: `AuthProvider` and `AppShell` each call `usePathname()` and short-circuit when the path starts with a prefix in `PUBLIC_PATH_PREFIXES` (`lib/utils/public-paths.ts` — one edit point to add another public path). AuthProvider skips its `/api/auth/me` check AND does not install its context — any accidental `useAuth()` call from a public page therefore throws, which is the correct fail-loud posture. AppShell renders bare children (no sidebar / topbar / drawers).
- **Rules for anything added under a public prefix**: must not call `useAuth()`; must not use `get`/`post` from `fetch.utils.ts` (they wrap `authFetch`, which redirects on 401 — use `lib/utils/public-fetch.utils.ts`); must not use `toast.*` (the ToastContainer is mounted but a dead-link viewer needs a full-page explanation, not a transient toast). Do NOT widen `PUBLIC_PATH_PREFIXES` to a prefix that also covers authenticated routes — it's the single decision that turns off auth redirects for a URL.
- **URL config** — every backend endpoint string lives in `web/config/url.config.ts`. Never hardcode a host or read `process.env` for an API URL anywhere else. Only `NEXT_PUBLIC_BASE_URL` is required.
- **Theme config — the same rule, for colour.** `web/app/globals.css` is the single source of truth for every colour in the product and is the only file allowed to contain a literal one. It declares five seeds — four brand blues (`--brand-primary #2062AF`, `--brand-sky #599CEB`, `--brand-soft #DBE3F2`, `--brand-navy #002654`) plus a gray anchor (`--gray-ink #1C2637`) — and derives everything else from them with `color-mix(in oklab, …)`: a 10-step gray ramp, a 10-step blue ramp, then surfaces, borders, text, focus rings, gradients, shadows, scrims, chart series and hover/press states. Changing those five hexes re-themes the whole app.
  - **The design rule, and it is load-bearing: the interface is GRAY; blue is spent only where it means something** — primary action, active nav, link, focus ring, selected row, brand mark, chart series #1. Page, cards, hairlines, table rules, body copy and labels are all neutral cool gray. If a new surface "needs" to be blue, the answer is almost always gray. Hover states are a neutral lift (`--border-strong` + shadow); blue is reserved for state that persists. The only non-blue/gray hues are status (green/amber/red), which are functional, plus `--slate` as the neutral 4th categorical pill (it replaced a purple).
  - Three layers, each reading only the one above: **globals.css** (theme tokens: `--gray-*`, `--blue-*`, `--tone-*`, `--status-*`, `--chart-*`) → **design.css** (semantic aliases: `--accent`, `--surface`, `--text`, `--danger`, `--c1`…`--c7`) → **components** (`var(--accent)`).
  - Components must name the SEMANTIC alias, never a brand seed and never a hex/oklch/rgba literal — not in a `style={{}}` prop, not in a `var(--x, #fallback)` fallback. Adding a colour means adding a token in `globals.css`, aliasing it in `design.css`, then using the alias. Audit with `grep -rnE "#[0-9a-fA-F]{3,6}\b|oklch\(|rgba?\([0-9]" web/app web/lib` — it should only ever hit `globals.css` and the documented SSR snapshot below.
  - **The one deliberate exception:** `component/visualization/theme.ts`'s `FALLBACK` map. Canvas cannot read CSS variables, so charts resolve tokens at runtime via `resolveThemeColors()` (a probe element + 1×1 canvas that normalises `oklch`/`color-mix` to `rgb()`); `FALLBACK` is a flattened snapshot used only for the SSR/first-paint frame, overwritten on mount. Refresh it if you change a brand seed — a stale entry costs one frame, never a permanently off-brand chart.
  - Tailwind utilities (`bg-brand`, `text-ink`, `border-line`, …) come from the `@theme inline` bridge at the bottom of `globals.css` and resolve to the same tokens, so class-based and CSS-based styling can't drift apart.
- **HTTP layer** — all API calls go through `web/lib/utils/fetch.utils.ts` (`get`, `post`, `put`, `del`, `patch`). It wraps `authFetch` from `web/lib/utils/auth-fetch.utils.ts`, which adds `credentials: 'include'` (sends HttpOnly auth cookies) and redirects to `/api/auth/login` on 401.
- **Data fetching is SWR-only.** Every wired page (`datasource`, `glossary`, `insight`, sidebar conversation/insight lists) uses `useSWR`/`useSWRMutation` exclusively — there is no separate "getter/fetcher" abstraction layer beyond `fetch.utils.ts`. When adding a new module's frontend, follow this same pattern: add URLs to `url.config.ts`, call `get`/`post`/`del` as the SWR fetcher, don't write a bespoke `useEffect` fetch.
- **Redux Toolkit is present but effectively unused for product state.** `lib/redux/store.ts` only registers the leftover demo `counterSlice`, and `useAppSelector`/`useAppDispatch` appear nowhere outside `component/dev/ReduxTest.tsx`. Real app state lives in React Context (auth — `AuthProvider.tsx`), SWR caches (almost everything else), or local `useState`/`useRef` (chat state in `insight/page.tsx`). Don't reach for Redux for a new feature unless explicitly asked — it isn't the established pattern despite being in `package.json`.
- **TypeScript types** live in `web/lib/types/interface/features/` (e.g. `datasource.interface.ts`, `auth.interface.ts`, `annotation.interface.ts`, `glossary.interface.ts`, `chat.interface.ts`, `insight.interface.ts`, `artifact.interface.ts`, `visualization.interface.ts`). These mirror the backend Pydantic models — keep them in sync when changing schemas. (NL-query response types are the one exception — they're currently inlined in `insight/page.tsx` rather than a dedicated interface file.)
- **Engine metadata** (`web/config/engines.ts`) is mirrored in `api/app/config/engines_config.py` — update **both** when adding a new engine.
- **Placeholder pages — do not assume these are wired up:** `dashboard/page.tsx` (static empty-state), `users/page.tsx` (static empty-state, no user list or role assignment, no matching backend endpoints), `developers/page.tsx` (renders hardcoded API keys/endpoints from `lib/dummy-data.ts`; buttons have no handlers). The Settings modal and Notifications drawer in `component/modal/Modals.tsx` are also static mocks fed from `dummy-data.ts` — no `useSWR`, no API calls, "Save"/"Mark all read" buttons don't do anything.
- `component/insight/BarChart.tsx` and `component/insight/LineChart.tsx` are orphaned legacy components from an earlier mock UI — superseded by `component/visualization/*`. Nothing imports them; don't build on them.

---

## Backend (`api/`)

**Stack:** FastAPI · SQLAlchemy 2.0 async ORM · Pydantic v2 · asyncpg · python-oracledb · pyodbc · Cryptography (AES-256-GCM) · httpx · PyJWT · LangGraph/LangChain (Ollama-backed)

**Feature-module layout** — every module owns its own slice:

```
api/app/modules/<module>/
  router.py      ← FastAPI APIRouter (HTTP only, no logic)
  schemas.py     ← Pydantic v2 request/response models
  service.py     ← all business logic
  drivers/       ← per-engine adapters (datasources only)
```

Active modules today: `datasources`, `annotations`, `nl_query` (+ `agent/` LangGraph subpackage), `chat`, `insights`, `artifacts`, `glossary`, `auth`.

**Authentication:** `get_current_user()` in `api/app/core/security.py` resolves the caller from the `access_token` HttpOnly cookie (BFF flow) or an `Authorization: Bearer` header (service-to-service), verifying the JWT against Keycloak's JWKS (cached ~1h, 300s clock leeway, forces one refresh on an unrecognized `kid`). When `KEYCLOAK_URL` is empty it returns a hardcoded dev user so all endpoints work locally without Keycloak.

**Authorization:** two layers, both in `api/app/core/guards.py`. `insightx-admin` (realm role) bypasses both.

- `require_role(role)` — coarse, all-or-nothing dependency factory for a single named client role (e.g. `Depends(require_role("feat:datasource:create"))`). 403s the whole request if the caller lacks it.
- `get_allowed_datasources(current_user)` / `get_allowed_tables(current_user, ds_id)` — fine-grained, derive the _set_ of resource names a user may see from `feat:{datasource_name}:read` / `table:{table_name}:read` client roles, and are threaded into service-layer functions to filter results (list datasources, chat/insight queries) rather than reject the request outright. `None` return means "unrestricted" (the admin-bypass sentinel) — an empty set would incorrectly mean "no access to anything." **This is the app's only ABAC-like mechanism, and it's datasource/table-level only** — there is no row-level or column-level enforcement (see PII/sensitivity note under Module 2).

These per-resource roles aren't hand-provisioned in Keycloak — `api/app/core/keycloak_roles.py` derives and syncs them automatically by live-introspecting each registered datasource's `default_schema` (not gated on M2 annotations). It runs on every backend startup (`main.py`'s `lifespan()`), right after a new datasource is created, and via `api/scripts/publish_keycloak_roles.py` for a manual dry-run/apply. It authenticates to Keycloak's Admin REST API with a separate realm-admin service account (`settings.keycloak_admin_*`), not the InsightX client's own OAuth credentials.

New modules that need mutation-gating but don't have a role provisioned yet (e.g. glossary, and annotations' `/generate` endpoint which requires `feat:annotation:generate` — also not auto-provisioned) currently fall back to plain `Depends(get_current_user)` for writes, or require manually creating the role in Keycloak — see the module docstring in `api/app/modules/glossary/router.py` before tightening this.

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

Key files: `api/app/modules/auth/router.py`, `api/app/core/security.py`, `api/app/core/guards.py`, `api/app/core/config.py`, `web/app/component/auth/AuthProvider.tsx`, `web/lib/utils/auth-fetch.utils.ts`.

**Dev mode:** set `KEYCLOAK_URL=` (empty) — `/login` skips Keycloak and sets a placeholder cookie; `/me` returns a hardcoded dev identity; `require_role` passes all requests through.

**Cookie path scoping:** `oauth_state` and `pkce_verifier` are scoped to `path="/api/auth"` so they are not sent with every API request — only to `/api/auth/callback` where they are needed.

**Keycloak registration requirement:** `REDIRECT_URI` must be added to the Keycloak client's valid Redirect URIs. Default dev value: `http://localhost:8091/api/auth/callback`.

**What's not here (M10 gaps):** no SAML 2.0, no local username/password + MFA (auth is exclusively Keycloak OIDC), no permission-matrix admin UI (role assignment happens only in Keycloak's own admin console or via the auto-sync script above), no persisted auth audit log (only `print()` statements in `auth/router.py`), no API-key management for service accounts. `users/page.tsx` in the frontend is a placeholder for what a permission-matrix UI would eventually need to become.

---

## Module 1 — Datasource Onboarding (complete)

Ten distinct operations under `/api/v1/datasources` (twelve route decorators counting the dual-path `""`/`"/"` aliases on create/list):

| Method | Path                       | Purpose                                                   |
| ------ | -------------------------- | --------------------------------------------------------- |
| POST   | `/test`                    | Pre-save connection test (plaintext creds, not persisted) |
| POST   | `/upload`                  | Upload TLS cert / Oracle Wallet / Kerberos keytab         |
| POST   | `/`                        | Create and persist datasource (encrypts creds)            |
| GET    | `/`                        | List all datasources (creds stripped from response)       |
| POST   | `/{id}/test`               | Re-test a saved datasource (decrypts creds at runtime)    |
| GET    | `/{id}/schema`             | Discover accessible schema objects                        |
| GET    | `/{id}/tables`             | Paginated table/view browser for `default_schema`         |
| GET    | `/{id}/search`             | Table name search within `default_schema`                 |
| GET    | `/{id}/columns`            | Column metadata for a single table                        |
| POST   | `/{id}/sync-relationships` | Trigger background FK discovery for a schema (202)        |
| PATCH  | `/{id}/deactivate`         | Soft-deactivate (`is_active=false`) without deleting      |
| DELETE | `/{id}`                    | Permanently delete a datasource + cascade its annotations |

The frontend is a single consolidated page at `web/app/datasource/page.tsx` using SWR.

**Auth methods per engine** (`api/app/core/engines_config.py`, mirrored in `web/config/engines.ts`): PostgreSQL → password/LDAP (+ mTLS via client cert/key); Oracle → password/wallet/Kerberos; MSSQL → password/Windows/Azure AD. All drivers implement their listed methods **except Kerberos**, which requires Oracle Thick Mode (`oracledb.init_oracle_client()`) — that init call does not exist anywhere in `main.py` today, so any Kerberos attempt deterministically returns `UNSUPPORTED_CONFIG`. Wiring Thick Mode init is the only remaining gap in this module.

---

## Module 2 — Annotations (complete)

Seven REST endpoints under `/api/v1/annotations`:

| Method | Path                                       | Purpose                                            |
| ------ | ------------------------------------------ | -------------------------------------------------- |
| GET    | `/{ds_id}/{schema}/{table}`                | Get table + column annotations                     |
| PUT    | `/{ds_id}/{schema}/{table}`                | Save annotations (triggers background M3 re-embed) |
| GET    | `/{ds_id}/{schema}/relationships`          | List FK relationships for a schema                 |
| POST   | `/{ds_id}/{schema}/relationships`          | Create a relationship                              |
| DELETE | `/{ds_id}/{schema}/relationships/{rel_id}` | Delete a relationship                              |
| POST   | `/generate`                                | AI-assisted description generation (SSE stream)    |

**Route order matters:** `/relationships` routes are registered before `/{table_name}` routes in the router to prevent FastAPI matching the literal string "relationships" as a table name.

**Auto-reindex:** `PUT` on a table annotation fires a `BackgroundTask` after the 200 response that re-embeds only that table into the M3 pgvector index. It uses `AsyncSessionLocal()` directly because the request DB session closes before background tasks execute.

**AI-assisted generation (`POST /generate`):** streams SSE events (`table_description`, `column`, `skipped`, `error`, then a final `done` carrying `{generated_count, skipped_count}`) while an LLM generates descriptions for all columns in a table, skipping any that already have a manual description unless `overwrite` is requested. Reuses the same upsert path as manual `PUT`, then re-indexes. Requires the `feat:annotation:generate` client role — **not** auto-provisioned by `keycloak_roles.py` like the `feat:`/`table:` roles are, so it must be created manually in Keycloak today.

**PII / sensitivity governance:** each column annotation carries a `pii_flag` (boolean) and a `sensitivity_tag` (`public` / `internal` / `confidential` / `restricted`, nullable — unset means "not yet classified"). These are independent: a column can be `confidential` business data without being PII. **These are captured and displayed correctly (satisfying M2's own acceptance criteria), but are not yet consumed anywhere in the M3 pipeline** — grepping `nl_query/` turns up zero references to `pii_flag`/`sensitivity_tag`. No column is currently excluded or masked based on these tags when building LLM context or returning query results. Treat this as a known compliance gap (M10/ABAC territory), not a bug in M2 itself — see `CLAUDE.local.md`.

---

## Module 3 — NL-to-SQL + Chat (complete)

### NL-to-SQL (`/api/v1/nl-query`)

| Method | Path                      | Purpose                                                  |
| ------ | ------------------------- | -------------------------------------------------------- |
| POST   | `/{ds_id}/query`          | Combined generate + execute (main flow)                  |
| POST   | `/{ds_id}/generate`       | Generate SQL preview only (no execution)                 |
| POST   | `/{ds_id}/execute`        | Execute a previously-generated (optionally edited) SQL   |
| POST   | `/{ds_id}/index`          | Build pgvector embeddings + Apache AGE graph for schema  |
| GET    | `/{ds_id}/history`        | List recent NL queries                                   |
| GET    | `/{ds_id}/suggestions`    | Previously thumbs-up'd questions for empty-state prompts |
| POST   | `/{ds_id}/feedback/{qid}` | Record thumbs-up/down on a result                        |
| GET    | `/health`                 | Check Ollama connectivity and model availability         |

**Pipeline (LangGraph, `api/app/modules/nl_query/agent/graph.py`):** `intent_classifier` → `export_detector` → (routes to `export_tool` / `context_loader`+`chat_node` / `table_selector`) → `sql_generator` → `safety_validator` → `syntax_validator` → `sql_executor` → `visualization` → `result_analyzer` → (export routing) → `END`. Two bounded retry cycles: `syntax_validator ↔ sql_generator` (max 3, sqlglot-caught errors) and `sql_executor ↔ sql_generator` (max 2, real-DB errors) — see `agent/state.py` / `agent/edges.py` before changing generation/execution behavior in either the `/nl-query` REST surface or chat.

**Report export (agent tool-calling loop):** after `intent_classifier`, `export_detector_node` (`agent/nodes/export_detector.py`) deterministically checks whether the message also asks for a PDF/Excel export — either combined with a fresh data question ("show district-wise accounts and then a pdf report") or as a standalone follow-up referencing the previous turn ("now export that as excel", which pre-loads that prior turn's stored result from `ChatMessage`/`NLQueryHistory` and skips the SQL pipeline entirely). If requested, `export_tool_node` (`agent/nodes/export_tool_node.py`) runs a genuine ReAct tool-calling sub-agent (`langgraph.prebuilt.create_react_agent`, bound to `generate_pdf_report` / `generate_excel_export`) that decides which tool(s) to invoke — falling back to a deterministic call keyed off `export_detector_node`'s regex hint if Ollama tool-calling itself fails or calls nothing. The tools' underlying document generation is 100% deterministic Python (`agent/tools/pdf_tool.py`, `agent/tools/excel_tool.py`) — the LLM only ever picks which tool to call, never touches the actual rows/SQL. The PDF is insight-only (narrative + a server-side matplotlib-rendered chart, see `chart_renderer.py` — no SQL shown, unlike `insights/pdf_generator.py`'s conversation-transcript export, itself dead code — see Module 4); the Excel export is the raw tabular result. Generated files are archived to the SAME `chat_artifacts` table/MinIO bucket as CSV/chart-spec artifacts (`artifact_type` `pdf_report` / `excel_export` — see `012_add_report_artifact_types.sql`), best-effort, in `chat/service.py` right before the `export_ready` socket event fires.

**Visualization payload:** `visualization_node` calls `visualization_builder.build_visualization()`, which returns the exact `{vizType, title, data}` envelope `VISUALIZATION_SPEC.md` defines. **Only 9 of the spec's 12 `vizType` values are auto-detected today** — `kpi_card, pie_chart, bar_chart, stacked_bar_chart, line_chart, scatter_plot, pivot_table, map, data_table` (see `_detect_candidates` in `visualization_builder.py`). `waterfall_chart`, `sankey_diagram`, and `gauge_chart` are deliberately excluded from auto-detection (per that module's own docstring) — the frontend has full renderer components for all 12 (`web/app/component/visualization/`, demoed on `/viz-demo`), but nothing in the backend pipeline currently produces those 3 payload shapes from a live query. `app/core/chart_renderer.py` (used only to rasterize a static PNG into PDF exports) has the same 9/12 coverage and gracefully falls back to a plain table for the other 3.

**Prerequisite:** run `POST /{ds_id}/index` at least once per schema before using `/query`. Re-run after bulk annotation changes (single-table saves auto-reindex via M2 background task).

**Ollama models required** (pull before using M3):

```bash
ollama pull nomic-embed-text   # embeddings
ollama pull sqlcoder:7b        # SQL generation
ollama pull llama3.1:8b        # narrative generation
```

### Chat Sessions (`/api/v1/chat` REST + Socket.IO)

Session/message CRUD is plain REST; actually _sending_ a message and streaming the response happens over Socket.IO, not SSE (an early user story spec'd SSE — that was superseded by the current Socket.IO design; don't reintroduce an SSE chat path).

| Method | Path                  | Purpose                                                                    |
| ------ | --------------------- | -------------------------------------------------------------------------- |
| POST   | `/conversations`      | Create a new chat session                                                  |
| GET    | `/conversations`      | List the caller's conversations                                            |
| GET    | `/conversations/{id}` | Fetch conversation + all messages (optional `?limit=` for tail-only fetch) |
| DELETE | `/conversations/{id}` | Delete a conversation                                                      |

**Realtime messaging:** `api/app/modules/chat/socket_handlers.py` registers Socket.IO event handlers on the `sio` server created in `main.py`. The client (`web/lib/utils/socket.utils.ts`) authenticates via the same `access_token` HttpOnly cookie (parsed out of the raw ASGI `environ` on `connect`), tries WebSocket first and falls back to HTTP long-polling. The client emits `send_message {conversation_id, question, glossary_term_ids?}` or `cancel_message {conversation_id}`; the server validates conversation ownership, applies `get_allowed_tables` scoping, runs the LangGraph pipeline as an independent `asyncio.Task` keyed by `conversation_id` (so `cancel_message` works across reconnects, and a client disconnect mid-run doesn't kill the in-flight query), and emits each event back to that socket as the pipeline progresses. The full event sequence a client should expect: `start, intent, tables, sql, result, visualization, narrative_chunk, narrative, error, done, cancelled`, plus `export_ready` (fires before `done` whenever the report-export tool loop above produced a file). `glossary_term_ids` lets the frontend inject selected M8 glossary terms as extra context for that message. On the frontend, the socket is treated as "a notification hint, not the source of truth" — `insight/page.tsx` has its own reconnect-reconciliation and stall-timeout logic that re-fetches conversation state via REST rather than trusting the socket alone.

**Socket.IO mounting (`main.py`):** `sio = socketio.AsyncServer(...)`; `app = socketio.ASGIApp(sio, other_asgi_app=fastapi_app)` — the module-level `app` that uvicorn points at is this wrapper, not the FastAPI instance. One ASGI callable serves both Socket.IO's own paths and every FastAPI route, so no separate process or port is needed.

---

## Module 4 — Insights & Shared Artifacts (complete)

### Insights (`/api/v1/insights`)

| Method   | Path                                  | Purpose                                                                    |
| -------- | ------------------------------------- | -------------------------------------------------------------------------- |
| POST     | `/`                                   | Save a NEW report from a conversation (v1)                                 |
| GET      | `/`                                   | List the caller's insights                                                 |
| GET      | `/{insight_id}`                       | Fetch one insight's metadata (head version's PDF URL)                      |
| PATCH    | `/{insight_id}`                       | **M5** — rename (does NOT bump the version)                                |
| DELETE   | `/{insight_id}`                       | Delete an insight and every version's PDF (cascades)                       |
| GET      | `/{insight_id}/download`              | Get a short-lived pre-signed MinIO download URL for the head PDF           |
| POST     | `/{insight_id}/versions`              | **M5** — regenerate the PDF from the current conversation as a new version |
| GET      | `/{insight_id}/versions`              | **M5** — version timeline, newest first, paginated                         |
| GET      | `/{insight_id}/versions/{n}/download` | **M5** — pre-signed URL for one specific version's PDF                     |
| POST     | `/{insight_id}/versions/{n}/restore`  | **M5** — restore an old version as a new head (non-destructive)            |
| GET      | `/{insight_id}/audit-log`             | **M5** — full audit trail                                                  |
| GET      | `/{insight_id}/export?format=pdf`     | **M6** — bytes with `{title}_pdf_{date}.pdf` filename                      |
| POST/GET | `/{insight_id}/share[s]`              | **M6** — create / list share links                                         |
| DELETE   | `/{insight_id}/share/{token}`         | **M6** — soft-revoke a share link                                          |

An insight is a whole-conversation PDF REPORT. Versioning applies to reports: saving from chat either creates a NEW report (v1) or bumps an EXISTING one to v{n+1} by regenerating its PDF from the now-longer conversation. **`insights.pdf_object_key` always points at the CURRENT head version's PDF**; per-version PDFs live via their own `insight_versions.pdf_object_key`.

**The live PDF-rendering path is `api/app/core/report_generator.py::build_report_pdf`** (pairs up Q&A turns via `_pair_up_turns`, synthesizes one whole-conversation narrative, renders via ReportLab). `api/app/modules/insights/pdf_generator.py::render_conversation_pdf` is **dead code** — nothing calls it; don't extend it, and consider deleting it in a cleanup pass. See `api/database/migrations/011_insights_pdf_export.sql` for the migration that made the pivot from per-query to whole-conversation; `014_insight_query_snapshot.sql` now just adds `current_version` (an earlier draft added a `query_snapshot` insight kind that was scoped out on user review — the filename is kept for prefix stability, the header explains). **Note:** `011_insights_become_reports.sql` is a near-duplicate of `011_insights_pdf_export.sql`.

Three dead helpers used to live in `insights/service.py`. They were removed during M5/M6 (`_get_datasource_engine_and_name`, `_to_summary_dict`, and a **synchronous** `_to_detail_dict`); the last one actively shadowed the real async `_to_detail_dict` — Python keeps the last definition of a duplicated name — so the live response shape depended on which of two same-named functions sat lower in the file.

The PDF bytes live in MinIO alongside chat artifacts (`pdf_object_key` mirrors `chat_artifacts.object_key`). Auth is plain `Depends(get_current_user)` (personal per-user resource, like a conversation), but any endpoint touching a specific datasource's insight additionally computes `get_allowed_datasources(current_user)` and passes it into `service.py`, which raises `PermissionError` if that insight's datasource isn't in the caller's allowed set — the same access boundary `socket_handlers.py` applies to live chat queries via `get_allowed_tables`. (`delete` deliberately skips this check — deleting your own saved artifact isn't gated by current datasource access.)

### Shared Artifacts (`/api/v1/artifacts`)

Backs the "Shared files" sidebar drawer — CSV exports, client-rendered chart images, and PDF/Excel report exports generated during a chat/insight flow, stored in MinIO (see `minio` in `api/requirements.txt`) with metadata in the Metadata DB.

| Method | Path                      | Purpose                                                           |
| ------ | ------------------------- | ----------------------------------------------------------------- |
| GET    | `/`                       | List the caller's shared artifacts                                |
| GET    | `/{artifact_id}/download` | Get a short-lived pre-signed MinIO download URL                   |
| DELETE | `/{artifact_id}`          | Delete an artifact (removes both the DB row and the MinIO object) |
| POST   | `/chart-image`            | Upload a client-rendered chart PNG (multipart/form-data)          |
| POST   | `/csv`                    | Server-builds a CSV artifact from posted columns/rows             |

Four `artifact_type`s exist: `csv`, `chart_image`, `pdf_report`, `excel_export`. The latter two are written by `chat/service.py` right after the agent's export tool loop runs, via `save_report_artifact()`, which then emits the `export_ready` socket event. **That wiring was added during M5/M6** — before it, `export_tool_node` returned `export_artifacts_pending` and nothing read it, `save_report_artifact()` had zero callers, and `export_ready` was never emitted, so the agent generated real PDF/Excel bytes and silently discarded them while the frontend's download buttons could never appear. "Shared" describes the sidebar UI panel, not cross-user visibility — artifacts are a personal, per-user listing, same auth pattern as insights and chat.

---

## Module 5 — Insight History & Versioning (complete)

Report versioning: saving from chat either creates a new report (v1) or bumps an existing one to v{n+1} by regenerating the PDF from the now-longer conversation. Logic lives in `insights/versioning_service.py`, not `service.py`.

**The model.** An `Insight` row is a REPORT FILE. `insights.pdf_object_key` always points at the CURRENT head version's PDF; `current_version` tracks the head number. `insight_versions` is a complete append-only log — each row is a self-contained downloadable artifact carrying its own `pdf_object_key`, `pdf_filename`, `pdf_size_bytes`, `synthesis` (the LLM narrative, word-diffed in the compare view — see `VersionDiff.tsx`), `turn_count`, and `source_conversation_id`.

**One conversation owns each report.** `POST /{insight_id}/versions` only accepts a `conversation_id` equal to the report's CURRENT `insights.conversation_id` — enforced in `versioning_service.create_new_version` (raises `PermissionError` → 403 otherwise, not just hidden in the frontend picker). A report can never be versioned from a chat conversation other than the one that produced its most recent version, even on the same datasource. Confirmed product decision: reports from different chats must not update/version each other.

**The compare view diffs at the WORD level, not the line level.** The LLM regenerates the entire narrative on every save rather than editing it in place, so a line-level diff on two independently-generated paragraphs almost always finds zero matching lines and degrades into "whole old paragraph removed, whole new paragraph(s) added" — a real diff, but not an informative one. `lib/utils/diff.utils.ts::diffNarrativeWords` (jsdiff's `diffWordsWithSpace`) finds the longest common subsequence of words across the whole text instead, so an unchanged sentence renders as plain text and only the words that actually differ (a changed number, an added clause) get highlighted — "track changes" style. `VersionDiff.tsx` also surfaces turn-count delta, PDF size delta, and title change under "Report details"; it does **not** diff which charts appear in each version — `insight_versions` stores only `synthesis` + `turn_count`, not the individual turns/visualizations, to keep the row small.

Three write flows, all append to `insight_versions`:

```
create              → v1 = the initial PDF                                 current_version = 1
new_version         → v(n+1) = a fresh PDF regenerated from the conversation
                              (new object key, insights head repointed)    current_version = n+1
restore v(k)        → v(n+1) shares v(k)'s SAME object key (no re-upload); current_version = n+1
                              insights head repointed to v(k)'s title/PDF   (v(k) itself untouched)
```

Old versions are NEVER deleted or overwritten. That is what makes the history tamper-evident and satisfies Story 115257's "never destructively rewritten" requirement. `change_summary` ("Regenerated — 15 turns (+3)" / "Restored from v2") is plain-Python — no LLM call — so restore is measured at ~50 ms against the AC's 30-second ceiling.

**Transactionality**: services only `flush()`, the router owns the single `commit()`. **Do not add a `commit()` to `versioning_service.py`.**

**Adaptation vs the literal AC**: Story 115256 calls for a "SQL diff". Reports have no SQL — the compare view diffs the stored `synthesis` narrative line-by-line via `lib/utils/diff.utils.ts::diffTextLines`, and lists `title` / `turn_count` changes separately. Same intent, adapted to the report model.

`insight_audit_log` is named with the `insight_` prefix on purpose — M10's own auth audit log is a separate concern, and claiming the bare `audit_log` name would force it into a shared table or a worse name later. Allowed actions: `create`, `update` (rename), `new_version`, `restore`, `share`, `revoke_share`, `export`, `delete`.

---

## Module 6 — Export, Share & Embed (mostly complete)

### Export (`insights/export_service.py`)

`GET /api/v1/insights/{id}/export?format=pdf` — the ONE format. Streams the head version's PDF bytes with a `{title}_pdf_{date}.pdf` `Content-Disposition` filename (Story 115258's mandated pattern). Any other `format=` value 400s at the router.

An earlier draft supported png / csv / xlsx / json for a per-turn "query_snapshot" insight kind that was scoped out on user review — reports have no single chart or query result to export in those formats. This endpoint returns bytes rather than a pre-signed MinIO URL because a pre-signed URL serves the object under its stored key and can't carry a per-request `Content-Disposition`.

### Share & embed

| Method | Path                                  | Auth                                                   |
| ------ | ------------------------------------- | ------------------------------------------------------ |
| POST   | `/api/v1/insights/{id}/share`         | owner                                                  |
| GET    | `/api/v1/insights/{id}/shares`        | owner                                                  |
| DELETE | `/api/v1/insights/{id}/share/{token}` | owner (soft revoke — sets `revoked_at`, keeps the row) |
| GET    | `/api/v1/public/insights/{token}`     | **none**                                               |

`visibility='public'` is genuinely anonymous (Story 115259's explicit requirement, confirmed with the project owner before implementation). `visibility='private'` requires the viewer's authenticated email to be in `allowed_emails`.

**`share_service.resolve_share()` is the ONLY function that turns a token into an insight**, and the check order is fixed: exists → not revoked (410) → not expired (410) → visibility (403). If you find yourself writing another query against `InsightShare.share_token`, use `resolve_share` instead.

The public surface lives in its own module (`app/modules/public_share/`) rather than as more routes on `insights/router.py` — every route in that file is unauthenticated, and isolating them keeps the blast radius obvious instead of making it hinge on one missing `Depends`. `get_optional_user()` in `core/security.py` supplies "authenticated if possible, anonymous otherwise"; it never grants access on its own. **Don't use it anywhere else.**

`to_public_view()` returns a deliberately narrow shape — `{title, watermark, pdf_download_url, created_at}`. No `datasource_id`, no `conversation_id`, no `current_version`. A share link grants "look at this report", not "learn what workspace it came from".

**NO POLL endpoint.** A report is a static PDF, not a re-runnable query — "refresh" means "the owner saved a new version", which the embed picks up automatically the next time its host page loads because `public_share.service.get_public_view` presigns the CURRENT head PDF at request time. The `insight_shares` table also has no `refresh_interval_seconds` column for the same reason.

**Frontend public routes**: `/share/{token}` and `/embed/{token}` live under `web/app/` alongside the authenticated pages. `AuthProvider` and `AppShell` check `usePathname()` against `PUBLIC_PATH_PREFIXES` in `lib/utils/public-paths.ts` and skip their auth-flow / chrome-render for those paths — so an anonymous viewer sees the report iframe without a Keycloak bounce or sidebar. `next.config.ts` sets `Content-Security-Policy: frame-ancestors *` on `/embed/:path*` **only**, so the widget can be framed by an internal wiki while every other route keeps the default posture.

**Not built:** scheduled export via email. There is no scheduler, queue or SMTP anywhere in the repo and no user story was written for it — it is a feature-level scope item only.

---

## Module 8 — Tools Glossary (partial — core CRUD + chat integration complete)

Five REST endpoints under `/api/v1/glossary` (standard CRUD on business-term definitions, each term mandatorily scoped to a `datasource_id`; `list` accepts an optional `datasource_id` filter). All endpoints — reads _and_ writes — currently use plain `Depends(get_current_user)`; there's no `feat:glossary:manage`-style role provisioned yet (see Authorization above), so don't gate mutations behind `require_role` until that role exists and is assigned in the target Keycloak realm. Glossary terms feed into chat: the frontend lets a user attach `glossary_term_ids` to a message via the "@" mention picker (`GlossaryMentionPicker.tsx`) so the LangGraph pipeline gets the term definitions as extra context.

**Not built:** full-text search (`list_terms` only does exact/optional `WHERE` + `ORDER BY keyword`, no `ILIKE`/`tsvector`), CSV/JSON import/export, and term versioning (the model only has `created_at`/`updated_at`/`last_applied_at`, no history table). These are called out in `Feature 107132`'s scope but not implemented — see `CLAUDE.local.md` / `docs/local/requirements.md` for the full traceability against that feature's user stories (some of which are also not yet written as Azure DevOps items).

---

## Module 9 — Model Configuration (Ollama + OpenRouter) — partial

Six REST endpoints under `/api/v1/model-config`:

| Method | Path               | Auth                 | Purpose                                                                                                            |
| ------ | ------------------ | -------------------- | ------------------------------------------------------------------------------------------------------------------ |
| GET    | `/`                | any user             | Effective config (never returns the raw API key — `has_api_key: bool`)                                             |
| PUT    | `/`                | `insightx-admin`     | Upsert config (encrypts new key, validates embed against allow-list)                                               |
| DELETE | `/openrouter-key`  | `insightx-admin`     | Wipe encrypted API key + force `use_cloud=false`                                                                   |
| GET    | `/available/local` | any user             | Proxies Ollama `/api/tags` at the tenant's `ollama_base_url`; filters embed candidates via the 1024-dim allow-list |
| GET    | `/available/cloud` | any user (needs key) | Proxies OpenRouter `/api/v1/models` using the tenant's saved key                                                   |
| POST   | `/test-openrouter` | `insightx-admin`     | Validates a candidate API key without persisting it (never saved)                                                  |

**Single LLM seam:** every LLM call in the backend now goes through
`app/core/llm_factory.py::get_chat(purpose, tenant_id, db, ...)` or
`get_embeddings(tenant_id, db)`. Nothing else instantiates `ChatOllama` /
`OllamaEmbeddings` / `ChatOpenAI` directly — 17 call sites across 13 files
were refactored to route through the factory. When adding new LLM-using
code, follow this seam: never read `settings.ollama_*_model` directly, and
never construct a `ChatOllama`/`ChatOpenAI` at the call site.

**Data model** — `tenant_model_config` (one row per tenant, uniqueness on
`tenant_id`; see `013_create_tenant_model_config.sql`). Stores the tenant's
Ollama picks (always present — act as fallback), optional OpenRouter picks

- AES-256-GCM-encrypted key (`iv:tag:ciphertext-hex`, same format
  `credential_encryptor.py` uses for datasource credentials — same
  `CREDENTIAL_ENCRYPTION_KEY` env var), and three per-task provider switches
  (`provider_sql`, `provider_narrative`, `provider_annotation` ∈
  `{'ollama','openrouter'}`). **Embedding is deliberately not switchable to
  cloud** — the `m3_table_embeddings.embedding` column is `vector(1024)` and
  swapping producer models invalidates every row; the frontend picker
  restricts to a hardcoded allow-list in `app/core/model_allowlist.py`
  (currently `snowflake-arctic-embed2`, `bge-large`, `mxbai-embed-large`), and
  the backend re-validates on save.

**First-request bootstrap:** an unconfigured tenant automatically gets a
row seeded from the current `settings.ollama_*` values on the first LLM
call. No admin action required to make the pipeline work — the Settings
modal is only needed to change anything from those defaults.

**Cloud provider:** OpenRouter is OpenAI-API-compatible, so the factory
returns `langchain_openai.ChatOpenAI` (bound to
`openrouter_endpoint || settings.openrouter_default_endpoint`) when
`provider_{purpose}=openrouter`. `langchain-openai==1.1.0` is pinned in
`requirements.txt` — do not bump without a fresh-venv install check (see
that file's own comment discipline about drift).

**Tool-calling caveat:** `export_tool_node.py`'s ReAct sub-agent needs
`.bind_tools()`. `ChatOllama` and `ChatOpenAI` both implement it, but
whether a specific downstream OpenRouter model actually honors tool calls
is model-dependent. The frontend picker surfaces a `supports_tools` boolean
per catalog entry (matched against
`model_allowlist.EXPORT_TOOL_CAPABLE_HINTS`); if the LLM refuses the tool
call at runtime, the existing regex fallback in `export_tool_node.py`
still fires and the export still happens.

**Frontend** — the Settings modal in `web/app/component/modal/Modals.tsx`
is now real (not a mock): SWR-driven, admin-only writes (`hasRole(user,
"insightx-admin")` gates all inputs), four separate task pickers, cloud
credentials card with a "Verify key" button, and a "Remove saved key" flow
that also disables cloud in one step. Types live in
`web/lib/types/interface/features/modelConfig.interface.ts`; endpoints in
the "Model Configuration (M9)" block of `web/config/url.config.ts`.

**What's still missing (Feature 107133 scope):** LM Studio provider, Azure
OpenAI / direct Anthropic / direct Gemini providers, token usage tracking
& budget alerts, fallback-model configuration, and a model-performance
benchmarking UI. Adding one more OpenAI-compatible cloud provider is a
schema addition plus another `_build_*_chat` branch in the factory; adding
a fundamentally different one (e.g. a non-OpenAI-compatible API) means a
second provider adapter and expanding the `provider_*` enum in both the
migration CHECK constraint and the ORM model.

---

## Knowledge Graph — Schema Matching Discovery (partial)

Five REST endpoints under `/api/v1/knowledge-graph`:

| Method | Path                                  | Auth     | Purpose                                                               |
| ------ | ------------------------------------- | -------- | --------------------------------------------------------------------- |
| GET    | `/health`                             | public   | `{neo4j_reachable: bool}` — matches the `/nl-query/health` convention |
| POST   | `/{ds_id}/discover`                   | any user | Run the full pipeline for a schema: embed → candidates → verify       |
| GET    | `/{ds_id}/candidates?schema_name=...` | any user | Human review queue (only `verified` edges — passed containment)       |
| POST   | `/{ds_id}/candidates/{cid}/approve`   | any user | Materialize into `table_relationships` with provenance                |
| POST   | `/{ds_id}/candidates/{cid}/reject`    | any user | Discard; never touches `table_relationships`                          |

**Pipeline stages** (`api/app/modules/knowledge_graph/`, all async):

1. `column_embedder.embed_and_load_columns` — one Neo4j `Column` node per annotated column, embedding stored as a node property in a native `column_embeddings` vector(1024) index. Embedding client is resolved through `app/core/llm_factory.get_embeddings(tenant_id, db)` — the M9 seam is honored here too, so a tenant's chosen embed model applies.
2. `candidate_generator.generate_candidates` — for each column, `db.index.vector.queryNodes(...)` finds top-K neighbors (default 10), MERGEs an undirected `SIMILAR_TO` edge for each cross-table hit above `SIMILARITY_THRESHOLD=0.70`. Deliberately permissive — precision comes from the next stage. **Excludes any pair already in `table_relationships`** (in either direction — the check uses a `frozenset` key so an FK-, manually-, or previously-discovery-approved pair naturally covers both directions with one lookup). The exclusion set is loaded once per discovery run via a single SQL query.
3. `containment_verifier.verify_all_candidates` — the trust-worthiness stage. For each `status='candidate'` edge, computes bidirectional containment ratios via `execute_sql` (the exact same executor `nl_query` uses, so credential decryption + Oracle transpilation + read-only guards are shared). Edges where the LOWER BOUND of `max(containment_ab, containment_ba)` reaches `CONTAINMENT_THRESHOLD=0.75` are promoted to `status='verified'`. Do NOT weaken this threshold without discussion — the whole pipeline's value depends on it. **Cardinality-aware sampling (v2):** a cheap `COUNT(DISTINCT)` runs first per column; if the true distinct count is ≤ `EXACT_CARDINALITY_LIMIT=5000` (the common case — status/type/code columns), the complete set is fetched and containment is EXACT. Only when cardinality exceeds that limit does the pipeline fall back to engine-native random sampling (`ORDER BY RANDOM()` on PG, `ORDER BY DBMS_RANDOM.VALUE` on Oracle) of `RANDOM_SAMPLE_SIZE=2000` values, and the promotion decision then uses a **one-sided 95% Wald lower confidence bound** on the estimate — never the raw point estimate. Every edge now also carries `is_exact_ab/ba` (boolean) and `population_size_ab/ba` (true distinct count) so the review UI can distinguish "100% exact" from "~92% (≥88% at 95% conf.)". **Per-run values cache** persists across both directions of a pair and across every pair reusing the same column — dropped the live-DB query count roughly 4× on the ~1,900-edge production run and gives sampled measurements reproducibility (same column, same sample, same ratio for every pair it appears in).

**Approve path** (`service.approve_candidate`): (a) requires `r.status='verified'` on the Cypher lookup (a candidate-status or rejected edge can't be approved by accident), (b) pre-checks `table_relationships` for a duplicate row on `(datasource_id, schema, from_table, from_column, to_table, to_column)` before insert (returns "Already promoted" if present), (c) inserts with `is_discovered=true, discovery_method='value_overlap_verified'`, (d) flips the Neo4j edge to `status='approved'`. Returns `(detail, inserted)` — the router uses `inserted` to decide whether to fire the AGE-rebuild background task.

**Auto-index into Apache AGE after approve.** The router registers `service.rebuild_age_graph_after_approve` as a FastAPI `BackgroundTasks` job on every genuine (not-already-materialized) approve. That helper opens a fresh `AsyncSessionLocal` and calls `context_builder._build_age_graph`, which MERGE-upserts every current `table_relationships` row for the affected `(datasource, schema)` into the AGE `insightx_schema_graph`. Same pattern M2 annotations use for their auto-reindex. Same failure semantics too — non-fatal; the DB row is already committed, and the next explicit `/index` or the next successful approve will re-sync AGE. Skips re-approvals to avoid piling up redundant rebuilds on rapid Approve-click flows.

**Why Neo4j vs the existing Apache AGE?** Two genuinely different concerns:

- Apache AGE (`app/modules/nl_query/schema_graph.py`) holds confirmed FK relationships and is queried on every live NL question — it must stay small, fast, and colocated with Postgres for join-path lookups.
- Neo4j (this module) is an offline discovery workspace — column-level, populated by batch runs, reviewed by humans, only its approved output ever reaches the live path. Kept separate so future GDS work (community detection, centrality-based prioritization) can grow here without touching the live-path graph.

**Frontend** is a peer tab inside `TableBrowserView` (`web/app/datasource/page.tsx`), mirroring the same `.tabs` pattern used inside `TableAnnotationView`. The tab body lives in `web/app/component/datasource/SchemaDiscoveryTab.tsx`. Empty states distinguish "no discovery run yet" from "discovery ran but nothing survived verification" from "queue was cleared this session."

**Config**: three new fields in `settings` — `neo4j_uri`, `neo4j_user`, `neo4j_password` (no default on password). Migration `014_add_discovery_method.sql` adds the `discovery_method` column to `table_relationships`.

---

## Adding a New Module (M9+)

1. Create `api/app/modules/<name>/` with `router.py`, `schemas.py`, `service.py`.
2. Register the router in `api/app/main.py`.
3. Add a migration under `api/database/migrations/` — pick the next unused numeric prefix and check the directory listing first (see the Module 4 note above about the `011` duplicate; don't repeat that mistake). **Next unused prefix as of M5/M6: `018`.**
4. Add frontend types in `web/lib/types/interface/features/<name>.interface.ts`, add all endpoint URLs to `web/config/url.config.ts`, and create the route under `web/app/<name>/`. Use `get`/`post`/`del` from `web/lib/utils/fetch.utils.ts` for all API calls, and `useSWR`/`useSWRMutation` for data fetching — not Redux, not a bespoke `useEffect` fetch (see Frontend patterns above).
5. Update `docs/local/requirements.md` and `CLAUDE.local.md`'s status table (both gitignored) with the new module's progress — that's where progress tracking belongs, not here.
