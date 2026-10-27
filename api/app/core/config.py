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
from pathlib import Path
from typing import Literal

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
    keycloak_realm: str = "InsightX"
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

    # When True (default), the startup role sync also DELETES any legacy flat
    # `table:{table_name}:read` roles — superseded by the datasource-scoped
    # `{datasource_name}:table:{table_name}:read` roles — so Keycloak converges
    # to the new naming on every startup.
    # ⚠ Deleting a role ALSO removes it from every user it was assigned to. If
    # you need to carry existing user→table grants over to the new roles, run
    # scripts/migrate_table_roles.py FIRST, or set this False until you have.
    keycloak_prune_legacy_table_roles: bool = True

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
    frontend_url: str = "http://10.11.200.109:5500"

    # Set cookie_secure=True in production (requires HTTPS).
    # SameSite=lax allows the Keycloak redirect (GET) to carry the state cookie.
    cookie_secure: bool = False
    cookie_samesite: str = "lax"

    # Keep backend settings separate from the Compose-only repository-root .env.
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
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

    # Context window for LOCAL narrative-purpose calls (narratives, the intent
    # verifier, the semantic critic, report synthesis). 0 = the model's default.
    #
    # LOAD-BEARING on a shared host. This Ollama version allocates a model's
    # FULL default context: granite4.1:8b loaded with 131,072 tokens and took
    # 40.9 GB — far past the host's free memory, so it spilled onto CPU and a
    # single call took minutes. The largest narrative prompt is report
    # synthesis (~100 tokens per chat turn), so 16,384 covers ~120-turn
    # conversations while keeping an 8B model around 7 GB.
    ollama_narrative_num_ctx: int = 16384

    # Same cap for LOCAL sql/annotation calls, which need a much bigger window:
    # the schema DDL for 12 tables runs 25k-44k characters (~7k-13k tokens)
    # before history, glossary terms and retry context. Measured on the shared
    # host: qwen3-coder:30b at 32,768 tokens occupies 22 GB and generates
    # correct SQL — its OWN default is 256k, which no host here can hold.
    # 0 = the model's default (uncapped).
    ollama_sql_num_ctx: int = 32768

    # Hybrid table retrieval (migration 026): fuse the whole-document vector
    # with a title+description vector and a lexical channel. False falls back
    # to the single whole-document vector, which ranked the employee master
    # 24th of 29 for a question naming it. Present so the change can be turned
    # off without a redeploy, not because it is expected to be.
    retrieval_hybrid_enabled: bool = True
    # D2/D3 representation/index switches; ranking experiments below remain off.
    retrieval_normalized_table_identity_enabled: bool = True
    m3_column_index_enabled: bool = True

    # Phase D ranking/context stages are independent opt-in experiments. Index
    # ownership and freshness do not depend on enabling these request features.
    retrieval_hierarchical_fusion_enabled: bool = True
    retrieval_graph_first_enabled: bool = True
    retrieval_selective_context_enabled: bool = True
    retrieval_plan_mode: Literal["off", "shadow", "active"] = "off"
    retrieval_plan_critic_enabled: bool = False
    retrieval_sufficiency_enabled: bool = False

    # Lexical channel: OR the question's terms instead of ANDing them.
    #
    # plainto_tsquery ANDs every term, so the channel required a table document
    # to contain ALL of them. Measured on the 20 ORBHRM golden questions it
    # returned nothing for 11 — inert on any question longer than a few words.
    # OR-ing the same to_tsvector-derived lexemes took recall@12 from 32/34 to
    # 34/34. websearch_to_tsquery was measured and is not a fix (it ANDs too).
    #
    # False restores the AND form exactly. Present because this changes ranking
    # for every question, not because a revert is expected — see
    # context_builder._TSQUERY_OR and _LEXICAL_DEPTH.
    retrieval_lexical_or_enabled: bool = True

    # EXPERIMENT (STAIR-inspired): let an LLM re-rank the retrieved table
    # candidates before the top-k cut.
    #
    # Every retrieval miss measured on both golden sets is a BRIDGE table —
    # PYEMPMAS needed only to turn a code into a name (H14) or to hop
    # PYLEVAPR -> PYCODMAS (H17); `applicant` needed only to connect account to
    # risk_grading (P07). Those questions contain no vocabulary pointing at the
    # bridge, so NO embedding can rank it: similarity is the wrong instrument
    # for "B is the only way to join A and C". A model shown the candidates and
    # their foreign keys can reason it out.
    #
    # ON, and it earned it. Gated --repeat 3 on both golden sets:
    #
    #   EKYC     34.48% -> 55.17%   6 cases fixed, 0 broken
    #   ORBHRM   55.00% -> 60.00%   3 fixed, 2 broken (net +1: a WASH, not a win)
    #
    # The EKYC result is what justifies this: +20.7 points is far outside the
    # 6.9-point run-to-run spread eval/VARIANCE.md documents, and the cases it
    # fixed (P01, P07, P14) are exactly the ones the retrieval probe showed it
    # recovering `applicant` on — mechanism and outcome agree.
    #
    # ORBHRM is honestly a wash and is NOT evidence for this flag: retrieval
    # there was already at 100% after re-ranking, so there was nothing left to
    # fix and all the re-ranker could do was perturb which twelve tables
    # surround the required ones. It broke two working cases doing so. Expect
    # this to help where BRIDGE tables are the binding constraint and to be
    # neutral-to-slightly-negative where they are not.
    #
    # Two costs accepted knowingly: an LLM call on the critical path of every
    # question, and a dependency on the STRONG model — measured, the small local
    # model (llama3.1:8b) evicts a correct table where gpt-oss-120b evicts none.
    # Turn this off if cloud availability must not affect retrieval quality.
    #
    # See app/modules/nl_query/table_reranker.py, including why this is NOT
    # "STAIR without the training" — that configuration scores BELOW plain dense
    # retrieval in the paper's own Table 4.
    retrieval_llm_rerank_enabled: bool = True

    # DATASOURCE QUERY RULES (m3_query_rules, migration 0024; module
    # app/modules/query_rules/). Character budget for the "### DATA SOURCE
    # RULES" block rendered into ONE SQL prompt (and the critic). Applicable
    # rules are kept whole, lowest priority number first; a rule that would
    # overflow is dropped and logged — never truncated mid-rule, because half a
    # convention is worse than none. 8,000 holds roughly 8-15 well-written
    # rules, a small fraction of a typical 60-120k-character schema context.
    # No-op for a datasource without rules (the block is then empty).
    query_rules_max_chars: int = 8000
    # Upper bound on tables appended to the selection because an APPLIED query
    # rule declares them in `required_tables` (migration 0025). Measured: when
    # a rule's table was in the prompt the model applied the rule's clause
    # every time; when it was not, in 1 of 15 cases — the manifest and rules
    # 2/3 forbid unlisted tables. Appended after the semantic top-k, only for
    # rules that apply, only tables the caller may read. 0 disables the
    # feature (rules then add text only, as before). No-op without rules.
    query_rules_max_required_tables: int = 8

    # A/B SWITCHES for the two prepended guidance blocks. They exist to
    # MEASURE whether these blocks help on a given datasource. False skips the
    # block's database and embedding work entirely and renders nothing.
    few_shot_enabled: bool = True
    known_mistakes_enabled: bool = True

    # PHASE 3 — prune COLUMNS out of the DDL, not just tables.
    #
    # A real 12-table ORBHRM context is 1,979 columns / ~14,300 tokens and a
    # typical answer reads three to six of them. Shadow-measured in
    # eval/phase3_shadow.py: 1,979 -> 731 columns (37%) while dropping a needed
    # column in 0 of 19 golden cases.
    #
    # OFF by default, and the asymmetry is why: a missing TABLE errors, a
    # missing COLUMN makes the model use a different one that IS present and
    # return a confident wrong number with nothing raising. Shadow mode shows
    # it can be made SAFE; it cannot show it HELPS, and every
    # context-composition change measured so far moved ORBHRM cases in both
    # directions inside variance. Enable only on a gate result that clears it.
    ddl_column_pruning_enabled: bool = False

    # Code-domain grounding: tell the SQL model what a code column's VALUES are.
    #
    # The model sees the schema and never the data, so "how many sick leave
    # applications" cannot become PYLEVTYP = 'LV003' by any amount of reasoning.
    # Selection is STRUCTURAL — derived from the discriminator literal already
    # stored in table_relationships.join_condition — because a vector search over
    # the embedded domains was measured and does not work: a wrong hit (0.3236)
    # outscored a correct one (0.2386), so no floor separates them.
    #
    # Off by default. Coverage on ORBHRM today is six relationship rows pointing
    # at a registered lookup source, so most questions ground nothing; see
    # app/modules/nl_query/code_grounding.py for what has to be declared first.
    code_domain_grounding_enabled: bool = False

    # VALUE GROUNDING RETRIEVAL (code_domains/retrieval.py). Kept in settings,
    # not as module constants, so they can be re-derived from retrieval-only
    # traces — never tuned until the eval gate passes.
    #
    # Structured groups (category / hierarchy domains): unchanged since B1.
    code_domain_top_k: int = 5
    code_domain_min_similarity: float = 0.30
    # Annotated lookup ROWS (0026). 15, not 5: a row is roughly one prompt line
    # (~40 tokens), so 15 rows cost less than one mid-size domain; in a flat
    # table the right answer is ONE row among siblings worded alike, so recall
    # matters more than for whole domains; and several declared tables share
    # the budget. Past ~20, near-duplicate rows start to crowd the right one.
    # The floor applies to DENSE-only hits; a lexical or exact key/synonym hit
    # is always kept (that is a direct, checkable match).
    code_row_top_k: int = 15
    code_row_min_similarity: float = 0.30

    # "Generate with AI" data profile (2026-10-27, annotations/data_profile.py):
    # at most this many rows are read from the table — randomly sampled when
    # the table is larger — and summarised per column (statistics + a few
    # values; governed columns statistics only, restricted never read).
    annotation_sample_rows: int = 2000

    # EVAL DETERMINISM: pin OpenRouter to one upstream provider.
    #
    # MEASURED: ten IDENTICAL calls to openai/gpt-oss-120b at temperature 0
    # were served by FIVE distinct upstreams (CoreWeave x3, Novita x2,
    # DekaLLM, AkashML, DeepInfra) and produced FOUR distinct completions.
    # The divergence is reproducible per provider, not random: CoreWeave,
    # DekaLLM, AkashML and DeepInfra all returned the identical consensus
    # answer while Novita differed on 2 of 2 - a different inference stack,
    # not GPU batch noise. The variation showed up as a changed column alias
    # and as EXTRACT(YEAR ...) in place of a date range, which are exactly
    # the shapes that flip FAIL_COLUMNS and FAIL_ROWS in the eval harness.
    #
    # Neither model_provider (always 'openai') nor system_fingerprint (always
    # None) identifies the upstream, so this cannot be detected after the fact
    # without a follow-up GET /api/v1/generation call.
    #
    # NOT FOR PRODUCTION. Pinning sets allow_fallbacks=false, which turns a
    # provider outage into a hard failure on every question. Leave unset
    # outside the eval harness.
    #
    # This is NOT the provider.require_parameters field that
    # _build_openrouter_chat warns about: that one is a CAPABILITY FILTER
    # which matched no provider and 404'd every request. `order` names a
    # provider directly.
    openrouter_pinned_provider: str | None = None

    # The LLM semantic critic (agent/nodes/semantic_critic.py).
    #
    # MEASURED: it fires on 18 of 20 ORBHRM golden questions and a large share
    # of its complaints are wrong - 'the question asks to show the employee
    # name, but the SQL only selects PYEMPNAM' (PYEMPNAM IS the employee name);
    # 'asks for holidays in March 2023, but the SQL does not filter by month or
    # day' on a case that PASSED. Every 'fail' spends a regeneration, so a
    # spurious complaint rewrites SQL that was already correct.
    #
    # is_hard_query() admits any GROUP BY / HAVING / window / aggregate /
    # subquery / 2+ joins, which in an analytical workload is essentially every
    # question - so the gate its own docstring calls provisional gates nothing.
    #
    # False skips the LLM critic ONLY. The deterministic Cartesian-join check
    # still runs: it is free, it never produced a spurious complaint, and a
    # cross product yields plausible-looking numbers from unrelated tables.
    # Default True preserves today's behaviour until the A/B says otherwise.
    semantic_critic_enabled: bool = True

    # Which configured model REVIEWS the SQL. "sql" (default) = the same
    # purpose that wrote it, so the reviewer is never weaker than the author.
    # It used to be hard-wired to "narrative", chosen when the SQL model was
    # sqlcoder:7b (a poor reader of intent); on a tenant whose narrative model
    # is gpt-oss-20b and SQL model gpt-oss-120b that meant a weaker model
    # second-guessing a stronger one — measured: false findings that made
    # revised SQL worse.
    semantic_critic_llm_purpose: Literal["sql", "narrative"] = "sql"
    # Reasoning effort requested from the critic model (unchanged default:
    # the review prompt is a multi-step procedure that needs reasoning room).
    semantic_critic_reasoning_effort: Literal["low", "medium", "high"] = "high"
    # Deadline in seconds for EACH critic LLM call (first review and the
    # re-check). Measured reviews took 18-233 s on OpenRouter with no client
    # timeout at all; 180 cuts only the worst tail. Tunable per deployment. On
    # timeout the review is "skipped_error" and the SQL proceeds unchanged
    # (fail open, like every other critic error).
    semantic_critic_timeout_seconds: float = 180
    # Character budget for the schema text shown to the critic. Built from
    # WHOLE "-- Table:" sections (tables the SQL references first, never cut
    # mid-section) instead of the old schema_context[:6000], which on a
    # 75-127k-character context almost never reached the table rules.
    critic_schema_context_chars: int = 24000
    # What happens when the critic still objects after the one revision
    # ("fail_final"), or the generator kept its SQL unchanged:
    #   execute — run it, say nothing (the pre-2026-10-14 behaviour);
    #   warn    — run it and show the unresolved concerns as a short caveat
    #             before the narrative (structured copy in review_caveats);
    #   block   — do not run it; end the turn listing the concerns
    #             (nl_query_history.error_kind = "critic_blocked").
    # Default "warn": the critic is advisory and can be wrong, so it must not
    # silently decide alone (execute) nor veto the generator (block) by default.
    # Critic errors/timeouts stay fail-open under every setting.
    critic_fail_final_action: Literal["execute", "warn", "block"] = "warn"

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

    # ── DEPRECATED: Neo4j — schema-matching knowledge graph ──────────────────
    #
    # NOTHING READS THESE. The schema-discovery pipeline used to run on an
    # external Neo4j instance, and `neo4j_password` had NO DEFAULT — which made
    # that second database a hard startup requirement for the entire
    # application. It now runs entirely on this deployment's own PostgreSQL:
    # per-column embeddings in a pgvector table with an HNSW cosine index,
    # candidate rows in an ordinary table, and a projection into the EXISTING
    # Apache AGE graph for graph queryability. See
    # app/modules/knowledge_graph/graph_store.py and migration
    # 0012_knowledge_graph_postgres.py.
    #
    # They are KEPT AS DECLARED-BUT-UNUSED FIELDS, with defaults, purely for
    # backward compatibility: this class does not set `extra=`, so
    # pydantic-settings defaults to `extra="forbid"` and ANY unrecognised key
    # in .env aborts startup. Deleting these three would therefore break every
    # already-deployed .env that still lists NEO4J_* — turning a dependency
    # removal into a coordinated-deployment problem for no benefit. Removing
    # the NEO4J_* lines from .env is safe and encouraged; these fields can be
    # deleted once no deployment carries them.
    neo4j_uri:      str = ""
    neo4j_user:     str = ""
    neo4j_password: str = ""

    # ── M3 query execution safety limits ─────────────────────────────────────
    #
    # These protect production databases from runaway queries.

    # Max rows returned to the frontend from any single NL query. Keep this
    # above the 2,245-row H20 reference result so it is not cut off.
    nl_query_max_result_rows: int = 2500

    # Per-statement execution timeout for NL queries (seconds), applied to ALL
    # three engines: PostgreSQL `SET statement_timeout`, Oracle
    # `connection.call_timeout`, MSSQL's asyncio.wait_for. (The old comment
    # said "PostgreSQL" only, which was never true.)
    #
    # 150 (was 30, then 120). Real analytical questions need it: day-by-day attendance
    # reconstructions over a raw punch log measured 73 s in Toad for a correct
    # reference query, and the 30 s ceiling turned correct-but-slow SQL into a
    # failed turn — whose "timeout" then became a "Known Mistake" in later
    # prompts. A timeout is now classified (execution_errors.py), excluded from
    # known mistakes, and gets a speed-focused retry prompt rather than the
    # "invented column" one. Override with NL_QUERY_STATEMENT_TIMEOUT_SECONDS.
    nl_query_statement_timeout_seconds: int = 150

    # asyncpg connection timeout (seconds).
    nl_query_connection_timeout_seconds: int = 10

    # ── M3 column-level data governance (nl_query/column_governance.py) ──────
    #
    # Master switch for all three enforcement layers: context filtering, SQL
    # reference rejection, and output masking. ON by default.
    #
    # It exists because this feature was already disabled ONCE by editing
    # source — an unconditional `return _EMPTY` at the top of load_governance()
    # plus three commented-out SQL clauses. That left the classification a
    # compliance reviewer sets in the UI corresponding to no behaviour at all,
    # with no signal anywhere that it had happened, and no test that would go
    # red. If a bad classification blocks production again, flip this, fix the
    # tag, flip it back — do not edit code.
    column_governance_enabled: bool = True

    # ── Semantic critic re-verification (ORBHRM accuracy plan, Phase B3) ──────
    # critic_reverify_enabled: after the critic flags SQL and sql_generator
    # regenerates it, run the critic ONCE more over the revision instead of
    # waving it through unreviewed. Costs one extra critic LLM call, only on
    # queries the critic already rejected once. A second failure is recorded
    # (verdict "fail_final") and the SQL still executes — never a second
    # revision, so the loop stays bounded.
    #
    # critic_persist_mistakes_enabled: when that re-check CONFIRMS a fix, save
    # the original finding to m3_known_mistakes so the same habit (e.g. an
    # unrequested status = 'A' filter) is warned against in future prompts for
    # the same tables.
    #
    # OFF BY DEFAULT since 2026-10-14. A "confirmed fix" only proves that the
    # generator COMPLIED with the finding, not that the finding was right — and
    # on ORBHRM it persisted false findings (e.g. "UNREQUESTED FILTER:
    # COMPCODE = '200'" for a company filter the table rules REQUIRE, and a
    # "GRAIN" complaint about grouping by a primary key plus its name). Once
    # stored, a false finding is injected into every future prompt touching
    # those tables. The code path is kept; set
    # CRITIC_PERSIST_MISTAKES_ENABLED=true to re-enable per environment.
    # NOTE: this stops NEW writes only; findings already stored are still read
    # (see knowledge_base/known_mistakes.py) until removed by hand.
    critic_reverify_enabled: bool = True
    critic_persist_mistakes_enabled: bool = False

    # ── M3 multi-turn intent classification (nl_query/intent/) ───────────────
    #
    # INTENT_CLASSIFIER_MODE decides who controls routing:
    #   legacy — the original single-label classifier, unchanged. This is the
    #            rollback switch: it restores the old routing with no deploy
    #            and no data migration.
    #   shadow — legacy still routes; the structured classifier runs in the
    #            background and only LOGS its decision beside the legacy one
    #            (agreement, escalation, latency — never the question text).
    #            Default, because the new classifier has no reviewed evaluation
    #            set yet and must not control routing before its shadow
    #            agreement has been reviewed.
    #   active — the structured contract routes the turn: clarification instead
    #            of guessing, relation-aware history, deterministic greetings,
    #            and answering follow-up questions from the previous result.
    intent_classifier_mode: Literal["legacy", "shadow", "active"] = "active"

    # Lightweight LOCAL model that classifies every non-deterministic turn.
    # Always served by Ollama (get_chat prefer_local=True), even when the
    # tenant's narrative model is on OpenRouter: the classifier reads
    # conversation history, which should not leave the premises just to pick a
    # route.
    #
    # granite4.1:3b chosen on a small SYNTHETIC benchmark (10 multi-turn cases)
    # against this deployment's Ollama host: 7/10 correct routes vs 6/10 for
    # llama3.2:3b, ~3.0s vs ~3.8s warm p50, 10/10 schema-valid for both, and it
    # was the only one that did not obey an injected instruction in history.
    # qwen3.5:4b could not load (host had 7.6 GiB free, model needs 10.1 GiB).
    # Ten cases is not an evaluation — re-benchmark with eval/intent_runner.py
    # once reviewed cases exist, and change this value, not code.
    intent_model: str = "granite4.1:3b"
    # Keeps the small model loaded between turns. The same Ollama host serves
    # 27B-120B models, so without this the 3B model is evicted and every
    # classification pays a cold load — defeating the point of a small model.
    intent_keep_alive: str = "30m"
    # Context window allocated for the intent model. LOAD-BEARING on this host:
    # Ollama sizes the KV cache for the model's DEFAULT context, and for
    # granite4.1:3b that request was 10.8 GiB — refused whenever the shared
    # host had less free ("model requires more system memory (10.8 GiB) than is
    # available (10.3 GiB)"). The classifier prompt is ~2k tokens (system
    # prompt + a clipped 3-turn window) plus <=350 output tokens, so 4096 fits
    # with room and makes the model small enough to load and stay loaded.
    intent_num_ctx: int = 4096
    # Wall-clock budget for one lightweight call. A timeout escalates the turn
    # to the verifier; it never fails the turn on its own.
    intent_timeout_seconds: float = 12.0
    # Output ceiling. The contract is ~60-120 tokens plus three short evidence
    # strings.
    intent_max_tokens: int = 350

    # The larger VERIFIER is the tenant's narrative model (whichever provider
    # the tenant chose). It runs only when the lightweight output is invalid,
    # contradicts application state, or falls into a risk category.
    intent_verifier_timeout_seconds: float = 30.0
    intent_verifier_max_tokens: int = 400
    # Relations the verifier always double-checks during the cautious rollout
    # (comma-separated; empty disables relation-based escalation).
    intent_escalate_relations: str = "correction,topic_switch"

    # How much conversation the CLASSIFIER sees: the last N turns, with each
    # user message and assistant summary clipped. Deliberately small: reference
    # resolution ("what about last year?", "export that") almost always targets
    # the previous one or two turns, and a 3B model degrades as older, unrelated
    # context fills the prompt. Replay cases at different N with
    # eval/intent_runner.py before changing it.
    intent_history_turns: int = 3
    intent_history_user_chars: int = 300
    intent_history_summary_chars: int = 200

    # Answering a follow-up FROM the previous result without re-querying
    # ("which district had the highest count?"). Bigger results go back to SQL
    # generation instead: a model reading hundreds of rows is slower, costlier
    # and less reliable than a GROUP BY / ORDER BY, and every row sent here goes
    # to the tenant's narrative provider.
    result_answer_max_rows: int = 100
    result_answer_max_chars: int = 12000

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

    # ── M7 — Notifications & Alerts (Feature 107131) ─────────────────────────
    # Story 116899: a chat turn whose END-TO-END wall time (LLM + SQL +
    # narrative, NOT just the SQL exec_ms the executors already measure)
    # exceeds this raises an insight_ready / insight_failed notification so the
    # user can navigate away and come back to it. The story specifies a simple
    # config value, deliberately not a per-user preference.
    notification_long_running_query_seconds: int = 10

    # Story 116900 — suspicious-activity rule thresholds. See
    # app/modules/notifications/suspicious_activity.py; each rule is
    # "more than N of this action within W minutes".
    suspicious_failed_login_threshold: int = 5
    suspicious_failed_login_window_minutes: int = 10
    suspicious_export_threshold: int = 10
    suspicious_export_window_minutes: int = 5
    # Business hours (inclusive start, exclusive end) IN
    # suspicious_business_timezone. Activity outside this window raises an
    # off-hours alert. Defaults span 07:00–21:00, wide enough that ordinary
    # late work doesn't trip it. Set both to 0 to disable the rule entirely.
    suspicious_business_hours_start: int = 7
    suspicious_business_hours_end: int = 21
    # The timezone those hours are expressed in — an IANA name, e.g.
    # "Asia/Dhaka". MUST be set for a non-UTC deployment.
    #
    # This rule used to read the SERVER's local time on the reasoning that an
    # on-prem server sits in the same timezone as the branch staff. Containers
    # break that assumption: neither the Dockerfile nor docker-compose sets
    # TZ, so the container runs UTC and the window silently shifts by the
    # deployment's offset. On UTC+6 that inverted the rule outright — alerting
    # through the whole local morning while missing genuine late-evening
    # activity. Naming the timezone explicitly is the only way this can be
    # correct in a container.
    suspicious_business_timezone: str = "UTC"
    # Don't re-raise the same rule for the same subject more often than this.
    # Without it, one burst of activity produces one alert per logged event.
    suspicious_alert_cooldown_minutes: int = 60

    # ── M11 — External API (Feature 107135, Story 116901) ────────────────────
    # Per-API-KEY limit on /api/v1/external/nl-query (not per-IP — see
    # app/core/rate_limiter.py's key_func note for why). The story specifies
    # "e.g. 60 requests/min"; full quota-management tooling is out of scope.
    # Same single-process caveat as the public_share limiter above.
    external_api_rate_limit_max_requests: int = 60
    external_api_rate_limit_window_seconds: int = 60

    # ── Observability — OpenTelemetry (Story 116917) ─────────────────────────
    # DEFAULT OFF, deliberately. When otel_enabled is false, app/core/
    # observability.py::setup_observability() is a no-op: no providers are
    # installed, no exporter is created, and get_tracer() hands back the SDK's
    # no-op tracer — so the instrumentation scattered through graph.py,
    # llm_factory.py and socket_handlers.py costs nothing and, critically,
    # never tries to reach a collector that isn't running. `docker compose up`
    # without the observability profile therefore behaves exactly as before.
    #
    # Turn it on with the profile: `docker compose --profile observability up`
    # (see docker-compose.yml, which sets these vars for the app service).
    otel_enabled: bool = False
    otel_service_name: str = "insightx-api"
    # Export traces? Set false for a METRICS-ONLY deployment — i.e. you have a
    # Prometheus but no Tempo/Jaeger. Spans are still created and timed locally
    # (that's what the LLM/node duration histograms measure), they're just
    # never shipped anywhere, so there's no exporter retrying against a
    # trace endpoint that doesn't exist. Metrics are unaffected.
    otel_traces_enabled: bool = True
    # OTLP over HTTP (port 4318), not gRPC (4317) — see requirements.txt for
    # why the HTTP exporter is the one pinned.
    otel_exporter_otlp_endpoint: str = "http://otel-collector:4318"
    # 1.0 = sample everything (the story's "100% in staging"). Lower it in
    # production; ParentBased means a sampled trace stays sampled end-to-end
    # rather than producing half-recorded traces.
    otel_traces_sampler_ratio: float = 1.0
    # Whether to attach generated SQL text to spans. OFF by default: the story
    # requires spans record STRUCTURE (durations, table names, row counts) and
    # never literal data. Even without parameter values, a WHERE clause can
    # embed a literal, so this stays an explicit debugging opt-in.
    # Ship application logs over OTLP to the collector (→ Loki). Separate
    # from otel_traces_enabled because the metrics-only deployment has no
    # Loki either — see infra/observability/otel-collector-metrics-only.yaml,
    # whose pipeline accepts metrics ONLY. Leaving this on there would make
    # every batch retry against a /v1/logs endpoint that isn't listening.
    otel_logs_enabled: bool = True
    otel_capture_sql: bool = False
    # Comma-separated URL substrings excluded from HTTP tracing. /docs is here
    # because the compose healthcheck hits it every 5 seconds — otherwise the
    # trace backend fills with healthcheck spans and nothing else.
    otel_excluded_urls: str = "docs,openapi.json,external/docs,external/openapi.json"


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
