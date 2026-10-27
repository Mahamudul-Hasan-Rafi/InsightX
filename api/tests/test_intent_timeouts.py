"""Per-stage budgets reach HTTP clients without leaking provider-specific options."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core import llm_factory
from app.core.config import Settings, settings
from app.modules.model_config import service as model_config
from app.modules.nl_query.intent import classifier as clf
from app.modules.nl_query.intent.clarification import clarification_text
from test_intent_classifier_policy import fakes, reply, run


def test_default_budgets_allow_local_and_cloud_latency_headroom():
    assert Settings.model_fields["intent_timeout_seconds"].default == 30.0
    assert Settings.model_fields["intent_verifier_timeout_seconds"].default == 60.0
    assert Settings.model_fields["conversational_gate_timeout_seconds"].default == 8.0


@pytest.mark.parametrize("provider, cloud, prefer_local, native", [
    ("openrouter", True, False, "cloud"),
    ("openrouter", True, True, "local"),
    ("openrouter", False, False, "local"),
    ("ollama", False, False, "local"),
])
def test_client_timeout_follows_the_resolved_provider(monkeypatch, provider, cloud, prefer_local, native):
    cfg = SimpleNamespace(provider_narrative=provider, use_cloud=cloud,
                          openrouter_narrative_model="cloud-verifier", ollama_narrative_model="local-model")
    monkeypatch.setattr(model_config, "get_effective_config", AsyncMock(return_value=cfg))
    monkeypatch.setattr(llm_factory, "_build_openrouter_chat", lambda **kw: kw["extra_kwargs"])
    monkeypatch.setattr(llm_factory, "_build_ollama_chat", lambda **kw: kw["extra_kwargs"])
    extra = {"client_kwargs": {"headers": {"X-Test": "kept"}}} if native == "local" else {}
    options = asyncio.run(llm_factory.get_chat(
        purpose="narrative", tenant_id="test", db=None, prefer_local=prefer_local,
        timeout_seconds=60.0, extra_kwargs=extra,
    ))
    if native == "cloud":
        assert options["timeout"] == 60.0
        assert "client_kwargs" not in options
    else:
        assert options["client_kwargs"] == {"headers": {"X-Test": "kept"}, "timeout": 60.0}
        assert "timeout" not in options
        assert extra["client_kwargs"] == {"headers": {"X-Test": "kept"}}


def test_no_timeout_override_preserves_existing_factory_defaults(monkeypatch):
    cfg = SimpleNamespace(provider_narrative="ollama", use_cloud=False, ollama_narrative_model="local-model")
    monkeypatch.setattr(model_config, "get_effective_config", AsyncMock(return_value=cfg))
    monkeypatch.setattr(llm_factory, "_build_ollama_chat", lambda **kw: kw["extra_kwargs"])
    options = asyncio.run(llm_factory.get_chat(purpose="narrative", tenant_id="test", db=None))
    assert "timeout" not in options and "client_kwargs" not in options


def test_classifier_stages_use_their_configured_client_and_invocation_budgets(monkeypatch):
    monkeypatch.setattr(settings, "intent_timeout_seconds", 31.0)
    monkeypatch.setattr(settings, "intent_verifier_timeout_seconds", 62.0)
    budgets = {}
    invoke = clf.invoke_model

    async def recorded(model, messages, **kw):
        budgets[kw["stage"]] = kw["timeout"]
        return await invoke(model, messages, **kw)

    monkeypatch.setattr(clf, "invoke_model", recorded)
    factory, light, verifier, requests = fakes([TimeoutError()], [reply()])
    decision = run(factory)
    assert decision.source == "verifier"
    assert budgets["lightweight"] == 31.0
    assert 0 < budgets["verifier"] <= 62.0
    assert requests[0]["timeout_seconds"] == 31.0
    assert requests[-1]["timeout_seconds"] == 62.0


def test_double_timeout_reports_processing_failure_without_guessing_a_query(monkeypatch):
    monkeypatch.setattr(settings, "intent_timeout_seconds", 0.01)
    monkeypatch.setattr(settings, "intent_verifier_timeout_seconds", 0.01)
    factory, *_ = fakes(["SLOW"], ["SLOW"])
    decision = run(factory)
    assert decision.contract.route == "clarification_required"
    assert decision.lightweight.validation == decision.verifier.validation == "timeout"
    text = clarification_text(None, decision.clarification_reason)
    assert "Please try again" in text
    assert "rephrase" not in text and "which measure" not in text


def test_verifier_repair_retry_uses_only_remaining_time(monkeypatch):
    monkeypatch.setattr(settings, "intent_verifier_timeout_seconds", 2.0)
    budgets = []
    invoke = clf.invoke_model

    async def recorded(model, messages, **kw):
        if kw["stage"] == "verifier":
            budgets.append(kw["timeout"])
            if kw["attempt"] == 1:
                await asyncio.sleep(0.02)
        return await invoke(model, messages, **kw)

    monkeypatch.setattr(clf, "invoke_model", recorded)
    factory, _light, verifier, _requests = fakes([TimeoutError()], ["", reply()])
    decision = run(factory)
    assert decision.source == "verifier" and decision.verifier.validation == "retried_valid"
    assert len(verifier.calls) == len(budgets) == 2
    assert 0 < budgets[1] < budgets[0] <= 2.0
