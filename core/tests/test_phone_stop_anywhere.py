# 手机队头杀不掉（11-19 prun_526b0）：任何阶段的手机任务都能被用户停止，停止请求不释放队头，节点确认结束后才落终态。
# 跑：uv run pytest tests/test_phone_stop_anywhere.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

import pytest

from pam.base.tool_api import ToolContext
from pam.phone import phone_center, phone_tasks, phone_use

from test_phone_center import NEW, Phone, done, drain, on, rpc, until, use  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _dead_phone_ask(ph, params):
    """问了用户一句就断线：不回包、也不理 cancel（手机已不在了）。"""
    await ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "ask", "question": "要占用你的屏幕，现在可以吗？",
                                     "options": ["现在可以", "等我用完"], "ask_key": "a1"})
    await asyncio.Event().wait()


async def _unkillable(ph, params):
    """连协程取消都吞掉的最坏情况：停止也必须当场落终态。"""
    ph.release = asyncio.Event()
    asyncio.ensure_future(ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "ask", "question": "要占用你的屏幕，现在可以吗？",
                                                      "options": ["现在可以", "等我用完"], "ask_key": "a1"}))
    while True:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if ph.release.is_set():
                raise


class _GonePhone(Phone):
    async def invoke(self, node_id, command, params, **kw):
        if command == "phone.task.cancel":
            from pam.mesh.nodes import NodeError  # noqa: PLC0415

            raise NodeError("手机不在线")
        return await super().invoke(node_id, command, params, **kw)


async def _head_waiting(on, monkeypatch, cls=_GonePhone, script=_dead_phone_ask):
    ph = cls(rpc(on), {"12306": script, "淘宝": lambda ph, p: _done()}, cmds=NEW,
             parallel={"sdk": 35, "low_ram": False, "user_max": 2, "exclusive": True, "pausable": True})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "STOP_GRACE_S", 0.05)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    a = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "12306查票", "app_hint": "铁路12306"})
    run = phone_use._by_id(a["run_id"])
    assert await until(lambda: run.phase == phone_center.WAITING_USER)
    return ph, run


async def _done():
    return done("好了")


async def test_stop_waiting_user_with_dead_phone_keeps_occupancy(on, monkeypatch):
    ph, run = await _head_waiting(on, monkeypatch)
    out = await rpc(on).call("phone.tasks.stop", {"run_id": run.run_id}, None)
    assert out["cancelled"] is True
    await asyncio.sleep(0.1)
    assert run.state == "running" and not run.terminal and run.stopping
    row = phone_tasks.lookup(on, run.run_id)
    assert not row["ended_at"]
    assert run in phone_use._center(on, "phone-1").tasks


async def test_stop_lost_run_does_not_prove_phone_ended(on, monkeypatch):
    """协程已经结束，阶段却没收尾（lost：收尾中途出错 / 被弄丢）：停止不能回「已结束」而什么都不落，也不能让它永远挡着队头。"""
    ph, run = await _head_waiting(on, monkeypatch)
    run.job.cancel()
    await asyncio.gather(run.job, return_exceptions=True)
    # 模拟收尾没走完：把「已收尾」的痕迹抹掉，回到「协程没了、阶段停在等用户、库里还是 running」
    phone_use._center(on, "phone-1").tasks.append(run) if run not in phone_use._center(on, "phone-1").tasks else None
    run.phase, run.result = phone_center.WAITING_USER, None
    phone_tasks.update(on, run.run_id, status="running")
    assert run.remote_pending and phone_tasks.lookup(on, run.run_id)["status"] == "running"
    out = await rpc(on).call("phone.tasks.stop", {"run_id": run.run_id}, None)
    assert out["cancelled"] is True
    assert not run.terminal and run.state == "running"
    row = phone_tasks.lookup(on, run.run_id)
    assert not row["ended_at"]
    assert run in phone_use._center(on, "phone-1").tasks


async def test_finish_error_in_a_step_still_releases_db_and_queue(on, monkeypatch):
    """收尾里通知这一步出错（以前整个收尾中断：库一直 running、队头不放）：现在每步兜错，库和队头照样落。"""
    ph = Phone(rpc(on), {"淘宝": lambda ph, p: _done()}, cmds=NEW)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.5)
    monkeypatch.setattr(phone_use.task_done, "from_phone", lambda app, run: (_ for _ in ()).throw(RuntimeError("boom")))
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看物流"})
    run = phone_use._by_id(out["run_id"])
    await drain()
    assert run.terminal
    row = phone_tasks.lookup(on, run.run_id)
    assert row["status"] == "succeeded" and row["ended_at"]
    assert run not in phone_use._center(on, "phone-1").tasks


async def test_ui_stop_of_orphan_requires_node_confirmation(on, monkeypatch):
    """库里是在途、Core 内存里已经没有（RUNS 被清 / 重启没认领）：用户点停止要把库落终态，不是回「已结束」就算。
    手机确认停下（stopped=true）才落终态；确认不了就记「停止中」（见 test_ui_stop_of_orphan_unconfirmed_stays_stopping）。"""
    ph = Phone(rpc(on), {}, cmds=NEW)
    monkeypatch.setattr(on, "nodes", ph)
    phone_tasks.record(on, "prun_ghost", "phone-1", "main", "chat", "12306查票", "铁路12306")
    out = await rpc(on).call("phone.tasks.stop", {"run_id": "prun_ghost"}, None)
    assert out["cancelled"] is True and out["status"] == "finished"
    row = phone_tasks.lookup(on, "prun_ghost")
    assert row["ended_at"] and row["outcome"] == "stopped"


async def test_ui_stop_of_orphan_unconfirmed_stays_stopping(on, monkeypatch):
    ph = _GonePhone(rpc(on), {}, cmds=NEW)  # 喊停送不到手机
    monkeypatch.setattr(on, "nodes", ph)
    phone_tasks.record(on, "prun_ghost2", "phone-1", "main", "chat", "12306查票", "铁路12306")
    out = await rpc(on).call("phone.tasks.stop", {"run_id": "prun_ghost2"}, None)
    row = phone_tasks.lookup(on, "prun_ghost2")
    assert out["status"] == "stopping" and not row["ended_at"] and row["reason_code"] == "stopping"


async def test_prune_keeps_runs_that_have_not_finished_closing(on):
    """_prune 只清收了尾的：没收尾的留在表里让它还能被停。"""
    sid = "main"
    runs = []
    for i in range(phone_use.KEEP_RUNS + 3):
        r = phone_use.Run(token=f"t{i}", run_id=f"prun_{i}", node_id="phone-1", goal="x", ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
        r.job = asyncio.get_running_loop().create_future()
        r.job.set_result(None)  # 协程没了
        r.phase = phone_center.RUNNING  # 阶段没收尾
        phone_use.RUNS[r.token] = r
        runs.append(r)
    phone_use._prune()
    assert all(r.token in phone_use.RUNS for r in runs)


async def test_stop_without_confirmation_keeps_next_run_queued(on, monkeypatch):
    ph, run = await _head_waiting(on, monkeypatch)
    b = await use(on)(on, ToolContext(session_id="ses_b", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看物流"})
    nxt = phone_use._by_id(b["run_id"])
    assert nxt.phase == phone_center.QUEUED
    await rpc(on).call("phone.tasks.stop", {"run_id": run.run_id}, None)
    await asyncio.sleep(0.1)
    assert nxt.phase == phone_center.QUEUED


async def test_stop_keeps_slot_if_coroutine_swallows_cancel(on, monkeypatch):
    ph, run = await _head_waiting(on, monkeypatch, script=_unkillable)
    out = await rpc(on).call("phone.tasks.stop", {"run_id": run.run_id}, None)  # 不 drain、不等协程：返回时库和队头已经落了
    assert out["cancelled"] is True
    assert not run.terminal and not phone_tasks.lookup(on, run.run_id)["ended_at"]
    assert run in phone_use._center(on, "phone-1").tasks
    ph.release.set()
    run.job.cancel()
    await asyncio.gather(run.job, return_exceptions=True)


# ---- 11-20 真机验收 P2：任务被停后，聊天里「现在可以 / 等我用完再做」询问卡仍可点 ----
# 根因：停止时 inbox.cancel() 只给等着的 future 放结果，wait_user 要等事件循环下一拍才醒来关卡；
# 可 finish()（唯一终态出口）同一拍就 _cancel_asks 把那个协程取消了，它的 _close_card 永远没执行 → 卡留着可点。
# 修法：finish 自己把收件箱里正等着的问句卡一并失效（和排队卡 run.choice 一样），不再依赖那个协程醒来。
def _pending_card_id(run):
    return run.inbox.pending.card


async def test_stop_while_asking_invalidates_the_ask_card(on, monkeypatch):
    ph, run = await _head_waiting(on, monkeypatch)
    pid = _pending_card_id(run)
    assert pid and not on.presentations.get(pid)["state"].get("selectedText")  # 停之前：卡是活的、可点
    await rpc(on).call("phone.tasks.stop", {"run_id": run.run_id}, None)
    await asyncio.sleep(0.1)
    assert not run.terminal and run.stopping
    st = on.presentations.get(pid)["state"]
    assert st.get("expired") is True and st.get("selectedText")  # 停后：卡作废，端上渲染成已选、不能再点
