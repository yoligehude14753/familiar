# 手机和 Core 之间的等待由 Core 定（G-C8-06）；Core 重启后手机晚连上先认领（N-C8-05）：还在跑的接回，做完的收结果，手机上也没了的维持中断。
# 跑：uv run pytest tests/test_phone_waits_restart.py
# ruff: noqa: F811  on 是从 test_phone_center 借来的 fixture，用例参数同名是 pytest 的用法
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import time

from test_phone_center import NEW, Phone, done, drain, on, rpc, until, use  # noqa: F401  on 是 fixture

from pam.phone import llm_proxy, phone_tasks, phone_use
from pam.base.tool_api import ToolContext


class LatePhone(Phone):
    """真手机的 attach：在跑的等它做完；不在跑、结果还留着的立刻给；都没有回 not_found。"""

    def __init__(self, *a, kept=None, **kw):
        super().__init__(*a, **kw)
        self.kept = kept or {}

    async def invoke(self, node_id, command, params, **kw):
        rid = params.get("run_id")
        if command == "phone.task.attach" and rid not in self.running:
            self.calls.append((command, dict(params)))
            if rid in self.kept:
                return {"ok": True, "result": self.kept[rid]}
            return {"ok": False, "error": {"code": "not_found", "message": "手机上没有这件任务"}}
        return await super().invoke(node_id, command, params, **kw)


def interrupted_by_restart(app, rid, token, told=1, started=None):
    """Core 重启、手机在宽限内没连回来：_expire_unclaimed 把它记成中断（told=1：已经跟发起的对话说过）。"""
    phone_tasks.record(app, rid, "phone-1", "main", "chat", "美团买水", "美团")
    phone_tasks.update(app, rid, token=token, step=4, last="点「去结算」")
    if started is not None:
        with app.db.write() as c:
            c.execute("UPDATE phone_runs SET started_at=? WHERE run_id=?", (started, rid))
    assert phone_tasks.interrupt_stale(app) == 1
    phone_tasks.update(app, rid, told=told)


async def test_waits_are_decided_by_core_and_sent_with_the_task(on, monkeypatch):
    seen = []

    async def task(ph, params):
        seen.append(params)
        return done()

    monkeypatch.setattr(on, "nodes", Phone(rpc(on), {"美团": task}))
    w = phone_use.waits(on)
    appr = max(on.sentinel.timeout_for(True), on.sentinel.timeout_for(False))
    assert w["approve_ms"] == int((appr + phone_use.REPLY_MARGIN_S) * 1000)
    assert w["ask_ms"] > max(phone_use.ASK_WAIT_S, phone_use.HANDOVER_WAIT_S, phone_use.PARK_S) * 1000
    assert w["max_run_ms"] == phone_use.MAX_RUN_S * 1000 and w["keep_result_ms"] == phone_use.KEEP_RESULT_S * 1000
    await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "美团买水"})
    await drain()
    assert seen and seen[0]["waits"] == w
    monkeypatch.setattr(on.sentinel, "timeout_for", lambda payment: 1200.0)  # 审批等待调长：手机那边跟着变
    assert phone_use.waits(on)["approve_ms"] == int((1200 + phone_use.REPLY_MARGIN_S) * 1000)


async def test_late_phone_still_running_is_relinked_not_killed(on, monkeypatch):
    ph = LatePhone(rpc(on), {})
    monkeypatch.setattr(on, "nodes", ph)
    interrupted_by_restart(on, "prun_l1", "tok-l1")
    assert phone_tasks.lookup(on, "prun_l1")["token"] == "tok-l1"  # 凭证留着，手机晚连上还能接
    ph.running["prun_l1"] = 6
    await phone_use.recover(on, "phone-1", set(NEW))
    run = phone_use._by_id("prun_l1")
    assert run is not None and run.adopted and run.relinked and "tok-l1" in llm_proxy.GRANTS
    assert not [p for p in ph.sent("phone.task.cancel") if p.get("force")]  # 没被当成没人认领的强行结束
    assert phone_tasks.lookup(on, "prun_l1")["status"] == "running"
    assert await until(lambda: "main" in on.told)
    item = phone_use.HANDOFF.undelivered("main")[0]
    assert "已经接上" in phone_use.HANDOFF.handoff_text(item)
    ph.attach_results["prun_l1"] = {"ok": True, "outcome": "done", "answer": "下单页停好了", "engine": "mika", "steps": 9}
    await drain()
    assert run.result["answer"] == "下单页停好了" and phone_tasks.lookup(on, "prun_l1")["status"] == "succeeded"


async def test_late_phone_already_done_hands_the_result_back(on, monkeypatch):
    ph = LatePhone(rpc(on), {}, kept={"prun_l2": {"ok": True, "outcome": "done", "answer": "买好了", "engine": "mika", "steps": 12}})
    monkeypatch.setattr(on, "nodes", ph)
    interrupted_by_restart(on, "prun_l2", "tok-l2")
    await phone_use.recover(on, "phone-1", set(NEW))
    await drain()
    run = phone_use._by_id("prun_l2")
    assert run is not None and run.result["answer"] == "买好了" and not run.relinked
    assert phone_tasks.lookup(on, "prun_l2")["outcome"] == "done" and "main" in on.told


async def test_late_phone_without_the_task_keeps_it_interrupted(on, monkeypatch):
    ph = LatePhone(rpc(on), {})
    monkeypatch.setattr(on, "nodes", ph)
    interrupted_by_restart(on, "prun_l3", "tok-l3")
    await phone_use.recover(on, "phone-1", set(NEW))
    assert ph.sent("phone.task.attach") == [{"run_id": "prun_l3"}]
    assert phone_use._by_id("prun_l3") is None and phone_tasks.lookup(on, "prun_l3")["status"] == "failed"


async def test_too_old_or_old_phone_is_not_reclaimed(on, monkeypatch):
    ph = LatePhone(rpc(on), {})
    monkeypatch.setattr(on, "nodes", ph)
    interrupted_by_restart(on, "prun_old", "tok-o", started=time.time() - phone_use.MAX_RUN_S - 60)
    ph.running["prun_old"] = 3
    await phone_use.recover(on, "phone-1", set(NEW))
    assert phone_use._by_id("prun_old") is None  # 超过任务总长：手机上那件是没人认领的，照旧由 Core 结束
    assert {"run_id": "prun_old", "force": True} in ph.sent("phone.task.cancel")


async def test_in_time_reconnect_collects_a_result_finished_while_core_was_down(on, monkeypatch):
    ph = LatePhone(rpc(on), {}, kept={"prun_d": {"ok": True, "outcome": "done", "answer": "订好了", "engine": "mika", "steps": 5}})
    monkeypatch.setattr(on, "nodes", ph)
    phone_tasks.record(on, "prun_d", "phone-1", "main", "chat", "订外卖", "美团")
    phone_tasks.update(on, "prun_d", token="tok-d")
    await phone_use.recover(on, "phone-1", set(NEW))
    await drain()
    assert phone_use._by_id("prun_d").result["answer"] == "订好了"
    assert phone_tasks.lookup(on, "prun_d")["outcome"] == "done"


async def test_recover_bg_handles_status_timeout_without_bg_failure(app, monkeypatch, caplog):
    """手机刚连上时 phone.task.status 探测超时会抛 OutcomeUnknown（保留任务与恢复凭据），
    后台恢复任务应记 WARNING 干净退出，不打 ERROR 堆栈、不污染 bg.failures。"""
    import logging
    from pam.phone import phone_use
    from pam.base.outcome import OutcomeUnknown

    called = []
    async def boom_status(*a, **kw):
        called.append(a)
        raise OutcomeUnknown("unknown", "手机任务状态没问到，保留任务和恢复凭据")

    monkeypatch.setattr(phone_use, "_status", boom_status)
    with caplog.at_level(logging.WARNING, logger="pam.phone.phone_use"):
        t = app.job_manager.spawn(phone_use._recover_bg(app, "phone-timeout-test", {"phone.task.status"}), name="phone_use.recover")
        await t
    assert len(called) == 1
    assert any(r.levelno == logging.WARNING and "phone-timeout-test" in r.getMessage() for r in caplog.records)
    assert not [f for f in app.job_manager.bg.failures if f.get("name") == "phone_use.recover"]


async def test_wait_user_task_tracked_by_bg_and_cancelled_before_db_close(on):
    """Physical K20 Pro S12 regression: phone.task.ask 的 wait_user 经 bg.spawn 登记，
    关停时 bg.stop_all 必须在 db.close 之前取消并收尾（不留到 asyncio.run 收尾时写已关闭数据库炸 ProgrammingError）。"""
    import asyncio
    from types import SimpleNamespace
    from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
    from pam.phone import llm_proxy, phone_tasks, phone_use
    from pam.runtime import shutdown

    rid = "prun_bg_ask_1"
    phone_tasks.record(on, rid, "phone-1", "main", "chat", "打开设置", "设置")
    tok = llm_proxy.grant("phone-1", rid, 300)
    run = phone_use.Run(
        token=tok, run_id=rid, node_id="phone-1", goal="打开设置",
        ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
        message_id=None, params={},
    )
    run._app = on
    run.job = asyncio.create_task(asyncio.sleep(60))
    phone_use.RUNS[tok] = run
    ask_route = next(r.fn for r in phone_use.routes(on) if r.name == "phone.task.ask")
    caller = asyncio.create_task(ask_route(
        {"run_token": tok, "ask_key": "k-bg-1", "question": "现在占用屏幕可以吗？", "options": ["可以", "稍后"], "consent": True},
        None,
    ))
    for _ in range(30):
        if "phone_use.wait_user" in on.job_manager.bg.names("task"):
            break
        await asyncio.sleep(0.02)
    assert "phone_use.wait_user" in on.job_manager.bg.names("task")
    shutdown.begin()
    try:
        left = await on.job_manager.stop_all(2.0)
        assert "phone_use.wait_user" not in left
        assert "phone_use.wait_user" not in on.job_manager.bg.names("task")
        res = await asyncio.gather(caller, return_exceptions=True)
        assert isinstance(res[0], asyncio.CancelledError)  # 关停时不回 {"stop": True} 给手机，避免误杀在跑任务
    finally:
        shutdown.reset()
        run.job.cancel(); phone_use.RUNS.pop(tok, None)
        llm_proxy.revoke(tok)


async def test_approve_task_shutdown_raises_cancelled_without_voiding_stopped(on):
    """Codex P1 regression: Core 正常关停取消 phone_use.approve 时，
    (1) 不把待批审批卡错标成 via=stopped 作废；(2) 不回 stopped/denied 给仍在连接的手机。"""
    import asyncio
    from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
    from pam.phone import llm_proxy, phone_tasks, phone_use
    from pam.runtime import shutdown

    rid = "prun_bg_apr_1"
    phone_tasks.record(on, rid, "phone-1", "main", "chat", "发微信", "微信")
    tok = llm_proxy.grant("phone-1", rid, 300)
    run = phone_use.Run(
        token=tok, run_id=rid, node_id="phone-1", goal="发微信",
        ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
        message_id=None, params={},
    )
    run._app = on
    run.job = asyncio.create_task(asyncio.sleep(60))
    phone_use.RUNS[tok] = run
    apr_route = next(r.fn for r in phone_use.routes(on) if r.name == "phone.task.approve")
    caller = asyncio.create_task(apr_route(
        {
            "run_token": tok, "approve_key": "k-apr-bg-1",
            "app": "com.tencent.mm", "app_name": "微信", "label": "发送",
            "detail": "发消息给张三", "reason": "对外发送需确认", "risk": "outbound", "risk_source": "model",
        },
        None,
    ))
    for _ in range(50):
        if "phone_use.approve" in on.job_manager.bg.names("task") and on.sentinel.list("pending"):
            break
        await asyncio.sleep(0.02)
    assert "phone_use.approve" in on.job_manager.bg.names("task")
    pending = on.sentinel.list("pending")
    assert pending
    aid = pending[0]["approval_id"]
    shutdown.begin()
    try:
        left = await on.job_manager.stop_all(2.0)
        assert "phone_use.approve" not in left
        res = await asyncio.gather(caller, return_exceptions=True)
        assert isinstance(res[0], asyncio.CancelledError)
        row = on.db.one("SELECT status FROM approvals WHERE approval_id=?", (aid,))
        assert row["status"] == "pending"  # 关停时不标成 stopped 作废，交由重启 expire_stale 统一收口
    finally:
        shutdown.reset()
        run.job.cancel()
        phone_use.RUNS.pop(tok, None)
        llm_proxy.revoke(tok)
