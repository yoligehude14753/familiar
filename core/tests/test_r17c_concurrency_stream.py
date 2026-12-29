"""按后端核算可用量、来源删除后的准入，以及流式首帧失败。
运行方式为 cd core && uv run pytest tests/test_r17c_concurrency_stream.py
依赖仓库的 App 夹具和 ModelGate，不访问外部模型。
"""
import sqlite3
from types import SimpleNamespace

import pytest

from pam.conf.config import ModelResource, Provider
from pam.model import concurrency
from pam.model.model_gate import DELEGATED, USER, ModelGate
from pam.runtime.capabilities import _gather_load
from pam.store.events import DELTA_MESSAGE_START, DELTA_TEXT_APPEND
from pam.turn.turn_registry import Busy, main_turn_limit
from pam.turn.turn_stream import StreamEvents


async def test_load_uses_each_backends_capacity_and_foreground_demand(app, monkeypatch):
    main = Provider("main", "http://127.0.0.1:8001", concurrency=8)
    other = Provider("other", "http://127.0.0.1:8002", concurrency=2)
    gate = ModelGate()
    monkeypatch.setattr(app.llm, "gate", gate, raising=False)
    monkeypatch.setattr(app.cfg, "providers", [main, other])
    gate.bind_providers(app.cfg.providers)
    assert concurrency.model_capacity(app) == 8
    for provider in (main, other):
        gate.release(provider, await gate.acquire(provider, USER))

    def load():
        return {r["resource_id"]: (r["max_concurrency"], r["active"], r["fg_reserve"], r["available"])
                for r in _gather_load(app)}

    assert load() == {"main": (8, 0, 1, 7), "other": (2, 0, 1, 1)}
    foreground = await gate.acquire(other, USER)
    assert load()["other"] == (2, 1, 0, 1)
    background = await gate.acquire(other, DELEGATED)
    assert load()["other"] == (2, 2, 0, 0)
    gate.release(other, foreground)
    assert load()["other"] == (2, 1, 1, 0)
    gate.release(other, background)


def test_load_caps_numeric_active_even_when_tier_counts_are_empty():
    row = dict(backend="other", capacity_set=3, active=5, in_flight={}, available=9)
    gate = SimpleNamespace(status=lambda: {"backends": [row]})
    load, = _gather_load(SimpleNamespace(llm=SimpleNamespace(gate=gate)))
    assert (load["max_concurrency"], load["active"], load["available"]) == (3, 5, 0)


async def test_retired_alias_occupies_physical_slot_only_until_release():
    gate = ModelGate()
    app = SimpleNamespace(llm=SimpleNamespace(gate=gate))
    resource = ModelResource("gpu", 1)
    old = Provider("old", "http://127.0.0.1", concurrency=8, resource=resource)
    new = Provider("new", "http://127.0.0.1", concurrency=1, resource=resource)
    gate.bind_providers([old, new])
    gate.release(new, await gate.acquire(new, USER))
    busy = await gate.acquire(old, USER)
    gate.bind_providers([new])
    row, = _gather_load(app)
    assert (row["max_concurrency"], row["available"]) == (1, 0)
    gate.release(old, busy)
    row, = _gather_load(app)
    assert row["available"] == 1
    # 切换前保留的引用在收尾时再次经过模型门，不能把已删除的来源登记回去。
    gate.release(old, await gate.acquire(old, USER))
    assert [lane.prov for lane in gate.lanes.values()] == [new]
    assert _gather_load(app) == [row]


async def test_foreground_reservation_is_shared_by_aliases():
    gate = ModelGate()
    app = SimpleNamespace(llm=SimpleNamespace(gate=gate))
    resource = ModelResource("gpu", 2)
    a, b = [Provider(name, "http://127.0.0.1", concurrency=2, resource=resource) for name in ("a", "b")]
    gate.bind_providers([a, b])
    gate.release(b, await gate.acquire(b, USER))
    foreground = await gate.acquire(a, USER)
    assert [(r["fg_reserve"], r["available"]) for r in _gather_load(app)] == [(0, 1), (0, 1)]
    other = await gate.acquire(b, DELEGATED)
    assert [r["available"] for r in _gather_load(app)] == [0, 0]
    gate.release(b, other)
    gate.release(a, foreground)


@pytest.mark.parametrize("in_flight", [False, True])
async def test_remove_busy_or_idle_source_immediately_changes_admission(app, monkeypatch, in_flight):
    gate = ModelGate()
    monkeypatch.setattr(app.llm, "gate", gate, raising=False)
    sources = app.model_sources
    data = sources._load()
    data.update(items=[dict(id=name, name=name, model=name, base_url=f"https://{name}.example.com/v1",
                            concurrency=capacity) for name, capacity in (("old", 8), ("new", 1))],
                order=["old", "new"], disabled=["platform"])
    sources._save(data)
    old, new = [p for p in app.cfg.providers if p.user]
    entry = await gate.acquire(old, USER)
    if not in_flight:
        gate.release(old, entry)
    assert concurrency.model_capacity(app) is None  # 付费来源走模型门
    assert app.agent.turns.limit("main") == 8
    sources.order(["new", "old"], ["platform"])
    sources.remove("old")
    assert app.cfg.sources == ["src:new"]
    assert app.agent.turns.limit("main") == 1  # 新来源还没收到第一次请求
    assert all(row["backend"] != "user:old" for row in gate.status()["backends"])
    holder = app.agent.turns.claim("main", "first")
    assert not isinstance(holder, Busy)
    try:
        refused = app.agent.turns.claim("main", "second")
        assert isinstance(refused, Busy) and refused.limit == 1
    finally:
        app.agent.turns.finish(holder, "done")
    if in_flight:
        assert entry in entry.lane.inflight
        gate.release(old, entry)
        assert entry not in entry.lane.inflight
    assert old.name not in gate.lanes
    gate.release(new, await gate.acquire(new, USER))
    assert gate.total() == 0 and app.agent.turns.limit("main") == 1


def test_admission_propagates_capacity_read_error(monkeypatch):
    def broken(app):
        raise RuntimeError("capacity read failed")

    monkeypatch.setattr(concurrency, "model_capacity", broken)
    with pytest.raises(RuntimeError, match="capacity read failed"):
        main_turn_limit(SimpleNamespace())


async def test_failed_start_cannot_be_skipped_by_drain(app, monkeypatch):
    streams = app.agent.streams
    original = streams.bus.emit_async
    calls = []

    async def fail_start(kind, payload, **kwargs):
        calls.append(kind)
        if kind == DELTA_MESSAGE_START:
            raise OSError("start write failed")
        return await original(kind, payload, **kwargs)

    monkeypatch.setattr(streams.bus, "emit_async", fail_start)
    events = StreamEvents(streams)
    identity = dict(session_id="main", message_id="m1")
    events.emit(DELTA_MESSAGE_START, dict(identity, role="assistant", turn_id="u1"))
    events.emit(DELTA_TEXT_APPEND, dict(identity, text="正文"))
    with pytest.raises(OSError, match="start write failed"):
        await events.drain()
    assert calls == [DELTA_MESSAGE_START]
    assert "m1" not in streams.owners


async def test_uncommitted_start_fails_but_explicit_mute_is_not_a_write_failure(app, monkeypatch):
    streams = app.agent.streams
    start = dict(session_id="main", message_id="m1", role="assistant", turn_id="u1")
    streams.bus.mute("main")
    try:
        assert (await streams.emit(DELTA_MESSAGE_START, start))["muted"] is True
    finally:
        streams.bus.unmute("main")

    original = streams.bus._insert_row

    def disk_full(connection, kind, *args):
        if kind == DELTA_MESSAGE_START:
            raise sqlite3.OperationalError("database or disk is full")
        return original(connection, kind, *args)

    monkeypatch.setattr(streams.bus, "_insert_row", disk_full)
    events = StreamEvents(streams)
    events.emit(DELTA_MESSAGE_START, start)
    with pytest.raises(OSError, match="开始事件未写入"):
        await events.drain()
    assert "m1" not in streams.owners
