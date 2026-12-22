# 手机任务 Core 侧无进展看门狗（F18：时钟任务 step=0 停 8 分钟没人收，STUCK_MIN 是手机自己的 StallClock、手机没在跑循环时不触发）
# 和喊停回执的真实性（F19：reached_phone 只在手机真的回确认时才为 true；Core 判结束后手机还在报的旧任务进度明确丢弃）。
# 跑：uv run pytest tests/test_phone_stall_and_ack.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import logging

import pytest

from pam.base.tool_api import ToolContext
from pam.phone import phone_center, phone_tasks, phone_use

from test_phone_center import NEW, Phone, done, drain, on, rpc, until, use  # noqa: F401

pytestmark = pytest.mark.asyncio
EXCLUSIVE = {"sdk": 35, "low_ram": False, "user_max": 2, "exclusive": True, "pausable": True}


async def _hang(ph, params):
    await asyncio.Event().wait()


async def _done(ph, params):
    return done("好了")


def _phone(on, monkeypatch, scripts, cls=Phone):
    ph = cls(rpc(on), scripts, cmds=NEW, parallel=EXCLUSIVE)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    monkeypatch.setattr(phone_use, "STOP_GRACE_S", 0.05)
    return ph


async def _run(on, goal, sid="main"):
    out = await use(on)(on, ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": goal})
    return phone_use._by_id(out["run_id"])


def _fast_stall(monkeypatch, stall=0.4):
    monkeypatch.setattr(phone_use, "STALL_S", stall)
    monkeypatch.setattr(phone_use, "STALL_TICK_S", 0.03)


async def test_step_zero_task_with_no_progress_is_reaped_and_frees_the_queue(on, monkeypatch):
    ph = _phone(on, monkeypatch, {"时钟": _hang, "淘宝": _done})
    _fast_stall(monkeypatch, 600.0)  # 排好队之前别让看门狗到点：用例自己的两次派单在慢机器上可能比一个短阈值还久
    run = await _run(on, "时钟定个闹钟")
    nxt = await _run(on, "淘宝看物流", sid="ses_b")
    assert nxt.phase == phone_center.QUEUED
    monkeypatch.setattr(phone_use, "STALL_S", 0.2)  # 看门狗每个 tick 现读 STALL_S：队排好了再让它到点
    assert await until(lambda: run.terminal, n=1500)
    assert run.result["stuck"] is True and run.result["outcome"] == "failed" and "还没做出第一步" in run.result["message"]
    row = phone_tasks.lookup(on, run.run_id)
    assert row["status"] != "running" and row["ended_at"]
    assert await until(lambda: nxt.phase != phone_center.QUEUED, n=1500)
    # 强制取消是收尾时另起的任务，不是 finish 里同步做完的：等它真的发出去，别在「放行」的同一个事件循环轮次里就去查
    assert await until(lambda: any(c[0] == "phone.task.cancel" and c[1].get("force") for c in ph.calls), n=1500)  # 让手机强制收屏
    assert await until(lambda: any(c[0] == "phone.task" and c[1]["goal"] == "淘宝看物流" for c in ph.calls), n=1500)
    order = [c[0] + ("!" if c[1].get("force") else "") for c in ph.calls if c[0] in ("phone.task.cancel", "phone.task")]
    assert order == ["phone.task", "phone.task.cancel!", "phone.task"], order  # 先喊停手机上这件、再放行下一件（独占的手机上，下一件的 phone.task 不能先到）


async def test_progress_keeps_the_watchdog_quiet(on, monkeypatch):
    async def steady(ph, params):
        for i in range(1, 30):
            await ph.call("phone.task.progress", {"run_token": params["run_token"], "step": i, "text": f"点第{i}下"})
            await asyncio.sleep(0.05)
        return done("好了")
    _phone(on, monkeypatch, {"美团": steady})
    _fast_stall(monkeypatch, 0.4)
    run = await _run(on, "美团买水")
    # 等事件而不是等秒数：跑到第 10 步（= 0.5 秒，已经比 STALL_S 长）时还不能被收掉；差一次 sleep 的边界不算判据
    assert await until(lambda: len(run.progress) >= 10, n=1500)
    assert not run.terminal
    assert await until(lambda: run.terminal, n=600)
    assert (run.result or {}).get("outcome") == "done"


async def test_watchdog_tick_that_overran_is_not_charged_to_the_phone(on, monkeypatch):
    """看门狗自己那一 tick 被拖过了 STALL_S（慢写事务 / 事件循环被占住）：这段空档不能算手机没进展。
    手机一直在报进展，只是这边晚了一点——用时钟跳一下模拟（确定性的，不靠真等）。"""
    class _Clock:
        def __init__(self, real):
            self.real, self.jump = real, 0.0

        def time(self):
            return self.real.time() + self.jump

    clock = _Clock(phone_use.time)
    monkeypatch.setattr(phone_use, "time", clock)
    async def steady(ph, params):
        for i in range(1, 20):
            await ph.call("phone.task.progress", {"run_token": params["run_token"], "step": i, "text": f"点第{i}下"})
            await asyncio.sleep(0.05)
        return done("好了")
    _phone(on, monkeypatch, {"美团": steady})
    _fast_stall(monkeypatch, 0.4)
    run = await _run(on, "美团买水")
    assert await until(lambda: run.progress, n=1500)  # 已经开工、报过进展
    clock.jump = 5.0  # 下一个 tick 回来时「已经过去 5 秒」：这一 tick 被拖住了
    assert await until(lambda: len(run.progress) >= 4, n=1500)
    assert not run.terminal  # 不是手机的错：不收
    assert await until(lambda: run.terminal, n=1500)
    assert (run.result or {}).get("outcome") == "done" and not (run.result or {}).get("stuck")


async def test_waiting_for_the_user_is_not_counted_as_stalled(on, monkeypatch):
    async def asker(ph, params):
        r = await ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "ask", "question": "选哪家？", "options": ["甲店", "乙店"], "ask_key": "k"})
        return done(r.get("answer") or "好了")
    _phone(on, monkeypatch, {"美团": asker})
    _fast_stall(monkeypatch, 0.3)
    run = await _run(on, "美团买水")
    assert await until(lambda: run.phase == phone_center.WAITING_USER)
    await asyncio.sleep(0.8)
    assert not run.terminal and run.phase == phone_center.WAITING_USER  # 等用户的时间不算没进展
    run.inbox.pending.future.cancel()


class _NoAck(Phone):
    """手机收到 phone.task.cancel 回一个空包（没有 cancelled 字段）：这不是确认。"""
    async def invoke(self, node_id, command, params, **kw):
        if command == "phone.task.cancel":
            self.calls.append((command, dict(params)))
            return {"ok": True, "result": {}}
        return await super().invoke(node_id, command, params, **kw)


class _Timeout(Phone):
    async def invoke(self, node_id, command, params, **kw):
        if command == "phone.task.cancel":
            self.calls.append((command, dict(params)))
            await asyncio.sleep(60)
        return await super().invoke(node_id, command, params, **kw)


async def test_reached_phone_is_true_only_when_the_phone_acked(on, monkeypatch):
    _phone(on, monkeypatch, {"设置": _hang})
    run = await _run(on, "设置里改个东西")
    assert await until(lambda: run.job is not None)
    out = await phone_use.stop(on, run, "用户停止")
    assert out["status"] == "stopping" and out["reached_phone"] is True and "phone_cancelled" not in out  # 手机回了 {cancelled: …}，但这是 Core 收尾用的，不进客户端返回
    await drain()


async def test_empty_ack_and_timeout_are_not_reached(on, monkeypatch, caplog):
    monkeypatch.setattr(phone_use, "CONFIRM_WAIT_S", 0.3)  # 手机始终不确认停下，drain 要等到确认上限计时收尾；默认 10 分钟
    for cls in (_NoAck, _Timeout):
        _phone(on, monkeypatch, {"设置": _hang}, cls)
        monkeypatch.setattr(phone_use, "CANCEL_SEND_S", 0.1)
        run = await _run(on, f"设置里改个东西 {cls.__name__}")
        assert await until(lambda: run.job is not None)
        with caplog.at_level(logging.WARNING):
            out = await phone_use.stop(on, run, "用户停止")
        assert out["reached_phone"] is False, cls.__name__
        await asyncio.sleep(0.4)
        await drain()
    assert any("没得到手机的确认" in r.getMessage() for r in caplog.records)
    assert any("喊停没送到手机" in r.getMessage() and "TimeoutError" in r.getMessage() for r in caplog.records)  # 超时异常的文本是空的，日志不再只剩一个冒号


class _Offline(Phone):
    """手机断线：phone.task.cancel 发不出去（NodeError），down 置 False 后恢复正常。"""
    down = True

    async def invoke(self, node_id, command, params, **kw):
        if command == "phone.task.cancel" and self.down:
            self.calls.append((command, dict(params)))
            from pam.mesh.nodes import NodeError
            raise NodeError("命令已发到节点，还没回结果连接已断开，结果未知", "unknown")
        return await super().invoke(node_id, command, params, **kw)


async def test_force_cancel_lost_to_a_disconnect_is_resent_after_reconnect(on, monkeypatch):
    """11-23 prun_ef1b562530bc：Core 收掉任务时手机正好断线，「喊停没送到手机」只记一行日志就算了，手机后台屏上那件事可能还在做。
    指名道姓的强制喊停没得到确认要记下来，手机重连（node.register）后补发，得到确认才销账。"""
    monkeypatch.setattr(phone_use, "PENDING_CANCELS", {})
    ph = _phone(on, monkeypatch, {"设置": _hang}, _Offline)
    assert await phone_use._cancel_on_phone(on, "phone-1", "prun_lost", force=True) is None
    assert phone_use.PENDING_CANCELS == {"phone-1": {"prun_lost"}}
    sent_while_down = len(ph.sent("phone.task.cancel"))
    ph.down = False
    phone_use.on_node_registered(on, "phone-1", list(NEW))  # 手机重连
    assert await until(lambda: len(ph.sent("phone.task.cancel")) > sent_while_down, n=1500)
    assert ph.sent("phone.task.cancel")[-1] == {"run_id": "prun_lost", "force": True}
    assert await until(lambda: not phone_use.PENDING_CANCELS, n=1500)  # 手机回了确认才销账
    await drain()


async def test_only_named_force_cancels_are_remembered(on, monkeypatch):
    """不带 run_id 的喊停（手机上全部）和温和喊停不记：补发出去会误伤重连后新开的任务，或者手机本来就会自己收尾。"""
    monkeypatch.setattr(phone_use, "PENDING_CANCELS", {})
    _phone(on, monkeypatch, {"设置": _hang}, _Offline)
    assert await phone_use._cancel_on_phone(on, "phone-1", None, force=True) is None
    assert await phone_use._cancel_on_phone(on, "phone-1", "prun_soft", force=False) is None
    assert phone_use.PENDING_CANCELS == {}


async def test_unconfirmed_cancel_stays_queued_until_the_phone_answers(on, monkeypatch):
    """重连后补发时手机又掉线：不丢、不重复记，留给下一次重连。"""
    monkeypatch.setattr(phone_use, "PENDING_CANCELS", {"phone-1": {"prun_a"}})
    ph = _phone(on, monkeypatch, {"设置": _hang}, _Offline)
    await phone_use._resend_pending_cancels(on, "phone-1")  # 手机还是断着
    assert phone_use.PENDING_CANCELS == {"phone-1": {"prun_a"}}
    ph.down = False
    await phone_use._resend_pending_cancels(on, "phone-1")
    assert phone_use.PENDING_CANCELS == {}


async def test_progress_after_core_ended_the_run_is_dropped(on, monkeypatch, caplog):
    ph = _phone(on, monkeypatch, {"时钟": _hang, "淘宝": _hang})
    run = await _run(on, "时钟定个闹钟")
    old = run.token
    await phone_use.stop(on, run, "用户停止")
    assert await until(lambda: run.terminal)
    nxt = await _run(on, "淘宝看物流", sid="ses_b")
    assert await until(lambda: nxt.phase == phone_center.RUNNING)
    before = (list(run.progress), phone_tasks.lookup(on, run.run_id)["step"], list(nxt.progress))
    from pam.base.rpc_base import RpcError
    with caplog.at_level(logging.WARNING):
        with pytest.raises(RpcError) as ei:
            await ph.call("phone.task.progress", {"run_token": old, "step": 7, "text": "旧任务还在点"})
    assert ei.value.code == "not_found" and "已丢弃" in str(ei.value)
    assert (list(run.progress), phone_tasks.lookup(on, run.run_id)["step"], list(nxt.progress)) == before  # 旧的、新的都没被碰
    assert run.late == 1 and any("手机仍在上报" in r.getMessage() for r in caplog.records)


async def test_startup_assertion_catches_rpc_limit_shorter_than_the_wait(on, monkeypatch):
    from pam.base import limits
    monkeypatch.setattr(limits, "route_limits", lambda route: (600.0, 0))
    with pytest.raises(RuntimeError, match="phone.task.ask"):
        phone_use.routes(on)


async def test_watchdog_exits_when_the_coroutine_is_gone_and_does_not_hold_up_shutdown(on, monkeypatch):
    """协程没了（关停取消 / 异常）后看门狗自己退出：不能挂着 STALL_S 之后再对手机发强制取消（test_shutdown_restart 里表现为等 6 分钟再多一条取消）。"""
    _phone(on, monkeypatch, {"设置": _hang})
    _fast_stall(monkeypatch, 0.3)
    run = await _run(on, "设置里改个东西")
    assert await until(lambda: run.job is not None)
    run.job.cancel()
    await asyncio.gather(run.job, return_exceptions=True)
    await asyncio.sleep(0.6)  # 比 STALL_S 长
    watchers = [t for t in asyncio.all_tasks() if "_watch_stall" in repr(t) and not t.done()]
    assert not watchers
