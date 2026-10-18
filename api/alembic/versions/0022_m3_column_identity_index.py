"""Independent, opt-in M3 question-to-column identity index.

Revision ID: 0022_m3_column_identity_index
Revises: 0021_normalized_annotations
"""
from alembic import op

revision = "0022_m3_column_identity_index"
down_revision = "0021_normalized_annotations"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS m3_column_embeddings (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            datasource_id UUID NOT NULL REFERENCES datasources(id) ON DELETE CASCADE,
            tenant_id VARCHAR(100) NOT NULL,
            schema_name VARCHAR(255) NOT NULL,
            table_name VARCHAR(255) NOT NULL,
            column_name VARCHAR(255) NOT NULL,
            column_annotation_id UUID NOT NULL REFERENCES column_annotations(id) ON DELETE CASCADE,
            identity_text TEXT NOT NULL,
            embedding vector(1024) NOT NULL,
            embed_model VARCHAR(255) NOT NULL,
            indexed_at TIMESTAMP NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_m3_column_embeddings UNIQUE
                (datasource_id,tenant_id,schema_name,table_name,column_name)
        );

        CREATE INDEX IF NOT EXISTS idx_m3_column_scope
            ON m3_column_embeddings (datasource_id,tenant_id,schema_name,table_name);
        CREATE INDEX IF NOT EXISTS idx_m3_column_hnsw
            ON m3_column_embeddings USING hnsw (embedding vector_cosine_ops);
        CREATE INDEX IF NOT EXISTS idx_m3_column_fts
            ON m3_column_embeddings USING gin (to_tsvector('english',identity_text));
    """)


def downgrade():
    # PostgreSQL removes the table's indexes with it.
    op.execute("DROP TABLE IF EXISTS m3_column_embeddings")
