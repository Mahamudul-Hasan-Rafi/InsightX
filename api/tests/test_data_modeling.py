"""
tests/test_data_modeling.py
────────────────────────────
Integration tests (Tier 2 — needs a live PostgreSQL already migrated to
`0010_add_datasource_foreign_keys`) for the FK/soft-link work in
api/alembic/versions/0010_add_datasource_foreign_keys.py.

WHY THESE AREN'T IN THE STATIC test_alembic_migrations.py SUITE
────────────────────────────────────────────────────────────────
That file's checks are Tier-1: static/in-memory, no live server, per its own
docstring. These tests are Tier 2 on purpose — they exercise REAL foreign-key
enforcement (CASCADE / SET NULL) at the database level, which is Postgres
behavior no static check or SQLite substitute can reproduce.

ISOLATION FROM THE SHARED DEV DATABASE
────────────────────────────────────────
`DATABASE_URL` here is whatever `api/.env` configures — on this repo that is
the shared dev instance, not a disposable throwaway. Every test:
  1. runs inside ONE connection-level transaction, opened by the
     `db_session` fixture via `engine.connect()` + `conn.begin()`;
  2. never calls `session.commit()` — only `.flush()`, so writes are visible
     mid-test without ending the transaction (mirrors the app's own
     services-flush / router-commits convention);
  3. is rolled back unconditionally in the fixture's teardown, pass or fail.
Postgres enforces FK constraints on flush, inside an open transaction, not
just at commit — so this gives real CASCADE/SET NULL behavior with ZERO
permanent writes to the shared database, every run.

If DATABASE_URL can't be reached at all, the whole module is skipped rather
than erroring out a plain `pytest` run on a machine with no DB configured.

WHY THERE ARE NO `relationship()`/`.table` NAVIGATION ASSERTIONS
───────────────────────────────────────────────────────────────────
0010_add_datasource_foreign_keys.py's own docstring records a deliberate
decision NOT to add SQLAlchemy `relationship()`/`back_populates` attributes
(e.g. a `ColumnAnnotation.table` you could navigate to) — this app is 100%
async, and an un-eager-loaded `relationship()` risks a MissingGreenlet crash
the moment anything touches it outside an explicit `selectinload()`. So
these tests verify the soft-link FK COLUMN VALUES directly (fetch the
parent by id, compare) rather than object-graph navigation. If you're
comparing this file against MIGRATION_IMPLEMENTATION_GUIDE.md's original
`fetched_column.table.table_name` example, that mismatch is intentional,
not a mistake — see CLAUDE.local.md's note on why `relationship()` was
rejected for this app.

A REAL GOTCHA THIS FILE RAN INTO, WORTH KNOWING BEFORE ADDING MORE TESTS
──────────────────────────────────────────────────────────────────────────
Because there's no `relationship()` between Datasource and TableAnnotation
(see above), SQLAlchemy's unit-of-work has no dependency information telling
it a TableAnnotation insert must follow its Datasource insert — that ordering
guarantee comes from configured `relationship()` processors, not from the
bare `ForeignKey`/schema-level constraint alone. Adding both objects in one
`add_all([ds, table])` and flushing once is NOT safe here; it can attempt
the child insert before the parent's and raise a real
`ForeignKeyViolationError`. Every test below flushes the parent immediately
after adding it, before constructing anything that references its `.id` —
mirror that ordering in any new test that spans these tables.

RUN:   pytest tests/test_data_modeling.py -v
SKIP:  automatically, if DATABASE_URL can't be reached — see
       `_db_is_reachable()` below.
"""
from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_current_user
from app.db.models.annotation import ColumnAnnotation, TableAnnotation, TableRelationship
from app.db.models.datasource import Datasource
from app.db.models.insight import Insight
from app.db.models.nl_query import M3TableEmbedding, NLQueryExamples, NLQueryHistory
from app.db.session import engine, get_db
from app.main import fastapi_app

pytestmark = pytest.mark.asyncio


# ── Live-DB guard ─────────────────────────────────────────────────────────────
async def _db_is_reachable() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(select(1))
        return True
    except Exception:
        return False


# ── Fixtures ──────────────────────────────────────────────────────────────────
@pytest_asyncio.fixture
async def db_session():
    """
    One real AsyncSession bound to a connection-level transaction that is
    ALWAYS rolled back in teardown — see the module docstring's isolation
    section. Skips the test (not the whole run) if no DB is reachable.
    """
    if not await _db_is_reachable():
        pytest.skip("No live database reachable at DATABASE_URL — skipping Tier 2 integration test.")

    async with engine.connect() as conn:
        trans = await conn.begin()
        session = AsyncSession(bind=conn, expire_on_commit=False)
        try:
            yield session
        finally:
            # Each cleanup step is isolated: if a test left the connection in
            # an aborted-transaction state (e.g. an unhandled
            # IntegrityError), session.close() itself can raise — and would
            # otherwise skip the rollback() below it, leaking a poisoned
            # connection back to the pool that fails the NEXT test's
            # _db_is_reachable() check with an unrelated-looking error.
            try:
                await session.close()
            except Exception:
                pass
            try:
                await trans.rollback()
            except Exception:
                pass
            # app.db.session.engine is a module-level singleton, but
            # pytest-asyncio gives each test function its OWN fresh event
            # loop by default. A connection pooled here is bound to THIS
            # test's loop, which is about to close — the next test's
            # engine.connect() would otherwise fail with "RuntimeError:
            # Event loop is closed". Disposing the pool after every test
            # forces the next one to lazily open a brand new connection
            # under whatever loop is current then.
            try:
                await engine.dispose()
            except Exception:
                pass


@pytest_asyncio.fixture
async def client(db_session: AsyncSession):
    """
    httpx client bound to the real FastAPI app in-process (no network,
    no server process) — `app.main.fastapi_app`, not the Socket.IO-wrapped
    `app.main.app`, since only the former is a plain ASGI app FastAPI's own
    dependency-override machinery understands.

    Two dependencies are overridden for the lifetime of this fixture:
      - get_current_user -> a fake `insightx-admin` user, so every
        `require_role(...)`-guarded route (guards.py's `_checker` sub-depends
        on get_current_user and bypasses all role checks for that realm
        role) passes without needing a real Keycloak token — this
        deployment's KEYCLOAK_URL points at a real, reachable Keycloak, so
        dev-mode's hardcoded-user shortcut isn't available here.
      - get_db -> yields the SAME db_session as the fixture above, so
        assertions made directly against db_session see exactly what the
        HTTP call wrote, inside the same rolled-back transaction.
    """
    fake_user = {
        "id": "test-user", "tenant_id": "test-tenant", "email": "test@example.com",
        "roles": ["insightx-admin"], "client_roles": [], "name": "Test User", "username": "test",
    }

    async def _override_get_db():
        yield db_session

    fastapi_app.dependency_overrides[get_current_user] = lambda: fake_user
    fastapi_app.dependency_overrides[get_db] = _override_get_db
    try:
        transport = ASGITransport(app=fastapi_app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            yield ac
    finally:
        fastapi_app.dependency_overrides.pop(get_current_user, None)
        fastapi_app.dependency_overrides.pop(get_db, None)


def _make_datasource(tenant_id: str = "test-tenant") -> Datasource:
    """A minimal, never-actually-connected-to Datasource row for these tests."""
    return Datasource(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        name=f"test_ds_{uuid.uuid4().hex[:8]}",
        engine="postgresql",
        host="localhost",
        port=5432,
        database_name="test_db",
        auth_method="password",
        encrypted_credentials="dummy:dummy:dummy",  # never decrypted by these tests
        default_schema="public",
    )


# ── Soft table_annotation_id link ────────────────────────────────────────────
async def test_column_annotation_soft_link_to_table_annotation(db_session: AsyncSession):
    """
    ColumnAnnotation.table_annotation_id points at its sibling
    TableAnnotation row when one exists for the same
    (datasource_id, schema_name, table_name) — the soft link this migration
    adds, populated at write time (put_table_annotations() /
    reconcile_deviations()), not enforced by a NOT NULL constraint.
    """
    ds = _make_datasource()
    db_session.add(ds)
    await db_session.flush()  # ds must exist before table_annotations FKs to it

    table = TableAnnotation(
        id=uuid.uuid4(), datasource_id=ds.id, tenant_id=ds.tenant_id,
        schema_name="public", table_name="users",
    )
    db_session.add(table)
    await db_session.flush()

    column = ColumnAnnotation(
        id=uuid.uuid4(), datasource_id=ds.id, tenant_id=ds.tenant_id,
        schema_name="public", table_name="users", column_name="id",
        table_annotation_id=table.id,
    )
    db_session.add(column)
    await db_session.flush()

    fetched = await db_session.get(ColumnAnnotation, column.id)
    assert fetched is not None
    assert fetched.table_annotation_id == table.id

    parent = await db_session.get(TableAnnotation, fetched.table_annotation_id)
    assert parent is not None
    assert parent.table_name == "users"
    assert parent.datasource_id == ds.id


async def test_column_annotation_soft_link_is_nullable_when_no_parent_exists(db_session: AsyncSession):
    """
    The soft link must NOT be required. put_table_annotations() legitimately
    creates a ColumnAnnotation with no sibling TableAnnotation row (a table
    saved with column annotations but no table-level description yet) — this
    is exactly the case a NOT NULL design (the rejected part of the original
    draft) would have broken. See 0010_add_datasource_foreign_keys.py's
    docstring for the full reasoning.
    """
    ds = _make_datasource()
    db_session.add(ds)
    await db_session.flush()

    column = ColumnAnnotation(
        id=uuid.uuid4(), datasource_id=ds.id, tenant_id=ds.tenant_id,
        schema_name="public", table_name="orphan_table", column_name="id",
        table_annotation_id=None,
    )
    db_session.add(column)
    await db_session.flush()  # must NOT raise a NOT NULL violation

    fetched = await db_session.get(ColumnAnnotation, column.id)
    assert fetched is not None
    assert fetched.table_annotation_id is None


# ── CASCADE delete (the 4 tables that die with their datasource) ─────────────
async def test_cascade_delete_datasource_cascades_annotations(db_session: AsyncSession):
    """
    Deleting a Datasource CASCADE-deletes its table_annotations,
    column_annotations, table_relationships and m3_table_embeddings rows —
    enforced at the DB level by the FKs this migration added (application
    code already did this manually too, via delete_datasource_annotations();
    this test is about the DB-level guarantee, not the app-level one).
    """
    ds = _make_datasource()
    db_session.add(ds)
    await db_session.flush()  # ds must exist before table_annotations FKs to it

    table = TableAnnotation(
        id=uuid.uuid4(), datasource_id=ds.id, tenant_id=ds.tenant_id,
        schema_name="public", table_name="users",
    )
    db_session.add(table)
    await db_session.flush()

    column = ColumnAnnotation(
        id=uuid.uuid4(), datasource_id=ds.id, tenant_id=ds.tenant_id,
        schema_name="public", table_name="users", column_name="id",
        table_annotation_id=table.id,
    )
    rel = TableRelationship(
        id=uuid.uuid4(), datasource_id=ds.id, tenant_id=ds.tenant_id,
        schema_name="public", from_table="users", from_column="id",
        to_table="orders", to_column="user_id", relationship_type="one-to-one",
        is_discovered=False, from_table_annotation_id=table.id,
    )
    db_session.add_all([column, rel])
    await db_session.flush()

    # M3TableEmbedding.embedding is mapped as Text at the ORM level, but the
    # real Postgres column is `vector` — the app itself never constructs
    # this model directly (see its own docstring: "We never read it back
    # through the ORM... all similarity queries go through raw SQL"); every
    # real write goes through text() with an explicit CAST(... AS vector),
    # exactly like context_builder.py's upserts. Match that here rather
    # than the ORM constructor, which would send a plain VARCHAR and fail
    # with a DatatypeMismatchError.
    embedding_id = uuid.uuid4()
    await db_session.execute(
        text("""
            INSERT INTO m3_table_embeddings
                (id, datasource_id, tenant_id, schema_name, table_name,
                 embedded_text, embedding, table_annotation_id)
            VALUES
                (:id, :ds_id, :tid, :schema, :tname, :etext,
                 CAST(:vec AS vector), :table_annotation_id)
        """),
        {
            "id": embedding_id, "ds_id": ds.id, "tid": ds.tenant_id,
            "schema": "public", "tname": "users", "etext": "users table",
            # m3_table_embeddings.embedding is a FIXED vector(1024) column —
            # a shorter literal raises "expected 1024 dimensions, not N".
            "vec": "[" + ",".join(["0.0"] * 1024) + "]",
            "table_annotation_id": table.id,
        },
    )
    await db_session.flush()

    await db_session.delete(ds)
    await db_session.flush()

    # Checked via plain `select(Model.id)...`, deliberately NOT
    # `session.get(Model, id)`: the DB CASCADE (a real FK, no ORM
    # relationship()) deletes these rows underneath the session, but
    # `.get()` on an identity-mapped object it still holds in memory either
    # returns the stale cached instance or (once expired) tries to REFRESH
    # that exact row and raises ObjectDeletedError/MissingGreenlet instead
    # of a clean None — neither of which is what this test wants to assert.
    # A fresh SELECT sidesteps the identity map entirely. Selecting only
    # `.id` (not the whole entity) also avoids ever reading
    # m3_table_embeddings.embedding back through the ORM, which the model's
    # own docstring says to never do (Text-mapped vs. the real `vector`
    # column type — asyncpg has no codec for it here).
    async def _still_exists(model, row_id) -> bool:
        result = await db_session.execute(select(model.id).where(model.id == row_id))
        return result.scalar_one_or_none() is not None

    assert not await _still_exists(TableAnnotation, table.id)
    assert not await _still_exists(ColumnAnnotation, column.id)
    assert not await _still_exists(TableRelationship, rel.id)
    assert not await _still_exists(M3TableEmbedding, embedding_id)


# ── SET NULL delete (the 3 tables meant to survive their datasource) ─────────
async def test_set_null_delete_preserves_history_and_insights(db_session: AsyncSession):
    """
    Deleting a Datasource must NOT delete nl_query_history / nl_query_examples
    / insights rows — only null out their datasource_id (ON DELETE SET NULL),
    preserving the audit trail, curated examples, and saved report. This is
    the non-destructive behavior deliberately chosen over CASCADE for this
    group, and the reason those three columns had to be relaxed from
    NOT NULL as part of the same migration (a SET NULL FK on a NOT NULL
    column fails the first real delete instead of at migration time).
    """
    ds = _make_datasource()
    db_session.add(ds)
    await db_session.flush()

    history = NLQueryHistory(
        id=uuid.uuid4(), datasource_id=ds.id, tenant_id=ds.tenant_id,
        user_id="test-user", schema_name="public", question="how many users?",
    )
    example = NLQueryExamples(
        id=uuid.uuid4(), datasource_id=ds.id, tenant_id=ds.tenant_id,
        schema_name="public", question="how many users?",
        example_sql="SELECT COUNT(*) FROM users",
    )
    insight = Insight(
        id=uuid.uuid4(), tenant_id=ds.tenant_id, user_id="test-user",
        title="Test Report", datasource_id=ds.id,
        pdf_object_key="test/key.pdf", pdf_filename="report.pdf", pdf_size_bytes=1,
    )
    db_session.add_all([history, example, insight])
    await db_session.flush()

    await db_session.delete(ds)
    await db_session.flush()

    # Read back as plain column values (.mappings()), NOT hydrated ORM
    # entities — this sidesteps the identity map entirely. `history`/
    # `example`/`insight` are still held as ORM objects in this session
    # from the inserts above; any attempt to re-materialize an entity for
    # the same primary key runs into the SAME expired-attribute lazy-reload
    # path that isn't reliably awaited here (MissingGreenlet), regardless
    # of whether it's triggered via session.get() or via a select(Model)
    # that resolves back onto the identity-mapped instance. Selecting bare
    # columns never touches an ORM instance at all, so there's nothing to
    # expire/reload.
    history_row = (
        await db_session.execute(
            select(NLQueryHistory.datasource_id).where(NLQueryHistory.id == history.id)
        )
    ).mappings().one()
    example_row = (
        await db_session.execute(
            select(NLQueryExamples.datasource_id).where(NLQueryExamples.id == example.id)
        )
    ).mappings().one()
    insight_row = (
        await db_session.execute(
            select(Insight.datasource_id, Insight.title, Insight.pdf_object_key)
            .where(Insight.id == insight.id)
        )
    ).mappings().one()

    assert history_row["datasource_id"] is None
    assert example_row["datasource_id"] is None
    assert insight_row["datasource_id"] is None
    # The report content itself must survive untouched — only the dead
    # pointer is cleared.
    assert insight_row["title"] == "Test Report"
    assert insight_row["pdf_object_key"] == "test/key.pdf"


# ── Real HTTP-layer cascade ───────────────────────────────────────────────────
async def test_delete_datasource_via_api_cascades(client: AsyncClient, db_session: AsyncSession):
    """
    End-to-end through the actual HTTP layer: save annotations via the real
    PUT /api/v1/annotations/{ds_id}/{schema}/{table} endpoint, then
    DELETE /api/v1/datasources/{id}, and confirm the annotation is gone.

    The datasource row is inserted directly via the ORM rather than through
    POST /api/v1/datasources, so this test never triggers that endpoint's
    Keycloak role-provisioning background task against this deployment's
    real, reachable Keycloak instance — annotation-save and datasource-delete
    don't touch Keycloak at all (see keycloak_roles.py).

    The annotation save also schedules a background re-embed task
    (index_single_table). It runs against a DIFFERENT pooled connection than
    this test's transaction, so — under Postgres's default READ COMMITTED
    isolation — it cannot see this test's still-uncommitted datasource/table
    rows; it finds nothing to embed, takes its own early-return path, and
    never calls out to Ollama. No network call, no flakiness, nothing to
    mock.
    """
    ds = _make_datasource()
    db_session.add(ds)
    await db_session.flush()
    ds_id = str(ds.id)

    put_resp = await client.put(
        f"/api/v1/annotations/{ds_id}/public/users",
        json={
            "description": "Application users",
            "annotations": [
                {
                    "column_name": "id",
                    "annotation": "Primary key",
                    "pii_flag": False,
                    "sensitivity_tag": None,
                },
            ],
        },
    )
    assert put_resp.status_code == 200, put_resp.text

    del_resp = await client.delete(f"/api/v1/datasources/{ds_id}")
    assert del_resp.status_code == 204, del_resp.text

    remaining = (
        await db_session.execute(
            select(TableAnnotation).where(TableAnnotation.datasource_id == ds.id)
        )
    ).scalar_one_or_none()
    assert remaining is None
