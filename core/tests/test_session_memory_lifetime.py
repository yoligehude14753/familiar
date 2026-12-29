# 检查反复连接、完成回合、删除会话和子任务收尾后的强引用。
# 在 core 下运行 .venv/bin/python -m pytest -q tests/test_session_memory_lifetime.py
# 使用临时库、回环网关和已有模型夹具。
import asyncio
import ctypes
import threading
from unittest.mock import Mock

import pytest

from conftest import wait_background
from pam.base import oscompat
from pam.model.context_budget import cached_fixed_tokens
from test_gateway import client, connect, login  # noqa: F401
from test_ws_liveness import until


def test_core_glibc_arena_limit_respects_host_settings(monkeypatch):
    libc = Mock(spec=["mallopt", "gnu_get_libc_version"])
    libc.mallopt.return_value = 1
    monkeypatch.setattr(ctypes, "CDLL", lambda name: libc)
    monkeypatch.setattr(oscompat.sys, "platform", "linux")
    monkeypatch.setenv("MALLOC_ARENA_MAX", "6")
    oscompat.limit_core_malloc_arenas()
    monkeypatch.delenv("MALLOC_ARENA_MAX")
    monkeypatch.setenv("GLIBC_TUNABLES", "glibc.malloc.arena_max=4")
    oscompat.limit_core_malloc_arenas()
    libc.mallopt.assert_not_called()
    monkeypatch.delenv("GLIBC_TUNABLES")
    oscompat.limit_core_malloc_arenas()
    libc.mallopt.assert_called_once_with(-8, 2)
    del libc.gnu_get_libc_version
    oscompat.limit_core_malloc_arenas()
    libc.mallopt.assert_called_once()


def assert_released(app, sid):
    agent = app.agent
    compactor = agent.compaction
    for mapping in (compactor._fixed, compactor._fixed_model, compactor._fixed_tokens_cache,
                    compactor._models, compactor._locks, compactor._failures,
                    agent._status_sent, agent.prompt._last_assemblies):
        assert sid not in mapping
    assert agent.prompt.get_last_assembly(sid) == (None, None)
    assert sid not in compactor._forget_pending
    assert cached_fixed_tokens(app.db, sid) == 0
    assert all(key[0] != sid for key in (*agent._preview_cache, *agent._context_emitted))


async def test_reconnect_turn_and_delete_release_session_state(client, app, fake_llm):  # noqa: F811
    token = (await login(client, app))["access_token"]
    registry = client.gw.streams
    app.agent.compaction.note_fixed("main", "保留主聊")
    main = app.agent.compaction._fixed["main"]
    for i in range(12):
        ws, hello = await connect(client, token)
        assert hello["type"] == "hello_ok"
        try:
            fake_llm.push("收到")
            reply = await ws.req("chat.stream", {"text": f"旁聊 {i}", "side": True})
            assert reply["ok"], reply
            sid = reply["result"]["session_id"]
            turn = await ws.until(lambda f: f.get("event") == "delta.turn_done"
                                 and f["payload"]["session_id"] == sid)
            assert turn["payload"]["status"] == "done"
            await wait_background(app)
            assert cached_fixed_tokens(app.db, sid) > 0
            assert app.agent.prompt.get_last_assembly(sid)[1] is not None
            child = app.session_store.new_session("subagent", parent_id=sid)
            app.agent.compaction.note_fixed(child, "子任务")
            app.agent.executor.mark_read(child, "report.txt")
            result = await ws.req("session.delete", {"session_id": sid})
            assert result["ok"], result
            assert_released(app, sid)
            assert_released(app, child)
            assert not app.agent.executor.was_read(child, "report.txt")
            assert app.agent.compaction._fixed == {"main": main}
        finally:
            await ws.ws.close()
        await until(lambda: not client.gw.conns, "连接收尾")
        assert not registry.connections and not registry.wakes and not registry.subscriptions


def test_direct_delete_releases_context_without_evicting_other_sessions(app):
    other = app.session_store.new_session()
    app.agent.compaction.note_fixed(other, "另一段会话")
    for _ in range(12):
        sid = app.session_store.new_session()
        app.agent.compaction.note_fixed(sid, "本轮提示", [{"description": "x" * 1024}], model="local")
        app.agent.prompt.set_last_assembly(sid, "msg", object())
        app.session_store.delete_session(sid, retract_memories=False)
        assert_released(app, sid)
        assert cached_fixed_tokens(app.db, other) > 0


async def test_delete_during_background_measurement_cannot_repopulate_context(app, monkeypatch):
    sid = app.session_store.new_session()
    compactor = app.agent.compaction
    entered, release = asyncio.Event(), asyncio.Event()

    async def pause_after_read(rows):
        entered.set()
        await release.wait()
        return True

    monkeypatch.setattr(compactor, "_previous_summary_over_cap", pause_after_read)
    compactor.after_turn(sid, system="待释放的提示词", tools=[], model="local")
    task = compactor._compacting[sid]
    await entered.wait()
    try:
        app.session_store.delete_session(sid, retract_memories=False)
    finally:
        release.set()
    await task
    assert sid not in compactor._compacting
    assert_released(app, sid)


async def test_delete_while_worker_is_building_preview(app, monkeypatch):
    sid = app.session_store.new_session()
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    fit = app.agent._fit_tools_budget

    def pause_preview(tools, model=None):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        return fit(tools, model=model)

    monkeypatch.setattr(app.agent, "_fit_tools_budget", pause_preview)
    compactor = app.agent.compaction
    compactor.after_turn(sid)
    task = compactor._compacting[sid]
    try:
        await asyncio.wait_for(entered.wait(), 5)
        app.session_store.delete_session(sid, retract_memories=False)
    finally:
        release.set()
    await task
    assert_released(app, sid)


async def test_finished_subagent_releases_task_without_removing_replacement(app):
    subs = app.subagents
    for i in range(32):
        aid = f"child-{i}"
        old = asyncio.create_task(asyncio.sleep(0))
        subs.tasks[aid] = old
        subs._enqueue("main", aid, old)
        gate = asyncio.Event()
        current = asyncio.create_task(gate.wait())
        subs.tasks[aid] = current
        subs._enqueue("main", aid, current)
        await old
        assert subs.tasks[aid] is current
        gate.set()
        await current
        assert not subs.tasks and not subs.waiting and not subs.holding


async def test_finished_workflow_steps_keep_history_without_live_tasks_or_prompt_cache(app, fake_llm):
    for i in range(4):
        fake_llm.push("已完成")
        step = await app.subagents.run_step("main", "执行一步", "步骤", run_id=f"run-{i}")
        await wait_background(app)
        assert step["status"] == "succeeded"
        sid = step["session_id"]
        assert app.session_store.history(sid)
        assert not app.subagents.tasks
        assert sid not in app.agent.compaction._fixed
        assert sid not in app.agent.compaction._fixed_tokens_cache


@pytest.mark.parametrize("kind", ["control_read", "db_write"])
async def test_cancel_between_dispatch_and_pickup_returns_worker_to_pool(app, monkeypatch, kind):
    """截住 AnyIO 的真实投递，模拟断线早于线程取件；同一线程必须还能接下一单。"""
    jm = app.job_manager
    worker = await jm.thread(threading.current_thread, kind=kind)
    queue = worker.queue
    put = queue.put_nowait
    for _ in range(12):
        queued = asyncio.get_running_loop().create_future()
        with monkeypatch.context() as patch:
            patch.setattr(queue, "put_nowait", queued.set_result)
            calls = []
            task = asyncio.create_task(jm.thread(calls.append, "late", kind=kind, settle=kind == "db_write"))
            item = await asyncio.wait_for(queued, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        put(item)
        await until(lambda: worker in worker.idle_workers, "取消后工作线程应归池", cap_s=2)
        assert not calls
        assert await jm.thread(threading.current_thread, kind=kind) is worker
