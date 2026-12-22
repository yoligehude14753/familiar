# 手机任务停得掉、不互相打断、重启找回（产品 11-11 §2.3，docs/design/phone-tasks.md）。
# 跑：uv run pytest tests/test_phone_tasks.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from pam.phone import llm_proxy, phone_tasks, phone_use
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext
from conftest import bg_tasks, mk

REAL_DETACHED = phone_use.detached


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


def phone(node_id="phone-1"):
    return {"node_id": node_id, "platform": "android", "online": True,
            "commands": [{"name": c} for c in ("phone.task", "phone.task.status", "phone.task.cancel")]}


class Phone:
    """假手机：phone.task 由 on_task 决定怎么跑；cancel 记下来并让在跑的那件结束（honor=False 时假装没听见）。"""

    def __init__(self, on_task=None, honor=True):
        self.nodes, self.calls = [phone()], []
        self.on_task, self.honor = on_task, honor
        self.stopped = asyncio.Event()
        self.running: str | None = None

    def list(self):
        return self.nodes

    def online(self, node_id):
        return True

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((command, dict(params)))
        if command == "phone.task.cancel":
            if self.honor or params.get("force"):
                self.stopped.set()
            return {"ok": True, "result": {"cancelled": self.running is not None}}
        if command == "phone.task.status":
            return {"ok": True, "result": {"running": self.running is not None, "run_id": self.running, "step": 3, "last": "点 @e4"}}
        if command == "phone.task":
            return await self.on_task(self, params)
        return {"ok": False, "error": {"code": "invalid", "message": command}}

    def cancels(self):
        return [p for c, p in self.calls if c == "phone.task.cancel"]


@pytest.fixture(autouse=True)
def _waits_for_result(monkeypatch):
    """这些用例测操作器本身：派出去照旧等到有结果。看得见的对话派出去这一轮就结束（R3-01）另见 test_phone_tasks 的 detached 用例。"""
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    phone_use._SEEN_NODES.clear()
    phone_use.CENTERS.clear()  # 别的用例留下的调度和手机并发上限（node_id 都叫 phone-1）
    phone_use.CAPS.clear()
    app.sentinel.poll_s = 0.02
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    return app


def use(app):
    return app.tools.get("phone.use").handler


async def until(pred, n=300):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.01)
    return False


async def drain():
    await asyncio.gather(*(r.job for r in phone_use.RUNS.values() if r.job is not None), return_exceptions=True)
    await asyncio.gather(*bg_tasks("phone_use."), return_exceptions=True)


async def test_stop_while_waiting_for_approval_really_ends_the_task(on, monkeypatch):
    """11-11 现场：任务停在待批的卡上，cancel 三次回 cancelled:true 仍 running。现在：卡作废 → 手机那次 approve 立刻拿到「已停」→ 任务结束。"""
    rpc, answers = Rpc(on, background=lambda c: None), []

    async def task(ph, params):
        ph.running = params["run_id"]
        p = {"run_token": params["run_token"], "risk": "outbound", "label": "提交评价", "app": "com.xunmeng.pinduoduo", "app_name": "拼多多",
             "detail": "宝贝很好", "approve_key": "k1"}
        answers.append(await rpc.call("phone.task.approve", p, Conn({"phone-1"})))  # 等卡（手机上这一步挂着）
        ph.running = None
        return {"ok": True, "result": {"ok": False, "outcome": "stopped", "message": "已按要求停下", "engine": "mika", "steps": 4}}

    monkeypatch.setattr(on, "nodes", Phone(task))
    first = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "给拼多多最近一单写好评"})
    rid = first["run_id"]
    assert await until(lambda: on.db.one("SELECT 1 FROM approvals WHERE turn_id=? AND status='pending'", (rid,)) is not None)
    assert (await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": rid, "wait_s": 0}))["status"] == "waiting_approval"

    assert phone_use.user_stopped(on, "main") == 1  # 删掉发起它的对话（Agent.stop_and_wait 调它）
    assert await until(lambda: bool(answers), 200)
    assert answers[0]["allowed"] is False and answers[0]["decision"] == "voided" and answers[0]["stop"] is True
    assert on.db.one("SELECT status FROM approvals WHERE turn_id=?", (rid,))["status"] == "timed_out"
    await drain()
    done = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": rid})
    assert done["status"] == "finished" and done["outcome"] == "stopped"
    assert {"run_id": rid} in on.nodes.cancels()
    assert phone_tasks.lookup(on, rid)["status"] == "cancelled"


async def test_chat_stop_leaves_the_phone_task_but_deleting_the_chat_stops_it(on, monkeypatch):
    """R3-01：聊天的停止键只停这一轮回复，手机上的任务照做（要停点卡上的停止）；删掉发起它的对话才连带停。"""
    seen = []
    monkeypatch.setattr(phone_use, "user_stopped", lambda app, sid, why="": seen.append(sid) or 1)
    on.agent.cancel("ses_x")
    assert seen == []
    await on.agent.stop_and_wait(["ses_x"], timeout_s=0.1)
    assert seen == ["ses_x"]


def _gated(gate):
    async def task(ph, params):
        ph.running = params["run_id"]
        await gate.wait()
        ph.running = None
        return {"ok": True, "result": {"ok": True, "outcome": "done", "message": "已签收，放在丰巢", "engine": "mika", "steps": 3}}
    return task


async def test_chat_dispatch_ends_the_turn_and_the_result_comes_back_by_handoff(on, monkeypatch):
    """看得见的对话派出去马上回 working（这一轮结束），做完由交回回合说；停止汇报说手机那件还在做。"""
    from pam.phone import phone_card
    from pam.jobs import stop_report

    monkeypatch.setattr(phone_use, "detached", REAL_DETACHED)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 30)  # 真等的话这里会卡 30 秒
    handed = []
    monkeypatch.setattr(on.agent.recovery, "handoff_ready", lambda sid: handed.append(sid))
    gate = asyncio.Event()
    monkeypatch.setattr(on, "nodes", Phone(_gated(gate)))
    r = await asyncio.wait_for(use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看猫抓板物流"}), 2)
    assert r["kind"] == "working" and r["note"] == phone_use.DISPATCHED and "停止" in r["note"]
    assert [x.run_id for x in phone_use.going("main")] == [r["run_id"]]
    lines = stop_report.going_lines([("phone", phone_card.title_of(x)) for x in phone_use.going("main")], "zh")
    assert len(lines) == 1 and "没有跟着停" in lines[0] and "手机任务" in lines[0] and "交办的事" in lines[0]
    assert "还在做" in stop_report.note("zh", None, [("phone", "淘宝看猫抓板物流")])
    monkeypatch.setattr(phone_use, "STATUS_WAIT_S", 0.2)
    st = await asyncio.wait_for(use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": r["run_id"], "wait_s": 999}), 2)
    assert st["kind"] == "working"  # status 等多久由 STATUS_WAIT_S 封顶，不照模型给的长等
    gate.set()
    await drain()
    assert await until(lambda: "main" in handed)
    items = phone_use.HANDOFF.undelivered("main")
    assert items and "已签收" in phone_use.HANDOFF.handoff_text(items[0])
    assert phone_use.going("main") == []


async def test_scheduled_run_dispatch_says_the_run_will_continue(on, monkeypatch):
    monkeypatch.setattr(phone_use, "detached", REAL_DETACHED)
    gate = asyncio.Event()
    monkeypatch.setattr(on, "nodes", Phone(_gated(gate)))
    sid = on.session_store.new_session("task", title="查快递", parent_id="job_x", context={"job_id": "job_x"})
    r = await asyncio.wait_for(use(on)(on, ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看猫抓板物流"}), 2)
    assert r["kind"] == "working" and r["note"] == phone_use.DISPATCHED_WORKER
    assert phone_use.pending(sid) == [r["run_id"]]
    sub = on.session_store.new_session("subagent", title="子任务")
    assert phone_use.detached(on, sub) is False  # 子 agent 没有续跑：照旧等到有结果
    gate.set()
    await drain()


async def test_scheduled_run_frees_its_slot_and_continues_when_the_phone_is_back(on, fake_llm, monkeypatch):
    """T-034：定时运行派了手机任务 → 这一轮结束、运行记录仍 running、不发中间话、并发位让出；手机做完 → 同一会话接着一轮，写完才发结果。"""
    from conftest import tool_call
    from pam.tasking.tasks import Scheduler

    monkeypatch.setattr(phone_use, "detached", REAL_DETACHED)
    gate = asyncio.Event()
    monkeypatch.setattr(on, "nodes", Phone(_gated(gate)))
    t = on.tasks.create("查快递", "淘宝看猫抓板物流，告诉我到哪了", "interval@1h")
    with on.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=1 WHERE job_id=?", (t["job_id"],))
    sched = mk(on, Scheduler, concurrency=1)
    fake_llm.push(tool_call("phone.use", action="run", goal="打开淘宝看猫抓板那单的物流", app_hint="淘宝"), "派给手机去查了。")
    n_main = len(on.session_store.history("main"))
    assert await sched.tick() >= 1
    await asyncio.wait_for(asyncio.gather(*sched.running), 5)
    run = on.tasks.runs(t["job_id"])[0]
    assert run["status"] == "running" and not run["message_id"]
    assert len(on.session_store.history("main")) == n_main  # 「派给手机去查了」是中间话，不发
    assert on.job_manager.resources.usage("scheduled").occupied == 0  # 等手机时不占执行资源
    assert on.tasks.running_run(t["job_id"]) == run["run_id"]  # 同一任务不会再起一份

    fake_llm.push("猫抓板已签收，放在丰巢。")
    gate.set()
    assert await until(lambda: on.tasks.runs(t["job_id"])[0]["status"] == "succeeded", 500)
    run = on.tasks.runs(t["job_id"])[0]
    last = on.session_store.history("main")[-1]
    assert last["message_id"] == run["message_id"] and last["content"] == "猫抓板已签收，放在丰巢。"
    assert "接着这次运行往下做" in fake_llm.calls[-1]["messages"][-1]["content"]
    assert on.tasks.phone_waits == {}
    await drain()


def test_run_that_dispatched_phone_tasks_is_not_redone_on_timeout(on):
    t = on.tasks.create("查快递", "淘宝看物流", "interval@1h")
    # 失败且没派过手机：照旧重试；派过手机：不重做。超时（派没派过）都不自动重做（R-04，test_task_system.py）
    for phoned, retry in ((False, "retry"), (True, None)):
        rid = f"run_{phoned}"
        with on.db.write() as c:
            c.execute("UPDATE tasks SET retry_count=0 WHERE job_id=?", (t["job_id"],))
            c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at) VALUES(?,?,?,?,?,?)", (rid, t["job_id"], "scheduled", "running", 1, 1))
        on.tasks._finish(on.tasks.get(t["job_id"]), rid, "scheduled", "failed", "", "boom", None, phoned=phoned)
        child = on.db.one("SELECT run_id FROM task_runs WHERE continues_run_id=? AND status='queued'", (rid,))
        assert bool(child) == (retry == "retry")


async def test_approval_wait_gives_the_scheduled_slot_back(app):
    from pam.jobs import run_center

    quota = app.job_manager.resources
    quota.set_capacity("scheduled", 1)
    slot = run_center.Slot(app, "scheduled", "run-wait")
    await slot.acquire()
    token = run_center.SLOT.set(slot)
    try:
        async with run_center.yielded():
            assert quota.has_room("scheduled")  # 等审批时不占执行资源：别的定时任务这时拿得到
            async with run_center.yielded():
                assert quota.has_room("scheduled")
        assert not quota.has_room("scheduled") and slot.held
    finally:
        run_center.SLOT.reset(token)
        slot.release()
    assert quota.has_room("scheduled")
    async with run_center.yielded():  # 不在定时运行里：什么都不做
        pass


async def test_waiting_turn_cancelled_is_not_recorded_as_user_stop(on, monkeypatch):
    """等结果的那一轮被取消（外层超时 / 被停下）：手机那件收掉，但记成 caller，不算「用户按了停止」（N-C8-03）。"""
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 30)
    gate = asyncio.Event()
    monkeypatch.setattr(on, "nodes", Phone(_gated(gate)))
    turn = asyncio.create_task(use(on)(on, ToolContext(session_id="ses_sub", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看猫抓板物流"}))
    assert await until(lambda: bool(phone_use.RUNS))
    run = next(iter(phone_use.RUNS.values()))
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert await until(lambda: bool(on.nodes.cancels()))
    assert run.stopped_by == "caller"
    gate.set()
    await drain()


async def test_another_session_cannot_stop_or_cancel_it(on, monkeypatch):
    async def task(ph, params):
        ph.running = params["run_id"]
        await ph.stopped.wait()
        ph.running = None
        return {"ok": True, "result": {"ok": False, "outcome": "stopped", "message": "停了", "engine": "mika", "steps": 1}}

    monkeypatch.setattr(on, "nodes", Phone(task))
    mine = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    rid = (await use(on)(on, mine, {"action": "run", "goal": "美团买一桶景田"}))["run_id"]
    other = ToolContext(session_id="ses_side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    by_id = await use(on)(on, other, {"action": "stop", "run_id": rid})
    assert by_id["cancelled"] is False and by_id["code"] == "not_yours"
    blind = await use(on)(on, other, {"action": "stop", "device_id": "phone-1"})
    assert blind["cancelled"] is False and blind["code"] == "not_yours" and "主聊天" in blind["error"]
    inv = await on.tools.get("device.invoke").handler(on, other, {"node_id": "phone-1", "command": "phone.task.cancel", "params": {}})
    assert "不能用 device.invoke" in inv["error"]
    inv = await on.tools.get("device.invoke").handler(on, other, {"node_id": "phone-1", "command": "phone.task", "params": {"goal": "x"}})
    assert "phone.use" in inv["error"]
    assert on.nodes.cancels() == []  # 别的对话一条 cancel 都没发出去

    queued = await use(on)(on, other, {"action": "run", "goal": "淘宝看物流"})  # 手机在忙：排队，不教它去停别人的
    assert queued["status"] == "queued" and queued["kind"] == "queued" and queued["position"] == 1
    assert queued["busy_with"]["run_id"] == rid and "不要去停" in queued["note"] and "主聊天" in queued["note"]
    assert (await use(on)(on, mine, {"action": "stop"}))["cancelled"] is True  # 发起它的对话能停
    await drain()
    await drain()


async def test_core_ends_the_task_itself_when_the_phone_does_not_stop(on, monkeypatch):
    """旧版手机挂在等模型里听不见 cancel：喊停后先占着等手机确认，最多等 CONFIRM_WAIT_S（用户 11-29 定 10 分钟）；
    到点还没确认，Core 自己收尾、记「结果不确定」、放开手机，并补一条 force 让手机收掉后台屏。"""
    monkeypatch.setattr(phone_use, "STOP_GRACE_S", 0.1)
    monkeypatch.setattr(phone_use, "CONFIRM_WAIT_S", 0.3)

    async def task(ph, params):
        ph.running = params["run_id"]
        await asyncio.Event().wait()  # 永远不交结果

    ph = Phone(task, honor=False)
    monkeypatch.setattr(on, "nodes", ph)
    rid = (await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "看拼多多待收货"}))["run_id"]
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "stop", "run_id": rid})
    assert out["cancelled"] is True and out["status"] == "stopping"
    st = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": rid, "wait_s": 0})
    assert st["status"] == "stopping" and "最多等 10 分钟" in st["note"]
    run = phone_use._by_id(rid)
    for _ in range(200):
        if run.terminal:
            break
        await asyncio.sleep(0.02)
    await drain()
    done = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": rid})
    assert done["status"] == "finished" and run.result["unconfirmed_stop"] is True
    assert {"run_id": rid, "force": True} in ph.cancels()


async def test_phone_busy_with_an_orphan_is_cleaned_up_and_resent(on, monkeypatch):
    """Core 重启过：手机上还挂着一件没人等的旧任务、报 busy。Core 结束它（force）再发一次，不让用户去退 App。"""
    tries = []

    async def task(ph, params):
        tries.append(params["run_token"])
        if len(tries) == 1:
            ph.running = "prun_old"
            return {"ok": False, "error": {"code": "busy", "message": "手机上另一件任务还没结束"}}
        return {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "待收货 2 单", "engine": "mika", "steps": 3}}

    ph = Phone(task)
    orig = ph.invoke

    async def invoke(node_id, command, params, **kw):
        out = await orig(node_id, command, params, **kw)
        if command == "phone.task.cancel" and params.get("force"):
            ph.running = None
        return out

    monkeypatch.setattr(ph, "invoke", invoke)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 5)
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "看拼多多待收货"})
    assert out["outcome"] == "done" and len(tries) == 2 and tries[0] != tries[1]
    assert {"run_id": "prun_old", "force": True} in ph.cancels()
    assert tries[0] not in llm_proxy.GRANTS and tries[1] not in llm_proxy.GRANTS


async def test_accessibility_turned_off_midway_says_how_to_turn_it_on(on, monkeypatch):
    """T-376：做到一半无障碍被关，手机报 accessibility_off。不按内部错误结束：照实说被关了、给打开路径、开好接着做。"""
    async def task(ph, params):
        return {"ok": False, "error": {"code": "accessibility_off", "message": "做到一半，手机上 Familiar 的无障碍被关了"}}

    monkeypatch.setattr(on, "nodes", Phone(task))
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 5)
    out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "看拼多多待收货"})
    text = json.dumps(out, ensure_ascii=False)
    assert out["outcome"] == "failed" and "无障碍被关了" in text and "去开启" in text and "已下载的应用" in text and "接着做" in text
    assert "internal" not in text


async def test_restart_marks_live_runs_interrupted_and_status_says_where(on):
    phone_tasks.record(on, "prun_r1", "phone-1", "main", "chat", "美团买水", "美团")
    phone_tasks.update(on, "prun_r1", step=7, last="点「去结算」")
    phone_tasks.record(on, "prun_r2", "phone-1", "main", "chat", "看物流", None)
    phone_tasks.update(on, "prun_r2", status="succeeded", outcome="done", message="待收货 2 单")
    assert phone_tasks.interrupt_stale(on) == 1
    st = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": "prun_r1"})
    assert st["outcome"] == "interrupted" and "第 7 步" in st["message"] and "不要问用户" in st["message"]
    assert (await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": "prun_r2"}))["outcome"] == "done"
    nope = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": "prun_zz"})
    assert "不要问用户手机上做到哪了" in nope["error"]


async def test_node_register_after_restart_ends_the_orphan(on, monkeypatch):
    ph = Phone()
    ph.running = "prun_old"
    monkeypatch.setattr(on, "nodes", ph)
    phone_use.on_node_registered(on, "phone-1", [{"name": "phone.task.status"}])
    phone_use.on_node_registered(on, "phone-1", [{"name": "phone.task.status"}])  # 同一进程里只查一次
    assert await until(lambda: bool(ph.cancels()))
    assert ph.cancels() == [{"run_id": "prun_old", "force": True}]
    for t in list(bg_tasks("phone_use.")):
        t.cancel()
