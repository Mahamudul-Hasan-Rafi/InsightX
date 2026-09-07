"""Move schema-matching discovery from Neo4j to Postgres (pgvector + Apache AGE)

Revision ID: 0012_knowledge_graph_postgres
Revises: 0011_openrouter_embed_provider
Create Date: 2026-09-06

WHY
───
The knowledge-graph discovery pipeline was the ONLY reason this application
talked to a second database. `settings.neo4j_password` has no default, so
Neo4j was a hard startup requirement pointing at an external host. Moving the
pipeline onto Postgres removes that dependency outright.

WHAT REPLACES WHAT
──────────────────
    Neo4j `(:Column)`  ──► kg_column_embeddings   (pgvector, HNSW cosine)
    Neo4j `SIMILAR_TO` ──► kg_relationship_candidates
                       └─► plus a projection into the EXISTING Apache AGE
                           graph as (:Column)-[:SIMILAR_TO]-(:Column), for
                           graph queryability only — never the source of
                           truth. See app/modules/knowledge_graph/age_mirror.py.

The relational tables are authoritative because AGE cannot hold either half
of what this pipeline needs: `agtype` has no vector type and AGE has no
vector index (so the embedding must be pgvector regardless), and
`ag_catalog.cypher()` accepts no bind parameters and returns agtype TEXT
parsed by hand — the wrong place for containment floats, booleans and
population counts. The pipeline performs no graph traversals at all; every
operation is a filtered list or a property update.

NO DATA MIGRATION
─────────────────
Nothing is copied out of Neo4j — deliberately, and confirmed with the project
owner. Discovery is fully re-derivable from `column_annotations` plus the live
datasource, and APPROVED candidates are not at risk: they already exist as
rows in `table_relationships`, which `candidate_generator._load_known_pairs`
reads to exclude them from new candidate generation. The only thing lost is
reviewer REJECTIONS, which resurface once in the queue on the first re-run.
A migration that needed a live Neo4j connection to succeed would also be the
wrong shape for a migration.

AGE LABELS ARE CREATED HERE, NOT AT RUNTIME
───────────────────────────────────────────
AGE stores one physical table per label, and creating a label is DDL. Doing
it lazily at runtime would require the non-superuser application role
(`insightx_app`) to hold CREATE on the graph's schema. Creating both labels
in this migration — which runs as the migration role — means the runtime role
only ever needs DML. The grants below are best-effort for the same reason
`003_create_nl_query.sql` sections 3-4 are: a fresh deployment may not have
`insightx_app` or the `age` extension yet, and that must not fail the whole
migration.

Reusing the existing `insightx_schema_graph` rather than creating a second
graph is deliberate. A new graph means a new Postgres schema whose tables the
app role has no grants on, and it buys nothing: AGE's label-per-table storage
means the new `Column`/`SIMILAR_TO` labels get their own tables and leave the
`Table`/`JOINS_ON` scans that `find_join_paths_sync` performs untouched.

`CREATE INDEX CONCURRENTLY` is NOT used — Alembic runs each migration inside
a transaction, and `tests/test_alembic_migrations.py` forbids it outright.
The HNSW build is therefore in-transaction, which is fine at these row counts
(hundreds to a few thousand columns per datasource+schema).

The downgrade EMPTIES the AGE projection but cannot drop its labels — see the
comment on `downgrade()` for the two AGE bugs that make that impossible here.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0012_knowledge_graph_postgres"
down_revision: Union[str, None] = "0011_openrouter_embed_provider"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


AGE_GRAPH = "insightx_schema_graph"

# Loading AGE into the session, tolerant of WHICH ROLE is running the migration.
#
# PostgreSQL only lets a non-superuser `LOAD` a library whose literal string
# starts with "$libdir/plugins/" — it checks the STRING, not where the bare
# name would resolve on disk. Alembic connects with `settings.database_url`,
# i.e. the ordinary runtime role (`insightx_app` here, not a superuser), so the
# bare `LOAD 'age'` that `003_create_nl_query.sql` uses fails outright with
# 'access to library "age" is not allowed'.
#
# This was NOT theoretical: the first run of this migration silently created no
# AGE labels at all, because the bare form failed and the surrounding exception
# handler swallowed it. The plugins-path form is tried FIRST and the bare form
# is the fallback, so this works whether the migration runs as the app role or
# as a superuser/owner. `schema_graph.py::_make_age_conn` has the same note.
_LOAD_AGE = """
            BEGIN
                EXECUTE 'LOAD ''$libdir/plugins/age''';
            EXCEPTION WHEN OTHERS THEN
                EXECUTE 'LOAD ''age''';
            END;
            EXECUTE 'SET search_path = ag_catalog, "$user", public';
"""


def upgrade() -> None:
    # pgvector must already be present (003_create_nl_query.sql creates it for
    # m3_table_embeddings), but assert it rather than fail later on an
    # unresolvable `vector` type.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")

    # ── kg_column_embeddings — replaces the Neo4j :Column node ───────────
    #
    # vector(1024) matches m3_table_embeddings exactly, and for the same
    # reason: every embed model a tenant can select is 1024-dim, enforced by
    # app/core/model_allowlist.OLLAMA_EMBED_MODELS_1024D on the Ollama side and
    # by a live embed-and-measure check in model_config/service.py on the
    # OpenRouter side. Changing this dimension invalidates every stored row
    # and requires a full re-index, never a silent switch.
    op.execute("""
        CREATE TABLE IF NOT EXISTS kg_column_embeddings (
            id                   UUID         NOT NULL DEFAULT gen_random_uuid(),
            datasource_id        UUID         NOT NULL,
            tenant_id            VARCHAR(100) NOT NULL,
            schema_name          VARCHAR(255) NOT NULL,
            table_name           VARCHAR(255) NOT NULL,
            column_name          VARCHAR(255) NOT NULL,
            annotation           TEXT,
            embedded_text        TEXT         NOT NULL,
            embedding            vector(1024) NOT NULL,
            column_annotation_id UUID,
            indexed_at           TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_kg_column_embeddings PRIMARY KEY (id),
            CONSTRAINT uq_kg_column_embeddings
                UNIQUE (datasource_id, tenant_id, schema_name, table_name, column_name),
            CONSTRAINT fk_kg_col_emb_datasource
                FOREIGN KEY (datasource_id) REFERENCES datasources (id) ON DELETE CASCADE,
            CONSTRAINT fk_kg_col_emb_annotation
                FOREIGN KEY (column_annotation_id) REFERENCES column_annotations (id) ON DELETE SET NULL
        );
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_kg_col_emb_scope
            ON kg_column_embeddings (datasource_id, tenant_id, schema_name);
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_kg_col_emb_annotation
            ON kg_column_embeddings (column_annotation_id);
    """)
    # Same HNSW parameters as idx_m3_emb_hnsw — see 003_create_nl_query.sql for
    # why HNSW over IVFFlat (no minimum row count, better recall at the same
    # latency, incremental inserts without a rebuild).
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_kg_col_emb_hnsw
            ON kg_column_embeddings
            USING hnsw (embedding vector_cosine_ops)
            WITH (m = 16, ef_construction = 128);
    """)

    # ── kg_relationship_candidates — replaces the SIMILAR_TO edge ────────
    #
    # (a_table, a_column) is always the lexicographically smaller endpoint.
    # That canonical ordering is what lets the UNIQUE constraint below be
    # direction-agnostic, replacing Neo4j's undirected MERGE and the
    # `elementId(a) < elementId(b)` filter the old queries all had to repeat.
    op.execute("""
        CREATE TABLE IF NOT EXISTS kg_relationship_candidates (
            id                    UUID         NOT NULL DEFAULT gen_random_uuid(),
            datasource_id         UUID         NOT NULL,
            tenant_id             VARCHAR(100) NOT NULL,
            schema_name           VARCHAR(255) NOT NULL,

            a_table               VARCHAR(255) NOT NULL,
            a_column              VARCHAR(255) NOT NULL,
            b_table               VARCHAR(255) NOT NULL,
            b_column              VARCHAR(255) NOT NULL,

            similarity_score      DOUBLE PRECISION NOT NULL,
            status                VARCHAR(40)  NOT NULL DEFAULT 'candidate',

            containment_ab        DOUBLE PRECISION,
            containment_ba        DOUBLE PRECISION,
            containment_ab_lower  DOUBLE PRECISION,
            containment_ba_lower  DOUBLE PRECISION,
            is_exact_ab           BOOLEAN,
            is_exact_ba           BOOLEAN,
            population_size_ab    BIGINT,
            population_size_ba    BIGINT,

            suggested_from_table  VARCHAR(255),
            suggested_from_column VARCHAR(255),
            suggested_to_table    VARCHAR(255),
            suggested_to_column   VARCHAR(255),

            rejection_reason      TEXT,
            created_at            TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            updated_at            TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_kg_relationship_candidates PRIMARY KEY (id),
            CONSTRAINT uq_kg_relationship_candidates
                UNIQUE (datasource_id, tenant_id, schema_name,
                        a_table, a_column, b_table, b_column),
            CONSTRAINT chk_kg_candidate_status CHECK (status IN (
                'candidate',
                'verified',
                'approved',
                'rejected_by_reviewer',
                'rejected_low_containment',
                'rejected_lob_incompatible'
            )),
            CONSTRAINT fk_kg_candidate_datasource
                FOREIGN KEY (datasource_id) REFERENCES datasources (id) ON DELETE CASCADE
        );
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_kg_candidate_scope
            ON kg_relationship_candidates (datasource_id, tenant_id, schema_name, status);
    """)

    # NOTE — no ":Word" tokens in any string below. `op.execute(str)` routes
    # through SQLAlchemy `text()`, which parses `:name` as a BIND PARAMETER even
    # inside a quoted SQL string literal. An earlier draft of this comment said
    # "the Neo4j :Column node" and shipped as "... the Neo4j NULL node" — caught
    # only by reading `alembic upgrade --sql` output. Write "Column vertex", not
    # ":Column".
    op.execute("""
        COMMENT ON TABLE kg_column_embeddings IS
            'Per-column embeddings for schema-matching discovery. Replaces the Neo4j Column node; see app/modules/knowledge_graph/graph_store.py.';
    """)
    op.execute("""
        COMMENT ON TABLE kg_relationship_candidates IS
            'Candidate column relationships awaiting/holding a review decision. Replaces the Neo4j SIMILAR_TO edge. (a_table, a_column) is always the lexicographically smaller endpoint, which is what makes the UNIQUE constraint direction-agnostic.';
    """)

    # ── Apache AGE labels for the graph projection ───────────────────────
    _create_age_labels()


def _create_age_labels() -> None:
    """
    Create the `Column` vertex label and `SIMILAR_TO` edge label inside the
    existing `insightx_schema_graph`, then grant the runtime role DML on them.

    Entirely best-effort, matching `003_create_nl_query.sql`'s treatment of
    AGE: the graph projection is a cache, and a deployment without AGE (or
    without `insightx_app` yet) must still get the relational tables above,
    which are what the pipeline actually depends on.

    `create_vlabel`/`create_elabel` raise if the label already exists, so each
    is guarded individually — a partially-created graph must still converge.

    Diagnostics are raised at WARNING, not NOTICE. A swallowed NOTICE is
    invisible in Alembic's output, which is precisely how the first run of this
    migration created nothing at all without anyone noticing. If AGE is
    genuinely unavailable you should SEE that in the migration output, even
    though it does not fail the migration.
    """
    op.execute(f"""
        DO $$
        BEGIN
            {_LOAD_AGE}

            BEGIN
                PERFORM ag_catalog.create_vlabel('{AGE_GRAPH}', 'Column');
                RAISE NOTICE 'Apache AGE: vlabel Column created in {AGE_GRAPH}.';
            EXCEPTION WHEN OTHERS THEN
                RAISE WARNING 'Apache AGE: vlabel Column not created (%) - likely already exists.', SQLERRM;
            END;

            BEGIN
                PERFORM ag_catalog.create_elabel('{AGE_GRAPH}', 'SIMILAR_TO');
                RAISE NOTICE 'Apache AGE: elabel SIMILAR_TO created in {AGE_GRAPH}.';
            EXCEPTION WHEN OTHERS THEN
                RAISE WARNING 'Apache AGE: elabel SIMILAR_TO not created (%) - likely already exists.', SQLERRM;
            END;
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'Apache AGE not available (%). Discovery graph projection disabled; the relational tables are unaffected.', SQLERRM;
        END;
        $$;
    """)

    # The runtime role needs DML on the per-label tables AGE just created, and
    # on the graph schema's sequences (AGE allocates vertex/edge ids from
    # them). 003 only ever granted on ag_catalog itself, which is not the same
    # schema — writes have worked so far only because of how the shared
    # deployment's roles happen to be set up. Granting explicitly here makes
    # that independent of luck. Best-effort, same as above.
    op.execute(f"""
        DO $$
        BEGIN
            EXECUTE 'GRANT USAGE ON SCHEMA {AGE_GRAPH} TO insightx_app';
            EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {AGE_GRAPH} TO insightx_app';
            EXECUTE 'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {AGE_GRAPH} TO insightx_app';
            RAISE NOTICE 'Apache AGE: DML grants applied to insightx_app on {AGE_GRAPH}.';
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'Apache AGE grants on {AGE_GRAPH} skipped (%).', SQLERRM;
        END;
        $$;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS kg_relationship_candidates;")
    op.execute("DROP TABLE IF EXISTS kg_column_embeddings;")

    # EMPTY the AGE projection, but leave the two LABELS in place.
    #
    # Dropping an AGE label cleanly is not possible on this AGE build, and both
    # available routes were tried against the real database:
    #   * `DROP TABLE insightx_schema_graph."SIMILAR_TO"` is refused outright —
    #     'table "SIMILAR_TO" is for label "SIMILAR_TO"'.
    #   * `ag_catalog.drop_label(graph, name)` raises an internal AGE error
    #     ('unrecognized class ID: ...'), and its `force` argument reports
    #     'force option is not supported yet'.
    # Hand-deleting the `ag_catalog.ag_label` row instead would leave the
    # physical table orphaned and the catalog inconsistent — strictly worse
    # than leaving a tidy empty label.
    #
    # An empty label costs one empty table and nothing else: it holds no rows,
    # it is not scanned by any query that doesn't name it, and re-running the
    # upgrade finds it already present and moves on. So the downgrade deletes
    # the DATA, which is what actually matters, and says plainly that it is
    # leaving the labels behind rather than pretending it removed them.
    op.execute(f"""
        DO $$
        BEGIN
            {_LOAD_AGE}
            EXECUTE 'DELETE FROM {AGE_GRAPH}."SIMILAR_TO"';
            EXECUTE 'DELETE FROM {AGE_GRAPH}."Column"';
            RAISE NOTICE 'Apache AGE: discovery projection emptied. The Column and SIMILAR_TO labels remain (this AGE build cannot drop a label); they are empty and inert.';
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'Apache AGE discovery-projection cleanup skipped (%).', SQLERRM;
        END;
        $$;
    """)
