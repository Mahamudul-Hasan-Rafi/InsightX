"""
tests/test_alembic_migrations.py
────────────────────────────────
Unit tests for the Alembic migration setup (api/alembic/).

WHAT THESE TESTS DO AND DON'T PROVE
───────────────────────────────────
These are *static / in-memory* unit tests. They run WITHOUT a live PostgreSQL
server, because the real schema depends on three server-side extensions
(pgcrypto, pgvector, Apache AGE) that a throwaway DB can't be assumed to have.
Standing up a real DB and running `alembic upgrade head` end-to-end is a
separate *integration* test (Tier 2) — these unit tests cover everything that
can be verified deterministically without one:

  * the Alembic revision graph is valid and single-headed;
  * the baseline discovers exactly the right legacy .sql files (and skips the
    known 011 duplicate);
  * every replayed statement is idempotent (so re-running upgrade is a true
    no-op, and an accidental un-stamped run can't half-apply);
  * the ORM metadata that `--autogenerate` diffs against is fully populated; and
  * the baseline SQL actually creates every table the ORM declares
    (structural guard against baseline↔ORM drift — the thing that would make a
    future autogenerate emit surprising DDL).

If all of these pass, the migration is internally consistent; the Tier 2
integration run then confirms it also *executes* cleanly against a real
Postgres with the extensions installed.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

# ── Paths ─────────────────────────────────────────────────────────────────────
_API_DIR         = Path(__file__).resolve().parents[1]          # api/
_ALEMBIC_DIR     = _API_DIR / "alembic"
_VERSIONS_DIR    = _ALEMBIC_DIR / "versions"
_BASELINE_FILE   = _VERSIONS_DIR / "0001_baseline_metadata_schema.py"
_LEGACY_SQL_DIR  = _API_DIR / "database" / "migrations"

# The full set of legacy SQL files the baseline is meant to replay, in order.
# Hard-coded here (rather than globbed) so that an accidental add/remove/rename
# in database/migrations/ is caught by a failing test instead of silently
# changing what the baseline builds.
_EXPECTED_SQL_FILES = [
    "001_create_datasources.sql",
    "002_create_annotations.sql",
    "003_create_nl_query.sql",
    "004_create_nl_query_examples.sql",
    "005_add_column_pii_sensitivity.sql",
    "005b_create_chat_sessions.sql",     # chat_conversations + chat_messages (must precede 006's FK)
    "006_create_chat_artifacts.sql",
    "007_create_insights.sql",
    "008_add_chart_image_artifact_type.sql",
    "009_create_glossary.sql",
    "010_glossary_datasource_scoped.sql",
    "011_insights_become_reports.sql",   # the duplicate — present on disk, but skipped
    "011_insights_pdf_export.sql",       # the canonical one — replayed
    "012_add_report_artifact_types.sql",
    "013_create_tenant_model_config.sql",
    "014_add_discovery_method.sql",
    "015_create_insight_versions.sql",
    "016_create_insight_audit_log.sql",
    "017_create_insight_shares.sql",
    "018_token_usage_tracking.sql",
    # NOTE two pairs of colliding numeric prefixes below (019_ and 020_). Unlike
    # the 011 pair — which really are near-duplicates, hence the skip-set — these
    # are four DISTINCT migrations that merely got the same number on different
    # feature branches. All four must be replayed. Ordering between the two
    # members of a colliding pair is alphabetical-by-full-name and neither
    # depends on the other, so it does not matter. Numbering hygiene only.
    "019_add_deviation_tracking.sql",       # M2 schema drift (US 116892)
    "019_column_type_metadata.sql",
    "020_create_activity_log.sql",          # M7 notifications
    "020_datasource_context_version.sql",
    "021_create_notifications.sql",         # M7 notifications
    "022_create_api_keys.sql",              # M11 external API
    "023_add_datasource_updated_action.sql",
    "024_token_usage_cost_accuracy.sql",
    "025_relationship_join_condition.sql",
    "026_hybrid_retrieval.sql",
    "027_retrieval_index_integrity.sql",
    "028_display_label_column.sql",
]


# ── Helpers ───────────────────────────────────────────────────────────────────
def _load_baseline_module():
    """
    Import the baseline revision file by path. Its module-level code only
    defines constants + functions (revision ids, _LEGACY_SQL_DIR, _SKIP_FILES,
    upgrade/downgrade) — nothing runs against a DB at import time, so this is
    safe without a migration context.
    """
    spec = importlib.util.spec_from_file_location("baseline_0001", _BASELINE_FILE)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _replayed_sql_files() -> list[Path]:
    """The .sql files the baseline actually executes (discovery minus skip-set)."""
    mod = _load_baseline_module()
    return sorted(
        p for p in mod._LEGACY_SQL_DIR.glob("*.sql") if p.name not in mod._SKIP_FILES
    )


def _strip_sql_comments(sql: str) -> str:
    """
    Remove SQL comments so that commented-out example DDL (e.g. the illustrative
    `-- CREATE INDEX ...` block in 003, or `-- ... uses CREATE TABLE IF NOT
    EXISTS` prose in 001) is never mistaken for real, executable statements.
    """
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)  # /* block */ comments
    sql = re.sub(r"--[^\n]*", " ", sql)                    # -- line comments
    return sql


def _normalize_ws(text: str) -> str:
    """Strip comments, then collapse all runs of whitespace to a single space, lowercased."""
    return re.sub(r"\s+", " ", _strip_sql_comments(text)).lower()


# ── Revision-graph tests ──────────────────────────────────────────────────────
def test_alembic_config_loads_with_single_head():
    """
    The script directory must parse and expose exactly ONE head. A second head
    means someone created a branching revision without merging — `upgrade head`
    would then be ambiguous and fail in production.
    """
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(_API_DIR / "alembic.ini"))
    # Force an absolute script_location so the test is cwd-independent.
    cfg.set_main_option("script_location", str(_ALEMBIC_DIR))

    script = ScriptDirectory.from_config(cfg)
    heads = list(script.get_heads())  # get_heads() returns a list

    # Assert the INVARIANT (exactly one head), not a specific revision id — the
    # head legitimately advances every time a migration is added, and a test
    # pinned to a literal id would fail on every schema change while catching
    # nothing. Branching, which genuinely breaks `upgrade head`, is what matters.
    assert len(heads) == 1, f"expected exactly one head, got {heads} — branched revisions"


def test_baseline_is_the_irreversible_root():
    """
    0001_baseline must be the root (down_revision is None) and must refuse to
    downgrade — it's a squashed snapshot, not a reversible step.
    """
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(_API_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_ALEMBIC_DIR))
    script = ScriptDirectory.from_config(cfg)

    rev = script.get_revision("0001_baseline")
    assert rev.down_revision is None, "baseline must be the root revision"

    mod = _load_baseline_module()
    with pytest.raises(NotImplementedError):
        mod.downgrade()


# ── File-discovery / skip-set tests ───────────────────────────────────────────
def test_all_expected_legacy_sql_files_present():
    """Every file the baseline relies on must exist on disk (and ship in the image)."""
    on_disk = {p.name for p in _LEGACY_SQL_DIR.glob("*.sql")}
    missing = sorted(set(_EXPECTED_SQL_FILES) - on_disk)
    unexpected = sorted(on_disk - set(_EXPECTED_SQL_FILES))
    assert not missing, f"legacy SQL files missing from disk: {missing}"
    assert not unexpected, (
        f"unexpected new SQL files not accounted for by the baseline: {unexpected}. "
        "Add them to _EXPECTED_SQL_FILES (and confirm they should be replayed)."
    )


def test_skip_set_is_exactly_the_known_duplicate():
    """The only file skipped must be the 011 near-duplicate — nothing else."""
    mod = _load_baseline_module()
    assert mod._SKIP_FILES == {"011_insights_become_reports.sql"}


def test_baseline_replays_all_files_except_the_duplicate():
    """Discovery must yield every expected file minus the 1 skipped duplicate, sorted."""
    replayed = [p.name for p in _replayed_sql_files()]
    assert "011_insights_become_reports.sql" not in replayed, "duplicate must be skipped"
    assert "011_insights_pdf_export.sql" in replayed, "canonical 011 must be replayed"
    assert len(replayed) == len(_EXPECTED_SQL_FILES) - 1  # all expected minus the 1 skipped duplicate
    assert replayed == sorted(replayed), "files must execute in sorted (numeric-prefix) order"


# ── Idempotency invariants (the safety net for re-runs / un-stamped runs) ─────
def test_every_create_table_is_idempotent():
    """
    Every CREATE TABLE across the replayed SQL must use IF NOT EXISTS. This is
    what makes a second `upgrade` a no-op and prevents a half-applied schema on
    an accidental un-stamped run.
    """
    offenders: list[str] = []
    for path in _replayed_sql_files():
        text = _normalize_ws(path.read_text(encoding="utf-8"))
        total = len(re.findall(r"create table ", text))
        guarded = len(re.findall(r"create table if not exists ", text))
        if total != guarded:
            offenders.append(f"{path.name}: {total - guarded} unguarded CREATE TABLE")
    assert not offenders, "non-idempotent CREATE TABLE found: " + "; ".join(offenders)


def test_every_create_index_is_idempotent_and_no_concurrently():
    """
    Every CREATE INDEX must use IF NOT EXISTS, and none may use CONCURRENTLY —
    a CONCURRENTLY index cannot run inside the per-migration transaction Alembic
    wraps each revision in, so it would raise at upgrade time.
    """
    idx_offenders: list[str] = []
    concurrently: list[str] = []
    for path in _replayed_sql_files():
        text = _normalize_ws(path.read_text(encoding="utf-8"))
        total = len(re.findall(r"create (?:unique )?index ", text))
        guarded = len(re.findall(r"create (?:unique )?index if not exists ", text))
        if total != guarded:
            idx_offenders.append(f"{path.name}: {total - guarded} unguarded CREATE INDEX")
        if "concurrently" in text:
            concurrently.append(path.name)
    assert not idx_offenders, "non-idempotent CREATE INDEX found: " + "; ".join(idx_offenders)
    assert not concurrently, "CREATE INDEX CONCURRENTLY can't run in a txn: " + ", ".join(concurrently)


def test_lifespan_column_shims_are_idempotent():
    """
    The ad-hoc column additions the baseline appends (historically applied in
    main.py's lifespan) must each use ADD COLUMN IF NOT EXISTS.
    """
    mod = _load_baseline_module()
    shim = _normalize_ws(mod._LIFESPAN_COLUMN_SHIMS)
    total = len(re.findall(r"add column ", shim))
    guarded = len(re.findall(r"add column if not exists ", shim))
    assert total > 0, "expected the shim block to contain ADD COLUMN statements"
    assert total == guarded, f"{total - guarded} shim ADD COLUMN(s) missing IF NOT EXISTS"


# ── ORM-metadata / drift tests ────────────────────────────────────────────────
def test_orm_metadata_is_populated():
    """
    Importing app.db.models must populate Base.metadata — that's the target
    `--autogenerate` diffs against. If it's empty, autogenerate would think the
    whole schema was dropped and emit a catastrophic diff.
    """
    import app.db.models  # noqa: F401 — side effect: registers models
    from app.db.base import Base

    tables = set(Base.metadata.tables)
    # A representative spread across modules must be present.
    expected = {
        "datasources", "column_annotations", "table_annotations",
        "m3_table_embeddings", "chat_conversations", "chat_messages",
        "insights", "glossary_terms", "tenant_model_config",
    }
    missing = expected - tables
    assert not missing, f"ORM metadata missing expected tables: {sorted(missing)}"


# Tables created by a POST-BASELINE Alembic revision rather than by a replayed
# legacy .sql file. The baseline can only ever contain what existed when it was
# squashed, so it is not drift for these to be absent from it — `alembic upgrade
# head` runs the later revision and creates them. `database/migrations/` is
# frozen (see its README), so this is the only way a new table can arrive from
# here on, and this list will grow.
#
# The exclusion is NOT taken on trust: test_alembic_only_tables_are_really_created
# below asserts each name is genuinely created by some revision under
# alembic/versions/, so a typo or an ORM table nobody ever wrote a migration for
# still fails rather than hiding here.
_ALEMBIC_CREATED_TABLES = {
    # 0012_knowledge_graph_postgres — the Neo4j → Postgres discovery move.
    "kg_column_embeddings",
    "kg_relationship_candidates",
    # 0020_auth_sessions — server-side BFF login sessions (oversized-cookie fix).
    "auth_sessions",
    # 0019_orbhrm_value_grounding — value grounding + confirmed critic findings.
    # (Authored as 0014_ in parallel with auth_sessions off the same parent;
    # re-parented and renumbered on merge. See that revision's docstring.)
    "m3_code_lookup_sources",
    "m3_code_domains",
    "m3_known_mistakes",
    # 0022_m3_column_identity_index — independent M3-owned column vectors.
    "m3_column_embeddings",
    # 0024_query_rules — curated per-datasource/schema query rules.
    "m3_query_rules",
    # 0025_datasource_dialect — curated per-datasource SQL rules (the prompt's
    # business-semantics layer). Post-baseline by construction: it is new, and
    # the frozen .sql directory is read-only input.
    "datasource_dialects",
    # 0026_generic_code_lookups — row-level annotations on declared lookup tables.
    "m3_code_row_annotations",
}


def test_baseline_sql_covers_every_orm_table():
    """
    STRUCTURAL DRIFT GUARD: every table the ORM declares must have a
    `CREATE TABLE IF NOT EXISTS <name>` somewhere in the replayed baseline SQL,
    unless it is listed in _ALEMBIC_CREATED_TABLES (created by a later
    revision instead).

    A table present in the ORM but created by NEITHER the baseline NOR a later
    revision means a fresh `alembic upgrade head` would build a DB that's
    missing it — and the first `--autogenerate` would want to CREATE it.
    Catching that here (no DB needed) is exactly the baseline↔ORM drift check.
    """
    import app.db.models  # noqa: F401
    from app.db.base import Base

    all_sql = _normalize_ws(
        "\n".join(p.read_text(encoding="utf-8") for p in _replayed_sql_files())
    )

    orm_tables = set(Base.metadata.tables.keys()) - _ALEMBIC_CREATED_TABLES
    missing = sorted(
        name for name in orm_tables
        if f"create table if not exists {name} " not in all_sql
        and f"create table if not exists {name}(" not in all_sql
    )
    assert not missing, (
        "ORM tables created by neither the baseline SQL nor a later revision "
        f"(baseline↔ORM drift): {missing}. If one of these IS created by a "
        "post-baseline revision, add it to _ALEMBIC_CREATED_TABLES."
    )


def test_alembic_only_tables_are_really_created_by_a_revision():
    """
    The companion to the exclusion above: every name in _ALEMBIC_CREATED_TABLES
    must actually be created by some revision under alembic/versions/, and must
    still be declared by the ORM.

    Without this, _ALEMBIC_CREATED_TABLES would be a hole in the drift guard —
    any table added to it would stop being checked by ANYTHING, which is the
    exact failure mode the guard exists to prevent.
    """
    import app.db.models  # noqa: F401
    from app.db.base import Base

    revision_sql = _normalize_ws(
        "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted(_VERSIONS_DIR.glob("*.py"))
            if p.name != _BASELINE_FILE.name
        )
    )

    uncreated = sorted(
        name for name in _ALEMBIC_CREATED_TABLES
        if f"create table if not exists {name} " not in revision_sql
        and f"create table if not exists {name}(" not in revision_sql
    )
    assert not uncreated, (
        "Listed in _ALEMBIC_CREATED_TABLES but no revision creates them: "
        f"{uncreated}"
    )

    stale = sorted(_ALEMBIC_CREATED_TABLES - set(Base.metadata.tables.keys()))
    assert not stale, (
        "Listed in _ALEMBIC_CREATED_TABLES but no longer declared by the ORM — "
        f"remove them from the set: {stale}"
    )


def test_variance_finding_is_documented():
    """
    Pins the variance write-up in place. Two repeat-3 runs of identical code
    measured 75.86% and 68.97%, and three published conclusions did not survive
    replication. Anyone reading a scorecard needs that context, so the document
    must not be quietly deleted along with the results it explains.
    """
    doc = (_API_DIR / "eval" / "VARIANCE.md")
    assert doc.exists(), "eval/VARIANCE.md is missing"
    text_ = doc.read_text(encoding="utf8")
    assert "75.86" in text_ and "68.97" in text_, "the two conflicting runs must stay recorded"
    readme = (_API_DIR / "eval" / "README.md").read_text(encoding="utf8")
    assert "VARIANCE.md" in readme, "README must point at the variance finding"
