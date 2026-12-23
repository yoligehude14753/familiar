# 关掉一个功能时它名下正在做的事立刻停（DEC-20，modules/halt.py）：手机任务、待批的卡、定时任务和后台作业、动态在写的那一期、主动产出、
# 工作流；手机任务回调和调模型的通道归手机能力；停止类方法永远放行；批准前再查一次开关；联网搜索和读网页单独一个开关（DEC-73）。
# 跑：uv run pytest tests/test_module_halt.py
from __future__ import annotations
from task_run_helpers import run_task

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from pam.phone import llm_proxy, phone_use
from pam.store.db import new_id, now
from pam.modules.halt import REASON
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import Tool, ToolContext
from conftest import bg_tasks

WHY = REASON["zh"]


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {"node_id": next(iter(node_ids)), "platform": "android"} if node_ids else {}  # 认证主体 = 这台手机


async def settle(n: int = 20) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


async def wait_live(app, jid: str, timeout: float = 5.0) -> None:
    """等到任务真正进入运行态：开跑前有线程落盘和闸门准入，固定让出事件循环轮次不足以保证。"""
    async def wait() -> None:
        while jid not in app.tasks.live:
            await asyncio.sleep(0.01)

    try:
        await asyncio.wait_for(wait(), timeout)
    except asyncio.TimeoutError:
        raise AssertionError(f"任务 {jid} 没有在 {timeout}s 内进入运行态") from None


# ---------- 停止类方法永远放行；回调和调模型的通道归手机能力 ----------
def test_stop_actions_pass_when_module_off(app):
    app.modules.set("browser", False)
    app.modules.set("phone", False)
    assert app.modules.rpc_ok("browser.stop") is None and app.modules.rpc_ok("browser.kill") is None
    assert app.modules.rpc_ok("phone.tasks.stop") is None
    assert app.modules.rpc_ok("browser.list") == "browser"
    for m in ("phone.task.progress", "phone.task.approve", "phone.tasks.list", "phone.vision.step"):
        assert app.modules.rpc_ok(m) == "phone_control", m  # 归「替你操作手机」，依赖手机能力：关 phone 也一起关


async def test_llm_proxy_belongs_to_phone(app, fake_llm):
    app.modules.set("phone", True)
    tok = llm_proxy.grant("phone-1", "main", "phone.task")
    app.modules.set("phone", False)
    with pytest.raises(RpcError) as e:
        await rpc(app).call("llm.proxy", {"run_token": tok, "messages": [{"role": "user", "content": "屏幕"}]}, Conn({"phone-1"}))
    assert e.value.code == "module_disabled"
    llm_proxy.revoke(tok)


# ---------- 搜索和读网页单独一个开关 ----------
def test_web_search_is_its_own_module(app):
    assert app.modules.owner_of_tool("web_search") == "web_search" and app.modules.owner_of_tool("web_fetch.open") == "web_search"
    assert app.modules.specs["web_search"].default is True
    app.modules.set("browser", False)
    assert app.tools.get("web_search") is not None and app.tools.get("browser.browse") is None
    app.modules.set("browser", True)
    app.modules.set("web_search", False)
    assert app.tools.get("web_search") is None and app.tools.get("browser.browse") is not None


# ---------- 手机任务 ----------
def _phone(node_id="phone-1"):
    return {"node_id": node_id, "platform": "android", "online": True,
            "commands": [{"name": c} for c in ("phone.task", "phone.task.status", "phone.task.cancel")]}


class HoldNodes:
    def __init__(self):
        self.nodes, self.calls, self.gate = [_phone()], [], asyncio.Event()

    def list(self):
        return self.nodes

    def online(self, node_id):
        return True

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((node_id, command, params))
        if command == "phone.task":
            await self.gate.wait()
            return {"ok": False, "error": {"code": "stopped", "message": "手机上停下了"}}
        if command == "phone.task.status":  # 停下后手机空着：Core 凭这个确认手机任务真结束
            return {"ok": True, "result": {"running": False}}
        return {"ok": True, "result": {"cancelled": True}}


async def test_turning_phone_off_stops_running_task_and_tells_the_chat(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    phone_use._SEEN_NODES.clear()
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)
    fake = HoldNodes()
    monkeypatch.setattr(app, "nodes", fake)
    monkeypatch.setattr(phone_use, "_wait_s", lambda a: 0.05)
    told: list[str] = []
    monkeypatch.setattr(app.agent.recovery, "handoff_ready", lambda sid: told.append(sid))
    first = await app.tools.get("phone.use").handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "翻一下备忘录"})
    assert first["status"] == "running"
    tok = fake.calls[0][2]["run_token"]
    r = app.modules.set("phone", False)
    assert "phone" in r["changed"]
    await settle()
    assert ("phone-1", "phone.task.cancel", {"run_id": first["run_id"]}) in fake.calls
    with pytest.raises(RpcError) as e:  # 手机的进度回调归手机能力：关了就不收
        await rpc(app).call("phone.task.progress", {"run_token": tok, "step": 2, "text": "点 @e7"}, Conn({"phone-1"}))
    assert e.value.code == "module_disabled"
    fake.gate.set()
    run = phone_use._by_id(first["run_id"])
    await asyncio.wait_for(run.job, 2)
    await settle()
    assert run.result["outcome"] == "stopped" and run.result["message"] == WHY
    assert "main" in told  # 发起的对话收到一次交回
    item = phone_use.HANDOFF.undelivered("main")[0]
    assert WHY in phone_use.HANDOFF.handoff_text(item)
    await asyncio.gather(*bg_tasks("phone_use."), return_exceptions=True)


# ---------- 待批的卡：作废、卡上写原因；批准前再查一次 ----------
def _card_tool(name: str, seen: list) -> Tool:
    async def handler(app, ctx, a):
        seen.append(a)
        return {"ok": True}

    return Tool(name, "测试用：要批准的动作", {"type": "object", "properties": {}}, handler, approval="ask")


async def _pending(app, tries: int = 200) -> dict:
    for _ in range(tries):
        rows = app.db.all("SELECT * FROM approvals WHERE status='pending'")
        if rows:
            return rows[0]
        await asyncio.sleep(0.01)
    raise AssertionError("没有出卡")


async def test_pending_card_is_voided_with_reason(app):
    app.modules.set("feed", True)
    seen: list = []
    app.tools.register(_card_tool("feed.zap", seen))
    t = asyncio.create_task(app.tool_executor.exec_tool(new_id("call"), "feed.zap", {}, ToolContext(session_id="main", turn_id="t1", origin=Origin.CHAT, allow=ALLOW_ALL), "m1"))
    row = await _pending(app)
    app.modules.set("feed", False)
    out = await asyncio.wait_for(t, 5)
    assert seen == [] and json.loads(out["content"])["error"] == "审批未通过"
    v = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (row["approval_id"],)))
    assert v["status"] == "timed_out" and v["stop_reason"] == WHY


async def test_approved_card_rechecks_module_before_running(app):
    app.modules.set("feed", True)
    seen: list = []
    app.tools.register(_card_tool("feed.zap", seen))
    t = asyncio.create_task(app.tool_executor.exec_tool(new_id("call"), "feed.zap", {}, ToolContext(session_id="main", turn_id="t2", origin=Origin.CHAT, allow=ALLOW_ALL), "m2"))
    row = await _pending(app)
    app.sentinel.decide(row["approval_id"], "allow_once")
    app.modules.set("feed", False)  # 批准之后、执行之前被关
    out = await asyncio.wait_for(t, 5)
    assert seen == [] and WHY in json.loads(out["content"])["error"]


# ---------- 定时任务、Bot 单聊里建的任务 ----------
def _task_in(app, title: str, sid: str | None, key: str = "daily@09:00") -> str:
    jid = app.tasks.create(title, "看一眼", key, kind="agent")["job_id"]
    with app.db.write() as c:
        c.execute("UPDATE tasks SET session_id=? WHERE job_id=?", (sid, jid))
    return jid


async def test_running_task_of_module_is_cancelled_and_chat_told(app, monkeypatch):
    app.modules.set("cron", True)
    jid = _task_in(app, "每天看看新闻", None)
    hold = asyncio.Event()

    async def slow(task, trigger, run_id=None, scheduled_for=None):
        await hold.wait()
        return "x", None

    monkeypatch.setattr(app.tasks, "_execute", slow)
    run = asyncio.create_task(run_task(app, jid, trigger='manual'))
    await wait_live(app, jid)
    app.modules.set("cron", False)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run, 2)
    r = app.db.one("SELECT status, error FROM task_runs WHERE job_id=? ORDER BY started_at DESC LIMIT 1", (jid,))
    assert r["status"] == "cancelled" and r["error"] == WHY
    msgs = [m["content"] for m in app.db.all("SELECT content FROM messages WHERE session_id=? ORDER BY created_at", (app.session_store.main_session_id(),))]
    assert any("每天看看新闻" in m and WHY in m for m in msgs)


async def test_task_run_session_and_its_subagents_stop(app, monkeypatch):
    app.modules.set("cron", True)
    jid = _task_in(app, "每周整理", None)
    hold = asyncio.Event()
    cancelled: list[str] = []
    sid = app.session_store.new_session("task", title="每周整理", parent_id=jid)

    async def slow(task, trigger, run_id=None, scheduled_for=None):
        await hold.wait()
        return "x", None

    monkeypatch.setattr(app.tasks, "_execute", slow)
    monkeypatch.setattr(app.subagents, "cancel_for", lambda s, *a: cancelled.append(s) or 1)
    run = asyncio.create_task(run_task(app, jid, trigger='manual'))
    await wait_live(app, jid)
    app.modules.set("cron", False)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run, 2)
    assert sid in cancelled  # agent.cancel 连带这次运行派出的子任务


async def test_goal_round_session_stops(app, monkeypatch):
    app.modules.set("goals", True)
    g = app.goals.create("学吉他", "学", "")
    sid = app.session_store.new_session("task", title="学吉他", parent_id=g["goal_id"])
    cancelled: list[str] = []
    monkeypatch.setattr(app.agent, "cancel", lambda s, **k: cancelled.append(s) or True)
    from pam.tasking.loops import Round

    rnd = Round(loops=app.loops, goal_id=g["goal_id"], run_id="r1", trigger="test", session_id=sid)
    app.loops.rounds[g["goal_id"]] = rnd
    app.modules.set("goals", False)
    assert rnd.stop.is_set() and cancelled == [sid]


def test_bot_chat_task_does_not_run_when_bots_off(app):
    app.modules.set("bots", True)
    sid = app.session_store.new_session("chat", title="小助手", context={"bot_id": "bot_x"})
    _task_in(app, "Bot 单聊里的任务", sid, "interval@1m")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=? WHERE title='Bot 单聊里的任务'", (now() - 5,))
    assert any(t["title"] == "Bot 单聊里的任务" for t in app.tasks.due())
    app.modules.set("bots", False)
    assert not any(t["title"] == "Bot 单聊里的任务" for t in app.tasks.due())
    t = app.db.one("SELECT * FROM tasks WHERE title='Bot 单聊里的任务'")
    assert app.tasks.module_of(t) == "bots"


# ---------- 动态在写的那一期、主动产出、工作流 ----------
async def test_feed_edition_in_progress_stops(app, monkeypatch):
    app.modules.set("feed", True)
    started = asyncio.Event()

    async def forever(kind, name, trigger):
        started.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(app.feed, "_generate", forever)
    assert app.feed.start("adhoc")
    await asyncio.wait_for(started.wait(), 2)
    app.modules.set("feed", False)
    await settle()
    assert not app.feed.generating()


async def test_proactive_work_stops_and_is_marked(app):
    app.modules.set("proactive", True)
    wid = new_id("pw")
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_work(work_id,trigger_id,kind,status,trigger,claim_ids,brief,claims,attempts,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,0,?,?)",
                  (wid, f"tg_{wid}", "material", "running", "{}", "[]", "{}", "{}", now(), now()))
    hold = asyncio.create_task(asyncio.sleep(3600))
    app.proactive_work.running[wid] = hold
    app.modules.set("proactive", False)
    await settle()
    assert hold.cancelled()
    r = app.db.one("SELECT status, error, reason_code FROM proactive_work WHERE work_id=?", (wid,))
    assert r["status"] == "cancelled" and r["reason_code"] == "module_off" and r["error"] == WHY


async def test_workflow_stop_all_tells_the_chat(app, monkeypatch):
    stopped: list[tuple] = []
    monkeypatch.setattr(app.workflows, "stop", lambda rid, reason="", tell=False: stopped.append((rid, reason, tell)))
    monkeypatch.setattr(app.workflows.db, "all", lambda q, *a: [{"run_id": "wf1"}] if "wf_runs" in q else [])
    app.modules.set("workflows", True)
    app.modules.set("workflows", False)
    assert stopped == [("wf1", WHY, True)]
    text = app.workflows._stopped_text({"error": WHY, "title": "周报", "agents_done": 2})
    assert "工作流模块被关掉了" in text and "要先重新打开工作流模块" in text
