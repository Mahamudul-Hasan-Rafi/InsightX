"""Per-stage model choices (Settings modal "Pipeline stages", migration 0032).

Offline: the factory's builders, the settings service and the database are
replaced by fakes, so these tests pin the precedence rule and the "nothing
chosen = nothing changes" guarantee without a model or a database.
"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core import llm_factory
from app.core import llm_stages
from app.core.config import settings
from app.modules.model_config import service
from app.modules.model_config.schemas import ModelConfigUpsert, StageModelChoice

API = Path(__file__).resolve().parents[1]
EXPECTED_STAGES = ["intent_classifier", "intent_verifier", "conversational_gate", "question_resolver",
                   "table_reranker", "query_planner", "semantic_critic"]


def cfg(**kw):
    """A tenant config with cloud on and every slot on OpenRouter."""
    base = dict(
        tenant_id="t1", ollama_base_url="http://ollama:11434", use_cloud=True,
        openrouter_encrypted_api_key="iv:tag:ct", openrouter_endpoint=None,
        provider_sql="openrouter", provider_narrative="openrouter", provider_annotation="openrouter",
        provider_embed="ollama",
        ollama_sql_model="qwen3-coder:30b", ollama_narrative_model="llama3.1:8b",
        ollama_annotation_model="llama3.1:8b", ollama_embed_model="snowflake-arctic-embed2:latest",
        openrouter_sql_model="openai/gpt-oss-120b", openrouter_narrative_model="openai/gpt-oss-120b",
        openrouter_annotation_model="openai/gpt-oss-120b", openrouter_embed_model=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


# ── Registry ────────────────────────────────────────────────────────────────

def test_the_seven_agreed_stages_in_order():
    assert [s.id for s in llm_stages.STAGES] == EXPECTED_STAGES


def test_every_stage_is_wired_at_a_call_site_and_nothing_else_is():
    """A stage listed in the modal must change a real call; a call tagged with
    an unknown stage would silently never be configurable."""
    used = set()
    for path in (API / "app").rglob("*.py"):
        if path.name in ("llm_factory.py", "llm_stages.py"):
            continue
        used |= set(re.findall(r'model_stage="([a-z_]+)"', path.read_text(encoding="utf-8")))
    assert used == set(EXPECTED_STAGES)


@pytest.mark.parametrize("stage_id,purpose,setting,value,expected", [
    # A stage with its own .env model: that model, on the borrowed slot's provider.
    ("intent_classifier", "narrative", "intent_model", "google/gemini-2.5-flash",
     {"provider": "openrouter", "model": "google/gemini-2.5-flash", "source": "server_setting"}),
    ("semantic_critic", "sql", "semantic_critic_model_override", "openai/gpt-oss-120b",
     {"provider": "openrouter", "model": "openai/gpt-oss-120b", "source": "server_setting"}),
    # A stage without one: the slot's own model.
    ("table_reranker", "sql", None, None,
     {"provider": "openrouter", "model": "openai/gpt-oss-120b", "source": "slot", "follows": "sql"}),
    ("intent_verifier", "narrative", None, None,
     {"provider": "openrouter", "model": "openai/gpt-oss-120b", "source": "slot", "follows": "narrative"}),
])
def test_default_describes_what_the_stage_did_before(monkeypatch, stage_id, purpose, setting, value, expected):
    if setting:
        monkeypatch.setattr(settings, setting, value)
    out = llm_stages.default_for(llm_stages.get_stage(stage_id), cfg())
    assert {k: out[k] for k in expected} == expected
    assert out["follows"] == purpose


def test_default_respects_cloud_off_and_local_pinning(monkeypatch):
    stage = llm_stages.get_stage("table_reranker")
    assert llm_stages.default_for(stage, cfg(use_cloud=False))["model"] == "qwen3-coder:30b"
    monkeypatch.setattr(settings, "conversational_gate_prefer_local", True)
    monkeypatch.setattr(settings, "conversational_gate_model", "granite4.1:3b")
    gate = llm_stages.default_for(llm_stages.get_stage("conversational_gate"), cfg())
    assert gate["provider"] == "ollama" and gate["model"] == "granite4.1:3b"


# ── Factory precedence ──────────────────────────────────────────────────────

@pytest.fixture
def factory(monkeypatch):
    """Capture what get_chat would build, for a given tenant config and stage pick."""
    state = {"cfg": cfg(), "pick": None, "built": None}

    async def effective(*, tenant_id, db):
        return state["cfg"]

    async def pick_for(*, stage_id, cfg, tenant_id, db):
        state["asked"] = stage_id
        return state["pick"]

    def build(kind):
        def _b(**kw):
            state["built"] = (kind, kw.get("model_override"), dict(kw["extra_kwargs"]))
            return SimpleNamespace(kind=kind)
        return _b

    monkeypatch.setattr(service, "get_effective_config", effective)
    monkeypatch.setattr(service, "stage_pick_for", pick_for)
    monkeypatch.setattr(llm_factory, "_build_openrouter_chat", build("openrouter"))
    monkeypatch.setattr(llm_factory, "_build_ollama_chat", build("ollama"))
    return state


async def _call(**kw):
    return await llm_factory.get_chat(purpose=kw.pop("purpose", "narrative"), tenant_id="t1", db=None, **kw)


@pytest.mark.asyncio
async def test_no_stage_argument_is_byte_for_byte_the_old_path(factory):
    await _call(model_override="google/gemini-2.5-flash")
    assert factory["built"][:2] == ("openrouter", "google/gemini-2.5-flash")
    assert "asked" not in factory               # no stage lookup at all


@pytest.mark.asyncio
async def test_a_stage_with_nothing_chosen_keeps_its_default(factory):
    await _call(model_stage="intent_classifier", model_override="google/gemini-2.5-flash",
                prefer_local=False)
    assert factory["asked"] == "intent_classifier"
    assert factory["built"][:2] == ("openrouter", "google/gemini-2.5-flash")


@pytest.mark.asyncio
async def test_a_local_choice_wins_over_a_cloud_slot_and_the_env_override(factory):
    factory["pick"] = {"provider": "ollama", "model": "granite4.1:3b"}
    await _call(model_stage="intent_classifier", model_override="google/gemini-2.5-flash")
    assert factory["built"][:2] == ("ollama", "granite4.1:3b")


@pytest.mark.asyncio
async def test_a_cloud_choice_wins_over_local_pinning_and_drops_ollama_options(factory):
    factory["pick"] = {"provider": "openrouter", "model": "qwen/qwen3-30b-a3b-instruct-2507"}
    await _call(model_stage="conversational_gate", prefer_local=True, model_override="granite4.1:3b",
                extra_kwargs={"keep_alive": "30m", "num_ctx": 4096, "max_retries": 0})
    kind, model, extra = factory["built"]
    assert (kind, model) == ("openrouter", "qwen/qwen3-30b-a3b-instruct-2507")
    assert "keep_alive" not in extra and "num_ctx" not in extra
    assert extra["max_retries"] == 0                 # the caller's other options survive


@pytest.mark.asyncio
async def test_the_trace_metadata_names_the_stage_and_where_the_model_came_from(factory):
    factory["pick"] = {"provider": "ollama", "model": "granite4.1:3b"}
    await _call(model_stage="table_reranker", purpose="sql")
    meta = factory["built"][2]["metadata"]
    assert meta["insightx_model_stage"] == "table_reranker"
    assert meta["insightx_model_source"] == "stage_setting"
    assert meta["insightx_model"] == "granite4.1:3b"


# ── Which stored choices are usable ─────────────────────────────────────────

@pytest.mark.parametrize("choice,config,usable", [
    ({"provider": "ollama", "model": "granite4.1:3b"}, cfg(use_cloud=False), True),
    ({"provider": "openrouter", "model": "a/b"}, cfg(), True),
    ({"provider": "openrouter", "model": "a/b"}, cfg(use_cloud=False), False),   # cloud turned off
    ({"provider": "openrouter", "model": "a/b"}, cfg(openrouter_encrypted_api_key=None), False),
    (None, cfg(), False),
])
def test_usable_stage_pick(choice, config, usable):
    assert (service.usable_stage_pick(choice, config) is not None) is usable


class Rows:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class StageDB:
    """Serves the to_jsonb read, the column probe and the UPDATE."""

    def __init__(self, stored, column=True):
        self.stored, self.column, self.updates = stored, column, []

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        if "to_jsonb(t) -> 'stage_models'" in sql:
            return Rows(self.stored if self.column else None)
        if "information_schema.columns" in sql:
            return Rows(1 if self.column else None)
        if sql.startswith("UPDATE tenant_model_config SET stage_models"):
            self.updates.append(params)
            return Rows(None)
        raise AssertionError(sql)

    def begin_nested(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def sp():
            yield
        return sp()


@pytest.mark.asyncio
async def test_load_keeps_only_well_formed_choices_for_known_stages():
    db = StageDB({"semantic_critic": {"provider": "ollama", "model": " qwen3:32b "},
                  "not_a_stage": {"provider": "ollama", "model": "x"},
                  "table_reranker": {"provider": "anthropic", "model": "x"},
                  "query_planner": {"provider": "ollama", "model": ""}})
    choices, available = await service.load_stage_models(tenant_id="t1", db=db)
    assert choices == {"semantic_critic": {"provider": "ollama", "model": "qwen3:32b"}}
    assert available is True


@pytest.mark.asyncio
async def test_a_database_without_0032_reads_as_no_choices_never_an_error():
    choices, available = await service.load_stage_models(tenant_id="t1", db=StageDB(None, column=False))
    assert choices == {} and available is False


# ── Saving ──────────────────────────────────────────────────────────────────

async def _apply(stage_models, *, stored=None, row=None):
    db = StageDB(stored or {})
    await service._apply_stage_models(ModelConfigUpsert(stage_models=stage_models), row or cfg(),
                                      tenant_id="t1", db=db)
    return db


@pytest.mark.asyncio
async def test_saving_a_choice_and_resetting_another():
    import json
    db = await _apply({"semantic_critic": {"provider": "openrouter", "model": "qwen/qwen3-32b"},
                       "table_reranker": None},
                      stored={"table_reranker": {"provider": "ollama", "model": "qwen3:8b"}})
    [update] = db.updates
    assert json.loads(update["v"]) == {"semantic_critic": {"provider": "openrouter", "model": "qwen/qwen3-32b"}}


@pytest.mark.asyncio
async def test_nothing_changed_writes_nothing():
    """So a database without 0032 can still save every other setting."""
    db = await _apply(None, stored={"table_reranker": {"provider": "ollama", "model": "qwen3:8b"}})
    assert db.updates == []


@pytest.mark.asyncio
@pytest.mark.parametrize("payload,row,message", [
    ({"no_such_stage": {"provider": "ollama", "model": "x"}}, cfg(), "Unknown pipeline stage"),
    ({"semantic_critic": {"provider": "openrouter", "model": "a/b"}}, cfg(use_cloud=False), "turn on cloud"),
    ({"semantic_critic": {"provider": "openrouter", "model": "a/b"}},
     cfg(openrouter_encrypted_api_key=None), "API key"),
    ({"semantic_critic": {"provider": "openrouter", "model": "qwen3:8b"}}, cfg(), "local Ollama tag"),
])
async def test_invalid_choices_are_refused(payload, row, message):
    with pytest.raises(ValueError, match=message):
        await _apply(payload, row=row)


@pytest.mark.asyncio
async def test_turning_cloud_off_drops_cloud_choices_and_keeps_local_ones():
    import json
    db = await _apply(None, row=cfg(use_cloud=False), stored={
        "semantic_critic": {"provider": "openrouter", "model": "a/b"},
        "table_reranker": {"provider": "ollama", "model": "qwen3:8b"}})
    assert json.loads(db.updates[0]["v"]) == {"table_reranker": {"provider": "ollama", "model": "qwen3:8b"}}


@pytest.mark.asyncio
async def test_a_failed_write_explains_the_missing_migration():
    from sqlalchemy.exc import ProgrammingError

    class NoColumn(StageDB):
        async def execute(self, stmt, params=None):
            if str(stmt).startswith("UPDATE"):
                raise ProgrammingError("UPDATE", {}, Exception("column stage_models does not exist"))
            return await super().execute(stmt, params)

    with pytest.raises(ValueError, match="migration 0032"):
        await service._apply_stage_models(
            ModelConfigUpsert(stage_models={"table_reranker": {"provider": "ollama", "model": "qwen3:8b"}}),
            cfg(), tenant_id="t1", db=NoColumn({}))


def test_choice_validation():
    with pytest.raises(ValueError):
        StageModelChoice(provider="ollama", model="   ")
    with pytest.raises(ValueError):
        StageModelChoice(provider="anthropic", model="x")       # type: ignore[arg-type]
    assert StageModelChoice(provider="ollama", model=" qwen3:8b ").model == "qwen3:8b"


# ── Response and schema ─────────────────────────────────────────────────────

def test_response_lists_every_stage_with_its_default():
    from datetime import datetime
    row = cfg(updated_at=datetime(2026, 11, 1), monthly_budget_usd=None)
    out = service._to_response(row, stage_models={"table_reranker": {"provider": "ollama", "model": "qwen3:8b"}},
                               stage_models_available=True)
    assert [s.id for s in out.stages] == EXPECTED_STAGES
    assert out.stage_models["table_reranker"].model == "qwen3:8b"
    reranker = next(s for s in out.stages if s.id == "table_reranker")
    assert reranker.default.follows_label == "SQL generation"


def test_column_is_unmapped_and_guarded_and_0032_follows_0031():
    from app.db.models.model_config import TenantModelConfig
    assert "stage_models" not in TenantModelConfig.__table__.columns
    env = (API / "alembic" / "env.py").read_text(encoding="utf-8")
    assert '("tenant_model_config", "stage_models")' in env
    mig = (API / "alembic" / "versions" / "0032_stage_models.py").read_text(encoding="utf-8")
    assert 'down_revision: Union[str, None] = "0031_feedback_review"' in mig
    assert "ADD COLUMN IF NOT EXISTS stage_models JSONB NOT NULL DEFAULT '{}'::jsonb" in mig
