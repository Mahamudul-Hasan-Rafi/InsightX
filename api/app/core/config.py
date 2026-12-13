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

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # --- InsightX metadata database ---
    # This is the INTERNAL database that stores datasource registrations.
    # It is NOT the same as the target databases users register through the UI.
    #
    # PostgreSQL is the expected metadata database. SQLite remains supported by
    # session.py only for explicit local/test DATABASE_URL overrides.
    database_url: str = Field(default=(
        "postgresql+asyncpg://insightx:insightx@localhost:5432/insightx_meta"
    ), repr=False)

    # --- AES-256-GCM credential encryption key ---
    # 64 hex characters = 32 bytes = 256 bits.
    # REQUIRED — no default. The app will refuse to start without this.
    # Store in a secrets manager in production; never commit to version control.
    # Generate: python -c "import secrets; print(secrets.token_hex(32))"
    credential_encryption_key: str = Field(repr=False)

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
    keycloak_client_secret: str = Field(default="",repr=False)
    # --- Token Introspection Cache ---
    # Prevents excessive calls to Keycloak by caching token validation results for a short period.
    # Units: seconds
    introspect_cache_ttl_seconds: int = 30

    # --- Keycloak admin API (role provisioning) ---
    # Separate from the InsightX client's own OAuth credentials above — a
    # realm-admin account used to call the Admin REST API and create client
    # roles. Used both by app startup's automatic role sync (see
    # keycloak_role_sync_* below) and by scripts/publish_keycloak_roles.py.
    keycloak_admin_realm: str = "master"
    keycloak_admin_client_id: str = "admin-cli"
    keycloak_admin_username: str = ""
    keycloak_admin_password: str = Field(default="",repr=False)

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
    ollama_base_url: str = "http://10.11.200.109:11434"

    # Model for generating vector embeddings of table descriptions.
    # snowflake-arctic-embed2: 1024-dim, purpose-built for retrieval.
    ollama_embed_model: str = "snowflake-arctic-embed2:latest"

    # Output dimension requested from an OpenRouter embedding model.
    #
    # LOAD-BEARING, NOT COSMETIC. Every pgvector column in this schema is
    # `vector(1024)` — m3_table_embeddings.embedding and .heading_embedding,
    # m3_column_embeddings.embedding, kg_column_embeddings.embedding,
    # m3_code_domains.embedding. A model whose native width differs will have
    # EVERY insert rejected on a dimension mismatch.
    #
    # MEASURED 2026-10-22 against OpenRouter: `openai/text-embedding-3-small`
    # returns 1536 by default and exactly 1024 when the request carries
    # `dimensions: 1024`. Matryoshka-trained models (OpenAI's
    # text-embedding-3-*) support this truncation natively, so sending it keeps
    # the existing schema valid and avoids a migration plus a rebuild of every
    # vector column. OpenRouter's embeddings catalog reports `dimensions: null`
    # for every model, so it cannot be validated from the catalog — this
    # setting is the contract instead.
    #
    # A model that does NOT support the parameter will either ignore it or
    # error; either way the mismatch surfaces at index time as a pgvector
    # dimension error rather than as silently wrong retrieval.
    openrouter_embed_dimensions: int = Field(default=1024, gt=0)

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
    # Opt-in table-selection experiment: keep model choices ahead of graph
    # components, then close rule/lookup and join dependencies before RRF fill.
    retrieval_model_first_enabled: bool = False
    retrieval_plan_mode: Literal["off", "shadow", "active"] = "off"
    retrieval_plan_critic_enabled: bool = False
    retrieval_sufficiency_enabled: bool = False

    # Answer verification is independent of supplemental retrieval planning.
    query_requirements_mode: Literal["off", "shadow", "enforce"] = "enforce"
    query_requirements_planner_enabled: bool = True
    query_definitions_max_chars: int = Field(default=18000, ge=2000, le=60000)
    result_judge_enabled: bool = True
    result_judge_model_override: str = ""  # Empty inherits tenant SQL purpose.
    result_judge_threshold: float = Field(default=0.8, ge=0, le=1)
    result_judge_max_retries: int = Field(default=1, ge=0, le=2)
    # Advisory while the new proof gate is validated. Verified mode still
    # requires independent material-defect proof; a low score cannot retry SQL.
    result_judge_regeneration_mode: Literal["advisory", "verified"] = "advisory"
    result_judge_timeout_seconds: float = Field(default=60, gt=0, le=180)
    result_judge_max_tokens: int = Field(default=2000, ge=256, le=8000)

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
    # Ranked semantic tables, before required lookup/join/rule dependencies.
    # A soft target: required evidence must never be evicted to meet a number.
    retrieval_table_top_k: int = Field(default=12, ge=1, le=32)

    # DATASOURCE QUERY RULES (m3_query_rules, migration 0024; module
    # app/modules/query_rules/). Character budget for the "### DATA SOURCE
    # RULES" block rendered into ONE SQL prompt (and the critic). Applicable
    # rules are kept whole, lowest priority number first; a rule that would
    # overflow is dropped and logged — never truncated mid-rule, because half a
    # convention is worse than none. 8,000 holds roughly 8-15 well-written
    # rules, a small fraction of a typical 60-120k-character schema context.
    # No-op for a datasource without rules (the block is then empty).
    # RAISED 8000 -> 12000 on 2026-10-22.
    #
    # MEASURED: the 14 curated ORBHRM rules total ~8,760 characters of text and
    # example SQL and render to roughly 9,500 with their headers, so at 8,000 two
    # rules were dropped on 20 of 29 benchmark examples — and the two dropped
    # were always the same ones, "Evening and overtime days" and "Leave days and
    # leave categories". Seven of the ten failures in the best-scoring run ran
    # with those two missing, and they are precisely the guidance the two weakest
    # domains need (leave scored 3/8, attendance 4/8).
    #
    # The saving was never worth it: 1,586 characters withheld from a prompt
    # measured at 100,000-190,000 characters, i.e. about 1%.
    #
    # Raise further ONLY on evidence. The rendering drops WHOLE rules and logs
    # each one, so "did truncation still happen" is answerable from the logs
    # rather than by guesswork; accuracy must also move beyond the measured
    # noise band (about +/-3 cases on 29) before a further increase is justified.
    query_rules_max_chars: int = 12000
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

    # Curator-reviewed thumbs-down feedback (app/modules/feedback_review) in
    # SQL prompts. A "known mistake" resolution writes a diagnosis to
    # m3_known_mistakes and, optionally, a corrected SQL to nl_query_examples;
    # while this is False the prompt readers (known_mistakes, few_shot and the
    # column pruner's example floor) skip exactly those rows, so curators can
    # review the queue without changing any user's prompt. Turn it on only
    # after a paired before/after evaluation (api/eval/README.md). Query rules
    # linked from a review are ordinary rules with their own enable switch
    # and are NOT governed by this flag. Read at request time; restart after
    # changing it (settings are read once per process).
    reviewed_feedback_in_prompts_enabled: bool = False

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
    # ON since 2026-10-23. The schema DDL was measured at 69% of the generation
    # prompt (102k of 147k chars, ~36.8k tokens a case) while only 2.3% of the
    # columns shown were used by the reference answer — the attention-dilution
    # problem this flag exists to address.
    #
    # It stayed off because a dropped column fails SILENTLY: the model
    # substitutes a present-but-wrong column and returns a confident wrong
    # number. What changed is that the selector now keeps rule-named columns,
    # which took needed-column recall to parity with the full DDL at 60% fewer
    # tokens. See column_pruner.py for the measurement and the failure it fixed.
    ddl_column_pruning_enabled: bool = True

    # Question-matched columns kept per table, on top of the structural floor.
    #
    # Swept on 15 dev cases against reference-parsed ground truth. k=8 reaches
    # 0.994 needed-column recall — IDENTICAL to the full DDL, whose only miss
    # (PYLEVAPR.APPROVED_LEAVES) is an annotation gap rather than a pruning
    # failure — at 58% fewer DDL tokens. k=4 saves a further 8% of the DDL but
    # drops ABSENT_APPROVAL_APPLICATION.APPLY_DATE, and k=0 drops five more.
    #
    # 8 rather than 4 because recall protects the answer while precision only
    # buys tokens, and the prose caps below already supply most of the
    # reduction — so the extra 8% was a bad trade for a real recall miss.
    ddl_column_match_budget: int = 8

    # Tables smaller than this are never pruned — the saving is not worth the
    # risk on a narrow table. Was 20, which exempted most of this schema.
    ddl_column_min_table_columns: int = 8

    # ── DDL prose budget (0 disables a cap) ─────────────────────────────────
    #
    # Dropping columns turned out to be the SMALLER half of the problem. A
    # census of one rendered schema context (72,478 chars, 380 lines) found:
    #
    #     column lines   191 lines   37,822 chars   52.2%   (mean 198 ch/line)
    #     comment lines  121 lines   33,269 chars   45.9%
    #
    # That is, ~98% of the DDL is PROSE, not structure — single column lines
    # reached 1,140 characters and one "Extended table semantics" block reached
    # 4,015. It is why pruning 60% of columns bought only 11.9% of the context:
    # the columns a question-aware selector keeps are precisely the ones
    # carrying the long annotations.
    #
    # Measured over 6 cases (398,921 chars of already-pruned DDL): capping the
    # per-column annotation at 120 chars recovers 27.3%, and the table-level
    # "Extended table semantics" and "Description" lines are a further 21.0%
    # and 15.6%.
    #
    # Both caps trim SEMANTIC prose only. Data-quality warnings and runtime
    # instructions are prefixed to a column comment AFTER this cap applies, so
    # a safety warning can never be truncated away.
    # BOTH DEFAULT TO 0 (off). Measured on dev, 27 scored cases:
    #
    #   arm                     schema   prompt   adjudicated   discordant
    #   prune only              -13.2%    -9.2%   18/27 66.7%   0 cases
    #   prune + caps 250/800    -28.3%   -19.7%   16/27 59.3%   4 cases
    #   prune + caps 160/400    -43.6%   -30.3%   16/27 59.3%   4 cases
    #
    # Column pruning alone reproduced the baseline EXACTLY — zero cases changed
    # correctness in either direction (sign test p = 1.000) — and strict
    # verdicts were one better (14/27 vs 13/27). Both capped arms sat 2 cases
    # below baseline. Neither delta clears the ~37-point bootstrap interval, so
    # the caps are not PROVEN harmful; they are simply not proven safe, and the
    # brief's acceptance rule requires beating the baseline, not matching it.
    #
    # Telling detail: the two capped arms broke DIFFERENT cases (H17/H37/H45 vs
    # H13/H17/H73). A systematic cost would break the same ones, so most of
    # that movement is run-to-run variance — which is also why the caps are
    # left available rather than deleted. Raise them deliberately to trade
    # prompt size against an unmeasured accuracy risk; a 43.6% schema cut is
    # real money and latency if that trade is wanted.
    ddl_column_annotation_max_chars: int = 0
    ddl_table_prose_max_chars: int = 0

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
    # ENABLED 2026-10-22, once the metadata it depends on existed.
    #
    # It was off because it was inert: this datasource had no declared lookup
    # source and no indexed domains, so the feature had nothing to retrieve.
    # Curation on 2026-10-22 declared PYCODMAS (PYHDRCDE / PYSOFCDE / PYCODDES,
    # filtered PYCOMCDE='999', concatenated references) and indexed all 76
    # domains, which is what makes switching this on meaningful.
    #
    # Why it matters on this schema: every dimension a user asks about —
    # designation, division, grade, category, leave type, status — is a code,
    # and the model is shown schema but never data. Without grounding it has to
    # GUESS that "executive" is CT001, and `code_filter_guard` then rejects the
    # guess, so the turn dies with "Could not reliably resolve the requested
    # code values" rather than answering.
    #
    # Only APPROVED domain labels are ever shown (retrieval._domain_dict passes
    # domain_label=None unless label_status='approved'; rendering.domain_heading
    # falls back to "PYHDRCDE=LV (unlabelled)"). All 76 domains are currently
    # unlabelled, which costs only the friendly domain TITLE — the actual
    # code-to-label pairs from PYCODDES still render, and those are the useful
    # part. An unapproved LLM proposal is never shown, deliberately: a wrong
    # label steers the model to trust the wrong domain.
    #
    # THIS FLAG GATES THE STRUCTURAL PATH ONLY, and the distinction matters —
    # conflating the two cost a debugging session. There are two independent
    # code-domain systems:
    #
    #   app/modules/nl_query/code_grounding.py   STRUCTURAL. Gated by THIS
    #       flag, called from sql_generator. Selects domains from the
    #       discriminator literal in table_relationships.join_condition, then
    #       requires a question term to match the domain label, the referencing
    #       column's annotation or a value label. No embedding, no threshold.
    #
    #   app/modules/code_domains/retrieval.py    SEMANTIC. NOT gated by this
    #       flag — it runs in table_selector whenever domains are indexed.
    #       CODE_DOMAIN_MIN_SIMILARITY (0.30) and CODE_DOMAIN_TOP_K (5) belong
    #       to THAT module and are unaffected by anything here.
    #
    # Either path renders domains with <=40 values in full, and larger ones as
    # label-matched values capped at 25.
    #
    # ON since 2026-10-22, on request, after curated join rules took structural
    # coverage from 6 relationship rows to 13 — PYLEVAPR.PYLEVCDE -> LV among
    # them, the row whose absence made every leave question ground nothing.
    # NOT YET MEASURED at that coverage: the module's own "+1 case" result and
    # two earlier measurements on the previous datasource all predate it, so
    # treat the accuracy prior as neutral until the ablation runs.
    code_domain_grounding_enabled: bool = True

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

    # ── SQL prompt section order (experiment, Phase 1) ──────────────────────
    #
    # context_v3 (2026-10-24) sends a separate system contract and unified
    # datasource guidance. Historical legacy/v2 layouts remain selectable.
    # Explicit rule repairs also changed legacy content; old byte fixtures
    # are historical evidence, not a current byte-identity guarantee.
    # Internal configuration only; end users cannot choose the prompt policy.
    sql_prompt_layout: Literal['legacy', 'v2a', 'v2b', 'v2c', 'context_v3'] = 'context_v3'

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

    # ── Eval determinism: a fixed decoding seed ─────────────────────────────
    #
    # None (the default) sends no `seed` at all, so ordinary product traffic is
    # untouched. A measurement run sets it, and the two settings are meant to be
    # used TOGETHER with openrouter_pinned_provider — a seed is only meaningful
    # within one provider's weights and kernels.
    #
    # Why both are needed here. `z-ai/glm-5.3-flash` is served by TEN OpenRouter
    # endpoints whose quantisation differs (fp4 on Parasail/DeepInfra/NextBit,
    # fp8 on SiliconFlow/Z.AI/BaseTen/Inceptron, undeclared elsewhere), and only
    # four of them accept a seed at all. Unpinned, OpenRouter is free to send
    # two arms of the same A/B to different numeric precisions, which would show
    # up as an accuracy delta that has nothing to do with the change under test.
    #
    # Honesty note: a seed makes a run REPRODUCIBLE, not deterministic in the
    # strong sense. Batching and non-associative floating-point reduction on the
    # provider's side can still move a token. Treat it as removing one known
    # source of variance, not as proof that two runs are comparable.
    openrouter_seed: int | None = None

    # Which models the pin above applies to, comma-separated. EMPTY = every
    # model, which is the original behaviour and the trap it created.
    #
    # The pin is a DIRECT provider choice with allow_fallbacks=false, so a
    # model the pinned provider does not serve has ZERO candidate endpoints
    # and OpenRouter answers 404 — not a fallback, a hard failure. Measured
    # 2026-10-23: Parasail was pinned for z-ai/glm-5.3-flash and
    # openai/gpt-oss-120b, but the gates and the intent classifier run
    # google/gemini-2.5-flash, which Parasail does not serve. Every
    # conversational_gate, domain_gate and lightweight call 404'd — 90 of 120
    # model calls in one benchmark run — and every question fell through to
    # the verifier with escalation reason 'lightweight_unavailable'.
    #
    # Listing the models the pin was actually validated for keeps eval
    # determinism exactly where it was measured and leaves every other model
    # on normal routing.
    openrouter_pinned_models: str = ""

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
    # Output budget for the review, in CONTENT tokens. The OpenRouter builder
    # adds _REASONING_HEADROOM_TOKENS on top, so the real ceiling sent to the
    # provider is this value + 8192.
    #
    # MEASURED 2026-10-22 on ERA HR DB. The symptom: the critic returned a
    # ZERO-LENGTH reply with finish_reason='length' on 17 of 29 benchmark
    # questions (59%), which is correctly classified `skipped_error` and fails
    # open — so the critic was absent on most hard queries while appearing
    # configured and enabled.
    #
    # The cause is NOT that 500 content tokens was too few. With the headroom
    # the ceiling was already 8,692, and on a reconstructed 75,314-char critic
    # prompt `openai/gpt-oss-120b` at effort="high" finished normally, spending
    # 4,406 reasoning tokens — about 51% of that ceiling. The ceiling was
    # roughly 2x the MEDIAN reasoning spend, and reasoning length varies a lot
    # per question, so harder reviews cross it and return nothing. This is
    # precisely the trap _REASONING_HEADROOM_TOKENS' own comment describes: "a
    # ceiling sized on the median of one model is not a ceiling."
    #
    # 4000 gives a 12,192-token ceiling, ~2.8x the measured median spend. It is
    # nearly free: max_tokens is a ceiling, not an allocation, so an unused
    # budget is never billed, and it is charged against a context window with
    # ample room.
    #
    # Note that the model matters more than the number here —
    # `anthropic/claude-sonnet-5.5` on the same prompt spent ZERO reasoning
    # tokens and returned 775-1,295 characters of verdict at both ceilings, so
    # a non-reasoning reviewer does not exhibit this failure at all.
    semantic_critic_max_tokens: int = Field(default=4000, gt=0)
    # Pin the reviewer to a specific model, independent of the tenant's `sql`
    # and `narrative` picks. Empty = use whatever `semantic_critic_llm_purpose`
    # resolves to, which is the prior behaviour.
    #
    # WHY THIS EXISTS: a reviewer must not be weaker than the author, but the
    # author is chosen for SQL throughput and the reviewer for judgement, and
    # those are not always the same model. Without this the only way to give
    # the critic its own model was to repoint the tenant's `narrative` pick,
    # which also moves result_analyzer, chat_node and the intent verifier.
    semantic_critic_model_override: str = ""
    # The optional reviewer must not hold up an otherwise valid query through
    # repeated provider waits. Includes model resolution and the review call.
    semantic_critic_timeout_seconds: float = Field(default=180.0, gt=0)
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

    # Whether the two warning banners are written INTO the answer text
    # (2026-11-02, product decision: both hidden). Only the visible prefix is
    # controlled here — every check still runs, and its structured result is
    # still returned and logged (`review_caveats`, `data_quality_caveats`), so
    # nothing is lost for audit or grading.
    #   narrative_show_review_caveats       "⚠ Unresolved reviewer concern(s)"
    #       (semantic critic, critic_fail_final_action="warn"). The reviewer's
    #       unproven objections read as errors to users and were mostly wrong.
    #   narrative_show_data_quality_caveats "⚠ Data-quality caveat(s)" for
    #       masked/stale/deprecated columns the SQL touched. The narrative model
    #       is still told about them either way, so it does not present a masked
    #       placeholder (e.g. base pay 1) as a real figure.
    narrative_show_review_caveats: bool = False
    narrative_show_data_quality_caveats: bool = False

    # ── Provider HTTP timeouts (seconds) ─────────────────────────────────────
    #
    # TWO settings, because generation and embedding fail for opposite reasons
    # and one number cannot serve both:
    #
    #   GENERATION  one prompt -> one response, and it cannot be split up. A
    #               30B model on CPU legitimately needs minutes for a single
    #               answer, so this must be generous. It is a ceiling, not a
    #               delay — a healthy call still returns immediately.
    #
    #   EMBEDDING   always chunked (llm_factory.embed_documents_batched(), 64
    #               documents per request), so one request's cost is bounded
    #               however large the schema is. Keeping this TIGHT is the
    #               whole point: it makes a wedged embedding host fail fast
    #               instead of holding an indexing request open for minutes.
    #
    # These were a single setting until the code-domain and Schema Discovery
    # indexing timeouts, where raising the shared value high enough to survive
    # one huge embed call also made every stalled chat generation hang just as
    # long. Splitting them removes that trade-off.
    #
    # Local 7B models on consumer GPUs take ~10-30s; 13B may need 60-120s on CPU.
    ollama_timeout_seconds: int = 300
    # Applies to BOTH embedding providers (Ollama and OpenRouter), hence the
    # provider-neutral name — unlike ollama_timeout_seconds, which is Ollama's
    # generation client only.
    embed_timeout_seconds: int = 120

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
    neo4j_uri: str = ""
    neo4j_user: str = ""
    neo4j_password: str = Field(default="",repr=False)

    # ── M3 query execution safety limits ─────────────────────────────────────
    #
    # These protect production databases from runaway queries.

    # Max rows returned to the frontend from any single NL query.
    nl_query_max_result_rows: int = 2000

    # PostgreSQL statement_timeout for NL query execution (seconds).
    nl_query_statement_timeout_seconds: int = 150

    # KG-guided Spark optimizer (nl_query/spark_kg_optimizer.py): per-query
    # shuffle partitions, broadcast hints and inner-join reordering for
    # delta_lakehouse datasources. Off by default so an ordinary deployment
    # runs exactly the SQL the model wrote, and so a benchmark's baseline arm
    # is the default behaviour.
    spark_kg_optimizer_enabled: bool = False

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
    # REVERTED to the local 3B on 2026-10-08. The cloud 8B was tried and measured
    # WORSE on the reviewed set (eval/intent_runner.py, 65 cases):
    #
    #                              route    relation   valid   escalated     p50
    #   granite4.1:3b    (local)   96.9%      96.9%     100%     13.8%     3431ms
    #   granite-4.2-8b   (cloud)   93.8%      96.9%     100%     21.5%     1225ms
    #
    # Faster per call, but 3.1pp less accurate AND escalating 7.7pp more often —
    # and an escalation summons the 30s verifier, so the median win is partly
    # paid back at the tail. Observed in production the same day: the 8B answered
    # `clarification_required` on a clear question, the verifier then timed out at
    # 29,995 ms, and the turn shipped the 8B's own clarification
    # (`lightweight_unverified`). Bigger is not better for this job; the contract
    # is a small structured decision, not a reasoning task.
    # OPENROUTER, by product decision (2026-10-13): the whole intent layer runs
    # on cloud models so a cold or contended Ollama host cannot time out the
    # pipeline. Same family as the gate, and schema-capable — this call passes a
    # JSON Schema, which the OpenRouter path translates to
    # response_format.json_schema, so a model without `structured_outputs`
    # support would silently answer unconstrained.
    #
    # It must stay DIFFERENT from openrouter_narrative_model (the verifier,
    # gpt-oss-20b) or escalation re-asks the identical model and the five-stage
    # design collapses into one call.
    #
    # MEASURED COST of leaving local (eval/intent_runner.py, 65 cases):
    #   granite4.1:3b   (local)  route 96.9%  relation 96.9%  escalated 13.8%
    #   granite-4.2-8b  (cloud)  route 93.8%  relation 96.9%  escalated 21.5%
    # Cloud is 3.1pp less accurate and escalates more; it is chosen anyway
    # because a local timeout costs the whole turn, which is worse than either.
    # SWITCHED OFF granite-4.2-8b. That model is served by only TWO upstream
    # providers on OpenRouter (DeepInfra, CoreWeave) at $0.00000006/token, and
    # its shared pool saturates: every benchmark run here hit "temporarily
    # rate-limited upstream" regardless of account balance (key had $40 of $50
    # remaining). Measured cost of that: 4 of 5 resolver refusals in the leak
    # benchmark were purely the model being unreachable, and 429s moved the
    # 65-case intent benchmark's `valid output` from 100% to 53.8%.
    intent_model: str = "google/gemini-2.5-flash"
    # Mirrors conversational_gate_prefer_local — see the long note there for the
    # measured reason both flipped to cloud. One extra constraint applies HERE:
    # the lightweight model must stay DIFFERENT from the verifier
    # (openrouter_narrative_model), or escalation re-asks the identical model and
    # the five-stage design collapses into one call. mistral-nemo (12B) against a
    # gpt-oss-20b verifier keeps that gap.
    #
    # NOTE the schema requirement: this call passes a JSON Schema, which the
    # OpenRouter path translates to response_format.json_schema. A model without
    # `structured_outputs` support silently answers unconstrained, so check the
    # catalog before changing this value.
    intent_prefer_local: bool = False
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
    # Budget shared by lightweight inference and its optional validation retry.
    # A live follow-up replay took 17.2s, beyond the former 12s limit; allow
    # headroom for shared-host queueing, prompt evaluation and model loading.
    # A timeout escalates the turn to the verifier.
    intent_timeout_seconds: float = 30.0
    # Output ceiling. The contract is ~60-120 tokens plus three short evidence
    # strings.
    intent_max_tokens: int = 350

    # The larger VERIFIER is the tenant's narrative model (whichever provider
    # the tenant chose). It runs only when the lightweight output is invalid,
    # contradicts application state, or falls into a risk category.
    # Allow cloud queueing/network time and the reasoning model's deliberation;
    # the former 30s deadline cancelled an otherwise valid employee follow-up.
    intent_verifier_timeout_seconds: float = 60.0
    intent_verifier_max_tokens: int = 400
    # Relations the verifier always double-checks during the cautious rollout
    # (comma-separated; empty disables relation-based escalation).
    #
    # intent-v6: "correction" only. `topic_switch` no longer exists (it is
    # `new_topic` now), and it was the costly half of this list: a label that
    # changed no context still summoned the verifier on every topic change.
    intent_escalate_relations: str = "correction"

    # ── Conversational gate (intent/conversational_gate.py) ──────────────────
    # A small model answering one question the regexes keep missing: does
    # this message need the database at all? Runs AFTER every deterministic
    # detector, so the free layer keeps the turns it already decides.
    #
    # WHY: "Very good" was not in the acknowledgement head-word list, fell
    # through to the classifier, was labelled "a data question that builds on
    # your last question", and the pipeline opened the datasource and searched
    # the schema to answer it. Patching the word list after each user hits it
    # does not converge; a model generalises.
    #
    # Measured on 151 cases: 96.7% correct destination, ZERO dangerous
    # diversions (a data turn short-circuited away from the pipeline), 5 safe
    # fall-throughs, p50/p95 200/259 ms.
    #
    # Enabled in active mode; shadow mode logs the judgement without routing.
    conversational_gate_enabled: bool = True
    # Shared by the conversational gate, domain check and value-request guard.
    # Use the OpenRouter Granite ID, not an Ollama tag. These calls use the
    # tenant's narrative provider and saved cloud credentials via get_chat.
    # Earlier local benchmarks remain in eval/gate_runner.py; model judgement
    # quality must be evaluated separately from these routing settings.
    # Same switch as intent_model above, and it matters MORE here: this value
    # is also the resolver's `model_override`, so it governs the pipeline's
    # hardest reasoning job (restoring a follow-up's missing context), which
    # was running on its weakest, most rate-limited model while the tenant's
    # configured narrative model sat unused. Reasoning headroom is already
    # added by llm_factory (+8192), so a thinking model does not starve the
    # 6-token gate verdict budget.
    conversational_gate_model: str = "google/gemini-2.5-flash"
    # Do not force Ollama when the tenant has OpenRouter narrative enabled.
    # For a local rollback, set this to True AND use an installed Ollama tag.
    conversational_gate_prefer_local: bool = False
    # Allow network/provider latency beyond the old 3-second local budget.
    # Each call remains bounded and fails open on timeout.
    conversational_gate_timeout_seconds: float = 8.0
    # One word is the whole answer; this only bounds a model that rambles.
    conversational_gate_max_tokens: int = 6
    # A SECOND gate call asking whether the question is about THIS datasource,
    # judged against a blurb derived from its own annotations. Only a confident
    # OUTSIDE ends a turn; UNSURE falls through. Separate from the flag above so
    # the cheaper reaction gate can run without it.
    #
    # WHY: "What is the population of Uganda" was answered with a dump of all 62
    # annotated tables, and "how many people are in Bangladesh?" reached SQL
    # generation against PYEMPMAS. The intent layer cannot catch these — it is
    # never shown the schema.
    conversational_gate_domain_check: bool = True

    # Review the turn when the model's two answers about the previous turn
    # DISAGREE — it labelled the turn a follow-up but also said the earlier
    # restriction must be dropped. normalize() resolves that to new_topic (the
    # concrete answer wins), and this decides whether the verifier double-checks.
    #
    # True reproduces the pre-v6 behaviour, which reviewed these turns only by
    # accident (the override wrote topic_switch, which was escalated). Set False
    # to trust the concrete answer outright and save the verifier call.
    intent_escalate_on_filter_disagreement: bool = True

    # How much conversation the CLASSIFIER sees: the last N turns, with each
    # user message and assistant summary clipped. Deliberately small: reference
    # resolution ("what about last year?", "export that") almost always targets
    # the previous one or two turns, and a 3B model degrades as older, unrelated
    # context fills the prompt. Replay cases at different N with
    # eval/intent_runner.py before changing it.
    intent_history_turns: int = 3
    intent_history_user_chars: int = 300
    intent_history_summary_chars: int = 200

    # Restore the context of a dependent SQL turn in one standalone question.
    # 2026-10-29: 650 -> 2000 tokens and 30 -> 45 s because the resolver now
    # defaults to a reasoning model (below); reasoning tokens count against the
    # same output budget, and 650 left no room for the JSON after reasoning.
    question_rewrite_timeout_seconds: float = 45.0
    question_rewrite_max_tokens: int = 2000

    # WHICH model resolves follow-ups (2026-10-29). The resolver used the
    # conversational gate's lightweight model; it now defaults to the tenant's
    # strongest configured purpose ("sql") at medium reasoning, because one
    # wrong standalone/resolved decision silently drops earlier constraints
    # for the whole turn. Unmeasured on the leak benchmark: to roll back, set
    # QUESTION_RESOLVER_PURPOSE=narrative,
    # QUESTION_RESOLVER_MODEL=google/gemini-2.5-flash and
    # QUESTION_RESOLVER_REASONING_EFFORT=low.
    question_resolver_purpose: Literal["sql", "narrative"] = "sql"
    # "" = the tenant's configured model for question_resolver_purpose.
    question_resolver_model: str = ""
    question_resolver_reasoning_effort: Literal["low", "medium", "high"] = "medium"
    # How many completed exchanges the RESOLVER reads (2026-10-29). Only the
    # resolver: chat loads this many, but every other stage keeps the existing
    # three-exchange `messages` window, byte-identical to before.
    question_resolver_history_turns: int = Field(default=5, ge=1, le=10)
    # A turn the classifier called new_topic but whose wording narrows an
    # earlier request ("only", "just", "of them", a bracketed column list) is
    # still REVIEWED by the resolver against history before it may stand
    # alone. Off restores the previous independent-turn bypass.
    question_resolver_review_refinements: bool = True

    # Whether intent/rewrite_validation.py may REJECT a resolver rewrite
    # (2026-11-02). DEFAULT OFF: its checks still run on every rewrite, but a
    # failure is only logged (diagnostics event
    # `question_rewrite_validation_advisory`) and the resolver's question is
    # used as written.
    #
    # WHY OFF. The checks are word patterns over free English, and they turned
    # correct rewrites into "which person do you mean?" for a person named in
    # the previous turn — twice in one day, through two different rules, on
    # ORBHRM ("Can you rank his late days count compared to all other
    # employees?"): the name rule read the sentence-initial verb as part of the
    # name ("Rank Ashiqur Rahman Ashik's"), and the pronoun rule refused "…
    # including Ashiqur Rahman Ashik, so his late days count…", where "his"
    # plainly refers to the name beside it. The repair attempt cannot help:
    # the model's question was right, so it returns it unchanged and the turn
    # fails. The resolver's own output was correct every time.
    #
    # The advisory log is the measurement: if it ever records a genuinely
    # invented number, ID or person, that is the evidence for turning the
    # rules it fired on back on. Set QUESTION_REWRITE_VALIDATION_ENFORCED=true
    # to restore rejection exactly as before.
    question_rewrite_validation_enforced: bool = False

    # Run the resolver at all. Off = the pre-resolver behaviour: the raw request
    # and its scoped history go straight to SQL generation, which then resolves
    # the reference itself. Exists so the resolver's value can be MEASURED
    # (eval/leak_runner.py with it on vs off) rather than assumed — the SQL
    # model demonstrably handles the inherit direction unaided; the open
    # question is the remove/drop direction that caused the filter-leak bug.
    question_resolver_enabled: bool = True

    # A resolver REFUSAL degrades to the ordinary SQL path (question + scoped
    # history) instead of ending the turn with a clarification prompt.
    #
    # DEFAULT OFF, ON MEASUREMENT. It was introduced to stop provider failures
    # costing a turn, and it does — but eval/leak_runner showed what it costs:
    # across two runs the degrade handled 7 dependent turns and silently dropped
    # a required filter on 1 of them (K05 lost '2023', then K03 lost '2023'),
    # producing a confident, wrong number. The same harness showed the no-
    # resolver path loses filters generally, which is the path a degrade hands
    # the turn to — so a degrade is most likely to corrupt exactly the turns the
    # resolver would have protected, and it fires when the provider is failing,
    # which is when that is most likely.
    #
    # The governing trade for this product: a refusal is recoverable (the user
    # rephrases); a number missing a filter is not (nobody can see it is wrong).
    # Turn this on only with a provider that is not rate-limited, and re-measure.
    question_resolver_degrade_on_refusal: bool = False

    # Bounded retry for PROVIDER failures (429/5xx) on intent-layer model calls.
    # A user is waiting, so this is seconds, not the minutes a benchmark can use.
    llm_retry_attempts: int = 3
    llm_retry_backoff_seconds: float = 0.75
    llm_retry_max_delay_seconds: float = 8.0

    # Per-query JSONL records: model attempts, routing, relations and context.
    # Relative paths resolve under api/, independent of the process cwd.
    intent_diagnostics_enabled: bool = True
    intent_diagnostics_dir: str = "logs"
    intent_diagnostics_capture_text: bool = True
    intent_diagnostics_max_text_chars: int = 65536
    intent_diagnostics_max_bytes: int = 10485760
    intent_diagnostics_backups: int = 5

    # Answering a follow-up FROM the previous result without re-querying
    # ("which district had the highest count?"). Bigger results go back to SQL
    # generation instead: a model reading hundreds of rows is slower, costlier
    # and less reliable than a GROUP BY / ORDER BY, and every row sent here goes
    # to the tenant's narrative provider.
    result_answer_max_rows: int = 100
    result_answer_max_chars: int = 12000

    # ── Schema exploration (`@schema-exploration` chat mode) ──────────────────
    # Answers questions ABOUT the schema ("where is branch information stored?")
    # from InsightX's own metadata only — never from the target database. See
    # app/modules/nl_query/schema_exploration/ (README section "Schema
    # exploration" in api/README.md). These are sizing knobs, not feature
    # flags: the mode is always available and needs no role.
    #
    # How many tables survive retrieval fusion before graph expansion. Larger
    # than the SQL pipeline's 12 because a schema question legitimately spans
    # more tables than a query does, and the LLM is asked to DISCARD the
    # irrelevant ones rather than write SQL against all of them.
    schema_exploration_table_top_k: int = 20
    # Column-level candidates (vector + identifier match) that vote for their
    # parent table. Deeper than the table list so a table reached only through
    # a column name can still enter the fusion.
    schema_exploration_column_top_k: int = 40
    # Per-channel depth before Reciprocal Rank Fusion — same role and value as
    # context_builder._CHANNEL_DEPTH.
    schema_exploration_channel_depth: int = 30
    # Top-N fused tables used as BFS seeds over table_relationships, the hop
    # limit, and the hard cap on visited tables (a hub table in a 1000-table
    # schema can reach hundreds of tables in two hops).
    schema_exploration_seed_tables: int = 6
    schema_exploration_graph_max_depth: int = 2
    schema_exploration_graph_max_nodes: int = 40
    # Approximate token budget for the metadata context shown to the model
    # (chars/4 — no tokenizer dependency); lowest-ranked tables are dropped
    # first, then the longest column lists are trimmed. Measured on ORBHRM
    # (118 tables, 2,095 annotated columns): at 6000/40 only FOUR tables fit,
    # because a fully documented HR table renders at ~1,500 tokens. 8000/30
    # fits 7-8 tables and still leaves the narrative model's 16k context
    # (ollama_narrative_num_ctx) room for the prompt and a 2k-token answer.
    schema_exploration_context_token_budget: int = 8000
    schema_exploration_max_columns_per_table: int = 30
    # The reasoning call: wall-clock budget and output ceiling for the
    # structured JSON answer (one repair retry and at most one expansion round
    # share the same budget).
    schema_exploration_llm_timeout_seconds: float = 60.0
    # Deadline of the one low-effort attempt made when the call above runs out of
    # time or tokens or hits a transient provider fault, ON TOP of that budget:
    # the alternative is a model-free answer the user cannot rely on. Measured
    # low-effort maximum 14 s over 24 calls, so 30 s leaves about twice that.
    # 0 turns the attempt off. Worst case for the step: retrieval ~3 s + selection
    # 45 s + 60 s + 30 s = ~138 s, under the chat page's 180 s stall timer.
    schema_exploration_llm_recovery_seconds: float = 30.0
    schema_exploration_llm_max_tokens: int = 2000
    # Which M9 model purpose reads the metadata. "narrative" (the default,
    # unchanged) treats it as reading comprehension; "sql" routes it to the
    # tenant's strongest configured model — the same switch the semantic
    # critic gained once a small narrative model proved too weak for review.
    # No measurement has been made either way for this mode.
    schema_exploration_llm_purpose: Literal["narrative", "sql"] = "narrative"
    # Table selection BEFORE the context is built — the SQL pipeline's own
    # LLM re-ranker (nl_query/table_reranker.py), run over the fused +
    # graph-expanded candidates. It reads a compact catalogue of each
    # candidate (business description, synonyms, grain, role, business
    # domains, trusted joins) and names the tables the question needs; those
    # are rendered first, so they get full blocks inside the token budget.
    # Why: fused ranking alone lets one topic of a multi-topic question take
    # every full block, so the only source table of another topic can end up
    # compacted or named only, and a lookup table omitted. Fails open to the
    # fused order. One extra LLM call (the "sql" purpose, as in chat); false
    # skips it.
    schema_exploration_rerank_enabled: bool = True
    # How many candidates the re-ranker sees (the chat pipeline's expanded
    # depth; table_reranker caps it at 36).
    schema_exploration_rerank_candidates: int = 36
    # M9 purpose of the selection call — "sql" (the chat pipeline's choice,
    # measured better than a small local model there) or "narrative".
    schema_exploration_rerank_purpose: Literal["sql", "narrative"] = "sql"
    # Deadline on that call. The node emits no socket event until it finishes,
    # so together with the reasoning budget this must stay well under the chat
    # page's 180 s stall timer. On timeout the fused order is kept.
    schema_exploration_rerank_timeout_seconds: float = 45.0

    # In-memory SQL over the previous result (nl_query/inmemory_result.py):
    # instead of a model READING the stored table, the SQL model writes one
    # SELECT over a throwaway DuckDB copy of it and the numbers come from the
    # engine. Only the single most recent result of the conversation, at most
    # `max_rows` rows, for the lifetime of one request.
    #
    # Enabled for explicit displayed-row scopes only; ordinary data follow-ups
    # restore a standalone question and query the datasource. This scoped path
    # uses it instead of the model reading the table, and RESULT_FIT guards that
    # existed only because a model was reading (row budget, arithmetic) relax to
    # the in-memory limits. Any refusal falls back to the normal SQL pipeline.
    previous_result_inmemory_enabled: bool = True
    previous_result_inmemory_max_rows: int = 1000
    # Hard wall-clock limit for one query over the in-memory table.
    previous_result_inmemory_timeout_seconds: float = 5.0
    # Per-call model budget, including provider resolution/network latency.
    previous_result_inmemory_model_timeout_seconds: float = 30.0
    # A computed result longer than this is not stated as a sentence; the turn
    # goes to the real pipeline, which returns it as a proper table.
    previous_result_inmemory_max_answer_rows: int = 20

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
    minio_secret_key: str = Field(default="",repr=False)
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

    # ── Langfuse — LLM prompt-quality tracing (app/core/langfuse_tracing.py) ──
    # The SWITCH. Default OFF: every tracing call is then a cheap no-op and no
    # SDK thread starts. Flip it in api/.env and restart the backend (settings
    # are read once per process). Unlike the OTel stack above, Langfuse
    # receives FULL prompt and response text plus a sample of result rows —
    # see CLAUDE.md "Langfuse tracing" for the data and access rules.
    langfuse_enabled: bool = False
    # Base URL of the Langfuse server, e.g. http://10.11.204.203:30001.
    langfuse_host: str = ""
    # Project API keys. Each deployment HOST has its own Langfuse organisation
    # and "InsightX" project, so the keys decide where this host's traces land.
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    # Langfuse "environment" dimension (lowercase letters, digits, - and _;
    # must not start with "langfuse"). Filter traces by it in the UI.
    langfuse_environment: str = "local"
    # Optional release/version label shown on every trace.
    langfuse_release: str = ""
    # Fraction of question turns / operations traced (0.0–1.0). Decided per
    # trace; an unsampled turn costs nothing.
    langfuse_sample_rate: float = 1.0
    # Result rows exported per traced query (row count and column names are
    # always included). Rows are exported AFTER column governance masking.
    langfuse_rows_sample_size: int = 5
    # Longest single string exported before it is cut (with a marker naming the
    # original length). Real SQL prompts reach ~175 KB; the Langfuse server's
    # per-field limit is 2 MiB.
    langfuse_max_text_chars: int = 200_000
    # Longest list exported before it is cut (head kept, remainder counted).
    langfuse_max_list_items: int = 200
    # SDK API request timeout (seconds) and background flush interval. Export
    # runs on the SDK's own thread; neither value can delay a user's turn.
    langfuse_timeout_seconds: int = 5
    langfuse_flush_interval_seconds: float = 2.0

    # ── Elasticsearch prompt archive (app/core/prompt_archive.py) ───────────
    # Full text of every LLM call — the system/user messages fed to the model
    # and the reply — one document per call in a data stream, searchable in
    # Kibana. Independent of Langfuse (either can be on alone). Default OFF;
    # restart the backend after changing. Same data rules as Langfuse.
    elastic_prompts_enabled: bool = False
    elastic_prompts_url: str = ""
    # The least-privilege writer created by scripts/setup_elastic_prompt_archive.py
    # (append-only on the data stream) — never the `elastic` superuser.
    elastic_prompts_username: str = ""
    elastic_prompts_password: str = ""
    # CA certificate that verifies the cluster's TLS (path relative to api/).
    elastic_prompts_ca_certs: str = "certs/elasticsearch-http-ca.crt"
    elastic_prompts_data_stream: str = "insightx-llm-prompts"
    # Filterable environment label on every document (local | dev-server | …).
    elastic_prompts_environment: str = "local"
    # In-memory queue between the request path and the writer thread. A full
    # queue DROPS documents (logged once) instead of slowing a turn.
    elastic_prompts_queue_max: int = 2000
    elastic_prompts_batch_size: int = 50
    elastic_prompts_flush_seconds: float = 2.0
    elastic_prompts_timeout_seconds: int = 10
    # Longest single text kept (real SQL prompts are ~175 KB); longer text is
    # cut with a marker naming the original length.
    elastic_prompts_max_text_chars: int = 1_000_000


@lru_cache
def get_settings() -> Settings:
    """
    Returns a cached Settings instance.
    lru_cache ensures the .env file is only read once per process lifecycle.
    Cached — calling this function 100 times is as fast as calling it once.
    """
    return Settings()


# Module-level alias — other modules do: `from app.core.config import settings`
settings = get_settings()
