# InsightX Grafana dashboards

Eleven provisioned dashboards. Everything in
`infra/observability/grafana/dashboards/` is picked up automatically — there is
no manual import step.

```bash
docker compose --profile observability up -d     # Grafana on :3001
```

---

## Read this before adding a panel

Three traps account for every broken panel found in this codebase so far. Two
of them had already shipped.

### 1. The OTel → Prometheus name transformation

A metric named `insightx.nl_query.node.duration` with unit `ms` is **not**
queryable under that name. The collector's Prometheus exporter rewrites it:

- dots and other illegal characters → `_`
- the **unit is appended** — `ms` → `milliseconds`, `By` → `bytes`,
  `s` → `seconds`; brace units like `{request}` are dropped
- histograms then gain `_bucket` / `_sum` / `_count`; counters gain `_total`
- attribute keys get the same dot→underscore treatment
- `resource_to_telemetry_conversion: true` turns `service.name` into the label
  `service_name`

So:

| Emitted in code | Queried in PromQL |
|---|---|
| `insightx.nl_query.node.duration` (ms) | `insightx_nl_query_node_duration_milliseconds_bucket` |
| `insightx.llm.duration` (ms) | `insightx_llm_duration_milliseconds_bucket` |
| `insightx.datasource.acquire.duration` (ms) | `insightx_datasource_acquire_duration_milliseconds_bucket` |
| `insightx.datasource.acquire.timeouts` (`{timeout}`) | `insightx_datasource_acquire_timeouts_total` |
| `insightx.datasource.pool.connections` (`{connection}`) | `insightx_datasource_pool_connections` |
| `http.server.duration` (ms) | `http_server_duration_milliseconds_bucket` |
| `db.client.connections.usage` (`connections`) | `db_client_connections_usage` *(verify — see below)* |

**Always confirm the real name before writing the query:**

```bash
curl -s 'http://localhost:9090/api/v1/label/__name__/values' | tr ',' '\n' | grep insightx
```

That single check would have caught both dashboards that shipped broken.

### 2. Span attributes are NOT metric labels

This is what broke `insightx-red.json`. Every panel grouped by `http_route` —
but the ASGI instrumentation filters duration metrics to a fixed allowlist
(`http.method`, `http.host`, `http.scheme`, `http.status_code`, `http.flavor`,
`http.server_name`, `net.host.*`) plus `http.target`. **`http.route` exists on
spans only**, so the template variable resolved to nothing and every panel
rendered empty. It now groups by `http_method` / `http_target`.

The same rule applies to our own instrumentation, deliberately:
`insightx.conversation_id` and `insightx.user_id` are on **spans**, never on
metrics — a per-user Prometheus label is unbounded cardinality. Slice by
identity in Tempo; slice by shape in Prometheus.

### 3. Datasource UIDs are literal

The committed JSON references `uid: prometheus`, `uid: tempo`, `uid: postgres`.
A datasource added by hand through the Grafana UI gets a **random** uid, and
every panel then renders "Datasource … was not found". Always provision through
`provisioning/datasources/datasources.yaml`.

### A metric that does not exist

`db_client_operation_duration_*` was queried by a panel in `insightx-llm-db`.
This SQLAlchemy instrumentor emits **only** `db.client.connections.usage` —
there is no query-duration metric. That panel has been removed. Metadata-DB
latency is available from Tempo spans instead.

---

## The dashboards

### Prometheus — work on any deployment, including metrics-only

| Dashboard | Question it answers |
|---|---|
| **API RED Metrics** (`insightx-red`) | Request rate, errors, latency for the HTTP surface. *Socket.IO chat traffic never reaches FastAPI and is absent by design.* |
| **NL-to-SQL Stage Durations** (`insightx-nlsql-stages`) | How long each of the 12 pipeline stages takes. |
| **Query Funnel** (`insightx-query-funnel`) | **Where do questions die?** Attrition stage by stage. A cliff at `safety_validator` means the model is writing DML; at `syntax_validator`, invalid SQL; at `sql_executor`, the database rejected valid SQL. |
| **Retry & Self-Correction** (`insightx-retry`) | Is the agent correcting itself, and does it work? Amplification = `sql_generator` ÷ `intent_classifier` calls. 1.0 = no retries; sustained >1.5 means the model is usually wrong first time — check the annotations before blaming the model. |
| **Datasource Health** (`insightx-datasource-health`) | **Is the target database reachable, saturated, or fine?** Read the timeout-*cause* panel first: `unreachable` = the pool holds zero connections, so nothing can be exhausted and the host isn't answering; `exhausted` = connections exist but none came free. Those have opposite remedies and were previously indistinguishable. |
| **LLM & Database** (`insightx-llm-db`) | LLM latency by purpose/provider/model, metadata-DB pool usage. |

### Tempo — needs `OTEL_TRACES_ENABLED=true` and a running Tempo

| Dashboard | Question it answers |
|---|---|
| **NL-to-SQL Pipeline** (`insightx-nlsql`) | Trace waterfall for the pipeline. |
| **Question Lifecycle** (`insightx-lifecycle`) | **Trace one user question end to end.** `chat.send_message` → 12 × `nl_query.<stage>` → `llm.<purpose>` → `db.query <engine>`. |

### Postgres — needs the `postgres` datasource (see below)

| Dashboard | Question it answers |
|---|---|
| **Token & Cost Economics** (`insightx-cost`) | What the cloud models cost, by model/purpose/day. Check **"Share priced from provider-reported cost"** when a figure looks wrong — `is_estimated=false` is OpenRouter's own number; `true` is our estimate, which cannot see per-request or BYOK fees. **"Calls with NO usage data" must be 0** — non-zero means cost is silently under-reported. |
| **Governance & Coverage** (`insightx-governance`) | Annotation coverage, sensitivity distribution, schema drift, embedding freshness. Drive **unclassified** to zero: the pipeline treats those columns as ordinary business data. |
| **Security & Audit** (`insightx-audit`) | Sign-ins and failures by IP, export volume by user, data-source changes, which suspicious-activity rules fired. |

---

## Enabling the Postgres dashboards

The three above read the metadata database directly. Cost, classification and
audit data are all naturally per-tenant/per-user — dimensions that would be
unbounded cardinality as Prometheus labels, but are just columns in SQL.

**Create a read-only role first. Do not point Grafana at the application's own
database user.**

```sql
CREATE ROLE grafana_ro LOGIN PASSWORD '<pick-one>';
GRANT CONNECT ON DATABASE insightx_meta TO grafana_ro;
GRANT USAGE ON SCHEMA public TO grafana_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO grafana_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO grafana_ro;
```

Then set these for the Grafana container:

```
GRAFANA_PG_HOST=postgres:5432
GRAFANA_PG_DATABASE=insightx_meta
GRAFANA_PG_USER=grafana_ro
GRAFANA_PG_PASSWORD=<the password above>
```

Without them the datasource provisions but every query fails to authenticate —
the three dashboards will render errors, not empty panels.

---

## Tracing one question end to end

1. Open **Question Lifecycle**.
2. Get a conversation id from the app URL (`/insight?chat=<uuid>`), paste it
   into the first panel's query, replacing `PASTE-CONVERSATION-ID`. No id?
   Start from "Slowest turns" or "Failed turns".
3. Click a trace to open the waterfall.

What you'll see, and what it means:

```
chat.send_message                    ← the whole turn; conversation_id, user_id, tenant
 ├─ nl_query.intent_classifier       ← is this a data question or chit-chat?
 ├─ nl_query.table_selector          ← pgvector similarity search
 ├─ nl_query.sql_generator           ← MULTIPLE siblings here = retries
 │   └─ llm.sql                      ← the model call itself
 ├─ nl_query.safety_validator        ← write-operation guard
 ├─ nl_query.syntax_validator        ← sqlglot; can send SQL back to the generator
 ├─ nl_query.sql_executor
 │   └─ db.query oracle              ← the actual target-database query
 └─ nl_query.result_analyzer
     └─ llm.narrative
```

Several `nl_query.sql_generator` spans in one trace is the retry loop —
`insightx.retry_count` tells them apart.

**Caveats worth knowing before you rely on it:**

- Each *turn* is a separate root trace. A conversation with five questions is
  five traces, distinguishable only by timestamp and
  `insightx.question_length`; there is no per-message id.
- `chat.send_message` is a true root with no HTTP span above it — Socket.IO
  never reaches FastAPI, so a chat turn cannot be correlated to
  `http.server.*` metrics.
- Trace ↔ log correlation works only when `OTEL_LOGS_ENABLED=true` and Loki is
  running. Set `OTEL_LOGS_ENABLED=false` on the metrics-only deployment, whose
  collector pipeline accepts metrics only — otherwise every log batch retries
  against a `/v1/logs` endpoint that isn't listening.

---

## Adding a panel

1. Confirm the metric exists (the `curl` above) and that the label you want to
   group by is a **metric** attribute, not a span attribute.
2. Edit the dashboard in the Grafana UI.
3. **Export it back into the repo**, or your change is lost on the next
   container restart — provisioned dashboards are re-read from disk:
   Dashboard settings → JSON Model → copy → paste over the file in
   `infra/observability/grafana/dashboards/`.
4. Keep the `uid` stable. It is how the file and the dashboard stay associated
   across restarts.

A panel showing "No data" is a failed check, not a cosmetic issue — it almost
always means one of the three traps above.
