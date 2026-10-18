"""
tests/test_single_flight.py
───────────────────────────
Part 8 (2026-10-18): one pipeline run per conversation at a time.

Observed in production logs: a critic "pass" and the PREVIOUS turn's SQL
executing before the current turn's regenerated SQL existed — two runs for one
conversation interleaving, because send_message overwrote the running task.
These tests drive the real send_message handler with the database, ownership
and pipeline seams stubbed. No database, no LLM.
"""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.modules.chat import socket_handlers as sh

CONV = str(uuid.uuid4())


class _FakeSio:
    """Captures the handlers register_handlers attaches, and every emit."""

    def __init__(self):
        self.handlers, self.emits = {}, []

    def event(self, fn):
        self.handlers[fn.__name__] = fn
        return fn

    def on(self, name):
        def deco(fn):
            self.handlers[name] = fn
            return fn
        return deco

    async def get_session(self, sid):
        return {"user": {"tenant_id": "t", "id": "u", "roles": [], "client_roles": []}, "ip_address": None}

    async def emit(self, name, data, room=None):
        self.emits.append((name, data))

    async def save_session(self, sid, session):
        return None


class _FakeDb:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, _model, _id):
        # A yield point, exactly where the real handler awaits the database.
        await asyncio.sleep(0)
        return SimpleNamespace(datasource_id=uuid.uuid4(), schema_name="S")


@pytest.fixture
def harness(monkeypatch):
    sio = _FakeSio()
    started = []
    release = asyncio.Event()

    async def fake_pipeline(**kwargs):
        started.append(kwargs["question"])
        await release.wait()          # stay "in flight" until the test releases it
        yield "done", {}

    async def fake_ds_name(*_a, **_k):
        await asyncio.sleep(0)
        return "HR"

    monkeypatch.setattr(sh, "AsyncSessionLocal", lambda: _FakeDb())
    monkeypatch.setattr(sh, "get_datasource_name", fake_ds_name)
    monkeypatch.setattr(sh, "_owns", lambda conv, user: True)
    monkeypatch.setattr(sh, "run_message_pipeline", fake_pipeline)
    sh._running_tasks.clear()
    sh.register_handlers(sio)
    yield sio, started, release
    sh._running_tasks.clear()


def _refusals(sio):
    return [d for n, d in sio.emits if n == "error" and "still running" in d.get("message", "")]


@pytest.mark.asyncio
async def test_concurrent_sends_start_exactly_one_run(harness):
    sio, started, release = harness
    send = sio.handlers["send_message"]
    # Both handlers interleave at their awaits (db.get, get_datasource_name):
    # without an atomic check-and-register, both would start a run.
    await asyncio.gather(
        send("sid-1", {"conversation_id": CONV, "question": "first"}),
        send("sid-2", {"conversation_id": CONV, "question": "second"}),
    )
    await asyncio.sleep(0)
    assert len(_refusals(sio)) == 1
    assert len(started) == 1
    release.set()
    await asyncio.gather(*sh._running_tasks.values(), return_exceptions=True)


@pytest.mark.asyncio
async def test_a_send_after_the_run_finished_is_accepted(harness):
    sio, started, release = harness
    send = sio.handlers["send_message"]
    release.set()                                   # runs finish immediately
    await send("sid-1", {"conversation_id": CONV, "question": "first"})
    await asyncio.gather(*list(sh._running_tasks.values()), return_exceptions=True)
    await send("sid-1", {"conversation_id": CONV, "question": "second"})
    await asyncio.gather(*list(sh._running_tasks.values()), return_exceptions=True)
    assert started == ["first", "second"] and _refusals(sio) == []


@pytest.mark.asyncio
async def test_refused_send_keeps_the_original_run_cancellable(harness):
    sio, started, _release = harness
    send = sio.handlers["send_message"]
    await send("sid-1", {"conversation_id": CONV, "question": "first"})
    original = sh._running_tasks[CONV]
    await send("sid-2", {"conversation_id": CONV, "question": "second"})
    assert sh._running_tasks[CONV] is original      # not overwritten
    await sio.handlers["cancel_message"]("sid-2", {"conversation_id": CONV})
    with pytest.raises(asyncio.CancelledError):
        await original


def test_claim_run_has_no_await_between_check_and_register():
    """The atomicity argument depends on _claim_run being synchronous."""
    import inspect
    assert not inspect.iscoroutinefunction(sh._claim_run)
