"""Model bootstrap races preserve earlier writes in the caller's transaction.

Use the real AsyncSession/savepoint implementation in an in-memory metadata DB.
The injected empty first read models another request winning the seed race;
the unique constraint still raises a real IntegrityError. No target SQL or
provider calls occur, and all bootstrap settings contain synthetic values.
"""
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import String, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.config import settings
from app.db.models.model_config import TenantModelConfig
from app.modules.model_config.service import get_effective_config


class JournalBase(DeclarativeBase):
    pass


class EarlierWrite(JournalBase):
    __tablename__ = "earlier_request_write"
    id: Mapped[str] = mapped_column(String, primary_key=True)


@pytest_asyncio.fixture
async def bootstrap_db(monkeypatch):
    for name, value in {
        "ollama_base_url": "http://provider.example.invalid",
        "ollama_sql_model": "synthetic-sql",
        "ollama_narrative_model": "synthetic-narrative",
        "ollama_annotation_model": "synthetic-annotation",
        "ollama_embed_model": "synthetic-embed",
    }.items():
        monkeypatch.setattr(settings, name, value)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(TenantModelConfig.__table__.create)
        await conn.run_sync(JournalBase.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as db:
        yield db
    await engine.dispose()


@pytest.mark.asyncio
async def test_new_seed_preserves_earlier_request_write(bootstrap_db):
    db = bootstrap_db
    db.add(EarlierWrite(id="pending-before-bootstrap"))
    row = await get_effective_config(tenant_id="test-tenant", db=db)
    assert row.ollama_sql_model == "synthetic-sql"
    await db.commit()
    assert (await db.execute(select(EarlierWrite.id))).scalar_one() == "pending-before-bootstrap"
    assert (await db.execute(select(TenantModelConfig.tenant_id))).scalar_one() == "test-tenant"


@pytest.mark.asyncio
async def test_unique_collision_recovers_winner_without_outer_rollback(bootstrap_db):
    db = bootstrap_db
    winner = await get_effective_config(tenant_id="test-tenant", db=db)
    winner.ollama_sql_model = "winning-request-model"
    await db.commit()
    db.add(EarlierWrite(id="must-survive-collision"))
    real_execute = db.execute
    first_read = True

    async def race_read(statement, *args, **kwargs):
        nonlocal first_read
        if first_read:
            first_read = False
            # A real empty result models the initial pre-collision observation.
            return await real_execute(select(TenantModelConfig).where(
                TenantModelConfig.tenant_id == "not-present"), *args, **kwargs)
        return await real_execute(statement, *args, **kwargs)

    with patch.object(db, "execute", side_effect=race_read), patch.object(
        db, "rollback", side_effect=AssertionError("outer rollback discards request writes")
    ):
        recovered = await get_effective_config(tenant_id="test-tenant", db=db)
        assert recovered.ollama_sql_model == "winning-request-model"
        assert recovered.id == winner.id
        assert (await db.execute(text("SELECT 1"))).scalar_one() == 1
        assert (await db.execute(select(EarlierWrite.id))).scalar_one() == "must-survive-collision"
        await db.commit()
    assert (await db.execute(select(EarlierWrite.id))).scalar_one() == "must-survive-collision"


@pytest.mark.asyncio
async def test_unrelated_integrity_failure_rethrows_without_outer_rollback(bootstrap_db, monkeypatch):
    db = bootstrap_db
    db.add(EarlierWrite(id="must-survive-invalid-seed"))
    monkeypatch.setattr(settings, "ollama_sql_model", None)
    with patch.object(db, "rollback", side_effect=AssertionError("outer rollback is forbidden")):
        with pytest.raises(IntegrityError):
            await get_effective_config(tenant_id="test-tenant", db=db)
        assert (await db.execute(select(EarlierWrite.id))).scalar_one() == "must-survive-invalid-seed"
        assert (await db.execute(select(TenantModelConfig))).scalar_one_or_none() is None
        await db.commit()
