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
