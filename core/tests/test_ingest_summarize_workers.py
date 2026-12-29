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


async def test_summarize_privacy_filtering_runs_on_ingest_group_thread(app, fake_llm, monkeypatch):
    """摘要的 task / specs 隐私清洗（含 realpath）走 ingest_group 登记线程，事件循环不被占住。"""
    from conftest import finish, mk
    from pam.ingest.summarize import Summarizer
    from pam.mem import privacy_scope

    s = mk(app, Summarizer)
    fake_llm.responder = lambda messages, role, tools: finish(rows=[{"text": "用户整理发布清单", "refs": ["o1"]}])
    observation = {"id": "o1", "source": "import.mail", "kind": "file", "observed_at": 1762700000.0,
                   "text": "发布清单.txt", "entities": []}
    main = threading.get_ident()
    loop = asyncio.get_running_loop()
    calls: list[int] = []
    entered, release = asyncio.Event(), threading.Event()
    real = privacy_scope.PrivacyScope.sanitize_observation

    def slow(self, row):
        calls.append(threading.get_ident())
        if len(calls) == 3:  # _prepare / task 之后，specs 里的清洗；这里在事件循环外阻塞，循环仍要能转
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)
        return real(self, row)

    monkeypatch.setattr(privacy_scope.PrivacyScope, "sanitize_observation", slow)
    task = asyncio.create_task(s.summarize(app, [observation]))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert not task.done()
        rows = app.job_manager.bg.status()["threads"]
        assert any(r["name"] == "ingest.group" and r["thread_kind"] == "ingest_group" and r["state"] == "running" for r in rows)
        await asyncio.sleep(0.05)  # 事件循环没被等待里的隐私清洗卡住
    finally:
        release.set()
    specs = await asyncio.wait_for(task, 5)
    assert specs and calls and main not in calls
    assert calls[2] != main
    await _wait_threads_empty(app)


async def test_summary_writeback_runs_on_db_writer_and_cancel_settles_once(app, monkeypatch):
    """写回在 db_write 登记线程；取消时等这次事务提交/回滚后再上抛，不会重复写条目。"""
    ing = app.ingest
    ing.summarizers.clear()
    ing.register_source(SRC, platform="macos", origin_kind="browser")
    ing.put_observations(SRC, [{"kind": "visit", "text": "页面"}])

    async def summarize(app_, obs):
        return [{"text": "用户看了页面", "refs": [o["id"] for o in obs]}]

    ing.register_summarizer(summarize, sources=[SRC])
    real = ing._write_items
    main = threading.get_ident()
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    workers: list[int] = []

    def slow(origin, obs, specs, looks_secret, *, source):
        workers.append(threading.get_ident())
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return real(origin, obs, specs, looks_secret, source=source)

    monkeypatch.setattr(ing, "_write_items", slow)
    task = asyncio.create_task(ing.observations_to_items())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert workers and workers[0] != main
        rows = app.job_manager.bg.status()["threads"]
        assert any(r["name"] == "db.write" and r["thread_kind"] == "db_write" and r["state"] == "running" for r in rows)
        await asyncio.sleep(0.05)  # 写回阻塞时主循环仍可调度
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done(), "取消要等这次写事务结算完"
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await _wait_threads_empty(app)
    assert len(workers) == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_items")["n"] == 1
    assert ing.pending(SRC) == 0
    again = await ing.observations_to_items()  # 已标摘要：重试不会把同一条再写一遍
    assert again["items"] == 0 and again["observations"] == 0 and len(workers) == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_items")["n"] == 1


async def test_summary_writeback_rechecks_auth_pending_and_alive(app, monkeypatch):
    """写回事务里按当前设备授权、未处理、存活复核：撤权的观察保持待摘要，不写出带撤权出处的条目，也不串到别的观察。"""
    ing = app.ingest
    ing.summarizers.clear()
    ing.register_source(SRC, platform="macos", origin_kind="browser")
    ing.put_observations(SRC, [{"kind": "visit", "text": "甲设备", "observed_at": 1762700001.0, "dedup_key": "a"}], device_id="phone-a")
    ing.put_observations(SRC, [{"kind": "visit", "text": "乙设备", "observed_at": 1762700002.0, "dedup_key": "b"}], device_id="phone-b")
    rows = {r["text"]: r["id"] for r in app.db.all(
        "SELECT o.id, b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.source=?", (SRC,))}
    a_id, b_id = rows["甲设备"], rows["乙设备"]

    async def summarize(app_, obs):
        ing.set_device_switch(SRC, "phone-a", False)  # 模型调用期间撤掉甲设备
        return [{"text": "只来自甲设备", "refs": [a_id]}, {"text": "两台设备都提到", "refs": [a_id, b_id]}]

    ing.register_summarizer(summarize, sources=[SRC])
    out = await ing.observations_to_items()
    await _wait_threads_empty(app)
    assert out["items"] == 1 and out["observations"] == 1
    items = app.db.all("SELECT text, source_ref FROM memory_items")
    assert [(i["text"], i["source_ref"]) for i in items] == [("两台设备都提到", f"obs:{b_id}")]
    state = {r["id"]: r["summarized_at"] for r in app.db.all("SELECT id, summarized_at FROM observations WHERE source=?", (SRC,))}
    assert state[a_id] is None and state[b_id] is not None


async def test_summary_writeback_skips_deleted_and_already_processed_observations(app):
    """取批后到写回前被删掉或已由别处处理完的观察：不再写出重复条目、不挂错出处，只消费仍待处理且存活的。"""
    ing = app.ingest
    ing.summarizers.clear()
    ing.register_source(SRC, platform="macos", origin_kind="browser")
    ing.put_observations(SRC, [{"kind": "visit", "text": text, "observed_at": 1762700000.0 + i, "dedup_key": str(i)}
                               for i, text in enumerate(("保留", "已删", "已处理"))])
    rows = {r["text"]: r["id"] for r in app.db.all(
        "SELECT o.id, b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.source=?", (SRC,))}
    keep_id, gone_id, done_id = rows["保留"], rows["已删"], rows["已处理"]

    async def summarize(app_, obs):
        with app.db.write() as c:
            c.execute("DELETE FROM observations WHERE id=?", (gone_id,))
            c.execute("DELETE FROM observation_bodies WHERE obs_id=?", (gone_id,))
            c.execute("UPDATE observations SET summarized_at=123, ttl_until=456 WHERE id=?", (done_id,))
        return [{"text": "只留还在的", "refs": [gone_id, done_id, keep_id]},
                {"text": "只引已删除", "refs": [gone_id]},
                {"text": "只引已处理", "refs": [done_id]}]

    ing.register_summarizer(summarize, sources=[SRC])
    out = await ing.observations_to_items()
    await _wait_threads_empty(app)
    assert out["items"] == 1 and out["observations"] == 1
    items = app.db.all("SELECT text, source_ref FROM memory_items")
    assert [(i["text"], i["source_ref"]) for i in items] == [("只留还在的", f"obs:{keep_id}")]
    done = app.db.one("SELECT summarized_at, ttl_until FROM observations WHERE id=?", (done_id,))
    assert (done["summarized_at"], done["ttl_until"]) == (123, 456)
    assert app.db.one("SELECT summarized_at FROM observations WHERE id=?", (keep_id,))["summarized_at"] is not None
    assert ing.pending(SRC) == 0


async def test_summary_rechecks_device_after_prompt_render(app, fake_llm, monkeypatch):
    """渲染期间关闭来源时，已生成的提示词不能外发。"""
    from conftest import mk
    from pam.ingest.summarize import Deferred, Summarizer

    app.ingest.register_source(SRC, platform="macos", origin_kind="browser")
    s = mk(app, Summarizer)
    render = s.task

    def revoke_after_render(*args):
        task = render(*args)
        app.ingest.set_device_switch(SRC, "phone-a", False)
        return task

    monkeypatch.setattr(s, "task", revoke_after_render)
    obs = {"id": "o1", "source": SRC, "device_id": "phone-a", "kind": "visit", "observed_at": 1762700000.0,
           "text": "设备上的浏览记录", "entities": []}
    with pytest.raises(Deferred, match="授权"):
        await s.summarize(app, [obs])
    assert fake_llm.calls == []
