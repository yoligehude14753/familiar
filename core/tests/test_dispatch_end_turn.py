# W8 派发即收尾（R3 状态语义 §5、§8）：异步任务发出后，本轮不得继续写记忆 / 目标 / 提醒。
# - 这一轮的工具结果里有「派发给手机 / 子 agent 且结果 in_progress」（phone.use run 回到 working / queued、
#   subagent.spawn 回到 running / queued）：end_reason=dispatched，这一轮到此结束，不再请求模型、不再走下一轮工具循环；
#   那之后同一批里排在后面的 memory / goal / cron 调用返回 dispatch_held 说明（status=ok，不报错执行），goals / tasks 增量为 0。
# - 派发那一条照旧是 status=ok 的工具记录，chat.history 的 tools[].summary 里带 dispatch_held（评测侧读得到）。
# - 子 agent 受众不受影响：它派出去的东西照旧等结果、接着做自己的报告。
# - 没有派发的普通轮次行为不变：记忆 / 目标 / 定时任务照写，end_reason 不出现，照常走第二步。
from __future__ import annotations

import asyncio
import json

from conftest import bg_tasks, tool_call

from pam.base.tool_api import Tool
from pam.entry.rpc import Rpc
from pam.phone import llm_proxy, phone_use
from pam.turn.session_loop import body_of


def _stub_phone(kind: str = "working"):
    """假手机：phone.use 的视图按要的回一种（形状同 phone_use._view_body：run_id + kind + outcome）。"""

    async def h(app_, ctx, a):
        if str(a.get("action") or "") != "run":
            return {"run_id": "prun_1", "status": "finished", "kind": "done", "outcome": "done", "answer": "好"}
        return {"run_id": "prun_1", "status": "running", "kind": kind, "kind_label": "还在做", "outcome": None}

    return Tool("phone.use", "测试用手机（返回指定的任务视图）",
                {"type": "object", "properties": {"action": {"type": "string"}, "goal": {"type": "string"}}}, h, approval="never")


def counts(app) -> tuple[int, int]:
    """目标 / 定时任务的现有条数（派发之后这一轮不许再加）。"""
    return app.db.one("SELECT count(*) AS n FROM goals")["n"], app.db.one("SELECT count(*) AS n FROM tasks")["n"]


def turn_done(app, sid: str = "main") -> dict:
    """这一轮推给端的收尾帧（delta.turn_done）。"""
    done = [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == "delta.turn_done" and e["payload"].get("session_id") == sid]
    return done[-1] if done else {}


async def history(app, sid: str = "main") -> list[dict]:
    return (await Rpc(app, background=lambda c: None).call("chat.history", {"session_id": sid}, None))["messages"]


async def test_dispatch_ends_the_turn_and_holds_memory_goal_and_cron(app, fake_llm):
    """派发给手机之后：这一轮就地结束，同一批里后面的记忆 / 目标 / 定时任务调用不执行，goals、tasks 增量为 0。"""
    app.tools.register(_stub_phone("working"))
    fake_llm.push({"text": "已经派到手机上开始做了，做完我在这个对话里告诉你。", "tool_calls": [
        ("phone.use", {"action": "run", "goal": "淘宝看猫抓板那单的物流"}),
        ("memory.note", {"text": "他在等猫抓板的物流", "kind": "event", "quote": "看下猫抓板到哪了"}),
        ("goal.create", {"title": "把猫抓板物流盯到签收"}),
        ("cron.add", {"title": "盯猫抓板物流", "prompt": "看猫抓板那单到哪了", "schedule_key": "interval@4h"}),
    ]})
    goals, tasks = counts(app)
    res = await app.agent.run_turn("帮我看下猫抓板到哪了", session_id="main")

    assert res["status"] == "done" and res["end_reason"] == "dispatched", res
    assert len(fake_llm.calls) == 1  # 不再请求模型：没有第二次工具循环
    assert res["dispatch_held"] == ["memory.note", "goal.create", "cron.add"]
    assert counts(app) == (goals, tasks)  # 目标、定时任务增量为 0
    assert [c["name"] for c in res["tool_calls"]] == ["phone.use", "memory.note", "goal.create", "cron.add"]
    assert res["tool_calls"][0]["status"] == "ok"
    for c in res["tool_calls"][1:]:  # 拦下不是报错：status=ok，正文里写明为什么没执行
        body = json.loads(c["content"])
        assert c["status"] == "ok" and body["dispatch_held"] and body["end_reason"] == "dispatched", c

    done = turn_done(app)
    assert done["status"] == "done" and done["end_reason"] == "dispatched"
    assert done["dispatch_held"] == ["memory.note", "goal.create", "cron.add"]
    assert body_of(res["tool_calls"][0]["content"])["run_id"] == "prun_1"  # 派的是哪一个手机任务记得下来
    # chat.history：工具记录里读得到 dispatch_held；这一轮的用户消息和回复都带 turn_end（刷新后与评测侧同一份事实）
    msgs = await history(app)
    assert "dispatch_held" in " ".join(str(t.get("summary") or "") for m in msgs for t in (m.get("tools") or []))
    end = {"end_reason": "dispatched", "dispatch_held": True, "held_calls": ["memory.note", "goal.create", "cron.add"]}
    assert [m["turn_end"] for m in msgs if m["role"] == "assistant" and m.get("turn_end")] == [end]
    assert [m["turn_end"] for m in msgs if m["role"] == "user" and m.get("turn_end")] == [end]
    # 同一份事实也平铺在消息 meta 上（turn_done 只是一刻的事件）
    said = [r for r in app.db.all("SELECT content, meta FROM messages WHERE session_id='main' AND role='assistant'") if (r["content"] or "").strip()]
    meta = json.loads(said[-1]["meta"] or "{}")
    assert meta.get("end_reason") == "dispatched" and meta.get("dispatch_held") == end["held_calls"]
    asked = json.loads(app.db.one("SELECT meta FROM messages WHERE session_id='main' AND role='user' ORDER BY created_at DESC")["meta"] or "{}")
    assert asked.get("turn_end") == end and asked.get("end_reason") == "dispatched"


async def test_dispatch_without_a_closing_sentence_still_holds_the_writes(app, fake_llm):
    """派发那一步一个字没写：再走一步让它说一句「已经派去做了」，但记忆 / 目标 / 定时任务照样拦下——拦的是写，不是收口时机。"""
    app.tools.register(_stub_phone("working"))
    fake_llm.push({"text": "", "tool_calls": [("phone.use", {"action": "run", "goal": "淘宝看猫抓板那单的物流"})]},
                  {"text": "", "tool_calls": [("memory.note", {"text": "他在等猫抓板的物流", "kind": "event"}),
                                              ("cron.add", {"title": "盯物流", "prompt": "看猫抓板那单到哪了", "schedule_key": "interval@4h"})]},
                  "派到手机上查了，查到我在这个对话里告诉你。")
    goals, tasks = counts(app)
    res = await app.agent.run_turn("帮我看下猫抓板到哪了", session_id="main")

    assert res["status"] == "done" and res["end_reason"] == "dispatched"
    assert [c["name"] for c in res["tool_calls"]] == ["phone.use", "memory.note", "cron.add"]
    assert res["dispatch_held"] == ["memory.note", "cron.add"]
    assert counts(app) == (goals, tasks) and app.db.one("SELECT count(*) AS n FROM memory_claims")["n"] == 0
    assert len(fake_llm.calls) == 3  # 派发 → 第二步（写被拦下）→ 收尾那句


async def test_dispatch_from_a_subagent_audience_is_not_an_end(app, fake_llm):
    """子 agent 受众派出去照旧接着做：end_reason 不出现，第二步照常请求模型、照常进执行器（不被 dispatch_held 拦）。"""
    app.tools.register(_stub_phone("working"))
    fake_llm.push({"text": "", "tool_calls": [("phone.use", {"action": "run", "goal": "在美团看今天有没有券"})]},
                  tool_call("goal.create", title="把券的事记下来"), "看过了，手机还在做。")
    res = await app.agent.run_turn("[子任务] 看下美团今天有没有券", session_id="main", layout="subagent")

    assert "end_reason" not in res and "dispatch" not in res and "dispatch_held" not in res  # 派发不当结束理由
    assert len(fake_llm.calls) == 3  # 没有因派发结束这一轮：三步都走到了（派发 → 第二步 → 收尾正文）
    assert [c["name"] for c in res["tool_calls"]] == ["phone.use", "goal.create"]
    assert body_of(res["tool_calls"][0]["content"])["kind"] == "working"
    assert "dispatch_held" not in (res["tool_calls"][1]["content"] or "")  # 第二步照常进执行器，不是被拦下的说明
    assert "end_reason" not in turn_done(app) and not [m for m in await history(app) if m.get("turn_end")]


async def test_plain_turn_without_dispatch_is_unchanged(app, fake_llm):
    """没有派发的普通轮次：记忆 / 目标 / 定时任务照写，end_reason 不出现，照样走第二步。"""
    fake_llm.push(tool_call("goal.create", title="盯着耳机降价", category="money"), "好，我盯着。")
    goals, tasks = counts(app)
    res = await app.agent.run_turn("帮我盯着耳机价格", session_id="main")

    assert res["status"] == "done" and "end_reason" not in res and "dispatch_held" not in res
    assert len(fake_llm.calls) == 2
    assert counts(app)[0] == goals + 1 and res["tool_calls"][0]["status"] == "ok"
    assert "end_reason" not in turn_done(app) and not [m for m in await history(app) if m.get("turn_end")]


# ---------- 真手机那条路：phone.use 的视图回到 working（detached）就结束这一轮 ----------
class Phone:
    """假手机节点：phone.task 挂着不返回（看得见的对话派出去这一轮就结束，不等结果）。"""

    def __init__(self):
        self.nodes = [{"node_id": "phone-1", "platform": "android", "online": True,
                       "commands": [{"name": c} for c in ("phone.task", "phone.task.status", "phone.task.cancel")]}]
        self.gate = asyncio.Event()
        self.calls: list = []

    def list(self):
        return self.nodes

    def online(self, node_id):
        return True

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((command, dict(params)))
        if command == "phone.task.status":
            return {"ok": True, "result": {"running": True, "run_id": params.get("run_id"), "step": 1, "last": "打开淘宝"}}
        if command == "phone.task.cancel":
            return {"ok": True, "result": {"cancelled": True}}
        await self.gate.wait()
        return {"ok": True, "result": {"ok": True, "outcome": "done", "message": "已签收，放在丰巢", "steps": 3}}


async def test_real_phone_dispatch_ends_the_turn(app, fake_llm, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    phone_use._SEEN_NODES.clear()
    phone_use.CENTERS.clear()
    phone_use.CAPS.clear()
    phone = Phone()
    monkeypatch.setattr(app, "nodes", phone)
    fake_llm.push({"text": "派到手机上去查了，查到我在这个对话里告诉你。", "tool_calls": [
        ("phone.use", {"action": "run", "goal": "淘宝看猫抓板那单的物流"}),
        ("memory.note", {"text": "他在等猫抓板的物流", "kind": "event", "quote": "看下猫抓板到哪了"}),
    ]})
    goals, tasks = counts(app)
    try:
        res = await app.agent.run_turn("帮我看下猫抓板到哪了", session_id="main")
        assert res["end_reason"] == "dispatched" and res["status"] == "done"
        first = body_of(res["tool_calls"][0]["content"])
        assert first["kind"] == "working" and first.get("note")
        assert res["tool_calls"][1]["status"] == "ok" and json.loads(res["tool_calls"][1]["content"])["dispatch_held"]
        assert counts(app) == (goals, tasks)
        assert turn_done(app).get("end_reason") == "dispatched"
        assert [x.run_id for x in phone_use.going("main")] and len(fake_llm.calls) == 1
    finally:  # 那件任务还挂在这个用例的假手机上：放它走，别把回调带进下一个用例
        phone.gate.set()
        await asyncio.gather(*(r.job for r in phone_use.RUNS.values() if r.job is not None), return_exceptions=True)
        await asyncio.gather(*bg_tasks("phone_use."), return_exceptions=True)
