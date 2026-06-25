# CLAUDE.md

AI assistant guide for the InsightX repository. Read this before touching any file.

## What Is InsightX

InsightX is a full-stack agentic reporting platform. Users register enterprise databases,
browse permission-scoped schema metadata, and later query data in natural language to build
shareable insights.

Only `web/` and `api/` are active today. `infra/`, `job/`, and `mcp/` are placeholders.

---

## Dev Commands

### Frontend (`web/`)

```bash
cd web
npm install
npm run dev      # Next.js dev server on :3000
npm run build    # type-check + production build
npm run lint     # ESLint
```

This project uses Next.js 16. Before changing Next.js-specific APIs or conventions, read the
relevant guide under `web/node_modules/next/dist/docs/`; `web/AGENTS.md` explicitly calls
this out.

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
KEYCLOAK_REALM=insightx
KEYCLOAK_CLIENT_ID=insightx-backend
KEYCLOAK_CLIENT_SECRET=
INTROSPECT_CACHE_TTL_SECONDS=30
```

---

## Architecture

```
Browser (Next.js :3000)
  └─ /api/* rewritten to FastAPI :8000
       ├─ Metadata DB (PostgreSQL via DATABASE_URL)
       │    └─ datasources table — connection config + encrypted credentials
       └─ Target DBs opened at runtime from saved datasource records
            ├─ PostgreSQL  asyncpg
            ├─ Oracle      python-oracledb
            └─ MSSQL       pyodbc
```

**Two distinct database concepts — never confuse them:**

| | Metadata DB | Target Datasource |
|---|---|---|
| Purpose | Stores registrations + encrypted creds | The user's Oracle / PG / MSSQL |
| How configured | `DATABASE_URL` env var | Runtime user input |
| Sensitive? | No | Yes — encrypted at rest |

---

## Frontend (`web/`)

**Stack:** Next.js 16 App Router · React 19 · TypeScript 5 · Tailwind CSS 4 · Redux Toolkit · Keycloak.js · SWR

Key files:

| File | Purpose |
|---|---|
| `web/app/datasource/page.tsx` | All active datasource UI (modal + browser + list) |
| `web/config/engines.ts` | Engine/auth/TLS metadata — **keep in sync with `engines_config.py`** |
| `web/config/url.config.ts` | Every API URL — always add new URLs here, never inline |
| `web/lib/utils/fetch.utils.ts` | Typed HTTP core: `get / post / del`. Use this, never raw `fetch()` |
| `web/lib/utils/auth-fetch.utils.ts` | Keycloak Bearer token injection |
| `web/lib/types/interface/features/datasource.interface.ts` | All M1 TypeScript interfaces |
| `web/app/component/AuthProvider.tsx` | Keycloak PKCE init + token refresh |
| `web/lib/keycloak.ts` | Keycloak singleton |
| `web/app/design.css` | InsightX design system — CSS tokens + all component classes |
| `web/app/globals.css` | Tailwind import + spinner animation only |

### Styling

Use `design.css` classes for all components: `.card`, `.btn`, `.pill`, `.field`, `.input`,
`.row`, `.between`, `.fade-up`, etc. Use CSS custom properties for all colours:
`var(--accent)`, `var(--text-muted)`, `var(--surface-2)`, `var(--danger)`. Don't hardcode
hex values or use Tailwind for components already covered by `design.css`.

Fonts: `var(--font)` (Plus Jakarta Sans) for UI text; `var(--mono)` (IBM Plex Mono) for
database identifiers, paths, and code.

### SWR pattern

```typescript
// Reads (declarative)
const { data, isLoading, mutate } = useSWR(URL, get<ResponseType>);

// Writes (imperative)
const { trigger } = useSWRMutation(URL,
  (url, { arg }: { arg: PayloadType }) => post<ResponseType, PayloadType>(url, arg),
);
await trigger(payload);

// Optimistic cache update (no refetch)
mutate((prev) => prev.filter(s => s.id !== deletedId), { revalidate: false });
```

### File upload pattern

Files (`File` objects) live in component state. Before calling `/test`:
1. Upload each `File` via `POST /upload` → receive server path
2. Swap the `File` object for the server path in the payload
3. Store the resolved credentials + TLS paths in component state
4. On save: **reuse the stored state — do not re-upload**

`resetTest()` clears stored state on every field change, forcing a fresh upload cycle if
the user edits anything after testing.

---

## Backend (`api/`)

**Stack:** FastAPI · SQLAlchemy 2.0 async ORM · Pydantic v2 · pydantic-settings ·
asyncpg · python-oracledb · pyodbc · cryptography

Key files:

| File | Purpose |
|---|---|
| `api/app/main.py` | App factory, CORS, router registration, lifespan startup |
| `api/app/core/config.py` | All env vars — **only** place that reads `os.environ` |
| `api/app/core/engines_config.py` | Backend engine capability registry |
| `api/app/db/session.py` | Async SQLAlchemy engine + `get_db()` dependency |
| `api/app/db/models/datasource.py` | Datasource ORM model |
| `api/database/migrations/001_create_datasources.sql` | PostgreSQL metadata DB DDL |

### Startup behaviour

- `main.py` asserts `EngineType` enum and `ENGINES` dict are in sync — the app refuses to
  start if they drift.
- `Base.metadata.create_all` runs in one transaction.
- Compatibility migration shims run in **separate** `engine.begin()` transactions, because
  PostgreSQL aborts an **entire** transaction on a single failed statement (e.g. a column
  already existing). Each shim must be its own transaction block.

### Service layer rule

`router.py` handles HTTP only (parse request, map exceptions to status codes, return
response model). `service.py` handles business logic. **Never put `HTTPException` in
`service.py`** — raise `ValueError` and let the router map it.

`get_db()` owns the transaction: service functions call `await db.flush()`, not
`await db.commit()`. The commit happens automatically when the route handler returns.

---

## Datasource Module

`api/app/modules/datasources/`

```
router.py               HTTP layer only
schemas.py              Pydantic request/response models
service.py              business logic
connection_tester.py    connection test dispatch + error classification
credential_encryptor.py AES-256-GCM encrypt/decrypt
schema_inspector.py     strategy-based schema inspect/browse/search
drivers/                per-engine connection-test adapters
```

### Endpoints (`/api/v1/datasources`)

| Method | Path | Purpose |
|---|---|---|
| POST | `/test` | Test unsaved connection — stateless, non-destructive |
| POST | `/upload` | Upload TLS cert, Oracle Wallet, or Kerberos keytab |
| POST | `/` | Save datasource with encrypted credentials → 201 |
| GET | `/` | List tenant datasources (sensitive fields stripped) |
| POST | `/{id}/test` | Re-test saved datasource using stored encrypted creds |
| GET | `/{id}/schema` | Full schema discovery |
| GET | `/{id}/tables` | Paginated table/view browse: `?schema_name&offset&limit` |
| GET | `/{id}/search` | Case-insensitive name search: `?schema_name&query` |
| DELETE | `/{id}` | Delete datasource → 204 |

Test endpoints always return HTTP 200. Connection failure is in the response body
(`success: false`), not an HTTP error.

### Test result error categories

| Category | Meaning |
|---|---|
| `AUTH_FAILED` | Wrong password, expired token, invalid wallet |
| `HOST_UNREACHABLE` | Wrong host, firewall, no listener, DNS failure |
| `TLS_HANDSHAKE_FAILED` | Cert mismatch, wrong mode, expired cert |
| `TIMEOUT` | No response within 10 s |
| `UNSUPPORTED_CONFIG` | Kerberos without Thick Mode, no ODBC driver |
| `UNKNOWN` | Uncategorised — check `message` field |

### Key implementation notes

- `schemas.py` uses Pydantic v2 discriminated credential union. `auth_method` is sent at
  payload level; a `model_validator(mode="before")` injects `credentials.method` before
  Pydantic validates the union. Cross-field rules (engine ↔ auth_method compatibility,
  `oracle_connection_type` presence) are enforced in `model_validator(mode="after")`.
- `service.py` centralises datasource lookup in `_get_datasource()` (enforces tenant
  isolation) and runtime connection config in `_datasource_runtime_config()` (decrypts
  credentials). Both re-test and schema discovery call these helpers.
- `schema_inspector.py` uses an `EngineDriver` ABC with `inspect()`, `browse()`, and
  `search()` methods. `PostgresDriver` and `OracleDriver` are natively async;
  `MSSQLDriver` wraps synchronous `pyodbc` calls in `asyncio.to_thread()`.
- `credential_encryptor.py` stores credentials as `iv_hex:tag_hex:ciphertext_hex`
  (AES-256-GCM, random 96-bit IV per encryption). **Never return plaintext credentials or
  server-side TLS file paths in API responses.** Use presence flags (`has_credentials`,
  `has_ca_cert`, `has_client_cert`) instead.

### Tenant isolation

Every query that reads or writes datasource records must filter by `tenant_id`:

```python
select(Datasource).where(
    Datasource.id        == uuid.UUID(datasource_id),
    Datasource.tenant_id == tenant_id,   # ← always present
)
```

A record belonging to another tenant returns 404 — identical to a nonexistent record.

---

## Auth Status

Backend authentication is **not fully implemented**. Datasource routes use
`get_current_user()` in `router.py`, which returns a hardcoded dev user and tenant.

Keycloak settings exist in `config.py` and the frontend has Keycloak wiring. **Do not
document or rely on backend `auth` modules unless they actually exist under
`api/app/modules/`.** Auth enforcement is M10 work.

---

## Adding Engines or Modules

### New database engine

1. Add the enum value in `api/app/modules/datasources/schemas.py` (`EngineType`).
2. Add capabilities in `api/app/core/engines_config.py` (`ENGINES` dict).
3. Add frontend metadata in `web/config/engines.ts`.
4. Add a driver under `api/app/modules/datasources/drivers/`.
5. Add an `EngineDriver` subclass in `schema_inspector.py`; register in `_DRIVERS`.
6. The startup assertion in `main.py` will catch enum/config drift automatically.

### New backend module (M2, M3, …)

1. Create `api/app/modules/<name>/router.py`, `schemas.py`, `service.py`.
2. Register the router in `api/app/main.py`.
3. Add migration SQL under `api/database/migrations/` if the module owns DB tables.
4. Add frontend pages under `web/app/<route>/`, API URLs in `web/config/url.config.ts`,
   types in `web/lib/types/interface/features/<name>.interface.ts`.
5. Do not modify existing M1 files unless the new module genuinely requires it.

---

## Hard rules

- **Never** return `encrypted_credentials`, `tls_*_path`, or credential values in any API response.
- **Never** read `os.environ` outside `api/app/core/config.py`.
- **Never** put `HTTPException` in `service.py` — raise `ValueError`.
- **Never** call `await db.commit()` in service functions — only `await db.flush()`.
- **Never** omit `Datasource.tenant_id == tenant_id` from any datasource DB query.
- **Never** call `fetch()` directly in frontend components — use `get()` / `post()` from `fetch.utils.ts`.
- **Never** hardcode API URLs in components — always use `web/config/url.config.ts`.
- **Never** add colour hex values to component files — use CSS custom properties.
- **Never** assume backend `auth` modules exist — check `api/app/modules/` first.
