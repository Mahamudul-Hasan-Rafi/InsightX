# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

This file is the shared architecture, workflow and development-history reference
for this repository. Its filename is retained for Claude Code compatibility.
Codex discovers [AGENTS.md](AGENTS.md) as its repository instruction entry point;
that file directs it to this guide and [NL_QUERY_PIPELINE.md](NL_QUERY_PIPELINE.md).

AI assistant guide for the InsightX repository. Read this before touching any file.

> **Requirements, per-module progress, and design-decision rationale live in `CLAUDE.local.md`**
> (gitignored, not tracked in git — see `docs/local/requirements.md` for the full user-story
> traceability matrix). This file (`CLAUDE.md`) only covers what's stable enough to commit:
> dev commands, architecture, auth, and coding conventions. Read `CLAUDE.local.md` first in any
> new session for "what's done, what's not, what to watch out for." **`NL_QUERY_PIPELINE.md`**
> (repo root, tracked in git — note `docs/` is gitignored except `docs/schema_exploration/` and
> `docs/visualization/`, so a new committed reference doc belongs at the root or in one of those
> re-included folders, never elsewhere under `docs/`) carries Module 3's full internals, split out here
> because that module alone had grown larger than several other modules combined.

`CLAUDE.local.md` is optional checkout-local context and is absent in this checkout
as of 2026-10-11. When unavailable, use these tracked references and verify the
working tree; do not assume its progress records have been recovered. Keep stable
architecture and solved-use-case rationale in these shared files, and update
their applicable sections when behavior changes. `AGENTS.md` contains the
cross-agent reading and documentation-maintenance workflow.

## What Is InsightX

InsightX is a full-stack agentic reporting platform. Users register enterprise databases,
browse permission-scoped schema metadata, and query data in natural language to build
shareable insights.

Heavily comment the generated code for explainability.

The primary application lives in `web/` and `api/`. `infra/` contains the
metadata-Postgres image and observability configuration; `mcp/` contains a
standalone authenticated `ask_database` server. `job/` remains a placeholder.

### Repository knowledge review (2026-10-14)

This review checked the working-tree implementation, including ongoing,
uncommitted intent-v13 changes. It is a source review, not a new deployment or
live-model accuracy result. `CLAUDE.local.md` was absent. Historical module
labels such as "complete" describe delivered scope, not proof that every
requirement, authorization path or model answer is correct.

| Concern | Implementation to consult | Verified boundary |
| --- | --- | --- |
| HTTP and realtime entry points | `api/app/main.py`, `api/app/modules/chat/socket_handlers.py` | FastAPI routers sit behind the Socket.IO ASGI wrapper; chat streaming uses Socket.IO while CRUD uses REST. |
| Identity and authorization | `api/app/core/security.py`, `session_store.py`, `guards.py`, `clearance.py` | Browser sessions are opaque; resource grants and sensitive-data clearance are separate. Clearance is per datasource (`{ds}:column:confidential\|restricted:read`); `insightx-admin` holds full clearance since 2026-11-01. |
| Datasource lifecycle | `api/app/modules/datasources/service.py`, `drivers/`, `api/app/core/datasource_pool.py` | Target connections are separate from metadata storage; connection repoints retain datasource identity and invalidate derived state. |
| Schema metadata and governance | `api/app/modules/annotations/`, `api/app/modules/nl_query/column_governance.py` | Annotation, drift and portability flows feed retrieval; restricted references are rejected and confidential/PII output is masked subject to clearance. |
| NL queries and follow-ups | `api/app/modules/nl_query/agent/`, `intent/`, `context_builder.py` | The compiled graph has 16 nodes. Routing, scoped history, question resolution, retrieval, SQL validation and execution are separate stages. See `NL_QUERY_PIPELINE.md`. |
| Saved results and caching | `api/app/modules/nl_query/previous_result.py`, `inmemory_result.py`, `result_cache.py` | Saved rows are reauthorized/remasked. The in-process cache includes table scope, clearance and context version; its default TTL is 300 seconds. Ordinary follow-up answering uses fresh SQL; explicit displayed subsets use guarded DuckDB. |
| Reports and shared surfaces | `api/app/modules/insights/`, `artifacts/`, `public_share/`, `api/app/core/report_generator.py` | Insights are versioned conversation PDFs in MinIO; public tokens resolve a current PDF rather than rerunning saved SQL. |
| Discovery | `api/app/modules/knowledge_graph/graph_store.py`, `age_mirror.py` | PostgreSQL/pgvector stores discovery state; AGE is a best-effort projection. Neo4j describes the superseded design below. |
| Model selection and usage | `api/app/core/llm_factory.py`, `api/app/modules/model_config/` | Tenant configuration, provider overrides, client timeouts and usage attribution belong at the existing factory/service seams. |
| LLM call tracing (Langfuse) | `api/app/core/langfuse_tracing.py`, self-hosted at `10.11.204.203:30001` | Off by default (`LANGFUSE_ENABLED`); one trace per question with every model call's messages, reasoning, usage and cost. Holds prompt text and sampled rows — see "Langfuse tracing". |
| LLM prompt archive (Elasticsearch) | `api/app/core/prompt_archive.py`, data stream `insightx-llm-prompts` at `10.11.200.99:9200` | Off by default (`ELASTIC_PROMPTS_ENABLED`); one full-text document per LLM call (prompt + reply), append-only writer, 30-day ILM — see "Elasticsearch prompt archive". |
| Frontend state and access | `web/config/url.config.ts`, `web/lib/utils/`, `web/app/component/auth/`, `web/app/component/layout/` | API calls target the configured backend directly; SWR, auth context and local chat state carry product state. Public fetch and authenticated fetch have different behavior. |
| Notifications and user directory | `api/app/modules/notifications/`, `users/`, `web/app/users/page.tsx` | Activity/access logs persist in metadata; the admin user directory reads Keycloak rather than a local users table. |
| External integrations | `api/app/modules/external_api/`, `mcp/server.py` | API keys and MCP bearer tokens use separate authentication adapters around the query service; their grants must be reviewed independently of browser grants. |
| Deployment and schema | `docker-compose.yml`, `api/entrypoint.sh`, `api/alembic/` | Containers migrate metadata before serving. Current on-disk head is `0034_merge_context_schema`, joining `0033_drop_public_internal` and `0029_chat_schema_exploration` (the context branch follows `0032_stage_models`, `0031_feedback_review`, `0030_query_feedback_reasons`, `0029_chat_interpretation` and the `0028_merge_code_branches` merge). The historical live stamp was `0025_datasource_dialect` on 2026-10-18; deployment state was not rechecked in the 2026-10-23 source review. |

**Reference precedence and remaining limits.** `README.md`, `api/README.md`
and `Architecture.md` retain earlier ports, auth/transport or scope descriptions;
use this guide and the current configuration for present behavior.
`agent-memory-stack.md` is generic design context: it does not establish that
Redis, Mem0 or a separate vector service is implemented. The backend Dockerfile
uses Python 3.11, while `api/pyproject.toml` declares Python >=3.12; this packaging
discrepancy is unresolved. Installed Next.js 16.2.7 requires Node >=20.9.0.
The MCP adapter currently does not pass browser table grants or explicit
clearance to `run_query`; sharing a graph does not establish grant parity.
Column governance also documents an unresolved confidential-value masking
limitation for some subquery aliases. See those implementations before making
security claims. Existing live evaluation results and failure counts remain
historical evidence; they were not rerun during this documentation review.

**Review verification:** AST parsing succeeded for 192 Python files under
`api/app/` and `mcp/`. Static inventory found 14 feature directories with routers,
110 frontend TS/TSX/CSS files and 24 Alembic revisions with no missing parents.
The graph registers 16 nodes. Documentation diff checks passed and no new broken
local Markdown links were introduced. These checks establish source/reference
consistency, not runtime behavior or the passing state of the working-tree tests.

**Module status at a glance** (see `CLAUDE.local.md` for the full gap analysis against
`docs/local/requirements.md`):

| Module                             | Status             | Notes                                                                                                                                                                                                                                                  |
| ---------------------------------- | ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| M1 — Datasource Onboarding         | ✅ Complete        | Kerberos is wired but non-functional today — needs Oracle Thick Mode init, not called anywhere; always returns `UNSUPPORTED_CONFIG`                                                                                                                    |
| M2 — Data Dictionary / Annotations | ✅ Complete        | Includes AI-assisted description generation (SSE) **and Data Deviation Detection** (US 116892 — schema-drift detect/reconcile; see Module 2 section below)                                                                                            |
| M3 — NL-to-SQL + Chat              | ✅ Complete        | 9 of 12 `VISUALIZATION_SPEC.md` vizTypes are auto-detected; `waterfall_chart`/`sankey_diagram`/`gauge_chart` have frontend components but no backend producer yet                                                                                      |
| M4 — Insights & Shared Artifacts   | ✅ Complete        | An insight = a whole-conversation PDF REPORT. "Save as insight" from chat either creates a new report (v1) or bumps an existing report to a new version (v2, v3, …) by regenerating its PDF from the current conversation state                        |
| M5 — Insight History & Versioning  | ✅ Complete        | `insight_versions` + `insight_audit_log`; per-version PDF, timeline + narrative-diff UI, non-destructive restore (~50 ms)                                                                                                                              |
| M6 — Export Insight                | 🟡 Mostly complete | PDF-only export with the AC's filename pattern, public/private share links, embed widget with watermark. **No scheduled email export** (no scheduler/SMTP in the repo, and no user story written for it)                                               |
| M7 — Notifications & Alerts        | ✅ Complete        | Real `activity_log` + `notifications` tables, suspicious-activity detection rules, admin-only Activity Log page, `NotificationsDrawer` wired to live SWR-polled data (see Module 7 section below)                                                     |
| M8 — Tools Glossary                | 🟡 Partial         | CRUD + datasource scoping + chat "@" mention integration done; no full-text search, CSV/JSON import-export, or term versioning                                                                                                                         |
| M9 — Model Configuration           | 🟡 Partial         | Per-tenant Ollama + OpenRouter provider selection, encrypted OpenRouter API key, live re-config (no restart), **real token usage tracking + budget alerts** (`GET /model-config/usage`, admin-settable `monthly_budget_usd`, live `budget_status` rollup — Story 115263). Settings modal in the frontend is real. No LM Studio, no other cloud providers, no per-provider benchmarking UI |
| M10 — Auth & RBAC/ABAC             | 🟡 Partial         | Keycloak OIDC/PKCE, coarse roles, datasource/table scoping and column-level ABAC with two auto-provisioned clearance roles per datasource. Read-only user directory and persisted access log are implemented. No row-level filtering, application SAML/MFA flow or permission-matrix editor. |
| M11 — API/SDK/Widgets              | 🟡 Partial         | Real external NL-to-SQL API (`/api/v1/external/nl-query`) gated by hashed API keys, admin key-management UI on the Developers page, per-key rate limiting, filtered Swagger docs at `/external/docs`. No SDK package, no GraphQL, no webhooks (see Module 11 section below) |
| M12 — Schema Exploration           | ✅ Complete        | `@schema-exploration` chat mode — answers questions ABOUT the schema from InsightX metadata only, never the target DB (proven by `tests/test_schema_exploration_isolation.py`). See the Schema Exploration section below and `api/README.md` |

---

## Dev Commands

### Frontend (`web/`)

```bash
cd web
npm install
npm run dev       # :5500, hot reload (same port docker-compose maps in production)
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

`NEXT_PUBLIC_BASE_URL` is required by `web/config/url.config.ts` and supplies the
backend address for endpoint URLs. `web/next.config.ts` has no API rewrites;
browser HTTP calls go directly to that address with credentials. Socket.IO uses
`NEXT_PUBLIC_SOCKET_URL` when supplied, otherwise the same base URL. Docker
replaces build-time URL placeholders through `web/scripts/inject-runtime-env.ts`.
Auth flows through the backend BFF (`/api/auth/*`); Keycloak communication and
token storage remain server-side. The `NEXT_PUBLIC_KEYCLOAK_*` examples and
`keycloak-js` dependency do not establish a browser-side Keycloak auth flow.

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

### Running tests

```bash
cd api
pytest                    # whole suite
pytest tests/test_intent_deterministic.py -v   # one file
pytest -k hybrid_retrieval                     # by keyword
```

`pytest`/`pytest-asyncio`/`pytest-benchmark` are pinned in `requirements.txt` (no separate dev-requirements file). `api/pyproject.toml` configures pytest discovery and async fixture loop scope; `tests/conftest.py` adds `api/` to `sys.path` and disables production diagnostics during synthetic tests. Most of the suite (the `test_intent_*`, `test_hybrid_retrieval`, `test_column_pruner`, `test_code_grounding`, `test_adaptive_k`, `test_composite_join_paths`, etc. files under M3) is pure unit/contract testing of prompt-construction, ranking-fusion, and routing logic — no live DB or Ollama connection required; `test_alembic_migrations.py` is explicitly a static/in-memory check for the same reason. `web/` has no test runner configured — `package.json` only has `dev`/`build`/`start`/`lint`.

### Metadata DB migrations

```bash
cd api
alembic upgrade head      # apply all revisions (containers also do this in entrypoint.sh before serving)
alembic current           # show the revision the DB is stamped with
```

New revisions: see "Database migrations" below — Alembic only, never `api/database/migrations/`.

### Accuracy evaluation harness (`api/eval/`)

```bash
cd api
python -m eval.<runner>   # e.g. eval.runner, eval.intent_runner, eval.retrieval_validation
```

These run against live models and datasources (unlike the unit suite). Per `api/eval/README.md`,
**no NL-to-SQL accuracy claim is valid unless it is a before/after delta against a scorecard
produced by this harness** — read that README for each runner's arguments, datasets and output
locations before running or citing results.

### Docker Compose

```bash
docker compose up         # minio (:9000 API, :9001 console) + app (:8091) + web (:5500)
```

MinIO (chat artifacts + insight PDFs) runs as the `minio` service with its data in the
`minio_data` named volume. The repo-root `.env` supplies `MINIO_ACCESS_KEY`, the single-quoted
`MINIO_SECRET_KEY` and `MINIO_HOST`, and they override `api/.env`'s `MINIO_*` inside the `app`
container. `MINIO_HOST` must be an address that both the container and users' browsers can reach,
because pre-signed download URLs are signed for that host. See `.env.example`.

The `postgres` service exists, but `app`'s `depends_on` on it is commented out — the backend
expects the metadata DB at `DATABASE_URL` to already be reachable. Observability profiles are
described under "Observability" below.

### MCP server (`mcp/`)

```bash
python mcp/server.py      # streamable-HTTP on settings.mcp_port (default 8100)
```

It inserts `api/` on `sys.path` and `chdir`s into `api/` itself so `api/.env` loads, so it can be
launched from any directory using the backend's venv. Bearer tokens are validated by Keycloak
introspection (`mcp/keycloak_verifier.py`) and must carry `settings.mcp_required_scope`.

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

# M3 bootstrap model defaults in config.py (tenant/provider overrides may differ)
OLLAMA_BASE_URL=http://10.11.200.109:11434
OLLAMA_EMBED_MODEL=snowflake-arctic-embed2:latest
OLLAMA_SQL_MODEL=qwen3-coder:30b
OLLAMA_NARRATIVE_MODEL=llama3.1:8b
OLLAMA_TIMEOUT_SECONDS=120
```

`OLLAMA_*` values act as the **bootstrap defaults** for any tenant that has no `tenant_model_config` row yet (M9). Once an admin opens the Settings modal and saves picks, the runtime resolves the model per-request from that table via `app/core/llm_factory.py` — no restart needed. See the M9 section below for the full flow. `OPENROUTER_DEFAULT_ENDPOINT` is the only OpenRouter env var; API keys are stored encrypted per tenant, never in `.env`.

`OLLAMA_TIMEOUT_SECONDS` is a real, load-bearing setting — every `ChatOllama`/`OllamaEmbeddings` built in `llm_factory.py` passes it through as `client_kwargs={"timeout": settings.ollama_timeout_seconds}`. Without this, the underlying `ollama` package's own httpx client defaults to `timeout=None` (no timeout at all), so a busy or wedged Ollama host — this deployment shares one Ollama instance across models from 3B to 120B parameters — hangs any call indefinitely with no client-side escape. That is exactly what a stalled pipeline with no further log line after `intent_classifier` looks like. If you ever see that symptom again, confirm `client_kwargs` is still present before assuming a new bug — it has been silently dropped once already during a merge.

---

## Architecture

```
Browser (Next.js :5500)
  └─ HTTP + Socket.IO → configured FastAPI :8091 (direct backend URL)
        ├─ /api/auth/*           BFF OAuth (Keycloak PKCE S256 flow; tokens server-side, opaque HttpOnly session cookie)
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

Docker Compose maps the frontend to host port `5500` (container listens on `5500` in production, see `web/Dockerfile`) and the backend to `8091`; local `npm run dev` (`next dev -p 5500`) already binds the same `5500`, so there is no dev/prod port split on the frontend today — only the backend's local `uvicorn --port 8091` vs. its own Docker mapping is worth double-checking.

**Two distinct database concepts — never confuse them:**

|                | Metadata DB                                     | Target Datasource              |
| -------------- | ----------------------------------------------- | ------------------------------ |
| Purpose        | Stores registrations, annotations, chat history | The user's Oracle / PG / MSSQL |
| How configured | `DATABASE_URL` env var                          | Runtime user input             |
| Sensitive?     | Contains business data/history and encrypted secrets | Credentials encrypted at rest; queried rows may be sensitive |

---

## Database migrations — one source of truth today, two directories on disk

**`api/database/migrations/*.sql` is historical, read-only input to a single baseline migration — never a place to add a new file, despite its numbering reaching all the way to `028`.** Two directories exist and look like they might be parallel systems; they are not:

- `api/database/migrations/*.sql` (`001`…`028`) — hand-numbered SQL. Its own `README.md` states plainly: *"These files are frozen. Do NOT add new `.sql` files here. Schema changes now go through Alembic."*
- `api/alembic/versions/*.py` (`0001`…`0025`, with the original `0021`/`0022` restored on 2026-10-11 and `0023` following `0022`; historically those files were absent from this branch) — the **real, current, single source of truth**, per `api/alembic/README.md`: *"Alembic is the single source of truth for the InsightX metadata database schema... It replaces the previous ad-hoc approach."*

**Why the frozen directory still matters at all**: `0001_baseline_metadata_schema.py::upgrade()` globs and replays *every* `.sql` file present in `api/database/migrations/` at run time, in order, to build the complete schema on a brand-new database in one shot — including objects the ORM can't express (the pgvector extension + HNSW index, the Apache AGE graph, CHECK constraints, grants). Delete those files and `alembic upgrade head` breaks on a fresh DB.

**History worth knowing before you go looking for a migration by number**: `001`-`018` genuinely predate Alembic. `019`-`028`, despite the README above, were added for a transitional period AFTER Alembic was adopted — each one paired with a mirrored, idempotency-guarded Alembic revision (e.g. `026_hybrid_retrieval.sql` ↔ `0016_hybrid_retrieval.py`) so the DDL is a no-op when baseline's glob already applied it on a fresh DB, but still applies when upgrading an EXISTING database that predates that `.sql` file. **That transitional pairing ended at Alembic `0019_orbhrm_value_grounding.py`** — `0019`, `0020_auth_sessions`, `0023_intent_provenance`, `0024_datasource_profile` and `0025_datasource_dialect` have no `.sql` counterpart at all, which is the current, correct, going-forward pattern.

**The two directories' numbers are independent sequences and a matching prefix means nothing across them** — `api/database/migrations/` even has two different files both named `020_*.sql` (`020_create_activity_log.sql` and `020_datasource_context_version.sql`), entirely unrelated to Alembic's own `0020_auth_sessions.py`. Never assume a cross-reference by number between the two.

**For any new schema change: `cd api && alembic revision --autogenerate -m "..."`, edit the generated file under `api/alembic/versions/`, done.** Do not add a file under `api/database/migrations/` — that directory's own README forbids it, current practice (everything from `0019` on) has already moved on from it, and the "Adding a New Module" checklist below reflects this.

## Architectural decisions — index

Every decision below is explained in full where it's marked **documented at**; this index exists so a reason doesn't have to be rediscovered by reading the whole file. Add an entry here whenever you write a paragraph elsewhere that starts with "why this exists" or "X was deliberately chosen over Y."

| Decision | Why, in one line | Documented at |
| --- | --- | --- |
| Thumbs-down feedback reaches prompts only through a curator's decision, written into the existing known-mistake / rule / example stores, and only once `REVIEWED_FEEDBACK_IN_PROMPTS_ENABLED` is turned on | A user comment is unverified, datasource-wide once in a prompt and an injection surface; the existing stores already carry relevance filters, so no new prompt surface was needed | `NL_QUERY_PIPELINE.md` — Few-shot relevance gate and curated feedback (2026-10-30) |
| A few-shot example is dropped only when its question is dissimilar (< 0.40) AND it shares no non-hub table with the question's own tables | Either signal alone removed examples the correct answer needed; the conjunction removed none on 77 held-out questions while ending a bonus example on an education question; a paired live run (2026-11-01) showed no regression | `api/eval/README.md` — Few-shot relevance gate (2026-10-30) |
| Refinement wording is reviewed against history; the resolver has its own five-turn window; every turn records how it was interpreted | A follow-up that repeated its population ("Show me only … of active employees[…]") was answered as a new topic and silently lost an earlier restriction; nothing showed which request was answered | `NL_QUERY_PIPELINE.md` — Refinement review and request interpretation (2026-10-29) |
| Opt-in model-first table selection with a flexible fourteen-table target | Let model choices and curated dependencies shape graph completion before RRF fill; fifteen live pairs show a small core gain with join-fanout and masking regressions, so keep default off | `NL_QUERY_PIPELINE.md` — Opt-in model-first table selection (2026-10-29) |
| Evidence-driven rule roots, calendar duplication proof and precise masking lineage | Curated rules are selected with tables; verified repeated dates trigger bounded regeneration; exact value origins prevent unrelated PII from hiding aggregates | `NL_QUERY_PIPELINE.md` — Targeted remediation (2026-10-29) |
| Actual system-role SQL contract and unified datasource guidance (`context_v3`) | Stable task/verification instructions precede evidence, with explicit provenance for current rules and historical examples | `NL_QUERY_PIPELINE.md` — Context-management repair (2026-10-24) |
| Compact reranking completes trusted paths after choosing endpoints | Speculative graph protection defeated the six-table budget; authorized bridges, lookups and rule dependencies still survive | `NL_QUERY_PIPELINE.md` — Context-management repair (2026-10-24) |
| Context impact uses frozen paired runs and case-clustered repeats | Smaller prompts alone do not establish accuracy, latency or usage gains; exact messages, references and failure evidence remain reviewable | `api/eval/README.md` — Frozen before/after context benchmark (2026-10-24) |
| Historical accuracy comparisons retain question-essence adjudication and exclusions | Full-reference matching is a separate diagnostic; case IDs and equal row counts cannot validate stale manual credits | `api/eval/README.md` — Comparable 27-case adjudication (2026-10-24) |
| Test remeasurement logs prior exposure and freezes the tested application | Preserve all cases and terminal responses, retry only broken pipelines, and report reference conflicts without test-driven tuning | `api/eval/README.md` — Frozen 35-case test remeasurement (2026-10-24) |
| Answer requirements are independent of retrieval planning; result judging sees governed samples | Curated facts must be grounded before enforcement; post-execution score retries stay bounded and candidate rows are withheld until publication | `NL_QUERY_PIPELINE.md` — Approved definitions and answer verification (2026-10-24) |
| Reviewed output roles require their unique source column when referenced | A generated alias such as `division` can hide a department lookup even when the resolved follow-up is correct; exact scoped metadata supplies a narrow pre-execution proof | `NL_QUERY_PIPELINE.md` — Follow-up recheck (2026-10-27) |
| Separate judge models remain configurable, with complete review output required | Qwen comparison exposed bare scores and false objections; model separation alone is not semantic validation | `NL_QUERY_PIPELINE.md` — Approved definitions and answer verification (2026-10-24); `api/eval/README.md` — Separate Qwen judge comparison |
| Reviewer evidence follows the executed SQL candidate, with a disclosed schema projection | Syntax normalization and the executor's deterministic Oracle schema qualification can each change candidate identity; each owner may advance only intact evidence through its own transformation | `NL_QUERY_PIPELINE.md` — Semantic critic / review policy (2026-10-27) |
| Tokens never reach the browser — opaque `insightx_session` cookie, real tokens server-side | A JWT with one client role per table blows the 4096-byte cookie ceiling for any user with broad grants | Auth — BFF Authorization Code + PKCE Flow |
| Services flush; the request/session owner commits (explicit router commit or `get_db` completion) | One place owns the transaction boundary; background/socket work owns an isolated session | Backend transaction ownership; Module 5 — "Transactionality" |
| Per-engine drivers behind one interface (`EngineDriver.inspect()`, three `SQLExecutor` implementations) — a Strategy pattern, though never named that in-line | PostgreSQL/Oracle/MSSQL need genuinely different introspection and execution code behind one call shape | Module 1 "Schema inspector"; Module 3 "Executors" (full detail in `NL_QUERY_PIPELINE.md`) |
| Feature-module layout: `router.py` (HTTP only) / `schemas.py` / `service.py` / `drivers/` | Keeps business logic out of route handlers, uniformly, across all 11 modules | "Backend (`api/`)" top-of-section note |
| Column clearance is two auto-provisioned roles per datasource keyed by sensitivity level, not roles per column; `insightx-admin` holds full clearance | Per-column roles would mean thousands of Keycloak roles and oversized tokens; level-based roles need no cluster UI and reuse the existing dropdown. Finer groups can be added later as extra roles | Module 2 — PII / sensitivity governance |
| Column governance as two independent axes (`pii_flag`, `sensitivity_tag`), not one enum | A column can be confidential without being personal, and personal without being tagged yet | Module 2 — PII / sensitivity governance |
| Reciprocal Rank Fusion, not score calibration, to combine retrieval channels | Cosine similarity and `ts_rank_cd` aren't comparable numbers, but their ranks are | `NL_QUERY_PIPELINE.md` — Table retrieval |
| Domain checks receive filtered current-topic data context, separate from reaction/classifier history | Ambiguous subjects, refusals and incorrect answers must not become domain evidence; pending period questions remain unresolved | `NL_QUERY_PIPELINE.md` — Compact current-topic domain context |
| Review unproven context dependencies; preserve standalone requests and pending detail roots | Sharing an HR subject does not make a complete question dependent; a slot answer must retain its unresolved request | `NL_QUERY_PIPELINE.md` — Population topic switches and lookup-code repair |
| Reject invented annotated categorical codes before execution; complete schema dependencies within a bounded authorized context | Executable SQL can report a false zero or use an unapproved label-to-code alias; optional semantic review is not sufficient | `NL_QUERY_PIPELINE.md` — Population topic switches and lookup-code repair |
| Keep Oracle engine syntax independent of datasource casing and business policy | Generic lowercase/banking assumptions misdescribe uppercase HR schemas; observed distributions do not approve headcount/status defaults | `NL_QUERY_PIPELINE.md` — Oracle syntax versus datasource business context |
| Curated per-datasource dialect is stored and rendered separately from the generated domain-gate profile | An engine has syntax, a datasource has semantics; and a regenerated profile must never be able to overwrite reviewed business rules | `NL_QUERY_PIPELINE.md` — Per-datasource SQL dialect |
| The semantic critic receives the SAME datasource rules as the generator — the 6,000-character slice was removed on 2026-10-22 | A reviewer held to a different brief undoes correct work: it judged SQL against rules whose last 4,848 characters it had never seen | `NL_QUERY_PIPELINE.md` — Per-datasource SQL dialect |
| The dialect block and the query-rules block are separate prompt variables, never one name | They were both called `rules_block`; the later assignment silently discarded the whole curated dialect while `prompt_composition` kept reporting it as present | `NL_QUERY_PIPELINE.md` — Per-datasource SQL dialect |
| Prompt section ORDER is a configurable registry, and `legacy` runs the original template path rather than being reconstructed | Identical rule text obeyed 3/3 at the front of a block and 0/3 buried ~6,000 chars in; and a control arm rebuilt by hand could not be trusted to be byte-identical | `NL_QUERY_PIPELINE.md` — SQL prompt section order |
| DuckDB, not SQLite, for in-memory previous-result answering | SQLite's integer division (`5/2=2`) silently corrupts share/percentage answers | `NL_QUERY_PIPELINE.md` — Previous-result reuse |
| Fail-closed for SQL safety parsing, fail-open for the semantic critic — a deliberate per-layer choice, not a global policy | A parser gap becoming a bypass is unacceptable; a broken reviewer becoming an availability outage is also unacceptable — the two risks point opposite directions | `NL_QUERY_PIPELINE.md` — write protection / Semantic critic |
| PostgreSQL/pgvector discovery storage with an optional AGE projection; live joins use AGE Table/JOINS_ON labels | Keeps vector search and approval transactions in metadata Postgres; separate graph labels preserve the distinction between candidates and confirmed joins | Knowledge Graph — Current persistence |
| Alembic is the only migration system going forward; the legacy `.sql` directory is frozen, read-only baseline input | Two independently-numbered migration systems existing at once is a real hazard without this rule stated explicitly | Database migrations (above) |
| No row-level security — only datasource- and table-level ABAC | Explicit, acknowledged scope boundary, not an oversight discovered later | Module 10 — "What's not here (M10 gaps)" |
| Spark sessions use `.create()`, and each engine-to-dialect map names `delta_lakehouse` | `getOrCreate()` ignores the URL and would query another datasource's cluster; a missing map entry parses Spark SQL with the wrong grammar | `NL_QUERY_PIPELINE.md` — Delta Lakehouse engine |
| Socket.IO, not SSE, for chat | Streaming narrative plus a client-initiated cancel needs two-way messaging; an earlier SSE-based story was superseded | `NL_QUERY_PIPELINE.md` — Chat Sessions |
| An insight is a whole-conversation PDF report, versioned as a report — not a per-query snapshot | A per-turn "query_snapshot" kind was scoped out on user review; reports have no single chart/query to export per-version | Module 4 / Module 5 |
| A data question with he/him/his/she/her and history is forced to `follow_up`, never left `new_topic` | Labelled new_topic it got no history, so SQL generation filled "he" with an example employee code copied from a column annotation | `NL_QUERY_PIPELINE.md` — Personal pronoun with history forces `follow_up` (2026-11-02) |
| Intent `relation` taxonomy collapsed from 5 values to 3 in schema v6 | Downstream (`context_policy`) only ever consumed 3 distinguishable behaviors; the other 2 were pure escalation cost for zero behavioral difference | `NL_QUERY_PIPELINE.md` — Intent classification |
| An early domain refusal requires a profile matching the current full annotated inventory | A twelve-description fallback omitted employee data and diverted a valid follow-up to chat before retrieval | `NL_QUERY_PIPELINE.md` — Profile persistence and coverage repair |
| Resolve current-topic record references before accepting an early domain refusal | A full profile still summarizes subjects; Granite refused a blood-group correction before the person could be resolved | `NL_QUERY_PIPELINE.md` — Live follow-up repair and replay |
| Credentials AES-256-GCM encrypted, API keys SHA-256 hashed — two different primitives, deliberately | Credentials must be recovered in plaintext at connection time; API keys only ever need comparison, never recovery | Module 9 / Module 11 — API keys / Backend credential security |
| Per-resource Keycloak roles (`feat:`/`table:`) auto-provisioned by live schema introspection, never hand-created | Hand-provisioning one role per table doesn't scale; the live schema is already the source of truth for what roles should exist | Backend — Authorization |
| One connection pool per `datasource_id`, invalidated explicitly at the exact mutation point rather than TTL'd | A stale pool silently keeps serving the OLD database after a connection repoint; explicit invalidation is the only way to guarantee freshness | Module 1 — Connection update |
| Pipeline stages get their own model choice through one registry and one factory argument (`llm_stages.py`, `get_chat(model_stage=)`), stored unmapped | Stages had borrowed a slot or read `.env`, invisible to admins; an unset choice must reproduce the old call exactly, and an unmigrated DB must not break every LLM call | Module 9 — Per-stage models |
| Embedding model is not switchable to cloud, even though SQL/narrative/annotation generation are | Swapping the embed producer invalidates every stored vector (`vector(1024)` is model-specific); a hardcoded allow-list plus backend re-validation prevent an admin from silently corrupting the index | Module 9 — Data model |
| Public share resolution lives in its own module (`public_share/`), not more routes on `insights/router.py` | Every route in that module is unauthenticated; isolating them keeps the blast radius of "forgot one `Depends`" obvious rather than hinging on one missed decorator | Module 6 — Share & embed |
| `OTEL_TRACES_ENABLED=false` drops the exporter but keeps the TracerProvider/sampler recording | Spans must stay recording so timestamps survive — the per-stage latency histograms are derived from them; an `ALWAYS_OFF` sampler would silently kill those metrics too | Observability |
| Discovery approval accepts `verified` and `approved`; candidate status and relationship insert share a Postgres transaction | Retries converge; the earlier Neo4j/Postgres split-brain is eliminated for authoritative rows, while AGE remains a derived cache | Knowledge Graph — Current persistence and historical approve incident |
| Langfuse runs on a PRIVATE OTel TracerProvider, separate from the app's OTel stack | Without one, the SDK becomes the global provider or attaches to ours — either way prompt text would reach Tempo, whose spans carry structure only | Langfuse tracing |
| One Langfuse handler per graph run; `get_chat` adds a handler only OUTSIDE a run | LangGraph already propagates run callbacks into every model call — a second, factory-level handler would record each call twice | Langfuse tracing; `NL_QUERY_PIPELINE.md` — Langfuse tracing |
| Langfuse retention is a nightly API cleanup + MinIO lifecycle, not the project setting | Project-level retention is an Enterprise feature when self-hosting; without a licence data is kept forever | Langfuse tracing |
| The prompt archive writes as an append-only user, never `elastic` | A credential that only appends to one data stream cannot leak or destroy the archive (or anything else on the cluster) if the backend's `.env` leaks | Elasticsearch prompt archive |
| Schema exploration selects tables with the chat pipeline's own LLM re-ranker before rendering, not by fused rank alone | On a multi-topic question one topic's tables took every full block; the shared re-ranker reads the annotation cards and promotes the rest, failing open to the fused order | `docs/schema_exploration/SCHEMA_EXPLORATION.md` §1.2 |
| Schema exploration prose is checked sentence by sentence against what the caller may see | Structured facts were rebuilt from the catalog, but summaries reached chat and PDFs unchecked, and extended annotations can name any object | `docs/schema_exploration/SCHEMA_EXPLORATION.md` — §1.3 |
| A join path keeps every relationship of a table pair; a composite key is one join, different relationships are alternatives | A first-edge-per-pair index showed the category join for a division question and half of a two-column key | `docs/schema_exploration/SCHEMA_EXPLORATION.md` — §1.3 |
| Schema exploration retries a timed-out reasoning call once at `low` effort, keeping `medium` first | Measured p90 50 s, max 106 s at `medium` vs max 14 s at `low`; `low` has no answer-quality measurement, so it recovers answers that would be lost and does not replace working ones | `docs/schema_exploration/SCHEMA_EXPLORATION.md` §1.4 |
| A call label is CLAIMED per LangChain run id, not marked "used" | Langfuse and the prompt archive handle the same call concurrently; a used-flag let whichever ran second lose the label, while per-run claiming still stops it leaking to the next call | Elasticsearch prompt archive; `NL_QUERY_PIPELINE.md` — Langfuse tracing |

---

## Frontend (`web/`)

**Stack:** Next.js 16 (App Router) · React 19 · TypeScript 5 · Tailwind CSS 4 · Redux Toolkit

**Important:** This is Next.js 16, which has breaking changes from earlier versions. Read `node_modules/next/dist/docs/` before writing any Next.js-specific code. This is a hard rule from `web/AGENTS.md`.

**Dev startup (2026-10-13):** The repository root has a `yarn.lock` while the app has `web/package-lock.json`. Next 16 inferred the parent as Turbopack's root and also emitted React Client Manifest missing-module errors on `/` and `/insight`. `web/next.config.ts` now pins `turbopack.root` to `web/`, removing the root warning. The manifest errors persisted until the generated `web/.next` cache was regenerated; the old cache was archived under ignored `web/node_modules/.cache/`. After that, both routes returned HTTP 200 and `npm run build` passed. The repository-wide lint command still reports existing React hook errors in unrelated components.

**Context/schema merge repair (2026-11-02):** `insight/page.tsx` keeps request-interpretation notes and feedback from `feat/context-refinement` alongside `main`'s schema cards, glossary mentions, conversation-scoped socket events and missing-answer REST recovery. Interpretation events use the same conversation filter as other events. Completed/cancelled messages read write-through refs before deferred React updates; schema turns remain schema cards after live completion and reload. Datasource errors use `ErrorNotice` while retrying only failed requests, preserving unsaved annotations. Backend merge boundaries retain datasource-scoped clearance in both chat and schema exploration, and explicit exploration reranker purposes bypass the SQL stage override while ordinary SQL keeps it. The no-op `0034_merge_context_schema` joins both migration heads without changing deployed parents; no migration was run. Verification: production build and TypeScript passed; eight in-memory frontend handler/recovery checks passed. Targeted lint has the same existing hook/unused-variable findings as both parents. The relevant backend suites passed 433 tests across the final targeted runs (mocked models/metadata, not a live accuracy benchmark). See `api/alembic/README.md` for deployment boundaries.

**Chip editor and development overlay (2026-10-28):** Stored annotation synonyms may contain duplicate values even though `ChipInput` rejects duplicates typed by the user. Rendering each stored value as `key={chip}` then raises React's duplicate-key warning. `ChipInput` now trims and deduplicates displayed values case-insensitively, retaining the first label; editing emits the normalized list. A Next.js 16.2.7 development code-frame panic pointed into a box-drawing JSX comment adjacent to `StructuredAnnotationEditor`'s classification section (`end byte index ... is not a char boundary`). The decorative section comments in that component were changed to plain ASCII. Targeted ESLint, TypeScript and the Turbopack production build passed; the exact development-overlay panic has not been replayed after the edit.

**Key patterns:**

- All routes live under `web/app/` (App Router — not Pages Router) in a flat layout — no route groups. `web/app/layout.tsx` wraps everything in `Providers` (Redux → **AuthProvider** → toasts) and `AppShell` (Sidebar + Topbar), including the M6 public routes `/share/{token}` and `/embed/{token}`.
- **Public-path bypass** for those two routes: `AuthProvider` and `AppShell` each call `usePathname()` and short-circuit when the path starts with a prefix in `PUBLIC_PATH_PREFIXES` (`lib/utils/public-paths.ts` — one edit point to add another public path). AuthProvider skips its `/api/auth/me` check AND does not install its context — any accidental `useAuth()` call from a public page therefore throws, which is the correct fail-loud posture. AppShell renders bare children (no sidebar / topbar / drawers).
- **Rules for anything added under a public prefix**: must not call `useAuth()`; must not use `get`/`post` from `fetch.utils.ts` (they wrap `authFetch`, which redirects on 401 — use `lib/utils/public-fetch.utils.ts`); must not use `toast.*` (the ToastContainer is mounted but a dead-link viewer needs a full-page explanation, not a transient toast). Do NOT widen `PUBLIC_PATH_PREFIXES` to a prefix that also covers authenticated routes — it's the single decision that turns off auth redirects for a URL.
- **Page-level access (`feat:{feature}:view`).** `AppShell` wraps every authenticated page in `RouteGuard` (`app/component/auth/RouteGuard.tsx`). If the URL belongs to a feature the user lacks the view role for, the guard **replaces** the page with a "no access" panel, so the page never mounts and fires no fetches. The route → feature map is derived from `NAV` (`lib/dummy-data.ts`) in `lib/utils/route-access.utils.ts`, and the Sidebar filters its nav with the same helper, so the nav and the guard can't disagree. `/` sends the user to their first allowed page (`landingPath()`) instead of hard-coding `/insight`. To gate a new page, give its `NAV` entry a `feature`. Page-specific chrome (Sidebar chat history, Topbar "New chat") must key off `accessiblePage()`, not the raw pathname, or it leaks around the no-access panel. This is UX only. The backend checks `feat:*:view` on just three datasource routes (`require_role("feat:datasource:view")` in `datasources/router.py`); chat, insights, glossary and the rest accept any signed-in user.
- **URL config** — every backend endpoint string lives in `web/config/url.config.ts`. Never hardcode a host or read `process.env` for an API URL anywhere else. Only `NEXT_PUBLIC_BASE_URL` is required.
- **Theme config — the same rule, for colour.** `web/app/globals.css` is the single source of truth for every colour in the product and is the only file allowed to contain a literal one. It declares five seeds — four brand blues (`--brand-primary #2062AF`, `--brand-sky #599CEB`, `--brand-soft #DBE3F2`, `--brand-navy #002654`) plus a gray anchor (`--gray-ink #1C2637`) — and derives everything else from them with `color-mix(in oklab, …)`: a 10-step gray ramp, a 10-step blue ramp, then surfaces, borders, text, focus rings, gradients, shadows, scrims, chart series and hover/press states. Changing those five hexes re-themes the whole app.
  - **The design rule, and it is load-bearing: the interface is GRAY; blue is spent only where it means something** — primary action, active nav, link, focus ring, selected row, brand mark, chart series #1. Page, cards, hairlines, table rules, body copy and labels are all neutral cool gray. If a new surface "needs" to be blue, the answer is almost always gray. Hover states are a neutral lift (`--border-strong` + shadow); blue is reserved for state that persists. The only non-blue/gray hues are status (green/amber/red), which are functional, plus `--slate` as the neutral 4th categorical pill (it replaced a purple).
  - Three layers, each reading only the one above: **globals.css** (theme tokens: `--gray-*`, `--blue-*`, `--tone-*`, `--status-*`, `--chart-*`) → **design.css** (semantic aliases: `--accent`, `--surface`, `--text`, `--danger`, `--c1`…`--c7`) → **components** (`var(--accent)`).
  - Components must name the SEMANTIC alias, never a brand seed and never a hex/oklch/rgba literal — not in a `style={{}}` prop, not in a `var(--x, #fallback)` fallback. Adding a colour means adding a token in `globals.css`, aliasing it in `design.css`, then using the alias. Audit with `grep -rnE "#[0-9a-fA-F]{3,6}\b|oklch\(|rgba?\([0-9]" web/app web/lib` — it should only ever hit `globals.css` and the documented SSR snapshot below.
  - **The one deliberate exception:** `component/visualization/theme.ts`'s `FALLBACK` map. Canvas cannot read CSS variables, so charts resolve tokens at runtime via `resolveThemeColors()` (a probe element + 1×1 canvas that normalises `oklch`/`color-mix` to `rgb()`); `FALLBACK` is a flattened snapshot used only for the SSR/first-paint frame, overwritten on mount. Refresh it if you change a brand seed — a stale entry costs one frame, never a permanently off-brand chart.
  - Tailwind utilities (`bg-brand`, `text-ink`, `border-line`, …) come from the `@theme inline` bridge at the bottom of `globals.css` and resolve to the same tokens, so class-based and CSS-based styling can't drift apart.
- **HTTP layer** — all API calls go through `web/lib/utils/fetch.utils.ts` (`get`, `post`, `put`, `del`, `patch`). It wraps `authFetch` from `web/lib/utils/auth-fetch.utils.ts`, which adds `credentials: 'include'` (sends the HttpOnly `insightx_session` cookie) and redirects to `/api/auth/login` on 401 via the loop-guarded `redirectToLogin()` (see the Auth section).
- **One fetcher per SWR key — this is a correctness rule, not style.** SWR
  caches by the SERIALIZED KEY ALONE; the fetcher is not part of cache
  identity. Two components subscribing to the same URL with different fetchers
  therefore FIGHT over one entry, and whichever fetched last decides the shape
  the other reads. This shipped as a real crash: `/datasource` unwrapped the
  `{data, count}` envelope while `/insight` and the glossary modal did not, so
  navigating insight → datasource handed the page an object where it expected
  an array and `datasources.find(...)` threw, taking down the whole page (note
  `.length` on an object is `undefined`, so the list silently rendered nothing
  rather than erroring — only `.find()` actually required an array). Any
  endpoint read from more than one component gets a shared hook that owns the
  key AND the fetcher — see `web/lib/hooks/useDatasources.ts`.
- **"Show more" pagination grows a LIMIT, not an offset — and the URL helper for it needs a
  matcher, not a bare `mutate(url)`.** The sidebar's chat-history and saved-insights lists both
  used to hard-truncate at a fixed page size with no way to reach anything past it (once a chat
  history has 20+ conversations, older ones become permanently unreachable). `Sidebar.tsx` now
  keeps a `historyLimit`/`savedLimit` in component state, grown by a plain-text "Show more"
  control, and re-requests the SAME endpoint with a bigger limit each time — never an
  offset-paged second page. This matters specifically for conversations: they sort by
  `updated_at DESC` and every new message reorders them, so offset paging over an unstable order
  silently duplicates some rows and skips others; re-requesting a longer prefix from the top is
  self-consistent. Because `getConversations` therefore became a function of `limit` instead of a
  bare constant URL, every `mutate(getConversations)` call site had to change too — a literal
  key only invalidates that one exact limit, silently missing whatever limit the sidebar has
  since grown to. `matchesConversationsList` (a `startsWith` predicate, same shape as the
  pre-existing `matchesInsightsList`) is the fix: `mutate(matchesConversationsList)` invalidates
  every limit variant of that key. `keepPreviousData: true` on both SWR hooks avoids the list
  blanking to its empty state on every "Show more" click, since SWR clears `data` on any key
  change by default. The conversations endpoint returns a bare array with no total, so the
  sidebar asks for `limit + 1` and treats "got the extra row" as "there's more" rather than
  guessing from `length === limit` (which offers a dead-end "Show more" whenever the true count
  lands exactly on a page boundary); saved insights DOES return a total, so that one compares
  against it directly.
- **A popover/mention-picker's own trigger button must `stopPropagation()` on its toggle click,
  and the outside-click listener must be on `"click"`, not `"mousedown"`.** `mousedown` fires
  BEFORE the trigger's own `click`, so opening a popover and then clicking the same button to
  close it ran: `mousedown` → the listener's `onClose()` (state false) → `click` → the toggle
  reads `false` → `true` — the popover closed and instantly reopened, and the trigger could never
  dismiss its own popover. Both `DownloadOrSharePopup.tsx` and `GlossaryMentionPicker.tsx` had
  this; fixed by switching their listener to `"click"` and adding `e.stopPropagation()` on each
  trigger button (chart/table download popups, the "@" glossary picker), so the trigger's own
  click never reaches the document-level listener at all while every other outside click still
  closes it normally.
- **A response for a slow, superseded async request must be dropped, not applied — a null check
  alone isn't enough.** `insight/page.tsx::loadConversation` used to apply whatever
  `triggerLoadConversation`/`triggerLoadDatasources` resolved to unconditionally; both are keyed
  on constant `useSWRMutation` strings, so nothing dedupes or cancels per-conversation. Clicking
  conversation A (slow) then B (fast) let A's response land last and overwrite B's
  `messages`/`datasource`/`conversationId` — the URL and sidebar said B while the transcript was
  A, and the next message posted into A. Fixed with a monotonic `loadSeqRef`: claim a sequence
  number on entry, drop the response if the ref no longer matches by the time it resolves. The
  same shape of bug hit the socket handlers that build the final assistant message from
  `pendingTurn`/`streamingNarrative` — those are read from the closure captured at the last
  COMMITTED render, which goes stale when two socket events (e.g. `narrative` + `done`) arrive in
  the same batched React task, which is routine on the HTTP long-polling fallback transport.
  The handlers read `pendingTurnRef`/`streamingNarrativeRef` instead — and **those refs are
  written synchronously by the `setPendingTurn`/`setStreamingNarrative` wrappers, never copied
  from state in a `useEffect`.** The `useEffect` version shipped first and was itself the bug: a
  passive effect runs only after React commits and paints, so a `done` arriving within a frame of
  the events before it still read the old copy. On `@schema-exploration` turns (whose
  `schema_exploration`, `narrative` and `done` leave the server milliseconds apart) it rendered an
  empty "0 rows · 0.00s" card that a page refresh then fixed; a headless-Chrome harness reproduced
  it 20/20 on both transports and 0/20 with the write-through setters. The raw `useState` setters
  are named `set…State` and must not be called directly. **Read those refs in the handler body,
  never inside a `setMessages(m => …)` updater:** React may run an updater later, during render,
  after the same handler's `setPendingTurn(null)` has emptied the ref. `onDone` did that after the
  write-through change, so every field read as missing and every SQL turn showed an empty
  "0 rows · 0.00s" card until a refresh (40/40 in headless Chrome against the real page at every
  event spacing, 0/40 once the turn was captured first, 2026-11-01). `onDone` additionally falls back to
  reading the persisted message by `message_id` whenever the turn's ANSWER (narrative or
  schema-exploration payload) never reached the tab — every non-error turn ends with one, so its
  absence means lost events. It used to fire only when *nothing* arrived, and one stray event (an
  empty `result`) left an empty "0 rows · 0.00s" card that a refresh fixed. Reconnect
  reconciliation matches the turn by its `start` user-message id, not by question text — a Retry
  re-sends identical text, and the text match returned the earlier ask's old reply.
  `pendingTurnRef`/`streamingNarrativeRef` fix it the same way a functional `setState(prev => ...)`
  would for state — read a ref instead of a value closed over at render time. **The refs are
  WRITE-THROUGH (2026-11-02):** `setPendingTurn`/`setStreamingNarrative` are wrappers that write
  the ref and the state in one call. They used to be synced in a `useEffect`, which runs only after
  React commits and paints, so a `done` arriving in the next task (a result-cache hit replays
  `narrative` + `done` back-to-back) still read the ref without the narrative: the streamed text
  showed, then the final bubble replaced it with an empty one until a reload. Never call the raw
  `set…State` setters. `onDone` also falls back to the streamed text when no `narrative` arrived.
  **Corollary: snapshot the refs into locals at the top of a handler, never read them inside a
  functional updater.** React runs `setMessages((m) => …)` during the next render, after the
  handler's own `setPendingTurn(null)` has already cleared the write-through ref; the first version
  of this fix read the ref inside that updater and the finished card lost its SQL, rows and chart.
- **Search inputs need a debounce AND a response-sequencing guard — a null/empty check on the
  query string is not enough.** `/datasource`'s table search fired one request per keystroke with
  neither, so typing a 7-character term issued 7 concurrent queries against the target database's
  `information_schema`/`ALL_OBJECTS`, and whichever response landed last won — a stale response
  for an earlier, shorter prefix could overwrite the grid after the user had already typed
  further. Fixed with a 300ms `setTimeout` debounce plus a `searchSeqRef` sequence counter (same
  pattern as the conversation-load guard above): only the response matching the CURRENT sequence
  number is applied, and only that response may clear the loading spinner. The same page's search
  pagination was also being silently hidden — `!searchResults && totalPages > 1` is falsy for ANY
  non-null search result (an empty array is still truthy), so a search matching more than one
  page of tables rendered only the first `PAGE_SIZE` with no way to reach the rest despite the
  results header correctly reporting the true total.
- **Drill-down / tab state belongs in the URL, not `useState`.** `/insight`
  (`?chat=`, `?insight=`), `/datasource` (`?ds=`, `?table=`, `?tab=`, `?sub=`),
  `/developers` and `/users` (`?tab=`) all derive their view from search params
  rather than mirroring them into state, so refresh and Back/Forward behave and
  any view is linkable. Derive, don't mirror — an effect copying the param into
  state creates a window where the URL and the view disagree. Entering a level
  uses `router.push`; flipping a tab uses `router.replace` (pushing would make
  Back walk every tab you glanced at) — **except `/datasource`**, which drives
  its `?ds=`/`?table=`/`?tab=`/`?sub=` params with `window.history.pushState`/
  `replaceState` directly instead of `next/navigation`'s router. Next.js 16's
  RSC fetch for a router-issued navigation has no internal abort/timeout, so a
  stalled same-origin fetch there could hang indefinitely and, because it can
  starve the browser's small per-origin HTTP/1.1 connection pool, take the
  whole page down with it — this is what caused a real production "frozen
  tab" bug switching between the Tables/Schema Discovery/Schema Drift tabs.
  `window.history` changes the URL with no RSC round trip;
  `useSearchParams()`/`usePathname()` stay reactive to it either way. Don't
  "fix" `/datasource` back to `router.push`/`router.replace` without solving
  that underlying gap first. `useSearchParams()` needs a Suspense boundary,
  which is why these pages are split into an inner component plus a wrapper
  default export.
- **Every modal goes through `component/modal/Modal.tsx`** (or, for an existing
  hand-built `.overlay`/`.modal`, its `ModalPortal` wrapper). Two real bugs
  explain why: (1) `.page-inner.fade-up` keeps `transform: translateY(0)`
  after its animation (fill-mode `both`), and a transformed ancestor becomes
  the containing block for `position: fixed` — an un-portalled overlay
  rendered inside a page was positioned against the PAGE box and appeared in
  one part of the page only (`ConnectionModal`, `ShareModal`); (2) `.modal`
  caps its height, and without `flex: 1; min-height: 0` on `.modal-body` a
  tall form pushed the footer's Save/Cancel out of reach. `Modal` portals to
  `document.body`, ref-counts a body scroll lock, closes on Escape (not while a
  `ConfirmModal` is open), traps focus, closes on the backdrop only when the
  press AND release both land on it (dragging a text selection out no longer
  closes the dialog), and asks "Discard changes?" when `dirty`. Forms never
  expand inline under a list — the Query Rules editor, the lookup-table
  declaration and row annotations are all `Modal`s.
- **`app/error.tsx`** is the app-wide error boundary (Next 16: the recovery
  prop is `unstable_retry`, NOT the `reset` of Next 13-15 — `reset` only
  re-renders, `unstable_retry` re-fetches). It does not cover `app/layout.tsx`
  itself; that would need `global-error.tsx`, deliberately not added.
- **Data fetching is SWR-only.** Every wired page (`datasource`, `glossary`, `insight`, sidebar conversation/insight lists) uses `useSWR`/`useSWRMutation` exclusively — there is no separate "getter/fetcher" abstraction layer beyond `fetch.utils.ts`. When adding a new module's frontend, follow this same pattern: add URLs to `url.config.ts`, call `get`/`post`/`del` as the SWR fetcher, don't write a bespoke `useEffect` fetch.
- **Redux Toolkit is present but effectively unused for product state.** `lib/redux/store.ts` only registers the leftover demo `counterSlice`, and `useAppSelector`/`useAppDispatch` appear nowhere outside `component/dev/ReduxTest.tsx`. Real app state lives in React Context (auth — `AuthProvider.tsx`), SWR caches (almost everything else), or local `useState`/`useRef` (chat state in `insight/page.tsx`). Don't reach for Redux for a new feature unless explicitly asked — it isn't the established pattern despite being in `package.json`.
- **TypeScript types** live in `web/lib/types/interface/features/` (e.g. `datasource.interface.ts`, `auth.interface.ts`, `annotation.interface.ts`, `glossary.interface.ts`, `chat.interface.ts`, `insight.interface.ts`, `artifact.interface.ts`, `visualization.interface.ts`). These mirror the backend Pydantic models — keep them in sync when changing schemas. (NL-query response types are the one exception — they're currently inlined in `insight/page.tsx` rather than a dedicated interface file.) "Mirror" means nullability too, not just field names/shapes: `DatasourceResponse.default_schema` was typed as a bare `string` while the backend column is `nullable=True` and the Pydantic response model declares `Optional[str] = None` — the create-PAYLOAD interface correctly keeps it required (the backend does too, `min_length=1`), but the RESPONSE interface didn't. That let call sites pass it into URL builders unguarded, producing `?schema_name=null`, an empty state literally reading "No objects in null", and a drift-tab `localStorage` key ending in `.null`.
- **Engine metadata** (`web/config/engines.ts`) is mirrored in `api/app/config/engines_config.py` — update **both** when adding a new engine.
- **Wired pages versus remaining placeholders (verified 2026-10-14):**
  `dashboard/page.tsx` is still a static empty-state. `users/page.tsx` has an
  admin-only Keycloak Directory and persisted Access log; it does not assign
  roles. `developers/page.tsx` manages real API keys. Settings and Notifications
  in `component/modal/Modals.tsx` use live SWR data and mutation flows. The earlier
  description of all four as mocks is superseded by M7/M9/M10/M11 below.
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

Mounted modules today: `auth`, `datasources`, `annotations`, `nl_query` (+ `agent/`
LangGraph subpackage), `chat`, `insights`, `artifacts`, `public_share`, `glossary`,
`model_config`, `knowledge_graph`, `notifications` (including activity log),
`users` and `external_api` (including admin API keys). Verify mounts in `main.py`.

**Transaction ownership:** ordinary services flush changes without committing.
`api/app/db/session.py::get_db` commits after a successful route and rolls back
on exception; some routers explicitly commit before registering dependent work.
Socket pipelines, background tasks and the standalone MCP adapter own their own
sessions and commits. Read the actual caller before assuming an explicit router
`commit()` exists. This clarifies the older shorthand "only routers commit".

**Authentication:** `get_current_user()` in `api/app/core/security.py` resolves the caller from the `insightx_session` HttpOnly cookie → server-side session → access token (BFF flow, via `session_access_token()`) or an `Authorization: Bearer` header (service-to-service), verifying the JWT against Keycloak's JWKS (cached ~1h, 300s clock leeway, forces one refresh on an unrecognized `kid`). When `KEYCLOAK_URL` is empty it returns a hardcoded dev user so all endpoints work locally without Keycloak.

**Authorization:** two layers, both in `api/app/core/guards.py`. `insightx-admin` (realm role) bypasses both.

- `require_role(role)` — coarse, all-or-nothing dependency factory for a single named client role (e.g. `Depends(require_role("feat:datasource:create"))`). 403s the whole request if the caller lacks it.
- `get_allowed_datasources(current_user)` / `get_allowed_tables(current_user, ds_id)` — fine-grained, derive the _set_ of resource names a user may see from `feat:{datasource_name}:read` / `table:{table_name}:read` client roles, and are threaded into service-layer functions to filter results (list datasources, chat/insight queries) rather than reject the request outright. `None` return means "unrestricted" (the admin-bypass sentinel) — an empty set would incorrectly mean "no access to anything." **This is the app's only ABAC-like mechanism, and it's datasource/table-level only** — there is no row-level or column-level enforcement (see PII/sensitivity note under Module 2).

  `get_allowed_datasources` scoping was extended, using this exact same mechanism (no new role,
  no new code path — just the check `list_datasources` already applied), to three route groups
  that previously gated only on the coarse `api:datasource:read` role and let any holder of it
  reach a datasource they had no `feat:{name}:read` grant for: the four
  `/api/v1/knowledge-graph/{ds_id}/*` routes, `/api/v1/datasources/{id}/{schema,tables,search}`,
  and the six schema-scoped `/api/v1/annotations/{ds_id}/{schema}/*` routes (`/relationships` and
  its children, `/detect-deviations`, `/reconcile`, `/drift-summary`). See each module's own
  section for the specific blast radius each gap had. `annotations/router.py` gained a sibling
  helper, `_require_datasource_access`, alongside the existing table-level
  `_require_table_access` — use the datasource-level one for any route with no single
  `table_name` to check against.

These per-resource roles aren't hand-provisioned in Keycloak — `api/app/core/keycloak_roles.py` derives and syncs them automatically by live-introspecting each registered datasource's `default_schema` (not gated on M2 annotations). It runs on every backend startup (`main.py`'s `lifespan()`), right after a new datasource is created, and via `api/scripts/publish_keycloak_roles.py` for a manual dry-run/apply. It authenticates to Keycloak's Admin REST API with a separate realm-admin service account (`settings.keycloak_admin_*`), not the InsightX client's own OAuth credentials.

New modules that need mutation-gating but don't have a role provisioned yet (e.g. glossary, and annotations' `/generate` endpoint which requires `feat:annotation:generate` — also not auto-provisioned) currently fall back to plain `Depends(get_current_user)` for writes, or require manually creating the role in Keycloak. **The column-clearance roles are NOT in that category (2026-11-01):** `keycloak_roles.py` creates `{datasource_name}:column:confidential:read` and `{datasource_name}:column:restricted:read` for every datasource, at startup and on datasource creation, and deletes them with the datasource. See Module 2 — PII / sensitivity governance.

**Credential security:** credentials are encrypted with AES-256-GCM in
`credential_encryptor.py` before storage, and decrypted server-side for connection
tests and runtime target connections. The stored format is `iv:tag:ciphertext`
(all hex); connection testing is not the only runtime consumer.

**Startup:** `redirect_slashes=False` is set on the FastAPI app — trailing-slash mismatches return 404 instead of 307. Routes that must accept both forms register dual-path decorators (`""` and `"/"`).

---

## Auth — BFF Authorization Code + PKCE Flow

The backend drives the full OAuth dance so JavaScript never touches raw tokens.

**Endpoints** (mounted at `/api/auth`, no version prefix):

| Method | Path        | Purpose                                                               |
| ------ | ----------- | --------------------------------------------------------------------- |
| GET    | `/login`    | Redirect browser to Keycloak (generates state + PKCE S256 cookies)    |
| GET    | `/callback` | Exchange code + PKCE verifier; store tokens server-side, set session cookie |
| GET    | `/me`       | Return caller identity from the session's tokens                      |
| POST   | `/refresh`  | Rotate the session's tokens using its stored refresh_token            |
| GET    | `/logout`   | Revoke Keycloak session, delete server session, clear cookies, redirect to `/login` |

Key files: `api/app/modules/auth/router.py`, `api/app/core/session_store.py`, `api/app/core/security.py`, `api/app/core/guards.py`, `api/app/core/config.py`, `web/app/component/auth/AuthProvider.tsx`, `web/lib/utils/auth-fetch.utils.ts`.

**Tokens live server-side, never in cookies.** The browser holds exactly one auth cookie,
`insightx_session` — an opaque 43-char id. The Keycloak access/refresh/id tokens are stored
AES-256-GCM-encrypted (same `credential_encryptor` + key as datasource credentials) in the
`auth_sessions` table (Alembic `0020_auth_sessions` — originally written as `0014_auth_sessions`,
rebased onto the tip of the `0014_chat_message_route_relation`→`0019_orbhrm_value_grounding` chain
after both claimed `0013` as their parent and produced two Alembic heads), keyed by the SHA-256 of the cookie value so
a leaked row can't be replayed. All reads/writes go through `app/core/session_store.py`.
_Why:_ the original design put the raw tokens in cookies, and a Keycloak access token lists every
client role the user holds. Table access is granted with one client role **per table**
(`{datasource}:table:{table}:read`), so a user granted a schema's worth of tables (a "dba" user)
carries a token well over the browser's 4096-byte per-cookie limit, and browsers **silently
discard** an oversized `Set-Cookie`. `/me` then never saw an access token and 401'd, `/login`
bounced through Keycloak's still-live SSO session without showing a form, and the tab looped
forever. `insightx-admin` (a realm role, few client roles) never hit it, which is why it looked
user-specific. **Do not move tokens back into cookies, and do not add anything
role-count-dependent to a cookie.**

Two rules that keep this from regressing:

1. **A session-store failure is a 503, never a 401.** The frontend answers 401 by redirecting to
   Keycloak, which answers straight back, so reporting "DB unreachable" as "not authenticated"
   recreates the loop. `session_store` raises `SessionStoreUnavailable`; `security.py` and the
   auth router map it to 503.
2. **Every automatic redirect to login goes through `redirectToLogin()`**
   (`web/lib/utils/auth-fetch.utils.ts`). It records redirects in `sessionStorage` and refuses a
   third within 60 s, and `AuthProvider` then shows "Sign-in could not be completed" with
   Try again / Sign out buttons instead of looping. Never write
   `window.location.href = getAuthLogin` directly for an automatic redirect. User-initiated
   ones call `resetLoginRedirectGuard()` first.

Existing browsers holding the old `access_token`/`id_token`/`refresh_token` cookies re-authenticate
once, silently, after deploy; `/callback`, a failed `/refresh`, and `/logout` delete those legacy
cookies. `/callback` also sweeps expired `auth_sessions` rows (there's no scheduler in the repo).

**Dev mode:** set `KEYCLOAK_URL=` (empty) — `/login` skips Keycloak and sets a placeholder cookie; `/me` returns a hardcoded dev identity; `require_role` passes all requests through.

**Cookie path scoping:** `oauth_state` and `pkce_verifier` are scoped to `path="/api/auth"` so they are not sent with every API request — only to `/api/auth/callback` where they are needed.

**Keycloak registration requirement:** `REDIRECT_URI` must be added to the Keycloak client's valid Redirect URIs. Default dev value: `http://localhost:8091/api/auth/callback`.

**`GET /me` verifies the access token before trusting anything in it — it used to be a bare
base64 payload decode with no signature/expiry/issuer check.** That meant an EXPIRED session
still reported itself as live (so a stale-but-valid-looking identity stuck around while every
real API call 401'd, since nothing ever triggered a refresh or re-login), and `roles` — which
gates admin-only UI — came from a payload anyone could hand-craft. `/me` now calls the same
`_verify_token` (JWKS-backed, `api/app/core/security.py`) every other authenticated request goes
through, on the session's access token, BEFORE reading `realm_access`/`resource_access`/
`tenant_id` from it. The `id_token` is still decoded unverified afterward, but only for cosmetic
display claims (`name`/`email`/`given_name`) — never trusted until the access token has already
proven the session is genuine. Response shape and the dev-mode branch (`KEYCLOAK_URL` empty) are
both unchanged. Because this means an ordinary token expiry now surfaces as a real 401 from `/me`
on page load, `AuthProvider.tsx` was extended to attempt the existing silent refresh (shared with
`auth-fetch.utils.ts` via its now-exported `refreshAccessToken()`, which de-dupes concurrent
refresh calls into one) before redirecting to `/login` — so hardening `/me` costs no extra
Keycloak round-trips for a normal, still-refreshable session.

**`POST /refresh` returns its failure as a `JSONResponse` it clears cookies onto, not a `raise
HTTPException` after clearing them separately.** FastAPI only merges an injected `Response`
parameter's accumulated headers into the reply on the RETURN path — raising `HTTPException`
discards that object and builds a fresh one, so the `Set-Cookie` deletions never reached the
browser and the client kept replaying a dead session. `_refresh_failure()` builds that 401
response (with `_clear_auth_cookies` applied) and also backs the "no session" and "session ended"
cases. A failed refresh deletes the `auth_sessions` row too, **unless** the stored refresh token
changed while the call was in flight. That means another tab won the refresh race, so it reports
success rather than signing every tab out.

**User directory (`GET /api/v1/users`, admin-only).** Backs the Users page's
Directory tab by listing realm users through Keycloak's Admin REST API, reusing
`_get_admin_token()` from `api/app/core/keycloak_roles.py` so there is exactly
one place that knows how this app authenticates to that API. There is **no
`users` table** — Keycloak is the source of truth for identity, and mirroring
it into Postgres would go stale the moment someone is added or disabled there.
Deliberately READ-ONLY (no create/disable/role-assign — those stay in
Keycloak's console, which has the audit trail and permission model for them).
Always returns HTTP 200: an absent or unreachable Keycloak comes back as
`directory_available: false` with a reason, so the page explains itself instead
of showing an empty table that reads as "no users exist".

**M10 gaps:** no application SAML flow, local password/MFA implementation,
row-level filtering or permission-matrix editor. Role assignment remains in
Keycloak. The Users page is a read-only directory/access-log UI; external API-key
management exists separately under M11. Login/logout/callback activity is
persisted through M7, so the earlier "no auth audit log" status is superseded.
`auth/router.py` uses the module logger without logging raw OAuth codes or
reflecting Keycloak's raw error body to the client.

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
| POST   | `/{id}/connection-preview` | Dry-run a connection change; reports annotation overlap   |
| PUT    | `/{id}/connection`         | Repoint at a different database, keeping annotations      |
| PATCH  | `/{id}/deactivate`         | Soft-deactivate (`is_active=false`) without deleting      |
| DELETE | `/{id}`                    | Permanently delete a datasource + cascade its annotations |

The frontend is a single consolidated page at `web/app/datasource/page.tsx` using SWR.

### Connection update — repointing a datasource (test → live cutover)

`PUT /{id}/connection` changes a saved datasource's engine/host/port/database/schema/credentials **in place**. Before this existed, the only way to repoint was DELETE + re-create, and `delete_datasource()` cascades into `delete_datasource_annotations()` — so moving from an annotated sample database to the live one threw away every annotation.

It works because schema artifacts use datasource/schema/table/column identity
rather than host/database identity — `uq_table_annotation`,
`uq_column_annotation`, `uq_m3_table_embeddings` and discovery column storage
follow that pattern (discovery also scopes by tenant). Keep `datasource_id`
fixed and the annotations survive; M2's drift detector reports what changed.

**Two-step by design.** `POST /{id}/connection-preview` is a dry run returning a `verdict`:
`blocked` (connection failed, schema absent, or **zero** annotated tables exist in the new database), `warn` (under half survive, or the engine changed — every stored `data_type` is dialect-specific text), `safe` otherwise. `PUT` re-runs the same check server-side and 409s on `blocked`, so a client that skips the UI still cannot orphan an annotation set.

**Four things this had to get right — each is a silent failure if missed:**

1. **The connection pool must be invalidated.** `DatasourcePoolManager` caches one pool per `datasource_id` and `_get_pool()` never compares it against the config it was built from, so without `pool_manager.invalidate()` every subsequent read — schema browse, drift detect, live NL-to-SQL — keeps hitting the OLD database. It runs in a `finally` so a half-applied update can't leave a pool disagreeing with the row, and **before** the background tasks, which introspect the live database.

   **`invalidate()` itself had to be fixed before this was safe, and the bug it had is worth knowing.** It used to pop the registry entry FIRST, then call `pool.close()` — which for python-oracledb defaults to `force=False` and **raises when the pool still has busy connections** — then swallow that failure and log success regardless. The result was an unreachable pool with up to `max` Oracle sessions still open and nothing able to close them; the next request built a fresh pool, and the sessions accumulated against the server's `SESSIONS_PER_USER` until it refused new ones. Every datasource read then timed out and only a process restart recovered it. Before the connection-update feature, `invalidate()` was only reachable from deactivate/delete/idle-reap — all of which act on non-busy pools — so the defect was unreachable; repointing a live datasource is what first exercised it. It now closes forcefully and pops only after a successful close, logging a LEAK (not a success) otherwise.

   **The pool now emits telemetry**, which it never did before —
`insightx.datasource.pool.connections` (busy gauge), `.acquire.duration`, and
`.acquire.timeouts` split by `cause` (`unreachable` vs `exhausted`). That last label is the
whole point: those two have opposite remedies and were previously indistinguishable in a
bare timeout. See the Datasource Health dashboard.

   **Reading an acquire timeout correctly.** `_acquire_message()` branches on
`pool.opened`: **zero means the pool never established a single session, so the failure
is CONNECTIVITY, not exhaustion** — nothing is held, therefore nothing can be exhausted.
The old message advised checking pool sizing and `SESSIONS_PER_USER` in both cases,
which sends an operator hunting for a leak that cannot exist when the real cause is an
unreachable host, a closed port, or a VPN that dropped. `opened > 0` is the only case
that is genuinely contention.

   Two related hardening changes in `datasource_pool.py`: Oracle pools are built with `getmode=POOL_GETMODE_TIMEDWAIT` + `wait_timeout` (the driver default `POOL_GETMODE_WAIT` blocks **forever**, so a server-side `ORA-02391` was never raised or logged and surfaced only as our own client-side timeout pointing at the wrong layer), and `_acquire` no longer wraps `pool.acquire()` in `asyncio.wait_for` for either engine — both drivers take a native timeout, and cancelling an in-flight acquire can strand a slot the pool has already committed to the cancelled waiter.
2. **The preview must not touch the live pool.** `schema_inspector._connect_pooled()` *requires* a `datasource_id`, and passing the real one would read through the stale pool. The dry run therefore introspects under a synthetic key (`{id}::preview`) and drops it in a `finally`, so a cancelled preview is a complete no-op.
3. **Annotations are re-keyed when the schema name changes.** A test→live cutover often renames the schema (`EKYC_TEST` → `EKYC`); without rewriting `schema_name` on the three annotation tables the work strands under a name nobody browses and `_scan()` 404s. The preview compares old-schema annotations against new-schema live tables, so a pure rename reads as ~100% matched.
4. **Derived graph/discovery state is purged.** `build_schema_graph_sync` is
   MERGE-only, so old `JOINS_ON` edges would continue supplying wrong join hints.
   `_purge_stale_graphs` purges affected AGE schema state and explicitly removes
   Postgres discovery embeddings/candidates, whose containment ratios described
   the old target. Its isolated session commits discovery cleanup; AGE projection
   cleanup is best-effort. Reindex/discovery rebuilds the derived state.

**`name` is deliberately immutable.** Keycloak derives `feat:{name}:read` from it and the role sync is create-only (never renames), so a rename would silently orphan every user's grant. The update payload (`DatasourceConnectionUpdate`) simply omits it.

**Frontend**: `web/app/component/datasource/ConnectionModal.tsx` — one form serving both create and edit, extracted from the old inline create-only `CredentialModal`. Edit mode swaps "Test connection → Connect" for "Check impact → Apply update", renders the overlap report, and keeps an already-uploaded wallet/keytab unless a new file is chosen. On success it clears the drift tab's `insightx.deviation.lastRun.{id}.{schema}` localStorage entry for both old and new schema names, which would otherwise render the previous database's diff as current.

**Auth methods per engine** (`api/app/core/engines_config.py`, mirrored in `web/config/engines.ts`): PostgreSQL → password/LDAP (+ mTLS via client cert/key); Oracle → password/wallet/Kerberos; MSSQL → password/Windows/Azure AD. All drivers implement their listed methods **except Kerberos**, which requires Oracle Thick Mode (`oracledb.init_oracle_client()`) — that init call does not exist anywhere in `main.py` today, so any Kerberos attempt deterministically returns `UNSUPPORTED_CONFIG`. Wiring Thick Mode init is the only remaining gap in this module.

### Deleting a datasource — what cascades, and the one thing that cannot

Seven tables carry `ON DELETE CASCADE` on `datasource_id` since migration `0010`
(`table_annotations`, `column_annotations`, `table_relationships`,
`m3_table_embeddings`, `kg_column_embeddings`, `kg_relationship_candidates`,
`glossary_terms`), and later revisions added more on the same terms — among
them `m3_query_rules` (`0024_query_rules`). Three are deliberately `SET NULL` (`insights`,
`nl_query_history`, `nl_query_examples` — audit and user data that must outlive
the source), and `chat_conversations` is deliberately unconstrained.

**Apache AGE cannot participate in any of that.** Its four label tables store
`datasource_id` inside an `agtype` property, so no foreign key can reach them.
`delete_datasource` therefore purges the graph explicitly, via the same
`_purge_stale_graphs` helper the connection-repoint path uses, for every schema
the datasource left state under — collected from the annotation/embedding/
relationship tables **before** the delete, because the CASCADE removes the very
rows that record the answer. `default_schema` alone is not enough: a repoint
rewrites `schema_name` on the annotation rows and an older name can still own a
slice of the graph.

This is not housekeeping. Orphaned vertices are what caused the join-path outage
migration `0013` repaired: 49 of 91 `Table` vertices belonged to datasources
that no longer existed, and duplicate graphids among that dead weight made AGE's
variable-length-edge engine abort EVERY traversal, for every datasource, with
`insert_vertex_entry: failed due to duplicate`. **A deleted datasource's
leftovers break the live ones.** `tests/test_datasource_health.py`'s
`check_orphan_graph_slices` covers all four labels at FAIL severity for exactly
that reason — an orphan now means the purge is broken.

### `table_relationships` — three writers, and how duplicates happened

Writers: `annotations/service.py::create_relationship` (manual),
`::sync_discovered_relationships` (FK introspection),
`knowledge_graph/service.py::approve_candidate` (a reviewed discovery). There is
**no unique constraint** on the table — deliberately, since `A→B` and `B→A` are
distinct rows describing one relationship and FK direction is load-bearing for
`build_schema_graph_sync`'s directed `MERGE`.

Duplicates were a concurrency artefact, not a modelling error.
`sync_discovered_relationships` is DELETE-then-INSERT and ran with no lock from
a fire-and-forget BackgroundTask; two syncs firing together (React StrictMode's
dev double-invoke produced one per mount) each opened their own session, and
under READ COMMITTED neither DELETE saw the other's uncommitted INSERTs, so both
batches survived. Measured: 74 rows for 48 relationships, every duplicate pair
written 10.2 ms apart. Now guarded by a transaction-scoped
`pg_advisory_xact_lock` in the sync and an existence check in
`create_relationship`; `scripts/dedupe_table_relationships.py` cleared the
backlog.

**The DELETE in `sync_discovered_relationships` is scoped to
`discovery_method = 'fk_constraint'`, and that filter is load-bearing.** It used
to delete every `is_discovered` row, and `approve_candidate` writes its
human-approved relationships with `is_discovered=true,
discovery_method='value_overlap_verified'` — so **every FK sync silently
destroyed every relationship a reviewer had approved** through the Schema
Discovery queue. `discovery_method` had to be mapped on the ORM model for that
scoping to be expressible at all; while it was unmapped every ORM write took the
column default, which is also why `'manual'` was never written by anything
despite being in the documented vocabulary.

### Schema inspector (`schema_inspector.py`) — two fixes worth knowing before touching it

**Oracle row counts are live for small tables, stats-based for large ones — not simply `NUM_ROWS`.**
`ALL_TABLES.NUM_ROWS` is populated ONLY by `DBMS_STATS` (a manual or scheduled gather-stats job) —
unlike PostgreSQL's `n_live_tup` or MSSQL's `sys.partitions.rows`, which the engine itself keeps
current as ordinary DML bookkeeping, Oracle has no automatic equivalent. If the stats job hasn't
run since a bulk delete (or never ran at all for that table), `NUM_ROWS` can be off by any factor
and stays wrong indefinitely — confirmed in production as a table showing **1,708** rows in the
browser when Oracle itself (via TOAD) reported **37**. `browse()`/`search()` on `OracleDriver` now
replace the estimate with a live `SELECT COUNT(*)` for any `TABLE` object whose *existing* estimate
is ≤ `_ORACLE_LIVE_COUNT_MAX_ESTIMATE` (10,000) — gated on the estimate, not unconditional, because
live-counting every table on a page timed out the whole request against a real 118-table schema
with a few genuinely large tables. Each attempted count also carries its own short timeout
(`_ORACLE_LIVE_COUNT_TIMEOUT`, 8s) as a backstop for a stale LOW estimate hiding an actually-huge
table; on any failure it falls back to the stats estimate rather than failing the page. PostgreSQL
and MSSQL are untouched — their approximations update automatically and don't share this failure
mode.

**`EngineDriver.inspect()` takes an optional `schema_name` — pass it whenever the caller only
consumes ONE namespace.** Unscoped (`schema_name=None`, the default), it enumerates every
table/view across EVERY schema the DB user can see — on Oracle this means `ALL_OBJECTS` with a
correlated `ALL_TAB_COLUMNS` COUNT(*) subquery per row, across every schema on the instance. That
is necessary for `GET /{id}/schema` (a user must be able to see every schema to pick one) but was
being paid, unnecessarily, by two callers that only ever read a single matching namespace out of
the result: `deviation_detector._scan()` (schema-drift detect/reconcile) and
`service.py::preview_connection_update`. On a real multi-schema Oracle instance (one backing 15
schemas / 249 tables / 2,266 views) the unscoped call took the *deviation-detector* path past
`_SCHEMA_TIMEOUT` (30s) entirely — meaning `POST /{ds}/{schema}/detect-deviations` (and therefore
the Schema Drift tab's "Run discovery" button) could never complete on that instance. Both callers
now pass their own `schema_name` through `discover_schema(config, schema_name)`, which drops
runtime to ~18s on the same instance/schema. `_build_result()` needed no change — it already
groups rows into namespaces generically, so a schema-filtered query naturally yields a
`namespaces` list with just the one entry, the exact shape both callers already expected.

**Drift detection reads the schema with ONE query — `EngineDriver.schema_columns()` /
`discover_schema_columns()` — not `inspect()` plus `columns()` per table.** The per-table loop
cost a round trip per table, each carrying four correlated PK/FK subqueries drift never reads;
on the 239-table ORBHRM schema it ran past the browser's 20s request ceiling, so the UI showed
"signal is aborted without reason" while the backend finished unobserved. The snapshot is
tables LEFT JOIN columns, returns name + type only, and measured 0.3s warm (4,729 columns; the
first call also pays ~6s of Oracle connect). Three rules keep it correct: (1) the `type` CASE
in each `schema_columns` query must stay byte-identical to that driver's `columns()` — stored
`data_type` baselines were written by `columns()`, so any difference reports the whole schema as
`type_changed` (`tests/test_schema_snapshot_drift.py` enforces this); (2) a table with no
visible columns is kept as `[]` and its column diff is skipped, never treated as "all columns
dropped"; (3) `_SCHEMA_SNAPSHOT_TIMEOUT` (15s) must stay below the browser's 20s
`REQUEST_TIMEOUT_MS` so a slow database yields a readable 502 instead of a reasonless abort.
Do not "fix" a slow drift scan by raising the client timeout — that ceiling exists to stop the
Docker connection-pool freeze (see `auth-fetch.utils.ts`).

**The same rule now covers the single-table column lookup (2026-11-02).** The annotation
view's Columns tab showed "signal is aborted without reason" because `inspect_table_columns`
waited up to 30s. The query is fast (PYEMPMAS, 116 columns, 1.7s); slow calls are waiting for
a pooled connection. `_TABLE_COLUMNS_TIMEOUT` is 18s: above the pool's 15s acquire timeout,
so a busy pool reports itself instead of a cancelled acquire, and below the browser's 20s.
`_run_live_schema_op` now passes a timeout's own message through (the pool's message names
the cause) instead of `classify_error`'s "connection attempt timed out after 10 seconds".
On the frontend, `fetchWithTimeout` replaces the browser's abort wording with "The server
didn't respond within 20 seconds", and the Columns error card has a Retry button.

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
| GET    | `/{ds_id}/{schema}/export`                 | Download the schema's annotations as a JSON file    |
| POST   | `/{ds_id}/{schema}/import`                 | Import such a file (multipart; `merge` / `replace`) |
| POST   | `/{ds_id}/{schema}/column-comments/preview` | Preview copying DDL column comments into annotations |
| POST   | `/{ds_id}/{schema}/column-comments/import`  | Apply it (`fill_empty` / `overwrite`, optional `table_names`) |
| GET    | `/{ds_id}/{schema}/{table}/export`         | One table's annotations (same file format)          |
| POST   | `/{ds_id}/{schema}/{table}/import`         | Import into one table (`merge`/`replace`, `dry_run`) |

**Route order matters:** `/relationships` routes are registered before `/{table_name}` routes in the router to prevent FastAPI matching the literal string "relationships" as a table name.

**Auto-reindex:** `PUT` on a table annotation fires a `BackgroundTask` after the 200 response that re-embeds only that table into the M3 pgvector index. It uses `AsyncSessionLocal()` directly because the request DB session closes before background tasks execute.

**AI-assisted generation (`POST /generate`) — suggests, never saves (2026-10-27).** Streams SSE events `profile`, `table` (`description` + `metadata`), `column` (`annotation` + `metadata`), `skipped`, `done`, `error` (plus the old `table_description` for compatibility). It fills the legacy description AND the structured fields (business_description, synonyms, grain, semantic_role from the editor's role lists, business_domains, unit, temporal_role, value_semantics — never extended_annotation), only the EMPTY ones unless `overwrite`; per-column regenerate always rewrites that column's description. Every field passes the API's own validators (`normalized.py`); invalid ones are dropped. Columns go to the model in batches of 40 with one JSON-repair retry. **It writes nothing** — the frontend merges suggestions into the editors as unsaved drafts (AI · unsaved pill, review banner) and Save persists them. The model also sees a governed **data profile** (`annotations/data_profile.py`): one bounded SELECT (≤ `annotation_sample_rows`=2000 rows, engine-native `TABLESAMPLE`/`SAMPLE` when the browser's row estimate is larger, first-rows fallback, 15 s deadline, never fails the run); restricted columns are never selected, PII/confidential columns yield statistics and character shapes only (classified by `build_governance(clearance=None)` from the stored tags), LOB/binary name+type only; per-column text budgeted (24k chars total). The same rule applies to local and cloud annotation models. Requires the `feat:annotation:generate` client role — **not** auto-provisioned by `keycloak_roles.py`, so it must be created manually in Keycloak today.

**Structured-only documentation is indexed (2026-10-27).** `context_builder.column_document_text` / `effective_table_description` fall back to `business_description` (+ synonyms for columns) when the legacy text is empty — fallback only, so documents with legacy text are byte-identical. Membership (`_ANNOTATION_ROWS_SQL`, `index_single_table`, `reconcile_index_membership`, `comment_import`, `eval/scope.py`) counts a structured business description as documentation, and the KG `column_embedder` embeds structured-only columns too.

**PII / sensitivity governance — ENFORCED AT RUNTIME, two levels plus an orthogonal PII flag.** Each column annotation carries a `pii_flag` (boolean) and a `sensitivity_tag` (`confidential` / `restricted`, nullable — unset means "not classified", no role needed). These are independent axes: a column can be `confidential` business data without being personal, and personal without carrying any tag.

The policy lives in ONE place — `api/app/modules/nl_query/column_governance.py`:

| Tier | Model sees it? | Can SQL name it? | Values returned? |
| --- | --- | --- | --- |
| unset | yes | yes | yes |
| `confidential` | yes | yes — filter, join, GROUP BY, aggregate | **masked** (`•••`) |
| `restricted` | no | no — rejected | never |
| `pii_flag=true` (any tier) | yes | yes | **masked** (`•••`) |

**`public` and `internal` were removed on 2026-11-02 (migration `0033_drop_public_internal`).** Both behaved exactly like an unset tag, so the migration set every such tag (3,810 on the shared metadata DB) to NULL and narrowed the CHECK to `confidential`/`restricted`; no query result changed. The dropdown offers Unclassified / Confidential / Restricted. An annotation export written before then still imports — `ExportedColumn` reads `public`/`internal` as unset (`RETIRED_SENSITIVITY_TAGS` in `annotations/schemas.py`). Downgrade restores the four-value CHECK but not the cleared tags. `pii_flag` forces at-least-`confidential` treatment whatever the tag says.

Why `confidential` masks rather than blocks: sensitive columns usually need to be COUNTED and GROUPED without being READ ("how many customers per district"), so blocking outright would break ordinary analysis for no gain. `restricted` is the hard boundary.

**Column clearance — two roles per datasource, auto-provisioned (2026-11-01, `api/app/core/clearance.py`).** Every datasource gets exactly two Keycloak client roles, whatever its column count, created by `keycloak_roles.py` with its table roles (startup + datasource creation) and deleted with the datasource:

| Role | Without it | With it |
| --- | --- | --- |
| `{ds}:column:confidential:read` | confidential and PII-flagged columns usable in SQL, values masked | values in the clear |
| `{ds}:column:restricted:read` | restricted columns hidden from the model's context; generated SQL naming one is refused, terminal, with "This question needs data you aren't cleared to see (blood group). Ask your administrator for access." — the label is the column's first curated synonym, else its name. The check (`column_governance.check_restricted_reference`) runs in `syntax_validator` BEFORE the invented-column check (2026-11-02): a hidden column used to be reported as invented and the question regenerated, and the model wrote around it (`WHERE 1 = 0`, reported as "0 employees"). `sql_executor` and REST `/execute` run the same check | restricted columns visible, queryable and readable |

Each role unlocks its own level completely and neither implies the other. A restricted column that is also PII-flagged counts as restricted, so the restricted role alone reads it (until 2026-11-01 the restricted grant made a column queryable but left its values masked without the confidential grant). Unclassified columns need no role. The sensitivity dropdown in the annotation editor offers Unclassified / Confidential / Restricted; an admin assigns the roles to users in Keycloak. `guards.get_data_clearance(user, datasource_name)` requires the datasource name, so a grant on one datasource never unlocks another's columns. **`insightx-admin` holds full clearance on every datasource** — the same bypass as table roles, a product decision of 2026-11-01 that reverses the earlier "administering is not clearance" rule (dev mode's hardcoded user is an admin, so it sees everything too). The old global roles `data:confidential:read` / `data:restricted:read` are no longer read. An external API key holds no Keycloak roles, so it gets `Clearance.none()` — set explicitly in `external_api/router.py`, not left to a default; the MCP adapter passes no clearance either. Tests: `tests/test_column_governance.py`, `tests/test_column_clearance_roles.py`.

**Kill switch:** `COLUMN_GOVERNANCE_ENABLED` (default `true`). Read in exactly two places, both in `column_governance.py` — `load_governance()` (covers layers 2 and 3, which both consume its return) and `hide_restricted_columns()` (covers layer 1's four SQL predicates, which run before any governance object exists). It exists because this feature was once disabled by editing source instead, and stayed off silently.

**Three enforcement layers, because no one of them is sufficient:**
1. **Context filtering** (`context_builder.py`, 4 queries) — restricted columns are excluded from the embedding documents, from the DDL shown to the LLM, AND from `get_known_columns`. That last one is not an oversight: `find_hallucinated_columns` compares generated SQL against what the model was *shown*, so excluding them there means a model that somehow names one gets flagged. `get_known_columns` and `build_schema_context` **must receive the same clearance for the same request** — if they diverge, a cleared user's legitimate reference is reported as a hallucination. The two INDEX-building queries (`index_schema`, `index_single_table`) deliberately take **no** clearance: `m3_table_embeddings` is one index shared by every caller, so it is built at the strictest setting.
2. **Reference rejection** (`sql_validator.find_restricted_columns`) — a sqlglot AST walk over EVERY `Column` node, not just the projection (a restricted column in a `WHERE` leaks it just as effectively). This closes the `/execute` hole, where a user submits hand-edited SQL that never passed through a prompt, and it is the only layer that survives aliasing (`SELECT ssn AS x`). **Fails CLOSED on unparseable SQL** — unlike `find_unauthorized_tables`, because it may be called from paths that don't run `validate_sql` first.
3. **Output masking** (`column_governance.mask_rows`, at the executor boundary) — applied before the narrative/visualization are built, so masked values reach charts and PDF exports for free.

**Matching is TABLE-QUALIFIED, and that is the whole history of this module.** The first version kept governed column names in a flat set that included the BARE name alongside `table.column`, and fell back to the bare set when the table was unknown. Tagging `applicant.name` restricted therefore restricted `name` across the entire schema — measured on EKYC, 10 tables including `country.name`, `district.name` and `role.name`; `PYEMPNAM` hit 5 HR tables. Enforcement was switched off wholesale because of it (an unconditional `return _EMPTY` in `load_governance` plus three commented-out SQL clauses) and stayed off, with the UI still offering four tiers and a Grafana panel still counting restricted columns. **Do not reintroduce a bare-name fallback in `is_restricted_column`** — resolving the table is the caller's job, and `find_restricted_columns` does it from the query's own AST.

Output masking first uses precise value origins from `map_output_origins`: selected SELECT sources, renamed expressions, nested scalar projections and CTE star pass-throughs. Exact origins are authoritative; unresolved origins retain conservative table-wide masking. Where origins cannot be resolved, `mask_rows` retains the fallback ladder: AST table binding (`map_output_columns`) → query tables for `SELECT *` → bare names when parsing fails. This prevents unrelated PII in an unused CTE from masking a public aggregate. Direct sensitive values remain masked; saved-result remasking stays one-way. See the 2026-10-29 remediation in `NL_QUERY_PIPELINE.md`.

Names are compared **case-insensitively**, table keys included — Oracle folds unquoted identifiers to uppercase, so a case-sensitive match would silently fail to mask exactly the rows that most need it.

**Residual gap, stated honestly:** a value surfaced through a subquery alias sqlglot cannot resolve may escape masking. For `restricted` columns layer 2 already refused the query; for `confidential` it is a real, small exposure. A computed expression over a governed column (`SELECT SUBSTR(name,1,1) AS initial FROM applicant`) IS now bound and masked — that gap is closed. **Changing a classification takes effect on the next index run**: the document text changes, so `needs_reembed` re-embeds exactly the affected tables (measured: retagging 4 columns re-embedded 2 of 39 EKYC tables and 1 of 29 HR tables). Nothing triggers that until someone opens the chat page for that datasource, so after a classification change either re-index explicitly or accept the delay.

**Not yet governed, and worth knowing:** `knowledge_graph/column_embedder.py` embeds column names and `containment_verifier.py` samples actual column VALUES out of the target database into the metadata DB — neither has ever had a governance filter. The second is the larger exposure and needs the restricted set before it chooses sample columns, which is not a one-line change.

**Richer annotation metadata exists on both tables, mostly unconsumed so far.** Migration `0021_normalized_annotations.py` ("D1 nullable human-curated annotation metadata; no data backfill") added, all nullable: `table_annotations` gets `business_description`, `synonyms` (JSONB), `grain`, `semantic_role`, `business_domains` (JSONB), `extended_annotation`; `column_annotations` gets `business_description`, `synonyms`, `semantic_role`, `unit`, `temporal_role`, `value_semantics` (JSONB), `extended_annotation`. Of these, only **`business_domains`** has a live reader today — `datasource_profile.py` and `intent/conversational_gate.py` both read it (per-table tag array, e.g. `"employee"`/`"payroll"`) as the preferred input to the domain blurb and the out-of-domain check, falling back to the description collage when a table has none. The other eight columns are schema groundwork only — no endpoint writes or reads them yet (the migration's own "D1" naming implies a planned D2+). Don't assume a UI exists for them; check for a consumer before building on one.

### Annotation portability — export / import

Two buttons in the Table Browser header, beside Reconnect and Sync. The workflow
they exist for is the one `PUT /{id}/connection` already half-serves: annotate a
TEST database, then carry the dictionary to the LIVE one. Backup-before-a-risky-
change and handing a schema's documentation to a colleague fall out for free.

`GET .../export` returns the file BODY with an RFC 5987 `Content-Disposition`,
the same "keep the backend in the data path" exception `insights/export_service`
documents. **The browser cannot read that header** — `main.py`'s CORSMiddleware
sets no `expose_headers` and `Content-Disposition` is not CORS-safelisted — so
the frontend builds its own filename mirroring the server's. Don't "simplify"
that into reading the header back.

**The format carries human-authored content ONLY**, and the exclusions are the
design. Table `description`; column `annotation`, `pii_flag`, `sensitivity_tag`;
the relationship tuple plus `discovery_method`; and (format v5, 2026-10-17) the
schema's datasource query rules as a top-level `query_rules` array — see
"Datasource query rules" under Module 3 for merge/replace semantics. Everything
else on those three tables is machine-derived state describing the SOURCE
database:

- **`last_verified_at` — the drift baseline.** `deviation_detector` calls it
  "the ONLY field whose sole writer is reconcile_deviations". An import that
  wrote it would forge a baseline the target never earned, and the next scan
  would report every column the file omitted as genuine drift — the incident
  that once flagged 485 of 494 EKYC columns, this time caused by a feature.
  Creating rows *without* it is better than merely safe: `is_genuine_new_column`
  returns False for a row on an unbaselined table, and `_scan`'s dropped-column
  loop skips rows whose `data_type IS NULL`, so an imported row is invisible to
  drift in **both** directions until a reconcile baselines it.
- `is_stale` / `needs_review` — reconciler-owned, and meaningless elsewhere.
- `data_type` and the key flags — introspected facts about the source.
- ids, `tenant_id` and the soft links — identity, rebuilt on import. A file that
  could name its own destination would be a tenant-isolation hole, so
  `document.source` is provenance for humans and is never read by the importer.

**Relationships filter on `discovery_method`, not `is_discovered`.**
`fk_constraint` rows are regenerated by the target's own Sync, so exporting them
is noise and importing them asserts a foreign key the target may not have (it is
rejected at parse). `manual` and `value_overlap_verified` are human curation and
travel. This distinction is load-bearing rather than cosmetic: the human-approved
discovery rows carry `is_discovered=True`, so filtering on that field instead
would drop exactly the work worth keeping.

**A relationship may reference a table the file does not document.** "Which
tables may I write annotations for" and "which tables may a relationship point
at" are different questions, and only the second is about existence. The
importer's annotation set comes from the file's `tables` array; its relationship
set is every table that exists live and that the caller may see. Conflating them
was a real bug: a manually-created relationship between two real but undocumented
tables exported fine and was then silently dropped on import, with both endpoints
reported as "unresolved". The live-schema probe therefore inspects relationship
endpoints too, not just documented tables.

**The two relationship gates are separate sets, and only one of them may be
waived.** `plan_relationship_inserts` takes `authorized_tables` and `live_tables`
independently rather than intersecting them, because they answer different kinds
of question:

- **Authorization** (`table:{name}:read`) is a hard boundary. An edge naming a
  table the caller may not see is refused, whoever authored it, and is reported
  as `skipped_relationships_unauthorized` — never as "not present here", which
  would both mislead and leak whether the table exists.
- **Existence** is advisory for `discovery_method='manual'` and enforced for
  everything else. `service.create_relationship` performs **no existence check of
  any kind** — it accepts any four strings — so refusing those same four strings
  on import made import STRICTER THAN CREATE: the app stored a relationship it
  then refused to restore from the user's own export. A manual edge is imported
  and named in `imported_unverified_relationships`, with a warning, so a typo
  stays visible instead of becoming a silent phantom join hint. A
  `value_overlap_verified` edge is still dropped — its entire claim is measured
  value overlap in the _source_ database, which means nothing on a target that
  lacks the table, and there is no human intent to honour.

If existence is ever made a hard gate for relationships, `create_relationship`
has to gain the same check in the same change, or the asymmetry comes straight
back.

**Import semantics.** `merge` (the default) upserts and never deletes what the
file omits — and that applies at FIELD granularity: a blank value in the file
never erases an existing one, the exact inverse of `put_table_annotations`.
`replace` wipes the schema's annotations first, scoped to
datasource + tenant + schema (**not** `delete_datasource_annotations`, which
filters on `datasource_id` alone and would wipe every schema for every tenant),
and leaves `fk_constraint` relationships alone so the next Sync cannot make
`replace` look non-deterministic.

**Import does NOT go through `put_table_annotations`** — that function ends with
`elif col_row is not None: await db.delete(col_row)`, and an imported row carries
none of the `has_tracking` signals that would protect it, so a partial file would
silently destroy the target's annotations for every column it did not mention.
`transfer_service.py` is a separate module partly so a future "unify the write
path" refactor has to notice.

**Tables and columns absent from the TARGET are skipped and named in the
response**, never written — this is what stops the feature recreating the
`PYLEVDTL1` phantom-table incident. The check reuses the drift detector's own
`discover_schema` + `inspect_table_columns` pair, scoped to the tables the file
names, so cost tracks the file rather than the schema. It is best-effort: an
unreachable database yields `validated_against_live_schema: false` and a warning
rather than blocking a good file, and the UI then shows a persistent panel
instead of a toast.

**The background re-index passes `force=True`, and that is not defensive.**
`index_schema` gates the AGE rebuild on `if force or pending or evicted:`; a
relationship-only import changes no document text, so `pending` is empty and the
imported joins would never reach the query path — the import would report
success and deliver nothing. `force` also evicts a newly-`restricted` column
name from the stored `embedded_text`, which live governance alone cannot do. The
task also calls `invalidate_datasource` + `bump_context_version`; the same two
lines were added to `_reindex_schema_after_reconcile`, which had been missing
them since it was written.

**The exported file is as sensitive as the dictionary it contains** — it carries
the names and descriptions of `restricted` and PII-tagged columns, because a
reviewer legitimately sees those in the annotations UI. Treat it as a governed
artefact. Export applies `get_allowed_tables` scoping (which the sibling bulk
reads do not) so a caller with partial grants gets only their slice; import
requires `feat:annotation:edit` on top.

**Single-table export/import (2026-10-27).** Same file format (v7, with an
optional provenance-only `source.table_name`), same write path:
`transfer_service.import_table_annotations` picks the file's table (a one-table
file applies to the target WHATEVER its name — a rename is reported, not
refused; a schema file is searched for the target), maps columns to the live
table (exact, then a unique case-insensitive match), rewrites the document into
the target's names, and hands it to `import_schema_annotations` with
`scope_tables={table}` — which narrows `targets`, the `replace` wipe (that
table's rows, the portable relationships touching it) and the lookup replace,
and is deliberately separate from `allowed_tables` (authorization). A table
file carries no query rules (`query_rules: null`, so even replace cannot touch
them) and only that table's lookup declaration (`null` when it has none, so a
replace never deletes a declaration the file did not mention). The preview
(`dry_run=true`) runs the real import inside `db.begin_nested()` and rolls it
back; the per-column diff (`new`/`changed`+fields/`unchanged`/`cleared`, extra
in file, missing from file, case-remapped, ambiguous) is computed from stored
rows read BEFORE the savepoint — a rollback expires them. Data types are NOT in
the file (introspected facts never travel), so there is no type-mismatch check.
A target missing from the live schema is 409. Both import routes parse uploads
through one helper, `router._read_annotation_upload`.

**Import from column comments (2026-10-27).** `EngineDriver.column_comments()`
(one query per schema: PostgreSQL `col_description` over `pg_attribute`, Oracle
`ALL_COL_COMMENTS` with `UPPER(owner)`, SQL Server `MS_Description` extended
properties; not abstract, so drift test doubles stay valid) behind
`discover_column_comments` (15 s, readable timeout). `annotations/comment_import.py`
plans per column — `fill` / `conflict` / `same` / `stale` — (a third UI mode,
"Choose columns", sends `columns: [{table_name, column_name}]`: exactly those
are written, a ticked conflict overwritten, now-unwritable ones returned in
`skipped_selection`) — and writes ONLY
`annotation` (never governance, structured metadata or drift fields; not
through `put_table_annotations`). Preview then apply; apply re-reads the
comments and re-plans (never replays the preview). These routes are declared
BEFORE the `/{table}/export|import` routes: `POST .../column-comments/import`
otherwise matches `/{table_name}/import`. A request naming an ungranted table
is 403. Reindex: one table touched → `_reindex_table_after_annotation_save`,
several → `_reindex_schema_after_reconcile(reason=...)` (no force — no edges
change). Frontend: `ColumnCommentImportModal` / `TableAnnotationImportModal`;
the table view warns before an import when `hasUnsavedChanges()` (the same
comparison Save sends), because the reload reseeds every draft.

### Data Deviation Detection (US 116892 — schema drift detect & reconcile)

Three more endpoints under `/api/v1/annotations`, registered (like `/relationships`) **before** the `/{table_name}` catch-all:

| Method | Path                                   | Purpose                                                              |
| ------ | -------------------------------------- | ---------------------------------------------------------------------- |
| POST   | `/{ds_id}/{schema}/detect-deviations`  | Read-only diff of live schema vs. stored annotations                  |
| POST   | `/{ds_id}/{schema}/reconcile`          | Re-detect fresh and apply every deviation in one commit                |
| GET    | `/{ds_id}/{schema}/drift-summary`      | Lightweight per-table stale/needs-review counts for the Tables grid    |

`table_annotations`/`column_annotations` are written once and never re-validated against the live source schema by default — a DDL change on the target database (new/dropped column, retyped column, dropped table) would otherwise silently desync M3's context from reality. `deviation_detector.py` diffs the live schema (via the same `schema_inspector` Strategy-pattern drivers M1 uses) against stored annotation rows and classifies five deviation types: `new_table`, `dropped_table`, `new_column`, `dropped_column`, `type_changed`.

**Detect is read-only; reconcile is one atomic apply, not a review queue** — unlike the Knowledge Graph's per-candidate approve/reject flow (relationship *inference* is genuinely uncertain), schema drift is a structural fact. `reconcile_deviations` re-detects fresh and applies every deviation in a single `flush()`: new tables/columns get stub `TableAnnotation`/`ColumnAnnotation` rows (`needs_review=true`, empty `annotation` text); dropped tables/columns get `is_stale=true` (never hard-deleted — annotation history and any prior manual text/PII tagging survive); retyped columns get `data_type` refreshed and `needs_review=true`. A dropped table cascades `is_stale=true` to all of its still-tracked columns too.

**First scan is a BASELINE, not drift.** Since annotation rows only exist once a human gave them content, there's no pre-existing baseline on a never-scanned table — the first `detect-deviations` run reports every live table/column without a row as `new_table`/`new_column`, which doubles as a "here's what's undocumented" nudge. Reconcile creates the stub rows but does **not** set `needs_review` for them: drift is measured against a baseline, and a first scan is establishing one.

**"Has this table been baselined?" is `column_annotations.last_verified_at IS NOT NULL`** — the one field whose sole writer is `reconcile_deviations` itself (`put_table_annotations` explicitly refuses to touch it, and `scripts/backfill_column_types.py` deliberately doesn't either). It previously keyed off "does a `TableAnnotation` row exist", which is self-erasing: reconcile CREATES that row for a new table, so on the next run the table certified itself as documented and every one of its columns was reported as newly added. Combined with legacy rows whose `data_type` was NULL — migration 019 added that column with no backfill — this flagged **485 of 494 EKYC column annotations**, i.e. every column of every table, which the Schema Drift tab rendered as "44 tables need review". See `deviation_detector.is_genuine_new_column()`; the predicate is a module-level pure function so the rule is unit-testable without a live schema.

**Clearing flags: `POST /{ds_id}/{schema}/mark-reviewed`** (registered before the `/{table_name}` catch-all, like `/relationships`). Optional `table_names` scopes it to specific tables; omit it for the whole schema. It writes `needs_review` and nothing else — never `is_stale` (which would resurrect dropped tables into the M3 context), never `data_type`/`last_verified_at` (which would destroy the baseline and make the next scan re-report everything), never annotation text or PII tags. It does not re-scan, reconcile or re-index. Backed by "Mark all reviewed" plus a per-row action in the Schema Drift tab; before this existed the only way to clear a flag was opening each table and pressing Save.

**`needs_review` clears on the next manual "Save annotations"** (that's the admin's "I reviewed this" signal) — `is_stale` never clears there; only a reconcile that finds the table/column live again revives it. `service.put_table_annotations()` was extended with a `has_tracking` check so a column stub with tracking metadata but empty text (freshly created by reconcile) survives being resent with blank content on the next manual save — previously any "empty" column row was unconditionally deleted, which would have destroyed the stub before anyone reviewed it.

**Reconcile reindexes the WHOLE schema, not just one table** — `POST .../reconcile` fires a `BackgroundTasks` job calling `context_builder.index_schema()` (the same full-schema reindex `/nl-query/{ds_id}/index` uses), since a single reconcile can touch many tables at once. This is deliberately different from the existing manual-PUT-save flow, which still only reindexes the one saved table via `index_single_table()` — that path is untouched.

**Stale eviction, not just skip-on-reindex.** `context_builder.index_schema`/`index_single_table` filter `WHERE is_stale = false` when building the M3 embedding set, AND actively `DELETE FROM m3_table_embeddings` for anything that just became stale — skipping re-embedding alone would leave the OLD embedding row in place, so a dropped table would keep surfacing to NL-to-SQL indefinitely. `IndexSchemaResponse.evicted_tables` reports how many rows were purged.

**Reconcile also backfills PK/FK flags onto `column_annotations`, via `deviation_detector.refresh_key_flags()` — fixing a measured 0-of-2,975 columns bug.** `build_schema_context` renders those flags into the DDL the SQL model reads, and "PK/FK markers tell the model which columns are join keys" is the single strongest join hint it gets (see Module 3). But the only writer of those two flags used to be a manual annotation save that happened to carry them in its payload — measured across all four registered datasources, 0 of 2,975 columns had either flag set, so every `CREATE TABLE` shown to the model, everywhere, was keyless. `refresh_key_flags()` copies PK/FK roles from the LIVE schema (via each driver's `key_columns(schema_name)`, case-insensitive on both table and column — Oracle folds unquoted identifiers to upper case, PostgreSQL to lower) onto `column_annotations` whenever a schema is reconciled. Best-effort: a failure (unreachable target DB, insufficient `ALL_CONSTRAINTS` privilege) logs and returns 0 rather than failing the reconcile.

**Frontend**: a third peer tab, "Schema Drift" (alongside "Tables"/"Schema Discovery"), in `TableBrowserView` — `web/app/component/datasource/SchemaDriftTab.tsx` (detect button, five-category diff view, reconcile button, `localStorage`-persisted last-run summary, modeled on `SchemaDiscoveryTab.tsx`'s conventions). `TableCard`/`TableBrowserView` render a page-level "schema drift detected" banner plus per-table Stale/Needs-review pill badges from a schema-wide `drift-summary` SWR fetch — a stale table has no live row to browse, so it's greyed out and not clickable, but stays visible (its annotations are still readable, satisfying "never hidden"). `TableAnnotationView`'s column table renders live columns as normal plus one extra struck-through/disabled row per stale-only tracked column, and an amber "needs review" badge on any live column flagged by the detector.

Migration: `019_add_deviation_tracking.sql` (`data_type`, `last_verified_at`, `needs_review`, `is_stale` on `column_annotations`; `needs_review`, `is_stale` on `table_annotations`; all idempotent `ADD COLUMN IF NOT EXISTS`).

**`DELETE /{ds_id}/{schema}/{table_name}` (delete a stale annotation) must guard the column-only
case too, not just the "has a `TableAnnotation` row" case.** `put_table_annotations` only creates
the parent `TableAnnotation` row when a table-level description is supplied, so a fully live table
annotated column-by-column with the description left blank has tracked `ColumnAnnotation` rows but
no `TableAnnotation` row at all — and the staleness guard, keyed on `tbl_row is not None`, simply
never ran for that shape. The endpoint would hard-delete every column's annotation text, `pii_flag`
and `sensitivity_tag` and return 204, instead of the intended 409 "still exists in the live schema."
`delete_stale_table_annotation` now also checks `any(c.is_stale for c in col_rows)` when `tbl_row`
is `None`, closing the same guard for that path. Losing the PII/sensitivity tags this way also
silently disabled that table's column governance (see the PII/sensitivity table above) on the next
reindex — worth remembering if a table's masking mysteriously stops working after a "clean up stale
tables" pass.

### Real `datasource_id` foreign keys + non-enforced hierarchical soft links (migration 0010)

Before `0010_add_datasource_foreign_keys.py`, almost every table referencing `datasource_id`
(`table_annotations`, `column_annotations`, `table_relationships`, `m3_table_embeddings`,
`nl_query_history`, `nl_query_examples`, `insights`) held a **bare UUID with no foreign key** —
`glossary_terms` was the only exception. This migration adds real FKs to all seven:

- **CASCADE** (stay `NOT NULL`): `table_annotations`, `column_annotations`, `table_relationships`,
  `m3_table_embeddings` — the app already deleted the first three manually on datasource delete;
  the FK closes a real pre-existing leak on the fourth (`m3_table_embeddings` was never cleaned up
  by `delete_datasource_annotations` at all).
- **SET NULL** (relaxed from `NOT NULL` to nullable, in the same migration): `nl_query_history`,
  `nl_query_examples`, `insights`. A `SET NULL` FK on a column that is still `NOT NULL` is
  accepted by Postgres at constraint-creation time but fails the **first real delete** — the
  columns had to be relaxed as part of the same change, not left for a future surprise.

It also adds four **nullable, non-enforced** `table_annotation_id`-style soft links
(`column_annotations.table_annotation_id`, `table_relationships.from_table_annotation_id` /
`to_table_annotation_id`, `m3_table_embeddings.table_annotation_id`), all `ON DELETE SET NULL`,
populated opportunistically at write time (`put_table_annotations`, `reconcile_deviations`,
`create_relationship`/`sync_discovered_relationships`, `knowledge_graph.approve_candidate`, and
both `context_builder.py` embedding upserts). **A hierarchical version of this — making these NOT
NULL and replacing the `(datasource_id, schema_name, table_name)` composite-key convention
entirely — was explicitly considered and declined.** It would have broken three already-shipped
features that legitimately produce a soft-linkless row: orphan `ColumnAnnotation`s (a table
annotated column-by-column with no table-level description — see the delete-guard note above),
FK-sync-discovered relationships on tables nobody has annotated yet, and embedding indexing on
unannotated tables. A `NULL` soft link is therefore a normal, expected, non-error state — never
something to "fix" by backfilling or enforcing NOT NULL.

**Deploying this migration to any database where a datasource was ever deleted will hit its own
pre-flight orphan check and abort — this is expected, not a bug in the migration.** Before `0010`,
nothing ever cleaned up `m3_table_embeddings`/`nl_query_history`/`nl_query_examples`/`insights`
rows left behind by a deleted datasource, so those rows point at ids that no longer exist. The
migration's `_check_no_orphans()` raises with per-table counts and the exact remediation SQL
(`DELETE` for the dead-weight tables, `UPDATE ... SET datasource_id = NULL` for the audit/user-data
ones) rather than silently deleting anything itself — a human decides cleanup, on purpose. Going
forward the new FKs handle it automatically (CASCADE removes embeddings, SET NULL blanks the
other three).

**Regression this introduced, and the fix, because `chat_conversations.datasource_id` deliberately
still has no FK:** a conversation can legitimately outlive its datasource. Saving an insight from
such a conversation used to raise a raw `ForeignKeyViolationError` on the flush — *after* the PDF
had already been uploaded to MinIO, leaking an orphaned object — because
`insights/service.py::create_insight` only returns early (never raises) when the caller is
unrestricted/admin and the datasource can't be resolved. It now stores `NULL` in that case, which
is exactly what `ON DELETE SET NULL` would have produced. The same shape existed in both NL-query
history-insert paths (`nl_query/service.py::run_query`/`generate_sql_preview` and
`chat/service.py::run_message_pipeline`) — `NLQueryHistory` was the FIRST statement in each,
before anything checked the datasource still existed, so asking a question in a conversation whose
datasource was deleted raised the same raw constraint error and rolled back the transaction
holding the user's own message. All three now check existence first via
`datasources.service.get_datasource_name(...) is None` and degrade to the same "Data source not
found" error path the rest of the app already uses for a missing datasource.

---

## Module 3 — NL-to-SQL + Chat (complete)

**Full internals live in `NL_QUERY_PIPELINE.md`** (repo root, alongside `Architecture.md`; the visualization contract is `docs/visualization/VISUALIZATION_SPEC.md`) — intent classification (the 5-stage pipeline, route/relation contract and field-level SQL follow-up resolver), hybrid retrieval (RRF fusion, the LLM re-ranker, column pruning, code grounding), the semantic critic, previous-result reuse (including the in-memory DuckDB answering path), the deterministic/conversational gates, the datasource profile, per-engine executors, and every realtime chat/socket convention — plus every measured incident behind each of them. **Read it before touching anything under `api/app/modules/nl_query/` or `api/app/modules/chat/`.** Keep the two files in sync: a behavior change needs an update there; a REST-surface or overview change needs an update here too.

### NL-to-SQL (`/api/v1/nl-query`)

Retrieval remediation (2026-10-21): positive/negative SQL examples use physical
table scopes, substantive topics and bounded candidate pools. Positive examples
predating active datasource instruction edits carry historical provenance and
explicit current-rule precedence, rather than automatic exclusion; unexplained
thumbs-downs are retained in history but omitted from generation prompts. This
is conservative context hygiene, not proof of semantic accuracy. See
`NL_QUERY_PIPELINE.md`'s retrieval remediation section for behavior, tradeoffs and
the independent paired evaluation; target-server changes are evaluator-only.
Empty critic replies now use the existing reviewer-unavailable status while
preserving fail-open execution; this post-benchmark status repair is unit/replay
validated and does not establish a new accuracy improvement.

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

**Pipeline (LangGraph, `api/app/modules/nl_query/agent/graph.py`):** `export_detector` (deterministic turn detector — pure chart re-render / pure export of the previous result, and in active mode greetings and unresolvable references, never reach a classifier) → `intent_classifier` → (routes to `previous_result` / `context_loader` / `chat_node`) → `table_selector` → `sql_generator` → `safety_validator` → `syntax_validator` → **`semantic_critic`** → `sql_executor` → `visualization` → `result_analyzer` → (export routing) → `END`. Three bounded retry/revision cycles, all landing back on `sql_generator`: `syntax_validator ↔ sql_generator` (max 3, sqlglot-caught errors), `semantic_critic ↔ sql_generator` (max 1, `MAX_CRITIC_RETRIES` — see below), and `sql_executor ↔ sql_generator` (max 2, real-DB errors, including a zero-row JOIN — `route_execution` in `agent/edges.py` treats an empty result from a query that joins tables as a retry trigger, not success: a real case invented an extra join condition between two same-named-but-unrelated columns and silently zeroed out a month with 563 real rows, reporting "none found" instead of erroring). See `agent/state.py` / `agent/edges.py` before changing generation/execution behavior in either the `/nl-query` REST surface or chat. 14 nodes total, each traced identically via `_traced()` in `graph.py` (uniform `async def f(state, config) -> dict` signature) — adding a node costs one `_traced()`-wrapped `add_node`, no observability code.

**Intent classification (`api/app/modules/nl_query/intent/`) — a five-stage pipeline, not a single classifier call.** `settings.intent_classifier_mode: Literal["legacy","shadow","active"]`, currently **`active`** (`legacy` = the original single-label classifier, kept as the rollback switch; `shadow` = legacy still routes, the structured classifier only logs its decision via `schedule_shadow_classification` for agreement measurement, fire-and-forget on its own DB session).

1. **Lightweight** (`classifier.py::run_lightweight`) — the dedicated `settings.intent_model` override (current default and repaired local configuration `google/gemini-2.5-flash`, `intent_prefer_local=False`) resolves through the tenant's narrative provider. It is independent of the Settings narrative-model pick and can be overridden by `.env`; a stale Granite Ollama tag caused repeated OpenRouter 400s before the 2026-10-24 repair. Historical local-Granite measurements remain background, not the current provider contract. The model produces a structured `IntentContract`, with one controlled validation retry feeding back its actual error.
2. **Normalize** (`classifier.py::normalize`) — fixes what code can decide with certainty (forcing `relation` from wording markers when no history exists, several reroute guards — see below) so the verifier is spent only on genuine judgment calls.
3. **Escalate** (`escalation_reasons`) — purely OBSERVABLE risk signals, never a self-reported confidence number (deliberately excluded from the contract): contradictory fields, a value-request wording on a non-data route, `model_requested_clarification`, or a `relation` in the cautious-rollout set (`settings.intent_escalate_relations = "correction,topic_switch"` — measured on synthetic multi-turn cases: both 3B candidates produced schema-valid JSON every time yet still mis-routed exactly these two relations to `clarification`/`schema_exploration`).
4. **Verifier** (`run_verifier`) — the tenant's own larger narrative-purpose model (whatever provider they've configured in M9) re-decides, constrained to a narrowed `candidate_routes()` set. **Must be re-passed through `normalize()` as the LAST step** — forcing a relation from wording markers is literally what *causes* escalation in step 3, so trusting the verifier's raw output unnormalized would let it silently overwrite a correctly-forced relation, defeating the reason escalation fired in the first place.
5. **Fallback** — if the verifier is unavailable or invalid, `salvage_without_verifier` narrowly recovers relation-only escalations and lightweight-originated clarifications; anything else becomes `clarification_required`, never a guessed query. The reason recorded (`verifier_unavailable` vs `ambiguous`) is honest about which, so an outage doesn't read as the user's fault.

**The contract** (`intent/contract.py`, `PROMPT_VERSION = "intent-v4"`) is four orthogonal dimensions instead of one flat label: `route` (`sql_query | schema_exploration | previous_result_action | conversational | clarification_required`, drives graph routing) × `relation` (`new_topic | continuation | refinement | correction | topic_switch`, drives history policy) × `analytical_operations`/`presentation_action`/`chart_type` (narrative focus and post-processing) × `result_operation` (`rerender | export | answer`, disambiguates "export that" from "which district is highest?" on the `previous_result_action` route). A legacy single-label projection (`to_legacy_intent`/`legacy_intent_to_route`) keeps every existing consumer — the frontend stage label, `chat_messages.intent`, narrative focus — working unchanged.

**`intent/deterministic.py`** — narrow, whole-message-only regex detectors that never spend an LLM call: greetings, acknowledgements, pure references with no history ("do the same again" → clarification), negative feedback with no new info, correction/topic-switch wording markers, vague requests, and `result_cannot_answer()` (see the previous-result guards below).

**`intent/context_policy.py`** decides what conversation history SQL generation sees, keyed on `relation`: `new_topic`/`topic_switch` get none; `continuation`/`refinement` get only the current topic's turns (segmented at the last topic-boundary AI message via `segment_current_topic`), with SQL included; `correction` gets the same plus `corrected_by_user=True` flagged on the corrected assistant turn, so the model treats that prior SQL as possibly wrong. Nothing is deleted from the DB — this is a per-turn read projection only.

**`intent/history.py`** builds the classifier's OWN input — a compact, XML-escaped block (last `intent_history_turns=3` turns, one-line assistant summaries, previous route/outcome, previous-result row count + column names, glossary term *names*) — deliberately separate from the history `sql_generator` sees, which includes full SQL. Routing has no business seeing SQL (an injection surface and pure token noise for what is a classification decision), so it never does.

**`intent/clarification.py`** renders what the user sees on `clarification_required`: the model's own generated question if `is_usable_question()` passes it (10-300 chars, contains "?", no SQL/markup injection), else a fixed template keyed by reason. Fixed text is deliberate — templates fire exactly when a model failed or disagreed, the worst moment to depend on one for wording.

**A clarification answer used to get silently dropped.** A clarification turn persists with `relation=NULL`, and a bare-fragment reply ("May 2023 for employee 000323") superficially resembles a `new_topic` — if the classifier read it that way, `context_policy` handed SQL generation zero history and the model had no idea what the fragment was answering, producing a re-ask loop. Fixed via `intent/history.py::awaiting_clarification()` + `looks_like_an_answer()` forcing `relation=refinement` whenever the prior assistant turn asked a question and this message reads as its answer rather than a new one.

`chat_messages.route`/`relation` persist the decision (Alembic `0014`). Benchmark routing with `eval/intent_runner.py`.

**Report export (agent tool-calling loop):** before classification, `export_detector_node` (`agent/nodes/export_detector.py`) deterministically checks whether the message also asks for a PDF/Excel export — either combined with a fresh data question ("show district-wise accounts and then a pdf report") or as a standalone follow-up referencing the previous turn ("now export that as excel", which pre-loads that prior turn's stored result from `ChatMessage`/`NLQueryHistory` and skips the SQL pipeline entirely). If requested, `export_tool_node` (`agent/nodes/export_tool_node.py`) runs a genuine ReAct tool-calling sub-agent (`langgraph.prebuilt.create_react_agent`, bound to `generate_pdf_report` / `generate_excel_export`) that decides which tool(s) to invoke — falling back to a deterministic call keyed off `export_detector_node`'s regex hint if Ollama tool-calling itself fails or calls nothing. The tools' underlying document generation is 100% deterministic Python (`agent/tools/pdf_tool.py`, `agent/tools/excel_tool.py`) — the LLM only ever picks which tool to call, never touches the actual rows/SQL. The PDF is insight-only (narrative + a server-side matplotlib-rendered chart, see `chart_renderer.py` — no SQL shown, unlike `insights/pdf_generator.py`'s conversation-transcript export, itself dead code — see Module 4); the Excel export is the raw tabular result. Generated files are archived to the SAME `chat_artifacts` table/MinIO bucket as CSV/chart-spec artifacts (`artifact_type` `pdf_report` / `excel_export` — see `012_add_report_artifact_types.sql`), best-effort, in `chat/service.py` right before the `export_ready` socket event fires.

**Visualization payload:** `visualization_node` calls `visualization_builder.build_visualization()`, which returns the exact `{vizType, title, data}` envelope `VISUALIZATION_SPEC.md` defines. **Only 9 of the spec's 12 `vizType` values are auto-detected today** — `kpi_card, pie_chart, bar_chart, stacked_bar_chart, line_chart, scatter_plot, pivot_table, map, data_table` (see `_detect_candidates` in `visualization_builder.py`). `waterfall_chart`, `sankey_diagram`, and `gauge_chart` are deliberately excluded from auto-detection (per that module's own docstring) — the frontend has full renderer components for all 12 (`web/app/component/visualization/`, demoed on `/viz-demo`), but nothing in the backend pipeline currently produces those 3 payload shapes from a live query. `app/core/chart_renderer.py` (used only to rasterize a static PNG into PDF exports) has the same 9/12 coverage and gracefully falls back to a plain table for the other 3.

**Validator scope fixes (2026-10-18).** `find_hallucinated_columns` resolves each
qualifier in its own sqlglot scope (`traverse_scope`): a CTE/derived-table
qualifier is skipped (its outputs are not in the DDL), a base table is checked
as before — it used to reject valid CTE queries ("e.emp_code, d.day").
`find_unauthorized_tables` no longer treats CTE names as tables (every CTE query
was blocked for non-admins) and, on Oracle only, exempts DUAL unqualified,
`SYS.DUAL` or `<configured schema>.DUAL`. The governance walkers
(`find_restricted_columns`, `find_referenced_columns`, `map_output_columns`) use
the fail-safe `_alias_union` (an alias reused across scopes is checked against
every table it names); `_source_tables` was removed. Masking now also consults
`map_output_origins` (output column -> source (table, column), through aliases,
CTEs and derived tables): a renamed confidential/PII value (`SELECT ssn AS x`,
or renamed inside a CTE) used to escape masking because only the OUTPUT name
was matched. `check_cartesian_join(sql, primary_keys, engine)` exempts a
provably single-row side (all PK columns `= literal` under ANDs, an aggregate
CTE/derived table without GROUP BY/window/set-op, bare DUAL without CONNECT BY);
PKs come from the rendered DDL (`primary_keys_from_schema_context`); the regex is
only the parse-failure fallback.

**Prompt corrections (2026-10-18).** Rule 4 and every dialect note: UPPER() on
both sides for free text and labels only; codes, statuses, flags, identifiers
and code-domain values compared exactly (generated SQL had `UPPER('200')`).
Oracle prompts carry a ≤6-line conditional pattern block (bounded calendar via
CONNECT BY over DUAL, raw date ranges + pre-aggregation when equivalent,
EXISTS/NOT EXISTS without functions on large-table columns, never drop a
condition for speed). `sql_generator` logs and stores `prompt_composition`
(per-block character counts; `context_builder.render_join_block` is shared so
nothing re-parses the prompt).

**Write protection is FOUR layers, and only the last one is a real guarantee.**
`_DML_RE` regex (in `safety_validator` and again in `validate_sql`) → sqlglot AST
write-node walk in `validate_sql` (fails CLOSED on a parse error) → a
**database-enforced read-only transaction** → and, independent of both the model and the
parser, **a read-only DB user on the datasource**.

That third layer used to exist for PostgreSQL only (`conn.transaction(readonly=True)`).
Oracle now issues `SET TRANSACTION READ ONLY` per borrow — which matters more there than
anywhere else, because **Oracle DDL implicitly commits**, so the incidental "nothing calls
commit()" mitigation is worth nothing against a `DROP` or `TRUNCATE`. A violation raises
`ORA-01456`, deliberately kept OUT of `_ORA_PERMISSION_CODES` so it isn't mis-reported as a
missing grant. MSSQL has no `SET TRANSACTION READ ONLY` and `ApplicationIntent=ReadOnly` is
**not a security control** (it only affects Always On routing); the guard there is
`conn.rollback()` in the `finally`, which also fixes a real leak — pyodbc defaults
`autocommit=False` and nothing ever committed or rolled back, so every query left an open
transaction holding locks when the connection returned to the pool.

**Register NL-to-SQL datasources with a read-only database user.** It is the only
protection that holds if the parser or the model is wrong.

**The `_DML_RE` pre-check runs on a literal-stripped copy of the SQL, not the raw text.** It used
to run directly against the raw SQL string, so `SELECT COUNT(*) FROM activity_log WHERE action =
'DELETE'` was blocked outright as a write operation — `\bDELETE\b` matched inside the string
literal. `sql_validator.strip_string_literals()` blanks single-quoted literal CONTENTS (replacing
each with `''`, preserving token structure) before the regex runs, in both `safety_validator.py`
and `validate_sql`. This does **not** weaken write protection: only literal contents are touched
(`DELETE FROM t WHERE x = 'a'` still matches on its leading `DELETE`), double-quoted identifiers
are left alone (those are real object names, not data), and the sqlglot AST write-node walk plus
the read-only transaction/DB-user layers above are completely untouched — this only fixes the
fast pre-check's false positives on ordinary status/action columns.

**Prerequisite:** run `POST /{ds_id}/index` at least once per schema before using `/query`. Re-run after bulk annotation changes (single-table saves auto-reindex via M2 background task).

**Indexing is INCREMENTAL and the query path keeps itself honest.** `index_schema` compares each table's freshly built document against the `embedded_text` stored beside its vector **and the embedding model against `embed_model`** (migration `027`), embedding only what changed — authoritative rather than heuristic, since a vector is a pure function of *(document, model)*, and it catches deletions that no `updated_at` can express. **The model half is not optional:** M9 lets an admin switch the embed model from the Settings modal, which changes no document, so a document-only comparison keeps every stored vector and leaves one index holding vectors from two models whose cosine distances are not comparable — silently, with no error and no log line. `embed_model` stores `provider:model` (the provider counts — the same model served by Ollama and OpenRouter is not guaranteed to produce identical vectors) and is resolved through `llm_factory.get_embed_fingerprint()`, never read off the embedder object, because `index_schema` needs it *before* it knows whether anything must be embedded at all. A `NULL` means "unknown provenance" and is deliberately treated as stale. A repeat index of an unchanged 39-table schema went 15.1s → 0.26s. `IndexSchemaRequest.force` re-embeds everything, for when the VECTORS are suspect rather than the documents. Two prerequisites made this possible and are load-bearing: the relationships query in **both** index paths uses `SELECT DISTINCT ... ORDER BY` (without the order the document is non-deterministic and every multi-FK table looks changed on every run; without DISTINCT, real duplicate `table_relationships` rows repeat in the document).

`context_loader` calls `context_builder.ensure_index_fresh()` on every SQL turn, which always runs a cheap membership reconcile (metadata-DB only — two indexed SELECTs and a conditional DELETE, 20-40ms) and blocks on embedding only when the schema has nothing usable yet. This replaced a `COUNT(*) == 0` gate that one stale row suppressed forever, which is how 89 undocumented ORBHRM tables sat in the index competing for the fixed top-12 until someone POSTed `/index` by hand. It is the single choke point for socket chat, REST `/query`, resumed conversations and the external API. `POST /index` now bumps `context_version` and invalidates the result cache **only when it actually changed something** — unconditional invalidation would thrash the cache on every no-op source selection.

**Only tables with curated content are indexed.** `is_indexable_table()` requires a description or at least one annotated column; `reconcile_deviations` creates a stub row for every live table, and such a table's document is a bare keyword list that out-ranks properly documented tables against a fixed top-12. Three code paths share that one predicate (`index_schema`, `index_single_table`, `reconcile_index_membership`) — a disagreement would have one evicting exactly what another re-adds.

### Table retrieval — hybrid, LLM-reranked, and (as of this pass) one implementation

`context_builder.py::select_relevant_tables()` is the ONLY table-selection code
path — `agent/nodes/table_selector.py::table_selector_node` is a thin adapter
around it, genuinely so. **This was not always true, and the fix is worth
knowing even though it has landed.** The node used to run a SECOND,
independent selector: a single dense channel
(`ORDER BY embedding <=> :q_vec LIMIT 12`) with its own no-embeddings and
embed-failure fallbacks, reachable from socket chat, REST `/query` and the
external API — every user-facing path — while the hybrid fusion below was
reachable only from `POST /{ds}/generate`. Every retrieval number ever
measured against `select_relevant_tables()` directly therefore described code
no real user executed. Don't reintroduce a second selector in the node; if you
see this described elsewhere as "two implementations that have drifted," that
state is fixed.

**Three channels fused by Reciprocal Rank Fusion** (`rank_fusion()`,
`_RRF_K = 60`) at `_CHANNEL_DEPTH = 30` per channel, cut to
`MAX_TABLES_IN_CONTEXT = 12`:

1. **document** — cosine over `embedding`, the whole-table document (identity +
   description + every column's prose). The original single channel.
2. **heading** — cosine over `heading_embedding`, identity + description only
   (migration `026`). Rows with a NULL heading vector are **excluded, not
   sorted last**, so pre-026 rows cannot pollute the ranking.
3. **lexical** — Postgres full-text `ts_rank_cd` over `embedded_text`, gated on
   `settings.retrieval_hybrid_enabled` (default `True`; off leaves only the
   document channel).

RRF is used because cosine similarity and `ts_rank_cd` are not comparable
numbers but their RANKS are — agreement across channels beats a single first
place, and no channel needs its score calibrated against the others. Ties
break on the document channel's order so results are deterministic. A channel
that throws returns `[]` and is dropped, never fails the turn — a missing GIN
index must not cost the user an answer.

**Why hybrid exists.** Measured on ORBHRM: "How many employees are there in
the employee master?" ranked `PYEMPMAS` **24th of 29** on the document vector —
its own description diluted by 17,514 characters of column prose — but **1st**
on the heading vector. For a question whose match lives in column detail, the
ordering reverses. Neither channel wins everywhere.

**The lexical channel used to be inert on 11 of 20 golden questions.**
`plainto_tsquery` ANDs every term, so any table document missing even one word
of a multi-word question scored zero. `settings.retrieval_lexical_or_enabled`
(default `True`) switches it to OR-ed lexemes (`_TSQUERY_OR`, each lexeme
`quote_literal`-escaped so a value like `http://evil.com/a:b` can't be parsed
as tsquery weight-label syntax) — took recall@12 from 32/34 to 34/34 on that
gate. `websearch_to_tsquery` was tried first as "the obvious fix" and measured
identical, since it also ANDs unquoted terms.

**`table_reranker.py` — an LLM rescue pass for bridge tables, the one failure
class no embedding channel can catch.** Gated on
`settings.retrieval_llm_rerank_enabled` (default `True`). A bridge table
needed only to JOIN two others ("leave applications by division name" needing
an employee↔division bridge) shares almost no vocabulary with the question, so
it can rank outside the top 12 on every channel even after fusion. When the
flag is on, `table_selector_node` retrieves *wider* than the prompt can hold
(`table_reranker._CANDIDATE_DEPTH`, not `MAX_TABLES_IN_CONTEXT`) so there's
something to rescue from; an LLM call (purpose `"sql"` — the strongest
configured model, not `"narrative"`, because the small local model regressed
one case the strong model didn't) is shown a compact "table of contents" —
heading text + foreign keys, including any `join_rule` override, see composite
joins below — over the top-24 fused candidates and asked which are needed. It
can only **promote, never invent**: output is validated case-insensitively
against the candidate list, an unparseable/erroring/empty reply fails open to
the untouched fused ranking, and `_MAX_PROMOTIONS = 6` caps how many of the 12
slots one call can claim. Measured EKYC 34.48%→55.17%; ORBHRM 55%→60% but a
wash there specifically (3 fixed, 2 broken), since ORBHRM's retrieval was
already near 100%.

**Retrieval is now topic-aware on follow-up turns (R3), closing a real
column-validation gap.** `table_selector_node` used to embed the bare current
message even on a dependent turn, so a refinement like "and in April?"
retrieved on that fragment alone and the topic's own table could fall out of
the top-12 (measured: recall@12 7/11 for follow-ups as typed vs 11/11 with the
topic-opening question prepended — `PYHOLTAB` rank 22→2, `PYATNYER` 26→2). The
turn usually still *answered* correctly because the previous turn's SQL sits
in the generation prompt and the model copies the table name out of it — but
it was then writing SQL against a table whose DDL was never in context, and
`find_hallucinated_columns` silently skips column-checking any table it has no
column list for. `_topic_aware_question()` now prepends the topic-opening
question (found via `intent/context_policy.py::segment_current_topic` —
deliberately not re-derived here, so a second definition can't drift from it
the way the two selectors once did) whenever `relation` is one of
`intent/contract.py::DEPENDENT_RELATIONS`.

**Adaptive-k is a deliberate no-op — `MIN_TABLES_IN_CONTEXT ==
MAX_TABLES_IN_CONTEXT`.** Three separate narrowing attempts all regressed the
30-case eval gate and are kept in the code, not deleted, as a documented dead
end: ceiling 12→8 (dropped `applicant` from a profession-count question; the
model emitted a hardcoded `0` and charted zeros), R1 query enrichment
(72.41%→62.07%), R2 adaptive similarity-ratio cut (72.41%→68.97%, and slower —
p95 72.5s→82.6s). On this schema the similarity tail (observed top scores only
~0.32–0.45) isn't discriminative enough to trim safely; a needed table
genuinely ranks 9th. `_adaptive_cut()`/`SIMILARITY_RATIO = 0.75` and
`test_adaptive_k.py` stay in place so re-enabling is "restore," not "rebuild"
— don't re-enable without a fresh measurement, and if you do, it belongs
inside `select_relevant_tables()` applied to the FUSED ranking, not to one
channel's raw cosine scores.

**`column_pruner.py` (Phase 3, `settings.ddl_column_pruning_enabled`, default
`True` since 2026-10-23) prunes COLUMNS, not tables** — a finer axis on the same idea, still
off because its failure mode is worse than table-pruning's. Two tiers per
selected table with ≥`_MIN_COLUMNS_TO_PRUNE = 20` columns: Set A is
unconditional and never budgeted away (PKs, FKs, resolved join columns,
date/timestamp columns, declared lookup/display-label columns); Set B is
ranked-and-capped (`_MATCH_BUDGET = 15`) by matching question terms against
column name/annotation. Measured 1,979→731 columns (37%) with zero
needed-column drops on the ORBHRM golden set — but a missing *column* (unlike
a missing table) makes the model silently substitute a present-but-wrong
column and return a confident, wrong number, with nothing to raise an error.
Applies to the first generation attempt only; any retry sees full DDL.
`select_ddl_columns()` is called by both `build_schema_context` (what the
model sees) and `get_known_columns` (what the hallucination checker treats as
legitimate) — the same structural-parity requirement Module 2's governance
section documents for those two functions, now shared by a second caller.

**Turned ON 2026-10-23, and the DDL is now budgeted on two axes.** The
generation prompt was measured at 147k chars with the schema DDL 69% of it
(~36.8k tokens a case), while column precision against reference-parsed ground
truth was **0.019–0.023** — under 2.5% of the columns shown are used by a
correct answer. Mean need: 4.0 tables, 17.4 columns.

Three findings reshaped the fix:

1. **The flag had never pruned anything in production.** Both call sites were
   gated `if mode == "legacy"`, and the shipped path is `selective` — which
   bounds how much ANNOTATION a column gets while deliberately retaining every
   column's existence. Pruning now applies in every mode; both call sites
   changed together, preserving the parity invariant above.
2. **~98% of the DDL is prose, not structure.** A census of one rendered
   context (72,478 chars, 380 lines): column lines 191 lines / 37,822 chars
   (52.2%), comment lines 121 / 33,269 (45.9%), `CREATE TABLE` frame 1.4%.
   Mean 198 chars per column line, one column line at 1,140 and one "Extended
   table semantics" block at 4,015. This is why pruning 60% of columns bought
   only ~15% of the context — a question-aware selector keeps exactly the
   columns carrying the long annotations. Hence `ddl_column_annotation_max_chars`
   (160) and `ddl_table_prose_max_chars` (400); 0 disables either. Data-quality
   warnings and runtime instructions are prefixed AFTER the cap, so no safety
   text can be truncated, and truncation is marked with an ellipsis so a
   half-stated rule cannot read as a complete one.
3. **Rule-named columns are invisible to the question**, and this is what made
   pruning safe. The first selector scored 0.556 needed-column recall and its
   misses were systematic, not random: `PYCOMCDE` / `COMPANY_CODE` / `COMPCODE`
   plus `PYSTRDTE`, `PYENDDTE`, `ABSENT_FROM`, `ABSENT_TO`, `PYVLDFLG`,
   `PYJOINDT`, `PYSTDATE` — company-scope, validity-window and
   employment-window columns the curated rules REQUIRE and no question ever
   names. No question-driven selector can recover them, by string match or by
   embedding. A floor of 57 rule-named columns (extracted from the enabled
   query rules and the curated dialect, intersected against real column names)
   took recall 0.556 → 0.994. A narrow validity-RANGE name rule
   (`EFFDTFROM`/`EFFDTTO`) closed the last pruning-attributable miss; it keys on
   the NAME because `data_type` is NULL for every column on several tables
   (migration 019 added it with no backfill).

Measured on 15 dev cases against reference-parsed ground truth: `k=8` reaches
**0.994 recall — identical to the full DDL**, whose only miss
(`PYLEVAPR.APPROVED_LEAVES`) is an annotation gap rather than a pruning
failure. Mean DDL **79,378 → 39,073 chars (−50.8%)**: prune alone −14.7%, caps
alone −37.6%. The blanket "keep every DATE column" rule was removed — it cost
~86 columns a case and is redundant now that the rules supply the dates that
matter.

Rejected on evidence, not assumption: **embedding-ranked column selection**
(same recall as lexical at every k, more tokens, an extra round trip) and
**floor-only** (k=0 drops `PYCODMAS.PYYRLORG` and five further columns).
`k=4` saves 8% more DDL but loses `ABSENT_APPROVAL_APPLICATION.APPLY_DATE`;
recall protects the answer while precision only buys tokens, so 8 was chosen.

**This is a context-size result, not yet an accuracy result.** CHESS
(arXiv 2405.16755) reports its own schema selector as "boosting system accuracy
by approximately 2% and reducing the number of LLM tokens by ×5" — a 2-point
effect is invisible against this suite's ~±17-point bootstrap interval, so
pruning should be expected to pay for itself in cost and dilution rather than
in a visible accuracy jump.

**`code_grounding.py` (`settings.code_domain_grounding_enabled`, default
`True` since 2026-10-22) tells the SQL model what a code column's actual stored values are**
(e.g. `PYLEVTYP = 'LV003'` for "sick leave") — the model sees schema, never
data, and can't derive a code literal by reasoning about a column name alone.
Selection is structural, not semantic: derived from the discriminator literal
already stored in `table_relationships.join_condition` (migration `0015`),
because vector search over embedded domains was measured and doesn't separate
a correct hit from a wrong one (0.2386 vs 0.3236 — no usable floor). Small
domains render in full rather than filtered to question terms, because
filtering was measured to drop the correct answer whenever the organization's
vocabulary and the data's stored labels disagree.

**Turned ON 2026-10-22, and coverage raised from 6 rows to 81 BY MEASUREMENT.**
The module's "+1 case is why this stays OFF" result was taken when only **6**
`table_relationships` rows reached a registered lookup source, all from
`PYEMPMAS`/`PYATNYER` — `PYLEVAPR`, the leave-application table whose
`PYLEVCDE` motivated the module, had none, so every leave question grounded
nothing.

`eval/curation/discover_code_references.py` now derives the referencing columns
**from the data** rather than from column names, and that distinction is
load-bearing in this schema: `PYGRDCDE` reads as "grade" but its domain holds
ADMIN / STELAR / HIKMAH, and `PYLEVDTL.PYDEPCDE` reads as "department" while
carrying a DV division code — a name-matching pass mis-declares both, and a
wrong `join_condition` is worse than none because it renders a join that
matches nothing and reports zero. Because `reference_format` is
`concatenated`, a referencing column stores `PYHDRCDE || PYSOFCDE` ('DG000'),
so the two-character prefix IS the domain identity and value containment
settles the mapping with no threshold to tune. Result: **81 rows, 25 distinct
domains** (was 13 rows / 8 domains), covering 80 columns across the annotated
tables.

**The ceiling is the DATABASE, not the curation — 76/76 is not attainable.**
Classified all 1,058 short character columns in the live 117-table schema
(`eval/curation/diagnose_unreached_domains.py`): 104 concatenated (29 domains),
**415 EMPTY — no non-null value anywhere**, 426 not codes at all, 109 bare-code
columns whose values are contained by zero or by many domains, and 4 bare-code
columns with a unique container that add **no** new domain. So 47 domains have
no value evidence of any referencing column, because the tables that would
reference them are unpopulated in this database — `PYHISMAS` (52 empty
columns), `PYDOCMAS`, `PYDEPMAS`, `PYEOSBFT` and the appraisal / education /
training tables. The appraisal family (AL, AR, EC, MG, OF, OV, PG, PR, RT, SU,
WT), the education family (DB, EL, CL, SB, IN) and the district families (BL,
CG, DK, KL, RJ, SL, DI) are all in that set. Widening the scan from the 61
annotated tables to all 117 live ones adds only 2 domains, so undocumented
tables are not the gap either. Declaring the rest would mean choosing the
column by NAME — the one method already shown to mis-declare two of the eight
original rows — so it is deliberately not done.

Verified free (metadata DB + target reads, no LLM): the module docstring's own
worked example, "How many sick leave applications in April 2023?", now grounds
LV where it previously grounded nothing. **This is a coverage fact, not an
accuracy result** — no paid before/after run has been made against the 81-row
coverage, and the `IT OVER-FIRES` caveat in the module docstring still stands
unmeasured.

Alongside it, `is_relevant` gained singular/plural matching on the VALUE labels
(`_term_variants`). Containment is asymmetric and English puts the plural on
the side we search WITH: "Who are the executives?" grounded 0 domains while CT
was reachable and held the literal `EXECUTIVE`. The variants are deliberately
withheld from the domain-label and column-annotation channels — "employees"
appears in nearly every question against an HR schema, and depluralising it
there matched every employee-referencing domain by construction, measured as
"How many employees joined in 2023?" going from one grounded domain (777 chars)
to four (1,807). Two homonym false positives remain and were left alone rather
than narrowed, since narrowing against them would be tuning on the dev split:
"leave **applications**" reaches the job title `APPLICATION ENGINEER`, and
"**employees**" reaches `CONTRACTUAL EMPLOYEE`. The pre-existing noise is the
same shape and needs no variants at all ("leave" -> `APPLIED FOR LEAVE`,
"joined" -> `REJOINED`).

The separate SEMANTIC path (`code_domains/retrieval.py`, used by
`table_selector`, `CODE_DOMAIN_MIN_SIMILARITY = 0.30`) was left at its floor.
A 30-question dev retrieval-only trace re-derived the value and reproduced the
"no usable floor" finding above: rank-1 similarity has median 0.3004 but the
0.17-0.26 band is noise — lateness questions rank `CM` (banks) first at 0.1842
and absence questions `SL` (Sylhet districts) at 0.1892 — while >=0.37 is
almost all correct. Lowering the floor to 0.25 to admit `CT` (0.2721) and `LV`
(0.2692) would have admitted that band with them. Trace:
`api/eval/benchmark/2026-10-22/code_domain_trace_dev.json`.

**Composite/discriminated joins — a naive column-pair join hint is sometimes
worse than none.** ORBHRM stores some lookup codes without a type prefix
(`'310'`) in one place and with one (`'DV0310'`) in another, and a single
lookup table serves three different domains distinguished only by a
discriminator column. A plain `A.col = B.col` relationship renders a join that
matches nothing at all — it *looks* like a real hint, which is worse than
having none. Migration `025_relationship_join_condition.sql` adds a verbatim
`join_condition`/`join_rule` override on `table_relationships` that must win
over the naive column-pair rendering everywhere a join hint reaches the model
— both `table_reranker.py`'s table-of-contents and the DDL/context the SQL
generator actually sees.

**Retrieval/generation feature flags** (`api/app/core/config.py`):

| Flag | Default | Effect |
| --- | --- | --- |
| `retrieval_hybrid_enabled` | `True` | 3-channel fusion vs. document-vector-only |
| `retrieval_lexical_or_enabled` | `True` | OR- vs AND-ed lexical channel terms |
| `retrieval_llm_rerank_enabled` | `True` | LLM bridge-table rescue re-ranker |
| `ddl_column_pruning_enabled` | `True` | Phase-3 column-level DDL pruning (rule-aware floor) |
| `ddl_column_match_budget` | `8` | Question-matched columns kept per table |
| `ddl_column_annotation_max_chars` | `0` | Per-column annotation cap disabled; 160 was an experimental arm, not the final accepted default |
| `ddl_table_prose_max_chars` | `0` | Per-table prose cap disabled; 400 was an experimental arm, not the final accepted default |
| `code_domain_grounding_enabled` | `True` | Show code-column literal values in the prompt |
| `semantic_critic_enabled` | `True` | LLM semantic critic (the two deterministic pre-checks below always run) |
| `semantic_critic_llm_purpose` | `"sql"` | Which model purpose reviews the SQL (`sql` / `narrative`) |
| `semantic_critic_reasoning_effort` | `"high"` | Reasoning effort requested from the critic model |
| `critic_schema_context_chars` | `24000` | Cap on the critic's schema text (whole `-- Table:` sections) |
| `critic_fail_final_action` | `"warn"` | `execute` / `warn` / `block` when concerns survive the one revision |
| `narrative_show_review_caveats` | `False` | Write the "⚠ Unresolved reviewer concern" banner into the answer (2026-11-02: hidden; `review_caveats` still kept) |
| `narrative_show_data_quality_caveats` | `False` | Write the "⚠ Data-quality caveat" banner into the answer (2026-11-02: hidden; `data_quality_caveats` still returned, and the narrative model is still told which columns are masked) |
| `critic_persist_mistakes_enabled` | `False` | Persist "confirmed" critic findings to `m3_known_mistakes` (was `True`) |
| `query_rules_max_chars` | `12000` | Budget for the "### DATA SOURCE RULES" prompt block (whole rules only; raised from the earlier 8000) |
| `code_domain_top_k` / `code_domain_min_similarity` | `5` / `0.30` | Structured code groups (category / hierarchy) retrieved per question |
| `code_row_top_k` / `code_row_min_similarity` | `15` / `0.30` | Annotated lookup rows per question; the floor applies to dense-only hits |
| `query_rules_max_required_tables` | `8` | Cap on rule-required tables appended per question (0 = off) |
| `semantic_critic_timeout_seconds` | `180` | Deadline per critic LLM call (timeout -> `skipped_error`, fail open) |
| `few_shot_enabled` / `known_mistakes_enabled` | `True` | A/B switches: off skips the block's DB/embedding work |
| `reviewed_feedback_in_prompts_enabled` | `False` | Curator-reviewed thumbs-down diagnoses and corrected examples in SQL prompts; turn on only after a paired evaluation |
| `nl_query_statement_timeout_seconds` | `150` | Per-statement timeout on all three engines (was 30, then 120) |
| `intent_classifier_mode` | `"active"` | `legacy` / `shadow` / `active` (see Intent classification above) |
| `question_rewrite_validation_enforced` | `False` | Whether `intent/rewrite_validation.py` may reject a resolver rewrite; off = checks only log `question_rewrite_validation_advisory` (since 2026-11-02 — its word rules refused correct rewrites) |

**Companion tables — added 2026-10-14, withdrawn 2026-10-17.** A curated
per-table list (`table_annotations.companion_tables`) that `table_selector`
appended after the top-k. Withdrawn because (1) in later test runs the SQL
models used the rule tables even when retrieval had NOT selected them — table
presence was not the binding constraint, the business rules were; (2)
auto-appended tables reach the context whether relevant or not, enlarging every
prompt that touches the parent table. Query Rules (below) replace it: they add
guidance text, never tables. Revision `0023_error_kind_companions` keeps its id
but now adds only `nl_query_history.error_kind`; a database where the column
was added by hand drops it manually AFTER the new code is deployed and restarted
(`ALTER TABLE table_annotations DROP COLUMN IF EXISTS companion_tables;` —
earlier breaks every `select(TableAnnotation)` of the old code). v4 annotation
export files (which carried the field) still import; the key is ignored with
one info log line.

**Datasource query rules (2026-10-17, `m3_query_rules`, revision
`0024_query_rules`, module `app/modules/query_rules/`, "Query Rules" tab).**
Measured on two SQL models: for multi-clause business definitions the model
builds almost the right query and drops one or two clauses — a different one
each time — and each missing clause moves the answer by hundreds. Cross-table
conventions ("a current employee is …", "attendance counts only employees inside
their employment window") could previously live only inside one table's
annotation: absent when that table was not selected, buried in long schema text,
and cut from the critic's capped context. A rule is a short convention per
(datasource, tenant, schema): `title` (≤120, unique per scope), `rule_text`
(≤2,000), optional verified `example_sql` (≤4,000), `scope` `always` | `tables`
(+ `trigger_tables`, required non-empty for `tables`, validated against
`hierarchical_retrieval.current_tables()` with canonical casing — unknown names
422), `enabled`, `priority` (lower first). The shared validator is
`query_rules/rendering.py::validate_rule_fields` (API + import).
- **Deterministic, never similarity**: `table_selector._with_query_rules` runs
  after value grounding on the FINAL `selected_tables` — every enabled `always`
  rule plus every `tables` rule whose triggers intersect (case-insensitive),
  ordered priority-then-title, rendered by the pure `render_query_rules` keeping
  WHOLE rules under `query_rules_max_chars` (dropped ones logged and kept in
  `query_rules_dropped`). One savepointed read; any error (including a DB
  without `0024`) fails open to no rules. State keys `query_rules_context` /
  `_applied` / `_dropped` are declared in `NLQueryState` and seeded in
  `_initial_state`.
- **Rule-required tables (2026-10-18, revision `0025_rule_required_tables`).**
  A rule may declare `required_tables` (both scopes, ≤ 8, resolved like
  triggers). Measured on six attendance questions: a rule clause whose table
  was listed in the prompt was applied every time; unlisted, 1 of 15 — the
  manifest and rules 2/3 forbid unlisted tables. When a rule APPLIES its
  required tables are appended after the selection (`rule_required_append`
  trace, permission-filtered via `allowed_tables`, capped by
  `query_rules_max_required_tables`; dropped-over-budget rules contribute
  nothing), then the rules are recomputed ONCE on the extended selection (one
  bounded pass, no fixed point) — `query_rules/service.compose_rules_for_selection`,
  shared with the preview endpoint (which does not permission-filter). Not
  the withdrawn companion tables: tied to a curated rule, applies only when the
  rule applies, visible in the rule, capped, permission-aware. State keys
  `rule_required_tables`; `query_rules_applied` entries carry
  `required_tables`. With rules, rule 3 also allows "a condition a DATA SOURCE
  RULE below gives (EXISTS / NOT EXISTS against a listed table)" and one
  sentence after the block says every rule table is listed and all of a
  bearing rule's conditions are required. Byte-identical without rules.
- **Adds text (and its required tables) only** — never a SQL rewrite. `build_sql_prompt`
  takes `query_rules_context` and renders it directly BEFORE the history block
  in every template (after schema, joins and dialect notes; closest to the
  question), heading `### DATA SOURCE RULES (written by this database's data
  team — apply every rule that bears on the question)`, each rule as
  `-- [title]`, text, and a fenced example under "Verified pattern — adapt,
  don't copy blindly". It lives in `prompt_arguments`, so the first attempt,
  every syntax/execution/critic retry and the non-streamed recovery all carry
  it. Not in the prepended few-shot/known-mistakes/glossary area.
- **Critic**: the same block as its own section outside
  `critic_schema_context_chars` (like `resolved_terms`), with one sentence that
  makes DATA SOURCE RULES count as documented rules (traceable; a missing
  rule-required condition may be reported only by quoting the rule). That
  sentence lives inside the section, not in the static prompt, so the critic
  prompt stays byte-identical without rules.
- **Neutral**: no rules → byte-identical SQL and critic prompts
  (`tests/test_query_rules.py`).
- API `/api/v1/query-rules/{ds}?schema_name=` — list (with `budget_chars`,
  `always_chars`, `trigger_table_options`), create, PATCH (presence-aware,
  re-validated on the merged row), delete, `POST …/preview`
  (`{question?, selected_tables[]}` → applied/dropped + exact block; no table
  selection of its own). Auth exactly as `code_domains`: read
  `api:datasource:read` + datasource scope, write `feat:annotation:edit`. Every
  write calls `invalidate_datasource` + `bump_context_version` before commit.
- Portability: format **v6** (2026-10-18) adds per-rule `required_tables` (absent
  key = keep stored on merge / none on create; unknown names removed and
  reported in `skipped_rule_required_tables`, the rule kept). v1-v5 import.
- Portability: annotation export format **v5** carries a top-level
  `query_rules` array (v1-v4 import; v4 = withdrawn companions). Merge upserts by
  title and never blanks a field; replace replaces the schema's rules — only when
  the file has a `query_rules` key, so an older file never wipes them; a rule
  whose trigger tables are not current in the target is skipped and named in
  `skipped_query_rules`.

**Ollama models required** (pull before using M3):

```bash
ollama pull nomic-embed-text   # embeddings
ollama pull sqlcoder:7b        # SQL generation
ollama pull llama3.1:8b        # narrative generation
ollama pull granite4.1:3b      # optional local profile; configure INTENT_MODEL and INTENT_PREFER_LOCAL=true
```

### Semantic critic — the one gate that reads the question, not just the SQL

`agent/nodes/semantic_critic.py::semantic_critic_node` runs between
`syntax_validator` and `sql_executor`. Every gate before it checks a property
of the SQL in isolation — is it a write, does it parse, do the columns exist —
none compares the SQL back against the QUESTION, so a query can be safe,
valid, and executable while being confidently wrong. Three baseline failures
are exactly that shape and all execute cleanly: a unit mismatch
(`executionTime > 1000` against a column documented in seconds), a grain error
(`GROUP BY code, name` when the question asked for one row per code), and a
dropped row limit. Verified against a bare, unannotated two-table schema with
no InsightX context at all that the same model still produces the grain error
— no amount of better retrieval, join pruning, or richer DDL reaches this
class; it needs a reviewer that reads the question.

**Two deterministic pre-checks run unconditionally — before any LLM call, and
even when `semantic_critic_enabled=False`:**
1. **Cartesian join** (`result_shape.check_cartesian_join`) — catastrophic
   (plausible numbers from an unrelated cross product) and free to detect.
2. **Filter carry-over** (`sql_validator.dropped_filters`) — an arithmetic diff
   of two parse trees, the previous turn's SQL vs. this turn's, catching a
   refinement that silently drops a predicate it wasn't asked to drop.
   Measured on a real conversation: "late arrivals in May 2023?" → "and in
   June?" moved the month but dropped the year clause, counting every June
   ever (3,916) as June 2023's figure — non-deterministically, the same
   question sometimes kept the year and sometimes didn't. This is deliberately
   an AST diff rather than an LLM judgment, and runs ahead of the LLM critic,
   because the LLM critic's single most common complaint was literally
   "missing filters" and it was measured *net harmful* for exactly this —
   guessing from question wording alone instead of comparing two real parse
   trees.

**The LLM critic itself** — gated on `semantic_critic_enabled` (default
`True`) AND `is_hard_query()` (a cheap regex on the generated SQL for GROUP
BY/HAVING/window/aggregate/subquery/2+ joins, so the ~simple majority never
pays for a second model call) — reviews against eight categories (0-7) via an
explicit step procedure. **`MAX_CRITIC_RETRIES =
1`** — one revision only, feedback text injected into the next
`sql_generator` call; the critic never rewrites SQL itself, so `sql_generator`
stays the sole author of every statement the system executes. **Fails open
universally**: timeout, error, or unparseable output all proceed to execution
unchanged (`route_critic()` in `agent/edges.py` routes every non-"fail" state,
including all three skip reasons, straight to `sql_executor`) — a broken
reviewer must never become an availability regression.

**Advisory, rule-aware reviewer (2026-10-14).** Measured on six ORBHRM
attendance questions it was net harmful: 6 passes of wrong SQL, repeated false
"UNREQUESTED FILTER" findings for a company filter the table rules require, a
false GRAIN finding for grouping by a primary key plus its name, revisions made
worse by obeying it, false findings persisted — while running on the weaker
`narrative` model and seeing only `schema_context[:6000]`. Now:
- **Context** — `critic_schema_context()` builds the schema text from WHOLE
  `-- Table:` sections, tables the SQL references first (fail open to
  `selected_tables`), never cut mid-section, capped at
  `critic_schema_context_chars` (dropped sections are logged).
- **Model** — `semantic_critic_llm_purpose` (default `"sql"`, so the reviewer is
  never weaker than the author; the old `narrative` rationale dated from
  `sqlcoder:7b`), `semantic_critic_reasoning_effort` (default `"high"`).
- **Prompt** (generic, no schema names) — a condition is traceable if the
  question OR a documented rule for a table the SQL uses requires it; a missing
  documented rule may be reported only by quoting it; GRAIN exempts extra
  columns from the same table as a grouped PRIMARY KEY; every issue must cite
  question words or a quoted rule fragment, uncited issues are omitted.
- **Feedback** — LLM findings reach the generator as "reviewer notes that MAY BE
  WRONG — fix the valid ones, keep your SQL for the rest, never drop a
  documented-rule condition". Deterministic-check feedback is unchanged.
- **Unchanged revision** — if the regenerated SQL normalises to the flagged SQL,
  no verification pass runs and nothing is persisted; the original issues go to
  the fail-final policy.
- **Fail-final policy** — `critic_fail_final_action`: `execute` (silent),
  `warn` (default: run it; `review_caveats` + a "⚠ unresolved reviewer concerns
  (may be wrong)" note folded into result_analyzer's caveat prefix on every exit
  path, after any data-quality caveat; reset by every `sql_generator` run), or
  `block` (opt-in: `error_message` lists the concerns, `error_kind =
  "critic_blocked"`, `route_critic` → `"blocked"` → `END`; REST raises 422).
  Note the tension: with `block`, SQL the generator deliberately kept against a
  note it judged wrong is blocked.
- **Persistence** — `critic_persist_mistakes_enabled` defaults to `False`: a
  "confirmed fix" proves compliance, not correctness. Findings ALREADY stored in
  `m3_known_mistakes` are still read until removed by hand.
  **20 CURATED rows were loaded on 2026-10-22** (`eval/load_known_failures.py`,
  `issue_category = 'curated_dev_failure_2026_10_22'`, reversible with
  `--clear`) — human diagnoses of dev-split failures, NOT critic output, so the
  flag above stays False. Two things had to be fixed for them to work at all,
  and both are traps for anyone loading this table by hand:
  (1) `tables` is `NOT NULL` and the read predicate is a table-overlap EXISTS,
  so `unnest` of an empty array makes EXISTS false for every turn — rows with
  no tables are stored and then permanently unreachable. They are derived from
  each record's REFERENCE SQL, restricted to the schema's real table names.
  (2) Derived that way the arrays are too BROAD: a day-level attendance
  reference joins eight or more tables, so measured over these 20 records
  `PYEMPMAS` appeared in 70%, `ABSENT_APPROVAL_APPLICATION` and `PYHOLTAB` in
  55% — almost every turn matched most findings and the `occurrences` ordering
  returned the same three, serving a holiday question an attendance finding.
  Tables carried by more than half the records are therefore dropped as hubs
  (each record keeps its most distinctive ones, never fewer than two), which is
  the same rule `fetch_known_mistakes` already applies to its other source.
  Verified after narrowing: a holiday, a headcount, a lateness and a
  salary-hold selection each return a DIFFERENT three, and an unrelated table
  returns none. `issue_hash` is `varchar(32)`, not 40.
- **Correctness (2026-10-18).** An unreadable reply (empty, no verdict,
  malformed, "fail" without issues) is `skipped_error`, never "pass" — so it
  can never become `verified_fix` (logged with reply length + finish_reason).
  Each review/re-check runs under `asyncio.wait_for(semantic_critic_timeout_seconds)`
  and passes `get_chat(timeout=...)` -> `ChatOpenAI(timeout=...)` (OpenRouter
  only; None leaves other callers unchanged); timeout -> `skipped_error`,
  CancelledError still propagates. A re-check "pass" is downgraded to
  `fail_final` when a prior MISSING FILTER finding names a rule-required table
  the revision does not reference (`unresolved_rule_dependencies`, necessary
  condition only, nothing persisted). `sql_generator` returns
  `critic_feedback: ""` once it has used the notes, so later syntax/exec
  retries never re-inject them. `critic_schema_context` treats SQL-referenced
  and rule-required tables as mandatory: whole if they fit, else a trimmed
  section (header/description/business/extended/data-quality lines, referenced,
  rule-named and PK columns); overrun logged, never dropped.
- Known gap (FIXED 2026-10-18 — see above): the critic call had no client timeout on the
  OpenRouter path, which is why reviews took 3.5-4.5 minutes.

One A/B configuration
measured the LLM pass alone as *net harmful* (18/20 fires, many false
complaints; +25 points from disabling it) and it stays on "until the A/B says
otherwise" — the two deterministic pre-checks above are unconditional
specifically because, unlike the LLM pass, they have never produced a
spurious complaint.

### Previous-result reuse — guards against answering the wrong question

`nl_query/previous_result.py` defines "the previous result" as the most
recent assistant turn that actually ran SQL and succeeded — a prior re-render
or export turn stores row copies with no SQL and is skipped as a source, so
provenance stays traceable. Reuse re-runs BOTH security gates against the
caller's *current* grants, not the grants at query time: table permissions
(`find_unauthorized_tables`, fails closed on unparseable SQL) and column
masking (`mask_rows`, one-way — a lowered clearance masks more, never less).

**Three guards keep a stored result from answering a question it can't, all
in `intent/classifier.py::normalize` / `intent/deterministic.py`, and all
reroute to a fresh `sql_query` rather than block outright:**
- **Too large** — more than `settings.result_answer_max_rows = 100` rows is a
  SQL question, not a model reading exercise.
- **Too small** — 1 row or fewer, but the question's wording needs multiple
  (`needs_multiple_rows()` — "list", "each", "compare"). Deliberately biased
  toward rerouting: a false positive costs one extra correct query, a false
  negative reads an answer out of rows that don't contain it.
- **`result_cannot_answer()`** — right size, but a different question:
  `period_change` (a new month/year named that the stored result's
  originating question didn't have) or `column_mismatch` (subject words
  matching neither the stored columns nor the originating question, 4-char
  prefix matching, no stemmer). Two separate signals because one measured
  failure named no subject word ("same for the whole year") and another named
  an unchanged period ("how many employees in total" against a stored
  `["HOLIDAYS"]` result).

**A narrative can be a complete, successful, non-empty response and still be
garbage.** `agent/nodes/result_analyzer.py` treats the literal four-character
string `"null"` (and `"none"`, `"nil"`, `"undefined"`, `"n/a"`, `"na"`,
`"nan"`) as a degenerate narrative, not a real answer — `if not narrative`
alone doesn't catch it, since those are non-empty strings. Any code path that
trusts "the model returned something" as "the model returned a real answer"
needs the same content-level check, not just an emptiness/exception guard.

### Executors (`nl_query/executors/`) — MSSQL, row caps, timeouts

A fourth engine, `delta_lakehouse` (Spark Connect, 2026-12-12), is described in
`NL_QUERY_PIPELINE.md` — "Delta Lakehouse engine".

Three per-engine `SQLExecutor` implementations behind `get_executor(engine)`
(`nl_query/executors/{postgresql,oracle,mssql}.py`). `MSSQLExecutor` existed and worked but was
never added to the `_REGISTRY` dict — `get_executor("mssql")` raised `NotImplementedError` for
every MSSQL chat query, unconditionally. It is now registered alongside `postgresql`/`oracle`.

All three executors' `execute()` (and the abstract base) default `max_rows` to `None`, not a
literal `10_000` — the literal default meant the `if max_rows is None: max_rows =
settings.nl_query_max_result_rows` guard could never fire, because `sql_executor_node` calls
`execute()` with no `max_rows` at all. Every chat query therefore silently ran at 5× the
configured `NL_QUERY_MAX_RESULT_ROWS` (2,000). Callers that want a specific cap can still pass one
explicitly; the common case now actually resolves through the settings value.

PostgreSQL's row-cap guard (`_postgres_maybe_add_limit`) uses a word-boundary `\bLIMIT\b` regex,
not a bare `"LIMIT" in sql.upper()` substring check — the substring version matched inside any
column name containing "limit" (`credit_limit`, `daily_limit`, `transaction_limit` are all
ordinary banking columns), silently disabling the cap and materializing the entire table for a
query that merely selected such a column. Oracle's and MSSQL's equivalents already used proper
regexes (`_ORA_LIMIT_RE`, `\bTOP\s+\d+\b`); Postgres now matches that pattern.

MSSQL's query-execution `except` clause now catches `(asyncio.TimeoutError, TimeoutError)`
together, not `TimeoutError` first. On Python 3.11+, `asyncio.TimeoutError IS TimeoutError` (the
same class) — so the old `except TimeoutError` (checked first) caught the QUERY timeout raised by
`asyncio.wait_for` and reported it as *"Could not get a MSSQL connection from the pool"*, sending
an operator to investigate pool sizing for what was actually just a slow query; the
`except asyncio.TimeoutError` beneath it was unreachable dead code for the same reason.
(Still true, noted 2026-10-14: an MSSQL POOL-ACQUIRE timeout lands in the same
handler and is reported — and classified — as a query timeout.)

**Execution errors are classified and the retry advice follows the class
(2026-10-14).** `nl_query/execution_errors.py` (deliberately outside the
`executors/` package — its `__init__` imports adapters that import
`executor.py`, so a top-level import there would cycle):
- `classify_execution_error(exc)` → `timeout` / `permission` / `object_not_found`
  / `db_error`, walking `__cause__`/`__context__` (driver class names, PostgreSQL
  SQLSTATEs, ORA/MSSQL codes). `sql_executor` stores it as
  `execution_error_kind` on every attempt and sets the turn's `error_kind` on the
  terminal one (never re-derived later from a possibly stale `execution_error`).
- `sql_generator.execution_retry_block()` picks the advice: a timeout gets "the
  database accepted it but it was too slow — keep every table/join/condition,
  restrict the largest table first, raw date ranges, pre-aggregate, no correlated
  subqueries over large tables"; object-not-found gets the shared
  `object_not_found_guidance()`; everything else keeps the old block verbatim.
- Oracle: `DPY-4024` (call timeout) → "Query timed out after {n}s." (same as
  PostgreSQL/MSSQL); **ORA-00942 is no longer a `PermissionError`** — it says the
  object does not exist under that name, use only the listed tables, write DUAL
  unqualified; the GRANT hint goes to the log only (REST `/execute` now 422 for
  it). ORA-01031 is reported exactly as before (`PermissionError`, 403).
- DUAL qualified by the CONFIGURED schema (`orbhrm.DUAL`, `"ORBHRM"."DUAL"`, any
  casing) is rewritten to bare `DUAL` before the owner canonicalisation; other
  owners (`SYS.DUAL`) are left alone. Measured: the model copies the DDL's
  `schema."TABLE"` style onto DUAL, which cost a whole golden question.
- `nl_query_statement_timeout_seconds` is 150 (was 30, then 120; a correct attendance
  reference takes ~73 s) and applies to all three engines.
- `sql_generator` retries a TRANSIENT provider error mid-stream (idle timeout,
  HTTP 429/502/503/504, connection reset — `app/core/provider_errors.py`) once via
  the existing non-streamed recovery; if that also raises, it is re-raised
  (never a loop); other errors re-raise at once; logs carry class + category only.

**`nl_query_history.error_kind`** (migration `0023`; vocabulary defined once in
`app/db/models/nl_query.py`): `timeout`, `object_not_found`, `permission`,
`db_error`, `cancelled`, `critic_blocked`, `provider_error`, `other`. Written by
chat (main path via `execution_errors.turn_error_kind`; cancellation →
`cancelled`) and by REST `run_query`'s surviving success-path row. Nothing is
written on rolled-back paths (chat's generic exception handler, every REST
exception via `get_db`), so `provider_error` stays in the vocabulary unused —
by decision no new failure-path rows are added. `fetch_known_mistakes` now reads
up to 30 candidates excluding `timeout/cancelled/critic_blocked/provider_error/
permission` and legacy `'Cancelled by user'` rows (a thumbs-down always counts),
then ranks by how many of the current tables the failed SQL references (whole
word), then recency, keeping 3 — one hub table can no longer make every failure
relevant. The read is fail-soft (savepoint).

### Chat Sessions (`/api/v1/chat` REST + Socket.IO)

Ordinary data follow-ups now pass through `question_resolver`: it restores one
standalone `effective_question`, then runs fresh datasource SQL. Exports/chart
changes and explicit displayed-row computations retain previous-result reuse.
The original chat message is preserved; rewrite provenance and failures are
recorded in intent diagnostics. See `NL_QUERY_PIPELINE.md` for the v9 policy.
Datasource profiles now include every non-stale annotated table and are persisted
under migration `0024`. Early domain refusals require the assessed description to
match a profile fingerprint for the current inventory; missing, partial or stale
context falls through to classification and fresh retrieval. See the profile
repair incident in `NL_QUERY_PIPELINE.md` for deployment and verification.

Session/message CRUD is plain REST; actually _sending_ a message and streaming the response happens over Socket.IO, not SSE (an early user story spec'd SSE — superseded; don't reintroduce an SSE chat path). Full ownership/socket-event/streaming-bug detail in `NL_QUERY_PIPELINE.md`.

| Method | Path                  | Purpose                                                                    |
| ------ | --------------------- | -------------------------------------------------------------------------- |
| POST   | `/conversations`      | Create a new chat session                                                  |
| GET    | `/conversations`      | List the caller's conversations                                            |
| GET    | `/conversations/{id}` | Fetch conversation + all messages (optional `?limit=` for tail-only fetch) |
| PATCH  | `/conversations/{id}` | Rename a conversation (title only; does not touch messages)                |
| DELETE | `/conversations/{id}` | Delete a conversation                                                      |

Socket event sequence: `start, intent, tables, sql, result, step, visualization, narrative_chunk, narrative, error, done, cancelled`, plus `export_ready`.
**Ownership is tenant AND user on every `{id}` route** — `chat/service.py::_owns` is the single predicate, and `socket_handlers.py` wraps it for its own `user` dict shape. A conversation is a personal resource: `list_conversations` has always filtered on both, but read/delete/send/cancel previously checked only `tenant_id`, so a caller who knew another user's conversation UUID could read, delete, or post into it within the same tenant. All five paths were corrected; a miss reports the same generic "Conversation not found." as a nonexistent id so a probe can't confirm existence. Insights (`_get_owned_insight`) and artifacts were already scoped correctly and were not touched.

**A malformed/garbage conversation id (e.g. a stale or `undefined` `?chat=` search param) now 404s instead of 500ing.** `chat/service.py::_as_uuid` wraps `uuid.UUID(conversation_id)` in a try/except and returns `None` on failure; the four call sites that used to call `uuid.UUID(...)` directly (`get_conversation_with_messages`, `get_conversation_tail`, `rename_conversation`, `delete_conversation`) now go through it and express the miss however that function's own contract already does for "no such conversation" (`None`, `False`, or `ValueError`, per site) — never a raw `ValueError` propagating up as a 500.

**Thumbs-down reasons (2026-10-30, Phase 1 — capture only).** A "No" on a result is saved at once, then `FeedbackReasonModal.tsx` asks why: multi-select reasons (`wrong_numbers`, `wrong_records`, `wrong_period`, `misunderstood`, `wrong_visual`, `error_or_slow`, `other`) plus an optional comment (≤1000 chars). Submit re-sends `POST /nl-query/{ds}/feedback/{qid}` with `reasons`/`comment`, which overwrite; a thumbs-up clears them, and `FeedbackRequest` refuses reasons on a thumbs-up. They are stored in `nl_query_history.feedback_reasons` / `feedback_comment` / `feedback_at` (migration `0030`). The vocabulary is defined three times and must agree: `FEEDBACK_REASONS` in `db/models/nl_query.py`, the `FeedbackReason` Literal in `nl_query/schemas.py`, and the modal (`tests/test_feedback_reasons.py` enforces this). **Nothing a user writes reaches a prompt directly** — user comments are unverified, shared across the datasource once in a prompt, and a prompt-injection surface. Phase 2 (below) has a curator decide what each thumbs-down teaches. `FEEDBACK_REASONS_NOT_SQL` (chart/layout, error/slow) marks reasons that must never become known mistakes. Two safety details: (1) the columns are deliberately **not mapped** on `NLQueryHistory`; only the Core construct `NL_QUERY_FEEDBACK` (same file) names them, and `alembic/env.py::_CORE_ONLY_COLUMNS` stops autogenerate from proposing to drop them. `deferred=True` was tried first and is not enough: it protects loads, but the ORM writes an explicit NULL for every nullable mapped column on INSERT. On the shared DB, which is not yet on 0030, that made every new history row fail (caught by `tests/test_data_modeling.py`); (2) `record_feedback` writes them in a savepoint, so on an un-upgraded database the rating is still saved and only the detail is dropped, with a warning. `record_feedback` now checks tenant AND user. It used to check tenant only, so any peer could rate another user's result; a miss, including a malformed id, is 404.

**Thumbs-down review (2026-10-30, Phase 2 — `app/modules/feedback_review/`, `/api/v1/feedback-review`, "Feedback" tab on the datasource page).** `GET /{ds}?schema_name=&status=pending|reviewed|all` lists a datasource's thumbs-downs; `POST /{ds}/{qid}/resolve` records one decision; `POST /{ds}/{qid}/reopen` undoes it. Auth is the Query Rules router's: datasource access to read, `feat:annotation:edit` to write. The three decisions each feed a store that ALREADY has a prompt reader with topic and table-scope filters: **known mistake** (the curator's diagnosis → `m3_known_mistakes`, category `REVIEWED USER FEEDBACK`, labelled `Reviewed diagnosis` in the prompt; an optional corrected SQL → `nl_query_examples`, held to `/execute`'s checks: one read-only query, documented tables, no restricted column); **rule** (the ordinary `QueryRuleModal`, pre-filled with the comment via its `seed` prop; only the created rule's id is linked); **dismissed**. Resolve refuses a diagnosis the reader could never show (unparseable answer SQL, apology-like wording). Reopen removes exactly what the decision created; a known mistake shared with another review is only decremented, and a linked rule is never deleted. Prompt-changing decisions invalidate the result cache and bump the context version. With nothing resolved every prompt is unchanged. **Resolved known mistakes and corrected examples reach prompts only when `REVIEWED_FEEDBACK_IN_PROMPTS_ENABLED` is true (default false, 2026-11-01)** — `knowledge_base/reviewed_feedback.py` is the one switch, read by `known_mistakes`, `few_shot` and the column pruner's example floor; linked rules are ordinary rules and are not governed by it. A corrected SQL holding values tied to one question (a name search, a record id, a governed column's value — `feedback_review/specific_values.py`) is refused once with a structured 409 and saved only when the curator re-sends `allow_specific_values`. The review columns are unmapped like the 0030 ones (`NL_QUERY_FEEDBACK`). Tests: `tests/test_feedback_review.py`.

**`MessageResponse` now serializes `query_id`.** The column has always existed on `ChatMessage` (a soft FK to `NLQueryHistory.id`, used by the feedback endpoint) and has always been written on the assistant-turn insert — it was just never included in the Pydantic response model. On a RELOADED conversation (as opposed to a still-open one answered live via the socket's `done` event, which already carried the real id) the frontend fell back to the chat message's own id, so thumbs-up/down on any reloaded turn always 404'd against `NLQueryHistory` while the UI still rendered "Marked as correct" — `QueryResultCard`'s feedback handler now awaits the request and only shows that label on success.

**Rename semantics:** empty or unchanged titles are a no-op (no write, no `updated_at` bump). A successful rename *does* bump `updated_at`, which re-sorts the sidebar — renaming an old conversation moves it to "Today". Auto-titling (`run_message_pipeline` overwrites a title still equal to the literal `"New conversation"`) is naturally suppressed once a user renames to anything else.

**Retry** is frontend-only — `insight/page.tsx` re-sends the same question through the existing `send()`, appending a NEW turn rather than replacing the old one. It appears on successful, failed, and cancelled turns, gated behind a `ConfirmModal` (`variant="primary"`). No backend change was needed: `send_message` is stateless and `run_message_pipeline` always appends. Two consequences worth knowing: the retry re-runs with whatever glossary terms are attached to the composer *now* (the original turn's `glossary_term_ids` aren't stored client-side), and conversation history is fed back into the pipeline, so the model sees the previous answer as context — which is useful after a thumbs-down (`is_correct=False` surfaces to the model as "MARKED INCORRECT") but means a retry is not a clean-room re-run.

**Realtime messaging:** `api/app/modules/chat/socket_handlers.py` registers Socket.IO event handlers on the `sio` server created in `main.py`. The client (`web/lib/utils/socket.utils.ts`) authenticates via the same `access_token` HttpOnly cookie (parsed out of the raw ASGI `environ` on `connect`), tries WebSocket first and falls back to HTTP long-polling. The client emits `send_message {conversation_id, question, glossary_term_ids?}` or `cancel_message {conversation_id}`; the server validates conversation ownership, applies `get_allowed_tables` scoping, runs the LangGraph pipeline as an independent `asyncio.Task` keyed by `conversation_id` (single-flight since 2026-10-18: `_claim_run` atomically refuses a second `send_message` while that conversation's task is still running — the frontend re-enables the composer after its 180 s stall timer or a reconnect, and two overlapping runs interleaved their logs and history; `_claim_run` is per-process, so `service._try_claim_conversation_turn` also takes a transaction-scoped advisory lock for backends sharing one metadata database — see `NL_QUERY_PIPELINE.md`) (so `cancel_message` works across reconnects, and a client disconnect mid-run doesn't kill the in-flight query), and emits each event back to that socket as the pipeline progresses. Every dict event carries `conversation_id`, because a run outlives a chat switch in the same tab; `useChatSocket` drops events for a chat no longer shown (`shownConversationRef`, which moves on click, before the new chat has loaded). The full event sequence a client should expect: `start, intent, tables, sql, result, visualization, narrative_chunk, narrative, error, done, cancelled`, plus `export_ready` (fires before `done` whenever the report-export tool loop above produced a file). `glossary_term_ids` lets the frontend inject selected M8 glossary terms as extra context for that message. On the frontend, the socket is treated as "a notification hint, not the source of truth" — `insight/page.tsx` has its own reconnect-reconciliation and stall-timeout logic that re-fetches conversation state via REST rather than trusting the socket alone.

**`loadConversation` (switching between chats in the sidebar) is guarded against out-of-order responses via a monotonic sequence ref (`loadSeqRef`), not just a null check.** Both `triggerLoadConversation` and `triggerLoadDatasources` are keyed on constant SWR mutation strings, so nothing dedupes or cancels per-conversation — clicking conversation A (slow) then B (fast) used to let A's response land last and overwrite B's messages/datasource/`conversationId`, so the URL and sidebar said B while the transcript was A and the next message posted into A. `loadConversation` now claims a sequence number on entry and drops any response whose sequence no longer matches the latest claim before applying it. The same class of bug existed in the socket handlers that build the FINAL message from `pendingTurn`/`streamingNarrative`: they read those from the closure captured at the last committed render, which goes stale when two socket events (e.g. `narrative` + `done`) arrive in the same batched task — routine on the HTTP long-polling fallback. `pendingTurnRef`/`streamingNarrativeRef` are read instead. They are write-through: `setPendingTurn`/`setStreamingNarrative` write the ref and the state in one call (2026-11-02). Syncing them in a `useEffect` was not enough, because the effect runs only after commit and paint, so a `done` in the next task (e.g. a result-cache replay) still read a ref without the narrative and the finished bubble went blank until a reload.

**Socket.IO mounting (`main.py`):** `sio = socketio.AsyncServer(...)`; `app = socketio.ASGIApp(sio, other_asgi_app=fastapi_app)` — the module-level `app` that uvicorn points at is this wrapper, not the FastAPI instance. One ASGI callable serves both Socket.IO's own paths and every FastAPI route, so no separate process or port is needed.

---

## NL-to-SQL value grounding, guard rails & measurement (ORBHRM accuracy plan, Phases A–C)

ORBHRM is a legacy Oracle HR schema whose worst failures were missing
INFORMATION, not weak ranking: code values nobody read (`PYCODMAS`, 76 domains),
org conventions ("sick leave" = LV/003, not the literally-named 004/005),
masked/stale data answered confidently, and transformed joins a column-equality
relationship cannot express. Migration `0015_orbhrm_value_grounding`. Phase D
(schema-linking redesign) is deliberately NOT built.

**The load-bearing invariant: every feature below is a no-op without its
metadata.** A datasource with no declared lookup source, no bound glossary term,
no data-quality flag and no join rule (EKYC today) gets a byte-identical SQL
prompt — pinned by `tests/test_value_grounding.py`. Nothing removes context.
**Nothing here touches `intent_classifier.py`, its routing, or `glossary_context`
(which the classifier reads);** all new context lives in new state fields
populated in `table_selector_node`, after classification.

- **B1 — code-value catalog (`app/modules/code_domains/`, "Code Domains" tab).**
  An admin DECLARES a discriminated lookup table (`m3_code_lookup_sources`:
  table / discriminator / code / label columns, optional structured row filter,
  `reference_format` concatenated|code_only). `POST /api/v1/code-domains/{ds}/index`
  reads it from the target DB and embeds one `m3_code_domains` row per domain
  (incremental on `embedded_text`; review state preserved across re-index).
  Retrieval reuses table_selector's question vector (never embeds twice),
  filters `allowed_tables` INSIDE the query, top-5 above
  `CODE_DOMAIN_MIN_SIMILARITY` (a starting value — re-derive from retrieval-only
  traces, never tune on the gate). Size rule: ≤40 values injected in full,
  larger domains only label-matched values (cap 25). A needed lookup table not
  in the top 12 is APPENDED (never evicting). Domain labels: LLM proposes,
  only an approved label is ever embedded or shown.
- **B1′ — generic lookup tables (2026-10-26, revision `0026_generic_code_lookups`).**
  B1 assumed every lookup looks like PYCODMAS. Now a table is declared ON ITS
  OWN (picked from live tables only — `GET /code-domains/{ds}/table-options`,
  one `discover_schema_columns` query; the server re-validates and
  canonicalises every name in `declarations.py`) and every structure hint is
  optional: key columns, code/label, category (`discriminator_column`),
  parent/child hierarchy (`parent_column` + `root_markers`, e.g. NULL/`***`),
  AND-ed `row_filters` (the legacy single filter pair is folded in and only
  read as a fallback). One declaration per table. **Flat tables contribute
  ANNOTATED ROWS only** (`m3_code_row_annotations`): a TOAD-like grid
  (`GET /{ds}/data`, `LookupDataGrid.tsx`, also the schema browser's **Data**
  sub-tab for declared tables) lets a steward annotate any row. Row identity is
  declared key → PK → whole-row fingerprint (a changed row goes STALE, never
  re-attaches). Governance twice: the grid uses the VIEWER's clearance
  (restricted not selected, confidential/PII masked); anything STORED (keys,
  snapshots, embedded docs) uses NO clearance, so the metadata DB never holds a
  governed value. Hierarchy groups reuse `m3_code_domains` with
  `domain_kind='hierarchy'` (parent column in `discriminator_column`). "Index
  code domains" re-checks every row annotation against the live table first
  (`row_annotations.refresh_source_rows`), folds notes into domain values
  (`values_json[].note`, keyed on (group, code)), then builds groups.
  Retrieval: rows are a hybrid dense + lexical (`'simple'` FTS, OR-ed prefix
  terms) + exact (key value / synonym) channel fused by RRF, every channel in
  its own SAVEPOINT (fail open), dense-only hits floored. Defaults in settings:
  `code_domain_top_k=5`, `code_row_top_k=15` (a row is ~one prompt line;
  recall matters among similar siblings; >20 crowds), both floors 0.30. The
  "### CODE VALUES" block is appended to `code_domain_context`, so every
  prompt consumer carries it with no new parameter; empty → byte-identical
  prompt. `code_grounding.py` and glossary bindings stay category-only.
  **Row "Generate with AI" (2026-10-27):** `POST /{ds}/sources/{id}/rows/generate`
  (SSE: start/row/progress/warning/done/error; `feat:annotation:generate`)
  suggests an annotation + synonyms for every row (≤500 per run, batches of
  25, annotated rows skipped unless `overwrite`) from `code_domains/row_generation.py`.
  The model sees only key + strictly ungoverned columns (`matchable_columns()`),
  withheld ones named. It WRITES NOTHING: `RowAnnotationGenerateModal` shows
  editable drafts and saves the ticked ones one by one via the ordinary row PUT
  (live re-read, 409 per changed row).
  Export format **v7** carries `code_lookups` (structure + row annotations by
  key; never snapshots/vectors — rebuilt on the target's next index).
  **Group reads are schema-qualified on PostgreSQL/MSSQL (2026-11-02):**
  `indexer.build_lookup_sql` now uses `data_browser.table_ref`, like the grid.
  It used a bare table name, which those executors resolve to public/dbo, so
  no category/hierarchy group was ever built on a non-default schema (ERP
  Benchmark, `erp`: "relation code_value_view does not exist", 0 domains; 133
  after the fix). Oracle output is unchanged.
- **B2 — `glossary_terms.resolves_to`.** A term bound to exact codes is matched
  automatically (whole-phrase) against every question and rendered as
  "### RESOLVED BUSINESS TERMS". `value_checks.check_resolved_codes` verifies it
  deterministically in the critic (before the hard-query gate, fail-open on
  unparseable SQL); the critic prompt has a 7th category. Bindings are human
  curation — `scripts/seed_orbhrm_vocabulary.py` marks its seeds PENDING HR
  CONFIRMATION.
- **B3 — critic re-verification.** After flag → regenerate the critic reviews
  the revision ONCE: `verified_fix` (original finding persisted to
  `m3_known_mistakes`, surfaced as "Recurring reviewer finding") or `fail_final`
  (executed anyway — no feedback written, so no second revise). Switches:
  `CRITIC_REVERIFY_ENABLED` (default on) and `CRITIC_PERSIST_MISTAKES_ENABLED`
  (default OFF since 2026-10-14 — persisted false findings; see the semantic
  critic section). `fail_final` is now governed by `critic_fail_final_action`.
- **C1 — `data_quality_flag` + `coverage_note`** on column AND table annotations
  (masked_constant / stale / deprecated). Rendered inline in the DDL (folded
  into the column comment so the pinned column f-string is unchanged) and, via
  `nl_query/data_quality.py` + `sql_validator.find_referenced_columns`
  (fail-open), prepended as a caveat to the narrative on ALL result_analyzer
  exit paths, plus structured `data_quality_caveats`. Annotation PUT is
  presence-aware for these fields and counts them in `has_content`. Export
  format v2 carries them (v1 still importable).
- **C2 — `table_relationships.join_rule`.** Metadata only, never executed.
  `attach_join_rules` sets `join_condition` on matching edges (AGE and flat),
  and `build_sql_prompt` renders it INSTEAD of the column equality. Put rules on
  `manual` rows — FK Sync deletes `fk_constraint` rows. PATCH
  `/annotations/{ds}/{schema}/relationships/{id}` edits a rule.
  `scripts/report_relationship_coverage.py` found the ORBHRM dev DB had no
  relationship row for ANY of the 7 table pairs the suite joins.
- **A — measurement (`api/eval/`).** `--suite ekyc|orbhrm`, four grades
  (EXEC_FAIL / EXEC_OK_VALUES_WRONG / PASS / CAVEAT_EXPECTED), repeat noise floor
  with NOT MEASURABLE deltas, gold footprints + Recall@K/MRR/bridge recall from
  `retrieval_trace`/`join_trace`, failure-layer taxonomy, `--retrieval-only`,
  and `eval.verify_golden` reference fingerprints (never values — HR data). See
  `api/eval/README.md` §3.1 and `VARIANCE.md`.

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

**Markdown → PDF: `api/app/core/richtext.py` is the ONE converter.** Narratives reach every PDF generator as Markdown, deliberately — `result_analyzer.py`'s prompt permits `**bold**`, the chat UI renders it (`web/lib/utils/markdown.utils.tsx`), and those same `ChatMessage.content` values are re-read into reports. Every PDF site therefore calls `markdown_to_flowables(text, style)` instead of `Paragraph(_esc(text), style)`. **Escape order is load-bearing**: XML-escape first, then inject `<b>`/`<i>`/`<font>` — the reverse means the escape eats the tags. Fixing this at render time (rather than in the prompts) also repairs already-persisted `insight_versions.synthesis` rows, which `versioning_service.py` re-renders on restore. The synthesis prompt now carries an explicit formatting contract (prose, 4-6 paragraphs, `**bold**` for key figures only, no headings/bullets/tables); the per-turn chat prompt is unchanged so chat keeps its formatting.

**The live PDF-rendering path is `api/app/core/report_generator.py::build_report_pdf`** (pairs up Q&A turns via `_pair_up_turns`, synthesizes one whole-conversation narrative, renders via ReportLab). `api/app/modules/insights/pdf_generator.py::render_conversation_pdf` is **dead code** — nothing calls it; don't extend it, and consider deleting it in a cleanup pass. See `api/database/migrations/011_insights_pdf_export.sql` for the migration that made the pivot from per-query to whole-conversation. The `current_version` column is added by a SECOND migration block physically appended inside `014_add_discovery_method.sql` — its own internal header still reads `-- 014_insight_query_snapshot.sql` even though no file by that name exists on disk (an earlier draft added a `query_snapshot` insight kind that was scoped out on user review; the header text was never updated after the file got merged into `014_add_discovery_method.sql`). **Note:** `011_insights_become_reports.sql` is a near-duplicate of `011_insights_pdf_export.sql`.

Three dead helpers used to live in `insights/service.py`. They were removed during M5/M6 (`_get_datasource_engine_and_name`, `_to_summary_dict`, and a **synchronous** `_to_detail_dict`); the last one actively shadowed the real async `_to_detail_dict` — Python keeps the last definition of a duplicated name — so the live response shape depended on which of two same-named functions sat lower in the file.

The PDF bytes live in MinIO alongside chat artifacts (`pdf_object_key` mirrors `chat_artifacts.object_key`). Auth is plain `Depends(get_current_user)` (personal per-user resource, like a conversation), but any endpoint touching a specific datasource's insight additionally computes `get_allowed_datasources(current_user)` and passes it into `service.py`, which raises `PermissionError` if that insight's datasource isn't in the caller's allowed set — the same access boundary `socket_handlers.py` applies to live chat queries via `get_allowed_tables`. (`delete` deliberately skips this check — deleting your own saved artifact isn't gated by current datasource access.)

**`get_download_url` filters on `tenant_id` AND `user_id`, matching every sibling operation.** It
used to filter tenant only, while `_get_owned_insight` (used by every other insight operation)
filters both — an insight is a personal resource, same as a conversation. That gap meant a peer in
the same tenant who knew (or found in a log/URL) another user's insight UUID could mint a working
pre-signed MinIO download URL for that user's report PDF. Same cross-user shape as the chat-module
hole documented above; fixed the same way.

**`insight.datasource_id` is nullable** (see the `0010` migration under Module 2) — a
datasource-deleted insight is a normal state now, not an error. `InsightSummary`/`InsightDetail`
serialize it as `Optional[str]`, mirroring the existing `conversation_id` pattern
(`str(insight.datasource_id) if insight.datasource_id else None`); a bare `str(...)` with no guard
would have shipped the literal string `"None"` to the frontend the first time this column actually
went `NULL`. The TS interfaces (`web/lib/types/interface/features/insight.interface.ts`) match:
`datasource_id: string | null`.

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

**`share_service.resolve_share()` is the function that turns a token into an insight for an ANONYMOUS/public viewer**, and the check order is fixed: exists → not revoked (410) → not expired (410) → visibility (403). If you find yourself writing another query against `InsightShare.share_token` for that purpose, use `resolve_share` instead. The one legitimate exception is `revoke_share()` itself, in the same file — it queries `share_token` directly because it runs on the OWNER'S side (already holding `insight` via `_get_owned_insight`) and has no business re-deriving revoked/expired/visibility, which are specifically the anonymous-viewer's checks.

The public surface lives in its own module (`app/modules/public_share/`) rather than as more routes on `insights/router.py` — every route in that file is unauthenticated, and isolating them keeps the blast radius obvious instead of making it hinge on one missing `Depends`. `get_optional_user()` in `core/security.py` supplies "authenticated if possible, anonymous otherwise"; it never grants access on its own. **Don't use it anywhere else.**

`to_public_view()` returns a deliberately narrow shape — `{title, watermark, pdf_download_url, created_at}`. No `datasource_id`, no `conversation_id`, no `current_version`. A share link grants "look at this report", not "learn what workspace it came from".

**NO POLL endpoint.** A report is a static PDF, not a re-runnable query — "refresh" means "the owner saved a new version", which the embed picks up automatically the next time its host page loads because `public_share.service.get_public_view` presigns the CURRENT head PDF at request time. The `insight_shares` table also has no `refresh_interval_seconds` column for the same reason.

**Frontend public routes**: `/share/{token}` and `/embed/{token}` live under `web/app/` alongside the authenticated pages. `AuthProvider` and `AppShell` check `usePathname()` against `PUBLIC_PATH_PREFIXES` in `lib/utils/public-paths.ts` and skip their auth-flow / chrome-render for those paths — so an anonymous viewer sees the report iframe without a Keycloak bounce or sidebar. `next.config.ts` sets `Content-Security-Policy: frame-ancestors *` on `/embed/:path*` **only**, so the widget can be framed by an internal wiki while every other route keeps the default posture.

**Not built:** scheduled export via email. There is no scheduler, queue or SMTP anywhere in the repo and no user story was written for it — it is a feature-level scope item only.

---

## Module 8 — Tools Glossary (partial — core CRUD + chat integration complete)

Five REST endpoints under `/api/v1/glossary` (standard CRUD on business-term definitions, each term mandatorily scoped to a `datasource_id`; `list` accepts an optional `datasource_id` filter). All endpoints — reads _and_ writes — currently use plain `Depends(get_current_user)`; there's no `feat:glossary:manage`-style role provisioned yet (see Authorization above), so don't gate mutations behind `require_role` until that role exists and is assigned in the target Keycloak realm. Glossary terms feed into chat: the frontend lets a user attach `glossary_term_ids` to a message via the "@" mention picker (`GlossaryMentionPicker.tsx`) so the LangGraph pipeline gets the term definitions as extra context.

**Not built:** full-text search (`list_terms` only does exact/optional `WHERE` + `ORDER BY keyword`, no `ILIKE`/`tsvector`), CSV/JSON import/export, and term versioning (the model only has `created_at`/`updated_at`/`last_applied_at`, no history table). These are called out in `Feature 107132`'s scope but not implemented — see `CLAUDE.local.md` / `docs/local/requirements.md` for the full traceability against that feature's user stories (some of which are also not yet written as Azure DevOps items).

**`update_term`'s duplicate-keyword `IntegrityError` handler reads `payload.keyword` BEFORE calling
`db.rollback()`, not after.** Rolling back expires every persistent object in the session, so
reading `term.keyword` afterward triggered a lazy attribute refresh from sync context inside an
`AsyncSession` — the exact `MissingGreenlet` trap this module's own docstring already warns about
elsewhere — turning the intended 409 into an opaque 500. Fixed by capturing the attempted keyword
from the Pydantic payload (never expired) before the rollback runs. `create_term`'s router-level
`except ValueError` also now distinguishes a genuine duplicate-keyword 409 from `_get_datasource`'s
"not found" 404 by sniffing for `"already exists"` in the message (mirroring what `update_term`
already did) — an unknown `datasource_id` used to come back as "keyword already taken", sending the
user looking for a conflicting term that didn't exist.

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

**Token-usage cost accuracy — four things that made the dashboard disagree
with OpenRouter's own billing, all fixed:**

1. **`stream_usage=True` is mandatory on the OpenRouter `ChatOpenAI`.**
   `langchain-openai` only auto-enables it when NO custom `base_url` is set,
   and this app always sets one — so `stream_options.include_usage` was never
   sent and every STREAMED call (which is most of the pipeline:
   `sql_generator`, `result_analyzer`, `chat_node`, `intent_classifier`,
   `export_detector`, `visualization_builder`) recorded NULL tokens and $0.
   Do not remove this flag; there is no test that would catch its absence,
   only a silently flat cost tile.
2. **`extra_body={"usage": {"include": True}}`** makes OpenRouter return its
   own authoritative `usage.cost`. `token_usage_tap` PREFERS that over the
   local estimate, and `token_usage_log.is_estimated` records which was used —
   estimation cannot see per-request fees, BYOK fees, or which upstream
   provider actually served the request.
3. **Cached prompt tokens are a SUBSET of `prompt_tokens`, not an addition**,
   and are billed at `pricing.input_cache_read`. Charging them at the full
   prompt rate systematically over-estimated. Note the same count arrives via
   BOTH `prompt_tokens_details.cached_tokens` and LangChain's normalised
   `input_token_details.cache_read` — take the max, never the sum.
4. **A catalog miss now warns instead of silently costing $0.**

Embeddings are tapped for call count and an ESTIMATED token count only:
`langchain-ollama` returns `response["embeddings"]` and discards Ollama's
`prompt_eval_count`, so the real number is unreachable without bypassing the
factory seam. Cost is unaffected — embeddings are local-only and free.

**OpenRouter usage panel (2026-11-01, `GET /model-config/usage/activity?days=&tz=`).**
The panel used to count from the 1st of the calendar month, so on the 1st it
showed $1.92 while OpenRouter's dashboard showed $50.08 for the past month,
and it mixed cloud cost with local token counts. It now mirrors OpenRouter's
Activity page, calculated from `token_usage_log` rows with
`provider_name='openrouter'` (calls made with the tenant's saved key only; no
OpenRouter API call, and no management key needed):
- rolling Today / 7 / 30 days, counted in the viewer's IANA time zone;
- spend, requests, tokens, cache hit rate (cached ÷ prompt tokens) and blended
  $/1M, each against the previous window of the same length;
- daily spend stacked by the top six models plus "Other", and the top models;
- the share of spend that is estimated, and local Ollama calls shown separately.

Measured on 2026-11-01 over 30 days: $50.32 / 37,004 requests / 229.3M tokens
/ 15.9% cache / $0.22 per 1M, against OpenRouter's account-wide $50.08 / 36.5K
/ 242M / 15.4% / $0.21. The budget banner still uses the calendar month. The
old `/usage` endpoint is unchanged. Chart colours come from `useThemeColors`:
the earlier chart passed `var(--accent)` to the canvas, which cannot resolve
CSS variables, so its bars never drew. Tests: `tests/test_usage_activity.py`.

**Per-stage models (2026-11-01, "Pipeline stages" in the Settings modal,
migration `0032_stage_models`).** Seven stages added after the four slots
borrowed one of them or read a model name from `.env`, so an admin could not
see or change them:
- intent classifier (`INTENT_MODEL`)
- intent verifier (Narrative slot)
- conversational & domain gate, plus the value-request guard (`CONVERSATIONAL_GATE_MODEL`)
- question resolver (SQL slot)
- table reranker (SQL slot)
- query requirements planner (`retrieval_plan`, SQL slot)
- semantic critic (`SEMANTIC_CRITIC_MODEL_OVERRIDE`)

`app/core/llm_stages.py` is the registry: ids, labels, the slot each borrows,
and `default_for()`, which describes the old behaviour. The call sites pass
`get_chat(model_stage=...)`. Precedence: the admin's stage choice (provider +
model) > the stage's `.env` model > the borrowed slot. With nothing chosen,
every call resolves exactly as before. A cloud choice is ignored, falling back
to the Default, while cloud is off or no key is saved; saving with cloud off,
or wiping the key, drops cloud choices.

Choices live in `tenant_model_config.stage_models` (JSONB, NOT mapped on the
ORM). Every LLM call reads that model, so a mapped column would break every
call on a database without 0032. The read uses `to_jsonb(row) ->
'stage_models'` and is valid either way; the write uses Core SQL and, without
0032, fails with "needs migration 0032". `GET /model-config` returns
`stages` (with each Default), `stage_models` and `stage_models_available`.
`PUT` takes a partial `stage_models` map, where `null` means back to Default.
Narrative-family calls (result analyzer, chat, visualization, report, export)
still follow Narrative writing, and annotation-family calls still follow
Column annotation. Tests: `tests/test_stage_models.py`.

**What's still missing (Feature 107133 scope):** LM Studio provider, Azure
OpenAI / direct Anthropic / direct Gemini providers, fallback-model
configuration, and a model-performance benchmarking UI. (Token usage
tracking & budget alerts are NOT on this list — they're fully built, see
above; an earlier version of this note incorrectly listed them as missing.)
Adding one more OpenAI-compatible cloud provider is a
schema addition plus another `_build_*_chat` branch in the factory; adding
a fundamentally different one (e.g. a non-OpenAI-compatible API) means a
second provider adapter and expanding the `provider_*` enum in both the
migration CHECK constraint and the ORM model.

---

## Knowledge Graph — Schema Matching Discovery (partial)

### Current persistence (verified from source, 2026-10-14)

The current discovery backend is **metadata PostgreSQL + pgvector**, introduced
by Alembic `0012_knowledge_graph_postgres`. `graph_store.py` is its persistence
seam; `kg_column_embeddings` and `kg_relationship_candidates` are authoritative,
tenant-scoped rows with datasource foreign keys. **`neo4j_uri`/`neo4j_user`/
`neo4j_password` are still declared on `Settings` (`api/app/core/config.py`)
— they were never removed when this module moved off Neo4j, and nothing
reads them anymore.** Discovery does not require a Neo4j service; these three
settings are dead configuration, not a documentation error — don't assume
unsetting them breaks anything, and consider deleting them in a cleanup pass.

The stages remain embed → generate candidates → verify containment → human
review. Per-column 1024-dimensional embeddings are searched by cosine distance;
same-table neighbors are excluded before the top-10 ranking. Similarity >=0.70
only produces candidates. The containment verifier uses exact distinct values
up to 5,000, otherwise samples 2,000 and applies the existing lower-bound
threshold of 0.75. Known relationships are excluded in either direction.

Non-health routes require `api:datasource:read` and datasource access; store
lookups additionally scope candidates by tenant/datasource/schema. Approval
accepts `verified` or `approved`, avoids reinserting an existing relationship,
and changes the candidate status in the **same Postgres transaction** as the
`table_relationships` insert. Services flush; the request's `get_db` dependency
commits on success. This removes
the former authoritative cross-store approval failure described below.

`age_mirror.py` projects `Column`/`SIMILAR_TO` labels into the same
`insightx_schema_graph` that contains live `Table`/`JOINS_ON` labels. Discovery
does not read that projection; failures are non-fatal and it can be rebuilt.
After a genuine approval, a separate background session rebuilds confirmed
join edges through `context_builder._build_age_graph`. The public health route
returns `{graph_reachable: bool, backend: "postgres"}`, checking pgvector and
both discovery tables rather than AGE. These are source-verified contracts;
no live discovery run or health request was performed for this review.

### Historical Neo4j implementation and solved incidents

The following account preserves the earlier architecture and measured
incidents. Its Neo4j/Cypher storage, health field, configuration and split-store
transaction descriptions are **superseded by Current persistence above**.
Containment sampling rationale and the separation between discovery candidates
and confirmed live joins still apply.

Five REST endpoints under `/api/v1/knowledge-graph`:

| Method | Path                                  | Auth     | Purpose                                                               |
| ------ | ------------------------------------- | -------- | --------------------------------------------------------------------- |
| GET    | `/health`                             | public   | `{neo4j_reachable: bool}` — matches the `/nl-query/health` convention |
| POST   | `/{ds_id}/discover`                   | any user + datasource scope | Run the full pipeline for a schema: embed → candidates → verify       |
| GET    | `/{ds_id}/candidates?schema_name=...` | any user + datasource scope | Human review queue (only `verified` edges — passed containment)       |
| POST   | `/{ds_id}/candidates/{cid}/approve`   | any user + datasource scope | Materialize into `table_relationships` with provenance                |
| POST   | `/{ds_id}/candidates/{cid}/reject`    | any user + datasource scope | Discard; never touches `table_relationships`                          |

**All four non-health routes now additionally check `get_allowed_datasources` before doing
anything.** They used to gate only on the coarse `api:datasource:read` role and pass the URL's
`datasource_id` straight to Neo4j, which stores no `tenant_id` on its `:Column` nodes at all — so
any holder of that role could read another datasource's review queue (table/column names,
annotation text), `reject` and destroy it, or `approve` a candidate into `table_relationships`
stamped with the *caller's own* tenant_id, feeding the live NL-to-SQL join graph. The check reuses
the exact `feat:{datasource_name}:read` roles `list_datasources`/`get_allowed_datasources` already
enforce elsewhere — auto-provisioned by `keycloak_roles.py`, so this closes the gap for free for
anyone who could already see the datasource in the list; it does not require provisioning any new
role. `list_candidates`/`reject` had no `db` session parameter, so the check opens its own
short-lived `AsyncSessionLocal()`, mirroring `annotations/router.py::_require_table_access`.

**Pipeline stages** (`api/app/modules/knowledge_graph/`, all async):

1. `column_embedder.embed_and_load_columns` — one Neo4j `Column` node per annotated column, embedding stored as a node property in a native `column_embeddings` vector(1024) index. Embedding client is resolved through `app/core/llm_factory.get_embeddings(tenant_id, db)` — the M9 seam is honored here too, so a tenant's chosen embed model applies.
2. `candidate_generator.generate_candidates` — for each column, `db.index.vector.queryNodes(...)` finds top-K neighbors (default 10), MERGEs an undirected `SIMILAR_TO` edge for each cross-table hit above `SIMILARITY_THRESHOLD=0.70`. Deliberately permissive — precision comes from the next stage. **Excludes any pair already in `table_relationships`** (in either direction — the check uses a `frozenset` key so an FK-, manually-, or previously-discovery-approved pair naturally covers both directions with one lookup). The exclusion set is loaded once per discovery run via a single SQL query.
3. `containment_verifier.verify_all_candidates` — the trust-worthiness stage. For each `status='candidate'` edge, computes bidirectional containment ratios via `execute_sql` (the exact same executor `nl_query` uses, so credential decryption + Oracle transpilation + read-only guards are shared). Edges where the LOWER BOUND of `max(containment_ab, containment_ba)` reaches `CONTAINMENT_THRESHOLD=0.75` are promoted to `status='verified'`. Do NOT weaken this threshold without discussion — the whole pipeline's value depends on it. **Cardinality-aware sampling (v2):** a cheap `COUNT(DISTINCT)` runs first per column; if the true distinct count is ≤ `EXACT_CARDINALITY_LIMIT=5000` (the common case — status/type/code columns), the complete set is fetched and containment is EXACT. Only when cardinality exceeds that limit does the pipeline fall back to engine-native random sampling of `RANDOM_SAMPLE_SIZE=2000` values, and the promotion decision then uses a **one-sided 95% Wald lower confidence bound** on the estimate — never the raw point estimate. Every edge now also carries `is_exact_ab/ba` (boolean) and `population_size_ab/ba` (true distinct count) so the review UI can distinguish "100% exact" from "~92% (≥88% at 95% conf.)". **Per-run values cache** persists across both directions of a pair and across every pair reusing the same column — dropped the live-DB query count roughly 4× on the ~1,900-edge production run and gives sampled measurements reproducibility (same column, same sample, same ratio for every pair it appears in).

   **The random-sampling query is a wrapped subquery, not a bare `SELECT DISTINCT ... ORDER BY
   RANDOM()`.** That shape is invalid on BOTH engines — the ORDER BY expression isn't in the select
   list, so PostgreSQL rejects it with *"for SELECT DISTINCT, ORDER BY expressions must appear in
   select list"* and Oracle with `ORA-01791` — meaning EVERY column above `EXACT_CARDINALITY_LIMIT`
   (exactly the columns big enough to actually need sampling) failed its containment check outright
   and counted as an `errors`, not a measurement. Fixed by applying the random ordering OUTSIDE the
   DISTINCT, in a wrapping query (`SELECT v FROM (SELECT DISTINCT c AS v FROM t WHERE c IS NOT NULL)
   sub ORDER BY RANDOM()` / `DBMS_RANDOM.VALUE`) — adding the random column to the inner select list
   instead would defeat the DISTINCT (a `(value, random)` pair is distinct per ROW), sampling rows
   rather than distinct values and skewing containment toward whatever value occurs most often.

   **PostgreSQL `json` columns (not `jsonb`) are treated the same as an Oracle LOB — permanently
   skipped, not retried.** `json` defines no equality operator, so it can never support `DISTINCT`
   or `COUNT(DISTINCT)` at all; `_is_lob_incompatible_error` now also matches *"could not identify
   an equality operator for type"* and marks the edge `rejected_lob_incompatible` (name kept as-is —
   it's already persisted on live Neo4j edges; renaming it would strand those) so future runs don't
   re-issue the same permanently-broken query. Comparing two JSON documents for value overlap is
   meaningless as an FK signal anyway — these are payload columns, not keys.

**Approve path** (`service.approve_candidate`): (a) requires `r.status IN ('verified', 'approved')` on the Cypher lookup — accepts an already-`approved` edge too, not just `verified`, which is what makes a RETRY idempotent (see below); a candidate-status or rejected edge still can't be approved by accident, (b) pre-checks `table_relationships` for a duplicate row on `(datasource_id, schema, from_table, from_column, to_table, to_column)` before insert (returns "Already promoted" if present), (c) inserts with `is_discovered=true, discovery_method='value_overlap_verified'`, (d) flips the Neo4j edge to `status='approved'`. Returns `(detail, inserted)` — the router uses `inserted` to decide whether to fire the AGE-rebuild background task.

**Why accepting `'approved'` in the lookup matters:** the Neo4j status flip in step (d) commits IMMEDIATELY, while the Postgres `table_relationships` insert in step (c) is only `flush()`ed — the router owns the actual `commit()`, per this codebase's services-flush/routers-commit convention. If that later commit fails, Neo4j says `'approved'` while Postgres has no row for it. Before this fix that stranded the candidate permanently: `'approved'` matched none of the queries that could resurface it (`list_review_queue` needs `'verified'`, `containment_verifier.verify_all_candidates` needs `'candidate'`, and this function's own lookup needed `'verified'`), so a retry 404'd and only hand-editing Neo4j could recover it. Accepting `'approved'` too makes a retry simply re-run the INSERT (the duplicate pre-check in step (b) returns "Already promoted" if it already landed) — self-healing, without touching the commit boundary or the services-flush/routers-commit convention.

**Auto-index into Apache AGE after approve.** The router registers `service.rebuild_age_graph_after_approve` as a FastAPI `BackgroundTasks` job on every genuine (not-already-materialized) approve. That helper opens a fresh `AsyncSessionLocal` and calls `context_builder._build_age_graph`, which MERGE-upserts every current `table_relationships` row for the affected `(datasource, schema)` into the AGE `insightx_schema_graph`. Same pattern M2 annotations use for their auto-reindex. Same failure semantics too — non-fatal; the DB row is already committed, and the next explicit `/index` or the next successful approve will re-sync AGE. Skips re-approvals to avoid piling up redundant rebuilds on rapid Approve-click flows.

**Why Neo4j vs the existing Apache AGE?** Two genuinely different concerns:

- Apache AGE (`app/modules/nl_query/schema_graph.py`) holds confirmed FK relationships and is queried on every live NL question — it must stay small, fast, and colocated with Postgres for join-path lookups.
- Neo4j (this module) is an offline discovery workspace — column-level, populated by batch runs, reviewed by humans, only its approved output ever reaches the live path. Kept separate so future GDS work (community detection, centrality-based prioritization) can grow here without touching the live-path graph.

**Frontend** is a peer tab inside `TableBrowserView` (`web/app/datasource/page.tsx`), mirroring the same `.tabs` pattern used inside `TableAnnotationView`. The tab body lives in `web/app/component/datasource/SchemaDiscoveryTab.tsx`. Empty states distinguish "no discovery run yet" from "discovery ran but nothing survived verification" from "queue was cleared this session."

**Config**: three new fields in `settings` — `neo4j_uri`, `neo4j_user`, `neo4j_password` (no default on password). Migration `014_add_discovery_method.sql` adds the `discovery_method` column to `table_relationships`.

---

## Module 7 — Notifications & Alerts (complete)

Real backend replacing the old static mock drawer. Two new tables (`020_create_activity_log.sql`, `021_create_notifications.sql`) plus a new module, `api/app/modules/notifications/` (`router.py`, `service.py`, `schemas.py`, `activity_service.py`, `suspicious_activity.py`).

**Activity log** — `activity_service.log_activity(...)` is the write path; `client_ip()`/`actor_name()`/`record_request_activity()` are helper wrappers called from the modules whose actions are worth auditing: `auth/router.py` (login/logout), `chat/service.py` (queries), `datasources/router.py`+`service.py` (create/test/delete), `insights/router.py` (export/share), `nl_query/router.py` (long-running queries). Every write goes through the same best-effort, isolated-`AsyncSessionLocal()` pattern M2's auto-reindex and M4's `save_report_artifact()` already established — a logging failure never fails the parent request. `GET /activity-log` (admin-only, `insightx-admin`) backs the new `web/app/activity-log/page.tsx` viewer.

**Two audiences, one table (activity log vs access log).** `activity_log` is
read through two pages, split by a `category` query param on
`GET /api/v1/activity-log`: `user` (the default) returns product actions —
queries, reports, datasource changes, exports — and backs `/activity-log`;
`access` returns `login`/`login_failed`/`logout` and backs the Users page's
Access log tab. The classification lives beside the vocabulary in
`api/app/db/models/activity_log.py` as `ACCESS_ACTIONS` (explicit) and
`USER_ACTIONS` (everything else, so a newly added action defaults to the
activity log rather than disappearing from both). **This is a READ-side filter
only** — one table, one write path, one CHECK constraint, no migration — so
historical rows classify correctly and `suspicious_activity.py`'s
failed-login rules are untouched. `GET /activity-log/actions` takes the same
param so a page's filter dropdown can't offer actions that page never shows.

**Notifications** — `notifications` table + CRUD-ish endpoints (list, unread count, mark-read, mark-all-read) under `/api/v1/notifications`. `suspicious_activity.py` is a small rule engine evaluated alongside `log_activity()` writes: repeated failed logins within a window, an unusual volume of exports within a window, and activity outside configured business hours all raise a `notification` row, each independently cooldown-gated (`suspicious_alert_cooldown_minutes`) so one burst of bad behavior doesn't spam the drawer. Thresholds/windows/cooldown are all `api/app/core/config.py` settings (`suspicious_failed_login_threshold`, `suspicious_export_threshold`, `suspicious_business_hours_start/end`, etc.) — tune per-deployment, not hardcoded.

**Long-running query notifications** (US 116899): the NL-to-SQL pipeline fires a notification when a query exceeds `notification_long_running_query_seconds`.

**Frontend**: `NotificationsDrawer` in `component/modal/Modals.tsx` is now real — SWR-polled (`getNotifications`, `NOTIFICATION_POLL_MS` from `lib/utils/notification-poll.ts`), `notificationHref()` routes a click to the relevant page, optimistic mark-read on open, admin-gated "Activity log" link. `Sidebar.tsx`'s bell icon shows a live unread-count badge (`sb-badge`) via `useSWR(getNotificationsUnreadCount, ..., {refreshInterval: NOTIFICATION_POLL_MS})`. Types: `web/lib/types/interface/features/notification.interface.ts`. The old `AppNotification` mock interface in `lib/types.ts` and the `NOTIFICATIONS` mock array in `lib/dummy-data.ts` were both removed — don't reintroduce either.

---

## Module 11 — API Specifications, SDK & Widgets (partial)

External, API-key-gated NL-to-SQL surface plus a real API-key management UI, replacing the old hardcoded-mock Developers page.

**API keys** — `api_keys` table (migration `022_create_api_keys.sql`; SHA-256 `key_hash`, never stores the raw key) + `api/app/modules/external_api/` (`schemas.py`, `service.py`, `guard.py`, `router.py`, `activity_bridge.py`). SHA-256, not AES, on purpose: an API key is a high-entropy secret meant to be *compared*, not *decrypted back out* — hashing is the correct primitive here, distinct from the AES-256-GCM `credential_encryptor.py` uses for datasource passwords and the M9 OpenRouter key (both of which genuinely need to be recovered in plaintext at use time).

| Method | Path                                | Auth              | Purpose                                                     |
| ------ | ------------------------------------ | ----------------- | ------------------------------------------------------------- |
| POST   | `/api/v1/admin/api-keys`            | `insightx-admin`  | Create a key — raw value returned exactly once                |
| GET    | `/api/v1/admin/api-keys`            | `insightx-admin`  | List keys (hash never returned)                                |
| GET    | `/api/v1/admin/api-keys/scopes`     | `insightx-admin`  | List available scopes for the create-key form                 |
| DELETE | `/api/v1/admin/api-keys/{id}`       | `insightx-admin`  | Revoke a key                                                    |
| POST   | `/api/v1/external/nl-query/{ds_id}` | `X-API-Key` header | Run an NL question against a datasource via API key, not a user session |

`guard.py`'s `require_api_key(scope)` is a `Depends`-based factory (mirrors `guards.py`'s `require_role` shape) that resolves the key from the `X-API-Key` header, checks it's active and carries the requested scope, and calls `touch_last_used()` (best-effort, same isolated-session pattern as the rest of this list). The external endpoint reuses `nl_query.service.run_query` directly — the LangGraph pipeline is NOT duplicated for the external surface.

**Rate limiting** — `api/app/core/rate_limiter.py`'s in-process sliding-window limiter was extended with a `key_func: Callable[[Request], str]` parameter (default `client_ip_key`, preserving old per-IP behavior everywhere else it's used); the external API surface passes a `key_func` that rate-limits per-API-key instead of per-IP (`external_api_rate_limit_max_requests`/`_window_seconds` in `config.py`).

**The per-key limiter alone was bypassable by rotating a fresh, invalid `X-API-Key` on every
request.** It buckets on a hash of whatever value the header carries, and that bucketing runs
BEFORE `require_api_key` has established the key is real — so an unauthenticated caller sending a
new random header value each time landed in a brand-new bucket every request and never tripped the
limit, while each attempt still cost an indexed `SELECT` before its 401. Fixed additively: the
router now ALSO applies a per-IP floor (`rate_limiter(..., key_func=client_ip_key)`, set well above
the per-key limit) alongside the existing per-key one, not instead of it — legitimate integrators
keep their per-key quota (several hosts behind one key still share it, several keys behind one NAT
still get their own), and only single-origin abuse hits the extra ceiling.

**Docs** — `main.py`'s `_mount_external_docs(app)` serves a filtered OpenAPI surface at `/external/openapi.json` (via `get_openapi(routes=...)` scoped to just the external router) and a matching Swagger UI at `/external/docs`, so external API consumers don't see the internal BFF/admin surface.

**Activity bridge** — `external_api/activity_bridge.py` writes a best-effort `activity_log` row per external call, but checks the table's existence via `information_schema` first rather than importing M7's `notifications` module directly — this module was built on a branch that didn't have M7's `activity_log` table yet, and the check keeps it from hard-depending on M7 being present.

**Frontend** — `web/app/developers/page.tsx` is now real: SWR-driven key list, `component/developers/CreateKeyModal.tsx` (two-step: pick scopes → show the raw key exactly once, since it can never be retrieved again), revoke flow. Types: `web/lib/types/interface/features/apiKey.interface.ts`.

**What's still missing (Feature 107135 scope):** no SDK package (Python/JS client wrapping the external API), no GraphQL surface, no webhooks, no widget embed beyond what M6 already built for report sharing (`/embed/{token}`) — a genuinely separate, non-report widget system was not requested by the story text and wasn't built.

---

## Module 12 — Schema Exploration (`@schema-exploration` chat mode)

Full description, config knobs, access rules, measurements and limitations: **`api/README.md`,
section "Schema exploration"**. What a future session must not get wrong:

- **Trigger is a deterministic text token, checked FIRST.** `intent/deterministic.py::
  strip_schema_exploration_token` runs at the top of `export_detector_node` in every classifier
  mode (not only `active`), sets `route="schema_exploration"` + `schema_exploration_mode=True`,
  strips the token, and `route_after_turn_detection` sends the turn to the `schema_exploration`
  graph node whose only edge is END. The LLM-classified `schema_exploration` route for untagged
  questions reaches the same node through `route_intent`; the old `chat_node` table list is gone.
- **Structural isolation is a test, not a convention.** `app/modules/nl_query/schema_exploration/`
  must never import (directly or transitively) `datasource_pool`, the executors, `schema_inspector`,
  the drivers, `datasources.service` (it imports the pool at module level — that is why
  `access.lookup_datasource_name` is a one-line SELECT instead), `containment_verifier` or
  `deviation_detector`. `tests/test_schema_exploration_isolation.py` walks the import graph with
  `ast` and also runs the service with the pool and executor monkeypatched to raise.
- **Access uses the existing M10 helpers only** (`get_allowed_datasources`, `get_allowed_tables`,
  `get_data_clearance`, `hide_restricted_columns`), bundled once per request into
  `access.AccessScope`. Two discovery-time gaps were deliberately NOT copied: the mode enforces
  `feat:{ds}:read` (chat only does so indirectly), and compares table names case-insensitively
  (`UPPER(table_name) = ANY(:allowed_upper)`) like `find_unauthorized_tables`, unlike retrieval's
  exact-case `table_name = ANY(:allowed)`. `allowed_datasources` is a new graph-state key seeded by
  `_initial_state`; the socket layer and `/nl-query/{id}/query` pass it.
- **Grounding trusts metadata, never the model.** `validator.ground()` rebuilds every table,
  column, relationship and path from the `Catalog`/edges loaded under the scope; `is_pii` is the
  stored `pii_flag`; `sample_values` is always `[]` (nothing stores sample values). The rule is
  "exists in the access-filtered catalog", not "was rendered as a `<table>` block" — a
  budget-trimmed table still appears by name in a shown table's relationships.
- **2026-10-28 retrieval/grounding upgrade** (full detail: `docs/schema_exploration/SCHEMA_EXPLORATION.md`
  §1.1; tracked — `docs/schema_exploration/` is re-included in `.gitignore`). Relationships now come from
  `trusted_graph.load_trusted_relationships`, the SQL pipeline's join authority. Do not
  reintroduce a private `table_relationships` query: the old one showed joins on `restricted`
  columns and unvetted curated conditions. Each retrieval channel runs sequentially in its own
  savepoint (an unsavepointed channel failure aborts the whole turn's transaction). The column
  vector channel is `m3_column_embeddings`, with KG vectors as fallback, filtered by
  `embed_model`. Structured annotation fields, data-quality flags and `m3_code_lookup_sources`
  declarations are read through an allowlist. `via` uses the curated `join_condition`. Named
  tables are pinned first. Follow-ups use the previous exploration question. A new knob,
  `SCHEMA_EXPLORATION_LLM_PURPOSE`, selects the model purpose. Not accuracy-measured.
- **2026-10-29 — table selection and annotation-aware retrieval** (full detail:
  `docs/schema_exploration/SCHEMA_EXPLORATION.md` §1.2). `selection.py` runs the chat pipeline's
  own `table_reranker.rerank_tables` over the fused + graph-reached candidates (36). Picked tables
  render first and replace the fused head as graph seeds; any failure keeps the fused order.
  `rerank_tables` gained an optional `purpose` argument; chat passes none. New settings:
  `SCHEMA_EXPLORATION_RERANK_ENABLED` / `_CANDIDATES` / `_PURPOSE`. The lexical channels also
  match semantic role, unit, temporal role, grain and extended annotations (prose at word starts).
  The context shows the distinct business description and clipped extended notes (`notes:`), on
  columns only when matched. Measured on 30 validation cases: full-block coverage 50 → 70 of 80;
  answer recall 66 → 68 (within noise); +2.4 s mean.
- **2026-11-01 PR 12018 review fixes** (detail: `docs/schema_exploration/SCHEMA_EXPLORATION.md`
  §1.3): `validator._ProseGuard` removes model sentences naming an identifier outside the caller's
  metadata; `graph.joins_between` keeps every relationship of a table pair (`JoinPathOut.alternatives`);
  untagged classifier-routed turns use this pipeline; `table_reranker` savepoints its own reads. A
  follow-up review added refused-turn auditing, one shared reasoning budget, `ensure_index_fresh` and
  `without_schema_turns`. Not live-measured.
- **2026-11-01 "language model was unavailable" fix** (detail: `docs/schema_exploration/SCHEMA_EXPLORATION.md`
  §1.4): that fallback was a 60 s timeout, not an outage. `reasoner.reason` now makes one `low`-effort attempt
  (`SCHEMA_EXPLORATION_LLM_RECOVERY_SECONDS`, 30 s) after a timeout, token runaway or transient fault; the message
  names the real cause; `parse_output` rejects a reply whose tables are all nameless. Retry path mock-tested only.
- **Persistence**: `chat_messages.schema_exploration JSONB` (Alembic `0029_chat_schema_exploration`), emitted
  as socket event `schema_exploration` before `narrative`; `MessageResponse` and `NLQueryResponse`
  carry it. The chat service skips its generic activity row for these turns because the service
  writes its own (`action="query_executed"`, `details.source="schema_exploration"`, tables).
- **REST activity import repair (2026-11-02)**: the merge retained the
  `schema_activity_details(...)` call in `nl_query/router.py` but lost its import,
  causing successful SQL and schema responses to become HTTP 500 during activity
  logging. The route now imports the shared `activity_details` helper explicitly.
  Parameterized route tests cover SQL, answered schema and denied schema activity;
  the schema end-to-end and isolation suites passed 61 tests with mocked services.
- **Glossary built-ins**: `glossary/builtin_terms.py` defines code-level global entries that
  `list_terms` prepends for every tenant/datasource (`id="builtin:…"`, `is_builtin=True`,
  `datasource_id=None`). They are read-only, never sent as `glossary_term_ids` (the frontend
  inserts only the `@keyword` text), and `GlossaryTermResponse.datasource_id` became `Optional`
  for them.
- **Measured on ORBHRM (118 tables / 2,095 columns)**: retrieval + graph + context p50 ≈ 210 ms
  (embedding ≈ 57 ms of it). The vector queries plan as index-scan + sort, not HNSW — expected for
  a per-datasource slice this small. At the original 6000-token budget only four fully documented
  HR tables fit, hence the 8000/30 defaults.

---

## Observability — OpenTelemetry + Grafana (Story 116917)

Traces, metrics and logs from the FastAPI backend, exported over OTLP/HTTP to an OpenTelemetry Collector that fans out to Tempo (traces), Prometheus (metrics) and Loki (logs), visualized in Grafana.

**OFF BY DEFAULT, and that is the load-bearing design decision.** `settings.otel_enabled` defaults to `False`, and when it is false `setup_observability()` installs nothing — no providers, no exporter, no background export thread, no connection attempts. `get_tracer()` returns the OTel API's **no-op tracer**, whose `start_as_current_span()` is a do-nothing context manager. That is what lets every call site (every graph-node wrapper — 16 as of the latest pipeline additions, see Module 3; this count grows as nodes are added and is not re-stated elsewhere, check `graph.py`'s `add_node` calls for the current number — the LLM callback, the socket root span) be written **without** `if enabled:` guards, and why a plain `docker compose up` behaves exactly as it did before this story.

**The compose stack is profile-gated**, with two mutually exclusive setups:

```bash
docker compose up                                            # app + web only — unchanged
docker compose --profile observability up -d                 # SELF-CONTAINED: + collector/tempo/prometheus/loki/grafana
docker compose --profile observability-metrics up -d         # METRICS-ONLY: just otel-collector-metrics
```

- **Self-contained** (`observability`) — runs its own Tempo/Prometheus/Loki/Grafana. Grafana lands on host port **3001** (3000 is the Next.js dev port). Datasources and dashboards are provisioned from committed files.
- **Metrics-only** (`observability-metrics`) — for a deployment that ALREADY has Prometheus + Grafana elsewhere. One container; that existing Prometheus scrapes it on `:8889`. Requires `OTEL_TRACES_ENABLED=false` in `api/.env`, or the app keeps POSTing spans to a `/v1/traces` endpoint this config doesn't accept and logs a retry warning per batch. `infra/observability/external-grafana-datasource.yaml` is the drop-in for the external Grafana — **it sets `uid: prometheus` explicitly, which is load-bearing**: the committed dashboards reference that literal UID, and a hand-added datasource gets a random one, so the panels would render "Datasource prometheus was not found".

**`OTEL_TRACES_ENABLED=false` keeps the TracerProvider and sampler installed and only drops the exporter** — deliberately. Spans must stay *recording* so their timestamps survive, because the LLM-latency and pipeline-stage histograms are derived from them. Switching to an `ALWAYS_OFF` sampler instead would make spans non-recording, strip the timestamps, and silently kill exactly the metrics that mode exists to serve.

**Dashboards** (`infra/observability/grafana/dashboards/`): `insightx-red.json` (RED per route), `insightx-llm-db.json` (LLM latency + DB pool), `insightx-nlsql-stages.json` (per-stage durations **from metrics** — works without Tempo), and `insightx-nlsql-pipeline.json` (the trace waterfall — **needs Tempo**, so skip it in metrics-only mode). The stage durations are recorded both as spans and as an `insightx.nl_query.node.duration` histogram, which is why the breakdown survives a metrics-only deployment and additionally gives aggregate p95-per-stage that a waterfall can't.

**Dashboards: see `infra/observability/DASHBOARDS.md`** — 11 provisioned dashboards and,
more importantly, the three traps that account for every broken panel found here: the
OTel→Prometheus name transformation (dots→underscores, unit appended as a suffix), span
attributes are NOT metric labels (`http.route` is span-only — this is what broke
`insightx-red`), and datasource UIDs are literal. Verify any new metric name with
`curl /api/v1/label/__name__/values` before writing the query.

Three dashboards (cost, governance, audit) read the metadata database through a `postgres`
datasource — that data is naturally per-tenant/per-user, which would be unbounded
cardinality as Prometheus labels but is just a column in SQL. Requires a read-only role and
the `GRAFANA_PG_*` variables.

| Concern | Where |
| ------- | ----- |
| Provider setup / shutdown / `get_tracer` | `api/app/core/observability.py` |
| Log formatter with `trace_id` | `api/app/core/logging_config.py` |
| FastAPI auto-instrumentation | `main.py`, on `fastapi_app` **before** the `socketio.ASGIApp` wrap |
| Metadata-DB spans | `instrument_sqlalchemy(engine)` in `lifespan()` — uses `engine.sync_engine` |
| NL-to-SQL stage spans | `_traced()` in `agent/graph.py` — one uniform wrapper applied per `add_node` call (16 as of the current pipeline, see Module 3), **zero node files touched** |
| LLM latency span + histogram | `api/app/core/llm_span_tap.py`, attached in `llm_factory.get_chat` |
| Socket.IO root span | `chat/socket_handlers.py` |
| Collector / Tempo / Prometheus / Loki / Grafana config | `infra/observability/` |
| Dashboards (committed JSON) | `infra/observability/grafana/dashboards/` |

**Three things that are easy to get wrong here:**

1. **Never hand `FastAPIInstrumentor` the module-level `app`** — that's the `socketio.ASGIApp` wrapper, not a `FastAPI` instance, and it will raise. Instrument `fastapi_app`. (`create_app()` also has a *local* variable named `app`; only the module-level one at the bottom of `main.py` is the wrapper.)
2. **Socket.IO traffic never reaches FastAPI**, so `FastAPIInstrumentor` cannot see it — and the NL-to-SQL pipeline's primary entry point is the socket path, not an HTTP route. Hence the manual root span in `socket_handlers.py`; without it every graph-node span would be a parentless orphan and the AC's end-to-end trace would be impossible.
3. **`configure_logging()` runs from `lifespan()` startup, not at import time** — uvicorn installs its own logging config during startup and silently overwrites anything applied earlier. Relatedly, `LoggingInstrumentor` is called with `set_logging_format=False` so it injects `otelTraceID`/`otelSpanID` onto records while `logging_config.py` owns the format; enabling both would have them fight over the root formatter.

**Sensitive data (explicit AC).** Spans record STRUCTURE only — durations, table names, row counts, model/provider/purpose, retry counts. Never SQL parameter values, credentials, PII-flagged column values, or result rows. Generated SQL text is gated behind `otel_capture_sql` (default `False`), and the Collector deletes `db.statement`, auth headers and `x-api-key` as a second line of defence. Sampling is `ParentBased(TraceIdRatioBased(ratio))` from `otel_traces_sampler_ratio` (1.0 in staging, lower in production); `/docs` is excluded because the compose healthcheck hits it every 5 s.

**Not instrumented:** `mcp/server.py` is a separate process (`observability.py` is importable from it, but wiring that was out of scope), and target-datasource queries run through raw asyncpg/oracledb/pyodbc pools in `datasource_pool.py` that `SQLAlchemyInstrumentor` cannot see — `sql_executor`'s existing `exec_ms` is recorded as a span attribute instead.

**OpenTelemetry versions (2026-10-25).** The pins moved together from SDK
1.29.0 / contrib 0.50b0 to **1.45.1 / 0.66b1**, because every
OpenTelemetry-based Langfuse SDK needs ≥ 1.33.1 and langfuse 5.x needs ≥ 1.45.
`setup_observability()` was re-verified with traces, metrics and logs enabled.
One follow-up: 1.45 deprecates `opentelemetry.sdk._logs.LoggingHandler` in favour
of the handler in `opentelemetry-instrumentation-logging` — it still works and
emits a `DeprecationWarning` at startup.

---

## Langfuse tracing — LLM prompt-quality debugging (2026-10-25)

Every LLM call the backend makes is traceable in a self-hosted Langfuse:
exact system/user messages, reply, reasoning text, model and parameters, token
usage (input/output/reasoning/cached), OpenRouter's billed cost, latency and
time-to-first-token — grouped one trace per question, with each pipeline stage
as a span showing what it added to the context. Pipeline-level detail (trace
shape, naming, call-site labels, scopes): `NL_QUERY_PIPELINE.md` — "Langfuse
tracing". Code: `api/app/core/langfuse_tracing.py`; tests:
`api/tests/test_langfuse_tracing.py`.

**Separate from the OTel stack above, deliberately.** OTel spans carry
STRUCTURE only and go to Tempo; Langfuse carries CONTENT (prompts, replies,
sampled rows). The Langfuse SDK is OTel-based, so it runs on a PRIVATE
TracerProvider — otherwise it would either become the global provider (turning
`observability.py`'s no-op tracer into a real one) or attach to ours (shipping
prompt text to Tempo). Trace attributes are propagated with the current span
cleared so no `langfuse.*` attribute lands on an app span.

**The switch.** `LANGFUSE_ENABLED` in `api/.env` (default `false` — a cheap
no-op, no SDK thread). Set `true` with `LANGFUSE_HOST` and the host's key pair,
then restart the backend (settings are read once per process; `--reload` does
not watch `.env`). `LANGFUSE_SAMPLE_RATE` decides per trace. Fail-open: an
unreachable or misconfigured Langfuse logs one warning and never fails or slows
a turn; export runs on the SDK's background thread; shutdown flush is bounded
to 5 s. All options: `api/.env.example`.

**Server** — `10.11.204.203` (Oracle Linux 7.9, shared with Hadoop/MySQL),
Langfuse **v4.63.0** in `/opt/langfuse` (docker compose; upstream file kept as
`docker-compose.upstream.yml`). UI/API: **http://10.11.204.203:30001** — the
only published port; Postgres, ClickHouse, Redis, MinIO and the worker are on
the compose network only. Memory-limited per container (~5.4 GB ceilings on a
7.5 GB host) with a low-memory ClickHouse profile. Secrets in
`/opt/langfuse/.env` (root, 0600); sign-up disabled; telemetry to Langfuse off.
Python SDK `langfuse==5.0.4` requires server ≥ 4.59.0 — upgrade the server image
pin before the SDK.

**Tenants — one organisation per deployment host**, each with an `InsightX`
project and its own keys (all in `/opt/langfuse/tenants.env`, root-only):

| Organisation | For | Keys in tenants.env |
| --- | --- | --- |
| InsightX - Local Dev | developer machines | `local_dev_*` |
| InsightX - 10.11.200.37 | the deployed server | `srv_200_37_*` |

A new host = add a `<name>_*` block to `tenants.env`, run the web container once
with those values as the `LANGFUSE_INIT_*` variables (init upserts; existing
orgs are kept), then restore `.env` — the procedure used for the second tenant.
Login: local accounts only (user `era`, member of every org). Add people from
the UI (Organisation → Members), never by re-enabling sign-up.

**Retention: 30 days, enforced by us.** Langfuse's own retention is an
Enterprise feature when self-hosting. `/opt/langfuse/retention.py` (root cron
02:30 daily, log `/var/log/langfuse-retention.log`) lists observations older
than 30 days per tenant through the public API and deletes their traces
(`DELETE /api/public/traces`); a MinIO lifecycle rule expires raw event/media
objects after 30 days. Change the window with `RETENTION_DAYS` in the cron line.

**Data rule.** Langfuse holds full prompts (schema annotations including names
of restricted/PII-tagged columns, curated business rules, SQL) and — by product
decision — the first `LANGFUSE_ROWS_SAMPLE_SIZE` result rows plus row count and
column names. Rows are exported AFTER column-governance masking, so masked
values stay `•••`. `db_config`, embedding vectors and credential-like keys are
dropped before export. Treat the server as holding governed HR data: named
accounts only, no public trace sharing, 30-day retention.

**Adding a model call:** go through `get_chat` (that alone records it) and, if
the stage makes more than one kind of call, put
`langfuse_tracing.label_next_call("<label>")` immediately before it. Adding a
graph entry point: wrap it with `start_turn` / `apply` / `finish` like
`chat/service.py`.

---

## Elasticsearch prompt archive — full text of every LLM call (2026-10-26)

`api/app/core/prompt_archive.py` writes ONE document per LLM call to the
`insightx-llm-prompts` data stream on **https://10.11.200.99:9200** (single
node, ES 9.5, Basic licence — see "Cluster" below): every message fed to the model with its role and
full text, `system_prompt` / `user_prompt` / `prompt` (all `text`, full-text
searchable), and what came back — `response`, `reasoning`, `finish_reason`,
tokens, OpenRouter cost, `latency_ms`, `outcome` (`ok` / `error` /
`cancelled` / `no_end_event`) and `error`. Plus how to find it again: `node`, `stage` (the
same call label Langfuse uses), `call_name`, model/provider/purpose, the label
`details` (prompt composition, retry counters) and — inside a traced question —
the Langfuse `trace_id`, `session_id` (conversation), `user_id` and `tags`.
Kibana: http://10.11.200.99:5601, data view **"InsightX LLM prompts"**.

**Independent of Langfuse.** Switch: `ELASTIC_PROMPTS_ENABLED` in `api/.env`
(default `false`; restart after changing). Either sink can run alone.

**How it stays off the request path.** Attached by `get_chat` to every model
(the one seam — each call archived exactly once, inside or outside a graph).
The callback runs inline and only builds a dict and holds it until the call
ends; the finished document goes onto a bounded queue drained by a daemon
thread that bulk-writes (`create`, `_id` = LangChain run id). A full queue or an
unreachable cluster drops documents with one warning; shutdown waits ≤ 5 s.

**Server setup (done 2026-10-26; idempotent, re-run after mapping changes):**
`ELASTIC_ADMIN_PASSWORD=… python -m scripts.setup_elastic_prompt_archive`
creates the ILM policy `insightx-llm-prompts-30d` (daily rollover, **delete after
30 days**), the index template (explicit mapping, `dynamic: false`, 0 replicas),
role `insightx_llm_prompts_writer` (`create_doc` + `auto_configure` on the data
stream ONLY) and user `insightx_llm_prompts`, plus the Kibana data view. The app
uses that writer — it can append but not read, update or delete (verified:
search returns 403). The `elastic` superuser is never stored. TLS is verified
against the cluster's own CA, committed at `api/certs/elasticsearch-http-ca.crt`
(public certificate; the node cert covers 10.11.200.99). A mapping change only
reaches the NEXT backing index (daily rollover) unless the data stream is
rolled over by hand.

**Cluster (moved 2026-10-26).** Docker Compose in `/opt/elastic` on `eraaipc`
(10.11.200.99, Ubuntu 24.04 aarch64, GB10 with 121 GB unified memory shared
with Ollama): `elasticsearch:9.5.5` with an **8 GB heap locked in RAM**
(`bootstrap.memory_lock`, container capped at 16 GB), `kibana:9.5.5` capped at
2 GB, ML and self-monitoring off. Images come from Docker Hub (official Elastic
images) — `docker.elastic.co` repeatedly reset the 589 MB layer download from
this host. A one-shot `setup` service generated the CA + node certificate
(SANs 10.11.200.99 / eraaipc / localhost) and the `kibana_system` password;
`elastic` / `kibana_system` passwords and Kibana keys are in
`/opt/elastic/.env` (root, 0600). The first cluster (10.11.205.205, 1 GB heap
on a 5.5 GB host shared with nine Spring Boot services, swapping) was retired
for this; its 43 documents were copied by
`scripts/migrate_elastic_prompt_archive.py` (same `_id`/`@timestamp`, every id
verified, re-run after the cutover to catch late writes) and are still there.

**Verified 2026-10-26** (live, 3 chat turns): 25 Langfuse generations ↔ 25
archive documents, matched call by call on identical message lists, reply,
reasoning and model; a provider 429 archived as `outcome=error` with the same
message Langfuse recorded; phrase search finds every SQL-generation prompt;
non-graph calls archived too. Offline: `tests/test_prompt_archive.py`.

**Cancelled and timed-out calls (fixed 2026-10-27).** When a stage wraps a
model call in a deadline (`asyncio.timeout` / `wait_for` — the result judge,
the critic, the planner) and it fires, LangChain's `ainvoke` path sends NEITHER
`on_llm_end` nor `on_llm_error`. Both sinks used to lose the call completely —
a result-judge timeout left no trace anywhere. Now: the archive keeps unfinished
calls in a module-level registry; the handler's `__del__` writes them as
`outcome=cancelled` with the full prompt when the model is discarded, and the
writer thread sweeps anything older than 600 s as `no_end_event`. In Langfuse,
`InsightXCallbackHandler.close_open_runs()` ends still-open observations as
`WARNING` ("No end event: cancelled or timed out") — called by
`TraceHandle.finish` for turns and by the handler's `__del__` for factory
handlers. Tests: `test_cancelled_call_*` in both tracing test files.

**Data rule — same as Langfuse.** The archive holds full prompts (schema
annotations incl. restricted/PII column names, curated rules, history) and
replies, and the narrative/judge prompts contain query rows after governance
masking. Restrict Kibana access; 30-day ILM deletion.

---

## Adding a New Module (M12+)

1. Create `api/app/modules/<name>/` with `router.py`, `schemas.py`, `service.py`.
2. Register the router in `api/app/main.py`.
3. Add an **Alembic revision** under `api/alembic/versions/` (the `.sql` files in `api/database/migrations/` are frozen — `0001_baseline` replays them). Chain `down_revision` to the current head, add any new table to `_ALEMBIC_CREATED_TABLES` in `tests/test_alembic_migrations.py`, and any pgvector column to `alembic/env.py::_PGVECTOR_TEXT_COLUMNS`. **Current head in this tree: `0033_drop_public_internal` (2026-11-02; it clears `public`/`internal` sensitivity tags and narrows their CHECK, and the shared metadata DB was upgraded to it the same day; `0032_stage_models` adds `tenant_model_config.stage_models`; `0028_merge_code_branches` joins `0026_generic_code_lookups` and `0027_rule_assertions`, `0029_chat_interpretation` adds `chat_messages.interpretation`, `0030_query_feedback_reasons` adds the thumbs-down reason columns on `nl_query_history`, `0031_feedback_review` adds the curator-review columns and makes `feedback_at` a `TIMESTAMPTZ`). The shared metadata DB was upgraded to `0030_query_feedback_reasons` on 2026-10-30; the Feedback tab returns 503 until `0031` is applied there.** Caution: the shared dev metadata DB was observed stamped `0024_datasource_profile` and later `0025_datasource_dialect`, and another branch adds `0021_chat_message_schema_exploration` — revisions not in this tree. Re-check against `origin/main` and the target DB before picking a prefix; the unapplied revision is the one that moves (see `0023_error_kind_companions.py`). Keep revision ids ≤ 32 characters (`alembic_version.version_num` is `VARCHAR(32)`).

   **Two branches have now independently hit the exact same collision twice.** First: `0014_auth_sessions` and a since-renumbered `0014_orbhrm_value_grounding` both claimed `0014` off `0013`. Then, separately, this branch's `dev/intent-...` work ALSO started a `0014_chat_message_route_relation` → `0019` chain off the same `0013`, re-colliding with `0014_auth_sessions` a second time — resolved on `main` by moving `auth_sessions` to the END of that chain as `0020_auth_sessions` rather than renumbering the newer six-revision chain (see `0020_auth_sessions.py`'s own docstring for why). **Re-check your prefix against `origin/main` before merging, not just when you branch.** The rule either time: the revision that moves is the one NOT yet relied upon elsewhere — a revision ID is what a database records in `alembic_version`, so renumbering one that has already been applied somewhere leaves that database pointing at a revision Alembic cannot locate (recoverable with `alembic stamp --purge <parent>` + `upgrade head`, but only because every revision here is idempotent). Renumber the FILE and the ID together — every file's stem equals its revision ID, which is what `alembic.ini`'s `file_template` produces.

   **A handful of recent revisions (`0015`–`0018`) also got a matching numbered `.sql` file under `api/database/migrations/` (`025`–`028`)**, alongside their real Alembic revision — `_EXPECTED_SQL_FILES` in `test_alembic_migrations.py` tracks whichever such files exist on disk, so check that listing (not this line) before assuming a prefix is free in either location. This does not change the rule above: `api/database/migrations/` is still the frozen, baseline-replay-only directory for anything that needs to actually run; a new companion `.sql` file there is reference material, not a second place schema changes take effect.
5. Add frontend types in `web/lib/types/interface/features/<name>.interface.ts`, add all endpoint URLs to `web/config/url.config.ts`, and create the route under `web/app/<name>/`. Use `get`/`post`/`del` from `web/lib/utils/fetch.utils.ts` for all API calls, and `useSWR`/`useSWRMutation` for data fetching — not Redux, not a bespoke `useEffect` fetch (see Frontend patterns above).
6. Update `docs/local/requirements.md` and `CLAUDE.local.md`'s status table (both gitignored) with the new module's progress — that's where progress tracking belongs, not here.
