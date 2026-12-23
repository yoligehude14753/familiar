# 摘要取数 / pending 计数走 jobs.bg.current().thread 登记（复用 ingest_group），不占事件循环与控制槽；
# 取消时这批不被消费；来源 / 批次归属与统计语义保持不变。
from __future__ import annotations

import asyncio
import threading

import pytest

from pam.model import model_gate


SRC = "mac.safari_history"
CONTACTS = "android.contacts"


async def _wait_threads_empty(app):
    for _ in range(200):
        if not app.job_manager.bg.count(kind="thread"):
            return
        await asyncio.sleep(0.01)
    pytest.fail("登记的摘要线程没有出账")


def _slow_fetch(app, monkeypatch, matches):
    """按 SQL 片段拦住对应查询，记录线程 id，并在进入时通知事件循环。"""
    fetch = app.db._fetch
    loop = asyncio.get_running_loop()
    entered = {key: asyncio.Event() for key in matches}
    release = {key: threading.Event() for key in matches}
    workers: dict[str, int] = {}

    def slow(c, sql, args, one):
        for key, fragment in matches.items():
            if fragment in sql:
                workers[key] = threading.get_ident()
                loop.call_soon_threadsafe(entered[key].set)
                assert release[key].wait(5)
                break
        return fetch(c, sql, args, one)

    monkeypatch.setattr(app.db, "_fetch", slow)
    return entered, release, workers


async def test_summary_queries_register_on_ingest_group_threads(app, monkeypatch):
    ing = app.ingest
    ing.summarizers.clear()
    ing.register_source(SRC, platform="macos", origin_kind="browser")
    ing.put_observations(SRC, [{"kind": "visit", "text": f"页面 {i}", "observed_at": 1762700000.0 + i} for i in range(2)])
    obs_ids = {r["id"] for r in app.db.all("SELECT id FROM observations WHERE source=?", (SRC,))}
    seen = []

    async def summarize(app_, obs):
        seen.append(([o["source"] for o in obs], [o["id"] for o in obs], model_gate.current_task()))
        return [{"text": "最近看了两个页面", "refs": [o["id"] for o in obs]}]

    ing.register_summarizer(summarize, sources=[SRC])

    main = threading.get_ident()
    entered, release, workers = _slow_fetch(app, monkeypatch, {
        "sources": "GROUP BY o.source",
        "batch": "JOIN observation_bodies",
        "pending": "SELECT COUNT(*) AS n FROM observations WHERE summarized_at IS NULL",
    })
    task = asyncio.create_task(ing.observations_to_items())
    names = {"sources": "ingest.pending_sources", "batch": "ingest.batch", "pending": "ingest.pending"}
    try:
        for key, name in names.items():
            await asyncio.wait_for(entered[key].wait(), 3)
            rows = app.job_manager.bg.status()["threads"]
            row = next(r for r in rows if r["name"] == name)
            assert row["thread_kind"] == "ingest_group"
            assert workers[key] != main
            release[key].set()
        out = await asyncio.wait_for(task, 5)
    finally:
        for event in release.values():
            event.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    await _wait_threads_empty(app)
    assert out == {"observations": 2, "items": 1, "pending": 0, "skipped_sources": []}
    assert len(seen) == 1
    sources, ids, scope = seen[0]
    assert set(sources) == {SRC} and set(ids) == obs_ids
    assert scope == f"ingest:{SRC}"  # 实际批次仍归到 gate 的 ingest:<source> 名下
    item = app.db.one("SELECT source, source_ref FROM memory_items")
    assert item["source"] == f"browser:{SRC}" and item["source_ref"].startswith("obs:")


async def test_summary_cancel_during_batch_read_leaves_batch_pending(app, monkeypatch):
    ing = app.ingest
    ing.summarizers.clear()
    ing.register_source(SRC, platform="macos", origin_kind="browser")
    ing.put_observations(SRC, [{"kind": "visit", "text": "页面"}])
    called = []

    async def summarize(app_, obs):
        called.append(obs)
        return []

    ing.register_summarizer(summarize, sources=[SRC])
    entered, release, _ = _slow_fetch(app, monkeypatch, {"batch": "JOIN observation_bodies"})
    task = asyncio.create_task(ing.observations_to_items())
    try:
        await asyncio.wait_for(entered["batch"].wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert called == []
        assert ing.pending(SRC) == 1
        assert app.db.one("SELECT summarized_at FROM observations WHERE source=?", (SRC,))["summarized_at"] is None
        rows = app.job_manager.bg.status()["threads"]
        assert any(r["thread_kind"] == "ingest_group" and r["state"] == "abandoned" for r in rows)
    finally:
        release["batch"].set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    await _wait_threads_empty(app)


async def test_summary_batches_keep_origin_and_actual_counts(app, monkeypatch):
    ing = app.ingest
    ing.summarizers.clear()
    ing.register_source(SRC, platform="macos", origin_kind="browser")
    ing.register_source(CONTACTS, platform="android", origin_kind="device")
    ing.put_observations(SRC, [{"kind": "visit", "text": "页面 0", "observed_at": 1762700000.0},
                               {"kind": "visit", "text": "页面 1", "observed_at": 1762700001.0}])
    ing.put_observations(CONTACTS, [{"kind": "contact", "text": "联系人：张三"}])
    batches = []

    async def summarize(app_, obs):
        batches.append((obs[0]["source"], {o["text"] for o in obs}, model_gate.current_task()))
        return [{"text": f"来自 {obs[0]['source']}", "refs": [o["id"] for o in obs]}]

    ing.register_summarizer(summarize)
    out = await ing.observations_to_items()
    await _wait_threads_empty(app)
    assert out == {"observations": 3, "items": 2, "pending": 0, "skipped_sources": []}
    assert {b[0] for b in batches} == {SRC, CONTACTS}
    assert next(b[1] for b in batches if b[0] == SRC) == {"页面 0", "页面 1"}
    assert next(b[1] for b in batches if b[0] == CONTACTS) == {"联系人：张三"}
    assert {b[2] for b in batches} == {f"ingest:{SRC}", f"ingest:{CONTACTS}"}
    items = {r["source"]: r["text"] for r in app.db.all("SELECT source, text FROM memory_items")}
    assert items == {f"browser:{SRC}": f"来自 {SRC}", f"device:{CONTACTS}": f"来自 {CONTACTS}"}
