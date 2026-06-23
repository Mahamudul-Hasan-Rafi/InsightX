# InsightX

> **Agentic Reporting Platform** — connect data sources, query them in natural language, and turn results into shareable insights.

---

## Table of Contents

1. [Overview](#overview)
2. [Implementation Status](#implementation-status)
3. [High-Level Architecture](#high-level-architecture)
4. [Directory Structure](#directory-structure)
5. [Frontend (`web/`)](#frontend-web)
   - [Tech Stack](#frontend-tech-stack)
   - [Key Files](#frontend-key-files)
   - [Active UI — `/datasource`](#active-ui--datasource)
6. [Backend (`api/`)](#backend-api)
   - [Tech Stack](#backend-tech-stack)
   - [Design Patterns](#backend-design-patterns)
   - [Key Files](#backend-key-files)
   - [API Endpoints](#api-endpoints)
   - [Data Flow](#data-flow)
7. [Database](#database)
   - [Schema](#schema)
   - [Migrations](#migrations)
8. [System Architecture](#system-architecture)
9. [Prerequisites](#prerequisites)
10. [Setup & Running](#setup--running)
11. [Environment Variables](#environment-variables)
12. [M1 Feature Coverage](#m1-feature-coverage)

---

## Overview

InsightX is a layered application repository structured for frontend-first delivery. The platform allows users to:

- Connect enterprise databases (PostgreSQL, Oracle, MSSQL) with multiple authentication methods
- Query connected data using natural language (NL → SQL)
- Build, save, and share data visualisations (insights)

The repository is organised into five top-level directories. Only `web/` and `api/` are currently active — the others are scaffolded for later phases.

| Directory | Role                                 | Status                  |
| --------- | ------------------------------------ | ----------------------- |
| `web/`    | Next.js frontend                     | ✅ Active (M1 complete) |
| `api/`    | FastAPI backend                      | ✅ Active (M1 complete) |
| `infra/`  | NGINX, IaC, cloud manifests          | 🔲 Placeholder          |
| `job/`    | Background jobs, cron, batch workers | 🔲 Placeholder          |
| `mcp/`    | Model control plane / orchestration  | 🔲 Placeholder          |

---

## Implementation Status

| Module | Feature                                      | Status      |
| ------ | -------------------------------------------- | ----------- |
| M1     | Data Source Onboarding                       | ✅ Complete |
| M2     | Data Dictionary Generation                   | 🔲 Upcoming |
| M3     | NL to SQL Generation                         | 🔲 Upcoming |
| M4     | Create Insight                               | 🔲 Upcoming |
| M5     | Insight History & Versioning                 | 🔲 Upcoming |
| M6     | Export Insight                               | 🔲 Upcoming |
| M7     | Notifications & Alerts                       | 🔲 Upcoming |
| M8     | Tools Glossary                               | 🔲 Upcoming |
| M9     | Model Configuration (Cloud & On-Prem)        | 🔲 Upcoming |
| M10    | Authentication & Authorization (RBAC / ABAC) | 🔲 Upcoming |
| M11    | API Specifications, SDK & Widgets            | 🔲 Upcoming |

---

## High-Level Architecture

```
Browser (Next.js on :3000)
        │
        │  /api/* rewritten to :8000 in dev (NGINX in prod)
        ▼
FastAPI Backend (:8000)
        │
        ├── Metadata DB (PostgreSQL)
        │     └── datasources table — connection configs, encrypted creds
        │
        └── Target DBs (runtime connections — not env vars)
              ├── PostgreSQL (asyncpg)
              ├── Oracle    (python-oracledb)
              └── MSSQL     (pyodbc)
```

**Two distinct connection types:**

| Connection                        | What it is                                                 | How it's configured                                                              |
| --------------------------------- | ---------------------------------------------------------- | -------------------------------------------------------------------------------- |
| **Metadata DB**                   | Stores datasource registrations, credentials, test history | `DATABASE_URL` env var                                                           |
| **Target Datasource connections** | The actual Oracle / PG / MSSQL databases users register    | Created at runtime from user input, stored AES-256-GCM encrypted in Metadata DB  |

> After a server restart, saved datasources persist — credentials survive because they are stored encrypted in the Metadata DB, not in memory.

---

## Directory Structure

```
InsightX/
├── api/                            ← FastAPI backend (Python 3.11+)
│   ├── .env.example                ← Template for required env vars
│   ├── requirements.txt            ← Python dependencies
│   ├── app/
│   │   ├── main.py                 ← App factory: FastAPI, CORS, routers, migration shim
│   │   ├── core/
│   │   │   ├── config.py           ← Pydantic Settings: reads .env file
│   │   │   └── engines_config.py   ← Per-engine auth capability config
│   │   ├── db/
│   │   │   ├── base.py             ← SQLAlchemy DeclarativeBase
│   │   │   ├── session.py          ← Async engine + session factory
│   │   │   └── models/
│   │   │       └── datasource.py   ← Datasource ORM model
│   │   └── modules/
│   │       └── datasources/
│   │           ├── router.py       ← FastAPI router: 9 endpoints
│   │           ├── schemas.py      ← Pydantic request/response schemas
│   │           ├── service.py      ← Business logic (no HTTP concerns)
│   │           ├── connection_tester.py  ← Dispatch to per-engine driver
│   │           ├── credential_encryptor.py  ← AES-256-GCM encrypt/decrypt
│   │           ├── schema_inspector.py  ← Schema discovery, table browse, search
│   │           └── drivers/
│   │               ├── postgres_driver.py
│   │               ├── oracle_driver.py
│   │               └── mssql_driver.py
│   └── database/
│       └── migrations/
│           └── 001_create_datasources.sql
│
├── web/                            ← Next.js 16 frontend (TypeScript)
│   ├── next.config.ts              ← API proxy rewrites + allowedDevOrigins
│   ├── tsconfig.json               ← "@/*" alias → web/ root
│   ├── app/
│   │   ├── layout.tsx              ← Root layout
│   │   ├── page.tsx                ← Home route
│   │   ├── component/
│   │   │   ├── AppShell.tsx        ← Main chrome wrapper
│   │   │   ├── Sidebar.tsx         ← Navigation sidebar
│   │   │   ├── Icon.tsx            ← Icon component
│   │   │   ├── DBLogo.tsx          ← Database engine logo badge
│   │   │   └── ...                 ← Other shared components
│   │   ├── datasource/             ← /datasource route (active data source UI)
│   │   │   └── page.tsx
│   │   ├── dashboard/page.tsx
│   │   ├── insight/page.tsx
│   │   ├── users/page.tsx
│   │   ├── glossary/page.tsx
│   │   └── developers/page.tsx
│   ├── config/
│   │   └── engines.ts              ← Engine metadata: ports, auth methods, TLS modes
│   ├── hooks/                      ← Shared React hooks
│   └── lib/
│       ├── api/
│       │   ├── client.ts           ← Auth-aware fetch() wrapper
│       │   └── datasource.api.ts   ← All fetch() calls to the datasource backend
│       ├── types/
│       │   └── datasource.ts       ← Shared TS interfaces (mirrors Pydantic schemas)
│       └── redux/
│           ├── store.ts
│           ├── hooks.ts
│           └── features/counter/counterSlice.ts
│
├── infra/                          ← Placeholder
├── job/                            ← Placeholder
├── mcp/                            ← Placeholder
└── README.md
```

---

## Frontend (`web/`)

### Frontend Tech Stack

| Technology    | Version | Role                    |
| ------------- | ------- | ----------------------- |
| Next.js       | 16      | Framework (App Router)  |
| React         | 19      | UI                      |
| TypeScript    | ^5      | Type safety             |
| Tailwind CSS  | ^4      | Utility-first styling   |
| Redux Toolkit | ^2      | Global state management |
| React Redux   | ^9      | React bindings          |

### Key Files

#### `web/app/datasource/page.tsx`

The active data source management page (`/datasource`). Uses `design.css` CSS variables (warm light theme). Three sections:

1. **Add a connection** — engine selector cards (PostgreSQL, Oracle, MSSQL)
2. **CredentialModal** — full-featured connection wizard:
   - Connection fields: name, host, port, Oracle SID/service-name toggle, database, schema (required)
   - **Auth method tabs** (engine-filtered): Username/Password · LDAP · Oracle Wallet · Kerberos · Windows Auth (NTLM) · Azure AD
   - **Full TLS/SSL config**: enable toggle → SSL mode selector → verify-cert checkbox → CA cert upload → mTLS client cert + key upload
   - File uploads (wallet, keytab, TLS certs) resolved _before_ test and reused on save (no re-upload)
   - `canTest` is auth-method-aware (Wallet requires a file; Windows Auth requires nothing; etc.)
3. **Connected sources** — list of saved connections with status, delete, and click-to-browse

#### `TableBrowserView` (within `datasource/page.tsx`)

Shown when a saved connection is clicked:

- **Card grid**: each table/view shows name, type badge, column count, row count (from system statistics — fast, approximate)
- **Search**: `GET /{id}/search` — case-insensitive partial table name match; results shown without pagination
- **Pagination**: 10 cards/page with First/Prev/numbered-pages/Next/Last controls
- **Sync now**: re-fetches table list from the live database
- **Re-test**: re-tests the saved connection using stored credentials

#### `web/config/engines.ts`

Frontend single source of truth for engine metadata. Its backend mirror is `api/app/core/engines_config.py`. **Update both when adding a new engine.**

#### `web/lib/types/datasource.ts`

All TypeScript interfaces. Mirrors Pydantic models in `api/app/modules/datasources/schemas.py`. Key types:

- `DatasourcePayload` — `default_schema` is **required**; `auth_method` is one of the `AuthMethod` union
- `DatasourceRecord` — includes `default_schema` and has-credentials presence flags
- `SchemaObject` — `name`, `type`, `column_count`, `row_count`
- `TableBrowseResult` — paginated response from `GET /{id}/tables`
- `SearchTableResult` — search response from `GET /{id}/search`

#### `web/lib/api/datasource.api.ts`

All `fetch()` calls in one place — components never call `fetch()` directly:

```typescript
uploadSecureFile(file, type)                   // POST /upload
testDatasourceConnection(payload)              // POST /test
createDatasource(payload)                      // POST /
listDatasources()                              // GET /
retestSavedDatasource(id)                      // POST /{id}/test
browseSchemaTables(id, schema, offset, limit)  // GET /{id}/tables
searchSchemaTables(id, schema, query)          // GET /{id}/search
deleteDatasource(id)                           // DELETE /{id}
```

### Active UI — `/datasource`

**Auth methods per engine:**

| Engine        | Auth Methods                                                    |
| ------------- | --------------------------------------------------------------- |
| PostgreSQL    | Username/Password, LDAP                                         |
| Oracle 12c+   | Username/Password, Oracle Wallet (.sso/.p12), Kerberos          |
| MS SQL Server | Username/Password, Windows Auth (NTLM), Azure Active Directory  |

**TLS configuration options:**

| Setting            | Behaviour                                                           |
| ------------------ | ------------------------------------------------------------------- |
| Enable toggle      | On/off                                                              |
| SSL mode           | Engine-specific selector (e.g. require/verify-full for PostgreSQL)  |
| Verify server cert | Checkbox — warning shown when disabled                              |
| CA Certificate     | Optional file upload (.pem/.crt) — shown only when verify is on    |
| Client Cert + Key  | Optional mTLS cert and private key uploads                          |

---

## Backend (`api/`)

### Backend Tech Stack

| Technology      | Version | Role                              |
| --------------- | ------- | --------------------------------- |
| Python          | 3.11+   | Runtime                           |
| FastAPI         | 0.136+  | Web framework                     |
| SQLAlchemy      | 2.x     | ORM (async)                       |
| Pydantic        | v2      | Validation and settings           |
| asyncpg         | latest  | PostgreSQL async driver           |
| python-oracledb | latest  | Oracle driver (Thin + Thick mode) |
| pyodbc          | latest  | MSSQL driver                      |
| cryptography    | latest  | AES-256-GCM credential encryption |

### Design Patterns

#### Feature-Module Layout

All M1 code lives in `api/app/modules/datasources/`. M2+ each get their own directory with the same structure: `router.py`, `schemas.py`, `service.py`, `drivers/`.

#### Service Layer

The router handles HTTP concerns only; the service handles all business logic. No business logic in `router.py`, no HTTP knowledge in `service.py`.

#### Credential Encryption

Credentials are **never stored in plaintext**. `credential_encryptor.py` implements AES-256-GCM:

```
encrypt(plaintext, key) → "hex(iv):hex(tag):hex(ciphertext)"
decrypt(stored_str, key) → original plaintext
```

IV is random per-encryption. The key comes from `CREDENTIAL_ENCRYPTION_KEY` (32-byte / 64-hex chars).

#### Default Schema Scoping

Each datasource stores a required `default_schema`. The object browser always scopes to this schema. Changing the browsed schema requires adding a new datasource — by design, to keep permissions clear.

#### Row Count Strategy

Row counts come from system statistics (not `COUNT(*)`) for performance:

| Engine     | Source                                    |
| ---------- | ----------------------------------------- |
| PostgreSQL | `pg_stat_user_tables.n_live_tup`          |
| Oracle     | `all_tables.num_rows`                     |
| MSSQL      | `sys.partitions` (index_id IN (0, 1) sum) |

#### Startup Migration Shim

`main.py` runs small compatibility `ALTER TABLE … ADD COLUMN` shims on startup in isolated transactions, so a no-op/duplicate-column failure cannot abort the table creation transaction.

### Key Files

#### `api/app/modules/datasources/schema_inspector.py`

| Function                 | Description                                                     |
| ------------------------ | --------------------------------------------------------------- |
| `discover_schema()`      | Full schema discovery across all namespaces                     |
| `browse_schema_tables()` | Paginated table/view list for a single schema (offset + limit)  |
| `search_schema_tables()` | Case-insensitive partial table name search within a schema      |

Per-engine query sources:

| Engine     | Source                                                      |
| ---------- | ----------------------------------------------------------- |
| PostgreSQL | `information_schema.tables` + `pg_stat_user_tables`         |
| Oracle     | `ALL_OBJECTS` / `all_tables` (permission-scoped to user)    |
| MSSQL      | `INFORMATION_SCHEMA.TABLES` + `sys.partitions`              |

### API Endpoints

Base path: `/api/v1/datasources`

| Method   | Path           | Description                                                             |
| -------- | -------------- | ----------------------------------------------------------------------- |
| `POST`   | `/test`        | Pre-save connection test (plaintext creds, not persisted)               |
| `POST`   | `/upload`      | Upload a secure file (TLS cert, wallet, keytab); returns server path    |
| `POST`   | `/`            | Create and save a datasource with AES-256-GCM encrypted credentials     |
| `GET`    | `/`            | List all datasources for the tenant (credentials stripped)              |
| `POST`   | `/{id}/test`   | Re-test a saved datasource using stored encrypted credentials           |
| `GET`    | `/{id}/schema` | Discover all accessible schema objects (namespaces → tables/views)      |
| `GET`    | `/{id}/tables` | Paginated table list for `default_schema` (`offset`, `limit` params)   |
| `GET`    | `/{id}/search` | Table name search within `default_schema` (`query` param)              |
| `DELETE` | `/{id}`        | Permanently delete a datasource and its encrypted credentials           |

**Test result categories:**

| Category               | Meaning                                              |
| ---------------------- | ---------------------------------------------------- |
| `AUTH_FAILED`          | Wrong username/password/token                        |
| `HOST_UNREACHABLE`     | Network failure — can't reach the host               |
| `TLS_HANDSHAKE_FAILED` | Certificate or protocol mismatch                     |
| `TIMEOUT`              | Connection took longer than 10 seconds               |
| `UNSUPPORTED_CONFIG`   | e.g., Kerberos without Thick Mode installed          |
| `NETWORK_ERROR`        | InsightX server itself unreachable (frontend-synth.) |

### Data Flow

**Adding a new datasource:**

```
1. User picks engine → CredentialModal opens
2. User fills connection fields + default_schema
3. User picks auth method + fills credentials (or uploads wallet/keytab)
4. User configures TLS (mode, cert verify, optional cert file uploads)
5. Files uploaded → server returns paths → stored in modal state
6. POST /test called with resolved payload → SELECT 1 → {success, latency_ms}
7. On success: POST / called with same resolved payload
8. Backend encrypts credentials → writes to Metadata DB → returns DatasourceRecord
9. New entry appears in Connected Sources list
```

---

## Database

### Schema

```sql
CREATE TABLE datasources (
  id                     UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
  name                   VARCHAR(100) NOT NULL,
  tenant_id              VARCHAR(100) NOT NULL,
  engine                 VARCHAR(20)  NOT NULL,      -- 'postgresql' | 'oracle' | 'mssql'
  host                   VARCHAR(255) NOT NULL,
  port                   INTEGER      NOT NULL,
  database_name          VARCHAR(255) NOT NULL,
  oracle_connection_type VARCHAR(20),                -- 'sid' | 'service_name'
  default_schema         VARCHAR(255) NOT NULL,      -- schema scoped in object browser
  auth_method            VARCHAR(20)  NOT NULL,
  encrypted_credentials  TEXT         NOT NULL,      -- "iv:tag:ciphertext" (AES-256-GCM)
  tls_enabled            BOOLEAN      NOT NULL DEFAULT FALSE,
  tls_verify_server_cert BOOLEAN      NOT NULL DEFAULT TRUE,
  tls_mode               VARCHAR(20),
  tls_ca_cert_path       VARCHAR(500),
  tls_client_cert_path   VARCHAR(500),
  tls_client_key_path    VARCHAR(500),
  created_at             TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
  updated_at             TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
  created_by             VARCHAR(100),
  last_tested_at         TIMESTAMPTZ,
  last_test_status       VARCHAR(20),                -- 'success' | 'failed'
  CONSTRAINT uq_datasource_name_per_tenant UNIQUE (tenant_id, name)
);

CREATE INDEX idx_datasources_tenant ON datasources (tenant_id);
```

### Migrations

```
api/database/migrations/
  001_create_datasources.sql    ← Run once against your metadata DB
```

`create_all()` in `main.py` handles table creation on startup. The `default_schema` column is added via the migration shim in `main.py` (safe on existing databases — wrapped in `try/except`).

---

## System Architecture

### Security Boundary

```
                ┌──────────────────────────────────┐
                │    InsightX Backend (trusted)    │
                │                                  │
  User input ──▶│  Router → Service → Encryptor    │──▶ Metadata DB
  (plaintext)   │                                  │    (AES-256-GCM)
                │  Service → Driver ───────────────│──▶ Target DB
                │  (decrypts at runtime)           │    (no plaintext at rest)
                └──────────────────────────────────┘
```

Credentials flow: **plaintext in transit (HTTPS) → encrypted at rest in DB → decrypted in memory at connection time → never returned to the client**.

---

## Prerequisites

### Frontend

| Requirement | Version    |
| ----------- | ---------- |
| Node.js     | 18+        |
| npm         | Any recent |

### Backend

| Requirement                | Version        | Notes                                              |
| -------------------------- | -------------- | -------------------------------------------------- |
| Python                     | 3.11+          |                                                    |
| PostgreSQL                 | 14+            | Required metadata database                         |
| Oracle Instant Client      | 19+ (optional) | Required for Oracle Kerberos (Thick Mode)          |
| ODBC Driver for SQL Server | 17 or 18       | Required for MSSQL connections                     |

---

## Setup & Running

### Backend

```bash
cd api
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # Linux/macOS
pip install -r requirements.txt
cp .env.example .env            # fill in values
uvicorn app.main:app --reload --port 8000
```

Interactive API docs: **http://localhost:8000/docs**

### Frontend

```bash
cd web
npm install
npm run dev                     # :3000, hot reload
npm run build                   # type-check + compile
```

---

## Environment Variables

### Backend (`api/.env`)

```bash
DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/insightx

CREDENTIAL_ENCRYPTION_KEY=<64 hex chars>
# Generate: python -c "import secrets; print(secrets.token_hex(32))"

SECURE_FILES_DIR=./secure-uploads
MAX_UPLOAD_SIZE_MB=5
DATABASE_POOL_SIZE=10
DATABASE_MAX_OVERFLOW=20

# Leave empty for dev mode (no Keycloak required)
KEYCLOAK_URL=
KEYCLOAK_REALM=insightx
KEYCLOAK_CLIENT_ID=insightx-backend
KEYCLOAK_CLIENT_SECRET=
INTROSPECT_CACHE_TTL_SECONDS=30
```

---

## M1 Feature Coverage

### User Stories

| Story     | Title                                                                      | Status |
| --------- | -------------------------------------------------------------------------- | ------ |
| US 107147 | Database Connector Registration (Oracle, PostgreSQL, MS SQL Server)        | ✅     |
| US 107148 | Authentication Configuration (Password, LDAP, Kerberos, Azure AD, Wallet, Windows Auth) | ✅ |
| US 107149 | TLS/SSL Encryption Configuration (mode, verify, CA cert, mTLS)            | ✅     |
| US 107150 | Connection Test & Validation                                               | ✅     |
| US 107151 | Permission-Scoped Object Browser (cards, pagination, search, row counts)   | ✅     |

### Acceptance Criteria

| Criterion                                    | Implementation                                                                      |
| -------------------------------------------- | ----------------------------------------------------------------------------------- |
| At least 3 DB types supported                | PostgreSQL, Oracle 12c+, MS SQL Server                                              |
| Schema auto-scoped to `default_schema`        | Required at connection time; object browser always uses it                          |
| Tables shown as cards with metadata           | `TableCard` — type badge, column count, row count from system stats                 |
| Pagination in object browser                  | 10 cards/page; First/Prev/page-numbers/Next/Last                                    |
| Search tables within schema                   | Backend `GET /{id}/search` — case-insensitive partial match                         |
| Sync refreshes table list                     | `Sync now` button re-fetches from the live database                                 |
| Row counts without full table scan            | System statistics (pg_stat_user_tables / all_tables / sys.partitions)               |
| Invalid credentials show meaningful errors    | `TestConnectionResult.category` + `message` per error type                          |
| Test is non-destructive                       | Only `SELECT 1` executed                                                            |
| TLS verify-cert warning when disabled         | Warning banner shown in modal when `Verify server certificate` is unchecked         |
| Delete connection                             | Trash button in Connected Sources with confirm dialog → `DELETE /{id}`              |
| Files uploaded once, reused on save           | Wallet/keytab/certs uploaded at test time; resolved paths passed through to save    |
| Timeout threshold                             | 10 seconds per driver                                                               |

### Security

| Requirement                        | Implementation                                                                  |
| ---------------------------------- | ------------------------------------------------------------------------------- |
| Credentials never in plaintext     | AES-256-GCM (`credential_encryptor.py`)                                         |
| Multi-tenant isolation             | `tenant_id` on every row, filtered on every query                               |
| TLS files not in DB                | Server-side paths only; files stored in `SECURE_FILES_DIR`                      |
| Credentials stripped from API      | `DatasourceRecord` returns `has_credentials: bool` — never the raw credentials  |
| Server cert verification flag      | `verify_server_cert` stored and sent per connection; UI warns when disabled     |
