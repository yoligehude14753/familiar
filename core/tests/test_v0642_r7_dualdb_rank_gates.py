"""v0.6.4.2 R7：双库单向锁序守卫、整源删除 epoch 围栏、max_inflight 边界口径、事件驱动唤醒。

覆盖：
- agent_sessions.db 锁（rank 2）持有期间再申请 pam.db 锁（rank 1）在等待前立刻报错；正常 pam -> agent 顺序可用；
- forget_source 先在事务内推进 epoch/deleted_at 并关闭受理窗口，清理期间/旧 epoch 摄取直接拒绝且不复活，清理后新数据照常收；
- max_inflight 1/64/65/4096/4097 在模型门、准入与容量快照里同一边界（1..4096）；
- ModelGate.release() -> Admission 通知、Admission.release() -> admit() 立即唤醒、Ingest/Summarizer 事件驱动唤醒。
"""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from pam.conf.config import ModelResource
from pam.jobs import admission
from pam.jobs.admission import Admission, Ticket
from pam.model import concurrency, model_gate as mg
from pam.store.agent_sessions import AgentSessionsDB
from pam.store.db import DB, now


# ---------- 1. 双库单向锁序守卫 ----------
def test_reverse_dual_db_lock_order_raises_before_waiting(tmp_path):
    pam = DB(tmp_path / "pam.db")
    adb = AgentSessionsDB(tmp_path / "agent_sessions.db")
    try:
        # 允许方向：pam(rank 1) -> agent_sessions(rank 2)，嵌套写可重入且正常提交
        with pam.write() as c:
            c.execute("INSERT INTO kv(key,value) VALUES('k_ok','1') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
            with adb.write() as ac:
                ac.execute("INSERT INTO agent_ingest_files(path,source_id,agent,seen_at,updated_at) VALUES('/tmp/ok','claude','claude',1,1)"
                           " ON CONFLICT(path) DO UPDATE SET updated_at=excluded.updated_at")
        assert pam.kv_get("k_ok") == "1"
        assert adb.one("SELECT COUNT(*) AS n FROM agent_ingest_files")["n"] == 1

        # 另一位线程占着 pam.db 写锁：若实现只是去等锁就会卡住；守卫必须在等之前立刻报错
        held, release = threading.Event(), threading.Event()
        real_pam_write = pam.write

        def hold_pam():
            with real_pam_write():
                held.set()
                release.wait(5)

        t = threading.Thread(target=hold_pam, daemon=True)
        t.start()
        assert held.wait(2)
        try:
            t0 = time.monotonic()
            with adb.write():
                with pytest.raises(RuntimeError, match=r"dual-db lock order violation: agent_sessions -> pam"):
                    with pam.write():
                        pass
            assert time.monotonic() - t0 < 1.0  # 没有等锁超时，立刻失败
        finally:
            release.set()
            t.join(2)
        # 异常路径没有污染线程本地层级：之后正常顺序仍可用
        with pam.write() as c:
            c.execute("UPDATE kv SET value='2' WHERE key='k_ok'")
        assert pam.kv_get("k_ok") == "2"
    finally:
        adb.close()
        pam.close()


# ---------- 2. forget_source 先原子闭源/推进 epoch，再清理 ----------
@pytest.mark.parametrize(
    "source,platform,origin_kind,agent_module",
    [("android.sms", "android", "message", False), ("agent.codex", "core", "agent_runtime", True)],
)
async def test_forget_source_advances_epoch_first_and_rejects_old_epoch_batch(app, monkeypatch, source, platform, origin_kind, agent_module):
    from pam.mem import forget_run

    app.modules.set("ingest", True)
    if agent_module:
        app.modules.set("agent_ingest", True)
    ing = app.ingest
    ing.register_source(source, platform=platform, origin_kind=origin_kind)
    old = ing.get_source(source)
    old_epoch = old["deleted_at"]  # 删除水位/epoch：从未删过是 None；每次 forget_source 单调推进
    assert ing.put_observations(source, [{"kind": "sms" if not agent_module else "agent.intent", "text": "要忘掉的旧数据",
                                          "observed_at": now() - 30}]) == 1

    entered, release = threading.Event(), threading.Event()
    real_run = forget_run.run

    def gated_run(app_, scope, cx=None):
        entered.set()
        assert release.wait(5)
        return real_run(app_, scope, cx=cx)

    monkeypatch.setattr(forget_run, "run", gated_run)
    task = asyncio.create_task(asyncio.to_thread(lambda: asyncio.run(ing.forget_source(source))))
    await asyncio.to_thread(entered.wait, 2)

    # 清理还在进行中：来源行已先提交新的删除水位/epoch（单向闭源已生效）
    cur = ing.get_source(source)
    assert cur["deleted_at"] is not None and cur["deleted_at"] != old_epoch and cur["read_enabled"] is True

    # 携带旧 epoch 的批次直接拒绝（即使 observed_at 在未来，也不能借机写活）
    stale = ing.accept_observations(source, [{"kind": "sms" if not agent_module else "agent.intent", "text": "旧 epoch 写回",
                                              "observed_at": now() + 60}], expected_epoch=old_epoch)
    assert stale.deferred and stale.reason == "stale_epoch" and stale.added == 0
    # 清理窗口内即使未显式带旧 epoch 的并发摄取也被关闭的受理拒绝
    racing = ing.accept_observations(source, [{"kind": "sms" if not agent_module else "agent.intent", "text": "清理窗口写回",
                                               "observed_at": now() + 60}])
    assert racing.deferred and racing.reason == "forgetting" and racing.added == 0

    release.set()
    out = await asyncio.wait_for(task, 10)
    assert out["observations"] >= 1
    db = app.agent_db if agent_module else app.db
    table = "agent_observations" if agent_module else "observations"
    assert db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE source=?", (source,))["n"] == 0

    # 清理完成后：旧 epoch 仍被拒绝；新 epoch 且发生时间晚于删除水位的新数据照常收（没有永久关闭来源）
    assert ing.put_observations(source, [{"kind": "sms" if not agent_module else "agent.intent", "text": "旧 epoch 最终写回",
                                          "observed_at": now() + 120}], expected_epoch=old_epoch) == 0
    new_epoch = ing.get_source(source)["deleted_at"]
    assert ing.put_observations(source, [{"kind": "sms" if not agent_module else "agent.intent", "text": "删除后的新数据",
                                          "observed_at": now() + 180}], expected_epoch=new_epoch) == 1
    assert db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE source=?", (source,))["n"] == 1


# ---------- 3. max_inflight 1..4096 口径一致 ----------
def _prov(name: str, resource_id: str, max_inflight: int, concurrency_n: int = 4):
    p = SimpleNamespace(name=name, concurrency=concurrency_n, sign=None, user=False, base_url=f"http://{name}.local/v1",
                        pref_concurrency=None, auto_concurrency=None, engine_gpus=None)
    p.resource = ModelResource(resource_id, max_inflight)
    return p


@pytest.mark.parametrize("cap,valid", [(1, True), (64, True), (65, True), (4096, True), (4097, False), (0, False), (True, False)])
def test_max_inflight_boundary_consistent_across_gate_and_admission(app, monkeypatch, cap, valid):
    p = _prov("p", "res-a", cap)
    assert (mg.explicit_resource(p) is not None) is valid
    # 容量快照：显式资源合法时并用 min(N, max_inflight)；4097 等非法值退回未绑定（按 N）
    monkeypatch.setattr(concurrency, "main_backend", lambda a: p)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    assert concurrency.model_capacity(app) == (min(4, cap) if valid else 4)

    # 准入的显式多资源判定与模型门同一个 explicit_resource；接线后 background_limits 确实由本闸门安装
    q = _prov("q", "res-b", 4)
    app.cfg.providers = [p, q]
    gate = app.job_manager.gate
    gate.tickets.clear()
    g = mg.ModelGate()
    monkeypatch.setattr(app.llm, "gate", g, raising=False)
    gate.attach()
    assert g.background_limits == gate.background_limits
    assert g.on_call == gate.called and g.on_release == gate._notify
    assert gate._multi_resource() is valid  # 两个不同显式资源才算多资源；非法 cap 的 p 被当作未绑定

    # 边界值本身在模型门硬槽 / effective_cap 中口径一致
    g2 = mg.ModelGate()
    ln = g2.lane(p)
    assert g2.physical_max(ln) == (cap if valid else None)
    assert g2.effective_cap(ln) == (min(4, cap) if valid else 4)


# ---------- 4. 事件驱动唤醒：ModelGate.release / Admission / Ingest ----------
async def test_model_gate_release_notifies_admission_and_threadsafe_wakeup(app, monkeypatch):
    gate = app.job_manager.gate
    gate.tickets.clear()
    g = mg.ModelGate()
    monkeypatch.setattr(app.llm, "gate", g, raising=False)
    gate.attach()
    gate._bind_loop()
    p = _prov("p", "res-e", 4)
    ln = g.lane(p)
    e = mg.Entry(mg.IDLE, owner=None, friend=False, lane=ln, clk=lambda: 0.0)
    ln.inflight.append(e)
    gate.tickets["wait1"] = Ticket("loop", "wait1", "w", admission.ROUTINE, admission.WAITING, 1.0)
    woke = []
    gate.on_free(lambda: woke.append(threading.get_ident()), ("loop",))
    g.release(p, e)
    assert len(woke) == 1 and woke[0] == threading.get_ident()
    assert gate._wake.is_set()  # on_release -> Admission._notify 设置自己的 Event
    # 从后台线程 release 时通知必须回到事件循环线程执行
    gate._wake.clear()
    main = threading.get_ident()
    seen = []
    gate.on_free(lambda: seen.append(threading.get_ident()), ("loop",))
    e2 = mg.Entry(mg.IDLE, owner=None, friend=False, lane=ln, clk=lambda: 0.0)
    ln.inflight.append(e2)
    await asyncio.to_thread(g.release, p, e2)
    for _ in range(100):
        if gate._wake.is_set() and seen:
            break
        await asyncio.sleep(0.01)
    assert gate._wake.is_set() and seen and seen[-1] == main


async def test_admission_release_wakes_admit_waiter_before_poll_timeout(app, monkeypatch):
    real_pol = admission.pol
    monkeypatch.setattr(admission, "pol", lambda k, d: 30.0 if k == "poll_s" else real_pol(k, d))
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    gate = app.job_manager.gate
    gate.tickets.clear()
    gate._swept = float("inf")
    gate.attach()

    # 填满总数上限 8；这些票都标成已调过模型（parked），不让活跃并发上限提前拦住
    keys = []
    for i in range(8):
        k = f"r7fill{i}"
        assert gate.request("loop", k, k, rank="routine") is True
        gate.called(k)
        keys.append(k)
    task = asyncio.create_task(gate.admit("loop", "r7wait", "等待", rank="routine"))
    for _ in range(100):
        if "r7wait" in gate.tickets and gate.tickets["r7wait"].state == admission.WAITING:
            break
        await asyncio.sleep(0.01)
    assert gate.tickets["r7wait"].state == admission.WAITING
    t0 = time.monotonic()
    gate.release(keys[0])
    await asyncio.wait_for(task, 0.5)
    assert time.monotonic() - t0 < 0.5
    assert gate.tickets["r7wait"].state == admission.HELD


async def test_ingest_ticket_release_wakes_summarizer_event_driven(app, monkeypatch):
    gate = app.job_manager.gate
    gate.tickets.clear()
    gate._swept = float("inf")
    summarizer = app.ingest_summarizer
    from pam.ingest import imports

    wakes = []
    monkeypatch.setattr(summarizer, "on_slot_free", lambda: wakes.append(1))
    # 准入闸门里有一张等在排队的摄入票；释放另一张票时 on_free 只叫醒对应主人（app_wiring 注册的 ingest 唤醒）
    gate.tickets["ingest:r7src"] = Ticket("ingest", "ingest:r7src", "r7src", admission.IDLE, admission.WAITING, 1.0,
                                          reason="full", touched=gate.clock())
    gate.tickets["r7slot"] = Ticket("loop", "r7slot", "slot", admission.ROUTINE, admission.HELD, 1.0)
    gate.release("r7slot")
    for _ in range(100):
        if wakes:
            break
        await asyncio.sleep(0.01)
    assert wakes == [1] and not summarizer.kicked

    # Summarizer.kick 走事件循环立即触发一轮（排 0 秒定时），不靠固定轮询
    fired = asyncio.Event()

    def consolidated(app_, asked):
        assert app_ is app and asked
        fired.set()

    monkeypatch.setattr(imports, "consolidate_soon", consolidated)
    summarizer.kick()
    await asyncio.wait_for(fired.wait(), 1.0)
    await summarizer._running
