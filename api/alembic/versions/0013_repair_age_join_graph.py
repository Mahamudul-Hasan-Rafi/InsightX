"""Repair the Apache AGE join graph and prevent duplicate graphids recurring

Revision ID: 0013_repair_age_join_graph
Revises: 0012_knowledge_graph_postgres
Create Date: 2026-09-06

THE BUG THIS REPAIRS
────────────────────
`find_join_paths_sync` had been returning ZERO join paths for EVERY datasource
since roughly 2026-08-16 — silently, because its per-pair exception handler
logged at DEBUG with the message "No AGE path between X and Y", which asserts
the opposite of what was actually happening.

Root cause: the graph contained rows sharing a `graphid`.

    label        rows   distinct ids   duplicates
    Table         145            91           54
    JOINS_ON      146            99           47

Apache AGE's variable-length-edge (VLE) engine builds a graphid-keyed hash of
the label it walks. A repeated id makes `insert_vertex_entry` fail and AGE
aborts the ENTIRE query with 'insert_vertex_entry: failed due to duplicate'.
Since VLE walks the whole label table, duplicates belonging to a long-deleted
datasource broke join paths for every OTHER datasource too — confirmed against
a datasource whose own 21 vertices were perfectly clean.

Note the distinction, because it is easy to get backwards: duplicate LOGICAL
vertices (two `applicant` rows with DIFFERENT ids) are harmless and VLE handles
them fine. Only a repeated ID breaks it.

WHY DUPLICATE IDS WERE POSSIBLE
───────────────────────────────
AGE creates each label as a child table inheriting from `_ag_label_vertex`, and
PostgreSQL does NOT propagate a parent's PRIMARY KEY to inherited children (it
is not declarative partitioning). The only constraints in the whole
`insightx_schema_graph` schema are `_ag_label_vertex_pkey` and
`_ag_label_edge_pkey`, both on the PARENTS. Nothing enforced uniqueness on
`"Table".id`, so a duplicate insert was accepted silently.

HOW THEY GOT THERE
──────────────────
Reconstructed from `xmin` and the id sequence: one transaction inserted 63 rows
carrying sequence values 1..63, overlapping the 1..54 already allocated by
earlier transactions. Every one of the 54 duplicate pairs contains that
transaction, and the duplicated rows are byte-identical to their originals.
That signature — a single id-preserving transaction overlapping existing rows —
is a `pg_dump`/`pg_restore` data load applied on top of a live database. It
lines up with the EKYC backup-restore recorded in CLAUDE.local.md §1a.

WHAT THIS MIGRATION DOES
────────────────────────
(a) WIPES the `Table` and `JOINS_ON` labels. The join graph is a 100% derived
    cache of `table_relationships`, so nothing is lost — the next
    `POST /nl-query/{ds}/index` rebuilds each slice exactly (and now purges
    first, so the rebuild is idempotent by construction). A wipe is preferred
    over a surgical dedup because it ALSO clears 49 orphan vertices — 54% of
    the graph — belonging to three datasources that no longer exist; a dedup
    would preserve those forever.

    This is a deliberate departure from migration 0010, which refused to delete
    orphan rows and aborted with instructions instead. The distinction is the
    whole point: 0010 was refusing to delete AUDIT AND USER DATA, where
    deletion is irreversible and a human must decide. This is a rebuildable
    cache with no original content, so there is no judgement call to make.

(b) Adds a UNIQUE INDEX on (id) for every label. This is the change that stops
    the bug recurring: ids come from a per-label sequence, so no legitimate AGE
    operation can ever collide, and the next id-preserving restore therefore
    fails LOUDLY at insert time instead of silently breaking every join lookup
    for weeks.

(c) Re-syncs each label's sequence to max(id), so a restore that rewinds a
    sequence cannot hand out already-used ids.

Everything AGE-related is best-effort and wrapped, matching 0012 and
003_create_nl_query.sql: a deployment without AGE still migrates cleanly.
Diagnostics are RAISE WARNING, not NOTICE — a swallowed NOTICE is invisible in
Alembic's output, which is exactly how 0012's first run created nothing without
anyone noticing.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0013_repair_age_join_graph"
down_revision: Union[str, None] = "0012_knowledge_graph_postgres"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


AGE_GRAPH = "insightx_schema_graph"

# Every label this migration guards. `Table`/`JOINS_ON` are the live join graph
# (created by 003_create_nl_query.sql's create_graph, populated by
# build_schema_graph_sync); `Column`/`SIMILAR_TO` are the knowledge-graph
# discovery projection (created by 0012). Only the first two are WIPED — the
# discovery projection is measured clean and is rebuilt on its own schedule —
# but all four get the uniqueness guard, because the restore that caused this
# would corrupt any of them.
_ALL_LABELS = ("Table", "JOINS_ON", "Column", "SIMILAR_TO")
_JOIN_GRAPH_LABELS = ("JOINS_ON", "Table")  # edges first: they reference vertices

# See 0012 for the full explanation. Alembic connects as the ordinary runtime
# role, which may only LOAD a library whose literal path starts with
# "$libdir/plugins/", so the plugins form is tried first and the bare form is
# the superuser/owner fallback.
_LOAD_AGE = """
            BEGIN
                EXECUTE 'LOAD ''$libdir/plugins/age''';
            EXCEPTION WHEN OTHERS THEN
                EXECUTE 'LOAD ''age''';
            END;
            EXECUTE 'SET search_path = ag_catalog, "$user", public';
"""


def upgrade() -> None:
    _wipe_join_graph()
    _add_unique_id_indexes()
    _resync_label_sequences()


def _wipe_join_graph() -> None:
    """
    Empty the derived join graph so the next index rebuilds it clean.

    Plain `DELETE` on the label tables rather than Cypher `DETACH DELETE`: the
    graph is corrupt precisely because VLE cannot walk it, and any Cypher that
    touches a variable-length pattern would hit the same abort this migration
    exists to clear. `TRUNCATE` is avoided because the label tables inherit
    from `_ag_label_vertex`/`_ag_label_edge` and truncating a parent/child pair
    has surprising cascade semantics; a DELETE of a few hundred rows is
    trivially cheap and completely predictable.

    Edges before vertices, so nothing is momentarily dangling.
    """
    statements = "\n".join(
        f"            EXECUTE 'DELETE FROM {AGE_GRAPH}.\"{label}\"';"
        for label in _JOIN_GRAPH_LABELS
    )
    op.execute(f"""
        DO $$
        DECLARE
            v_before bigint;
        BEGIN
            {_LOAD_AGE}
            EXECUTE 'SELECT count(*) FROM {AGE_GRAPH}."Table"' INTO v_before;
{statements}
            RAISE WARNING 'Apache AGE: join graph wiped (% Table vertices removed). It is a derived cache — the next POST /nl-query/{{ds}}/index rebuilds each datasource slice from table_relationships.', v_before;
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'Apache AGE join-graph wipe skipped (%). If AGE is installed, join paths may still be broken — re-run this revision once it is reachable.', SQLERRM;
        END;
        $$;
    """)


def _add_unique_id_indexes() -> None:
    """
    The recurrence guard.

    A unique index on (id) per label. Safe by construction: AGE allocates ids
    from a per-label sequence, so a legitimate operation cannot produce a
    duplicate. Its only effect is to make the corruption impossible to
    introduce silently.

    Each index is created in its own guarded block so that a label which does
    not exist (a deployment that never ran discovery, say) does not prevent the
    others from being protected.
    """
    blocks = "\n".join(
        f"""
            BEGIN
                EXECUTE 'CREATE UNIQUE INDEX IF NOT EXISTS "{label}_id_uniq" '
                     || 'ON {AGE_GRAPH}."{label}" (id)';
            EXCEPTION WHEN OTHERS THEN
                RAISE WARNING 'Apache AGE: could not create unique index on {label}.id (%). Duplicate graphids remain possible for that label.', SQLERRM;
            END;"""
        for label in _ALL_LABELS
    )
    op.execute(f"""
        DO $$
        BEGIN
            {_LOAD_AGE}
{blocks}
            RAISE NOTICE 'Apache AGE: graphid uniqueness guards applied.';
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'Apache AGE uniqueness guards skipped (%).', SQLERRM;
        END;
        $$;
    """)


def _resync_label_sequences() -> None:
    """
    Push each label's id sequence past the highest id actually present.

    A restore can rewind a sequence (it carries its own setval) while leaving
    rows behind, which is how ids get handed out twice. The unique index above
    turns that into a loud failure; this makes it not happen in the first place
    for the rows we already have.

    AGE packs a graphid as `(label_id << 48) | sequence`, so the sequence value
    corresponding to an id is the low 48 bits — extracted here with a bitmask
    rather than by parsing text.
    """
    blocks = "\n".join(
        f"""
            BEGIN
                EXECUTE 'SELECT COALESCE(max((id::text)::bigint & 281474976710655), 0) FROM {AGE_GRAPH}."{label}"'
                   INTO v_max;
                EXECUTE 'SELECT last_value FROM {AGE_GRAPH}."{label}_id_seq"' INTO v_seq;
                IF v_max > v_seq THEN
                    PERFORM setval('{AGE_GRAPH}."{label}_id_seq"', v_max);
                    RAISE WARNING 'Apache AGE: {label}_id_seq was behind (% < %) — advanced to avoid reissuing used ids.', v_seq, v_max;
                END IF;
            EXCEPTION WHEN OTHERS THEN
                RAISE WARNING 'Apache AGE: sequence re-sync skipped for {label} (%).', SQLERRM;
            END;"""
        for label in _ALL_LABELS
    )
    op.execute(f"""
        DO $$
        DECLARE
            v_max bigint;
            v_seq bigint;
        BEGIN
            {_LOAD_AGE}
{blocks}
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'Apache AGE sequence re-sync skipped (%).', SQLERRM;
        END;
        $$;
    """)


def downgrade() -> None:
    """
    Drops the uniqueness guards only.

    The wipe is deliberately NOT undone and must not pretend to be: the deleted
    rows were a derived cache, half of them duplicates and half orphans of
    deleted datasources. There is nothing to restore, and re-introducing them
    would re-break every join-path lookup.
    """
    blocks = "\n".join(
        f"""            EXECUTE 'DROP INDEX IF EXISTS {AGE_GRAPH}."{label}_id_uniq"';"""
        for label in _ALL_LABELS
    )
    op.execute(f"""
        DO $$
        BEGIN
{blocks}
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'Apache AGE uniqueness-guard drop skipped (%).', SQLERRM;
        END;
        $$;
    """)
