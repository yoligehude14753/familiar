# C4 跟一件事（G3）：后台（主动工作 / 计划步骤 / 投递回合）自建定时任务、同一对象不重复建、每日上限；
# 结束条件 done_when + 截止时间：worker 调 cron.finish，这次结果送达后才结束（Hermes #111039）、送达失败不结束、到期自动停；
# 定时任务运行中只能动自己（update 频率、remove 自己 = 送达后结束），不能改 / 删别的任务；三端列表字段（tasks.list / tasks.runs）。
# 跑：cd core && uv run pytest tests/test_cron_self.py -q
from __future__ import annotations
from task_run_helpers import run_task

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import time

import pytest
from conftest import finish, schema_names, step_of, tool_call, mk

from pam.initiative import proactive_work as pw
from pam.store.db import now
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.tasking.tasks import DONE, Scheduler
from pam.base.tool_api import ToolContext

FOLLOW = {"title": "跟进猫抓板快递", "prompt": "去拼多多订单看「猫抓板」的物流，有变化就告诉他现在到哪了", "schedule_key": "interval@4h",
          "done_when": "物流显示已签收", "object_key": "拼多多 猫抓板"}
TRIGGER = {"kind": "ingest.updated", "ref": "obs:notif_pdd_1", "summary": "拼多多通知：猫抓板 未发货",
           "material": [{"ref": "obs:notif_pdd_1", "title": "拼多多", "excerpt": "您购买的猫抓板 商家未发货"}]}
BRIEF = {"ask": "看看猫抓板这单现在什么情况", "reason": "他在拼多多买了猫抓板，还没发货", "title": "猫抓板这单"}


@pytest.fixture(autouse=True)
def quiet_front(monkeypatch):
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)


def claim(app, text="在拼多多买了猫抓板") -> str:
    cid = f"claim_{int(time.time() * 1e6) % 10**12:012d}"
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,status,created_at) VALUES(?,?,?,?,?,?)", (cid, "fact", text, "notif", "kept", now()))
    return cid


def responder(make):
    def r(messages, role, tools):
        if step_of(messages) == "proactive_work/make":
            return finish(**make)
        return "一句话结论：猫抓板这单商家还没发货。\n跟的对象：拼多多 猫抓板；以后去订单页看物流，显示已签收就算结束。"
    return r


async def work(app, make, fp="1", brief=BRIEF):
    r = app.proactive_work.enqueue(TRIGGER, [claim(app)], {**brief, "fp": fp})
    await app.proactive_work.wait_idle()
    return app.proactive_work.get(r["work_id"])


def ctx(audience, **kw) -> ToolContext:
    return ToolContext(session_id=kw.pop("session_id", "main"), audience=audience, **{'origin': Origin.CHAT, 'turn_id': NO_TURN, 'allow': ALLOW_ALL, **kw})


async def call(app, action, c, **args):
    t = app.tools.get("cron", {"action": action})
    return await t.handler(app, c, args)


# ---------- 后台建：主动工作 make 交 follow ----------
async def test_background_work_creates_tracking_task_visible_and_stoppable(app, fake_llm):
    fake_llm.responder = responder({"outcome": "no_change", "reason": "还没发货，不值得做文件", "follow": FOLLOW})
    w = await work(app, None)
    assert w["status"] == "cancelled" and w["reason_code"] == "skipped"
    tasks = app.tasks.list()
    assert len(tasks) == 1
    t = tasks[0]
    assert t["title"] == "跟进猫抓板快递" and t["done_when"] == "物流显示已签收" and t["created_by"] == "assistant"
    assert t["object_key"] == "拼多多猫抓板" and t["session_id"] == "main" and t["until_at"] is None  # 没给截止：不替它定（F-05）
    src = json.loads(t["source"])
    assert src["by"] == "proactive_work" and src["work_id"] == w["work_id"] and src["trigger_ref"] == "obs:notif_pdd_1"
    rpc = Rpc(app, background=asyncio.ensure_future)
    row = next(x for x in (await rpc.call("tasks.list", {}))["tasks"] if x["job_id"] == t["job_id"])
    assert row["done_when"] == "物流显示已签收" and row["created_by"] == "assistant" and row["until_at"] is None and row["finished_reason"] is None
    detail = (await rpc.call("tasks.runs", {"job_id": t["job_id"]}))["task"]
    assert detail["done_when"] == "物流显示已签收" and detail["created_by"] == "assistant"
    await rpc.call("tasks.update", {"job_id": t["job_id"], "enabled": False})  # 用户能停
    assert app.tasks.get(t["job_id"])["enabled"] == 0


async def test_same_object_not_created_twice_and_active_cap(app, fake_llm):
    fake_llm.responder = responder({"outcome": "no_change", "reason": "没发货", "follow": FOLLOW})
    await work(app, None, fp="1")
    fake_llm.responder = responder({"outcome": "no_change", "reason": "已发货",
                                    "follow": {**FOLLOW, "object_key": "拼多多·猫抓板", "schedule_key": "interval@2h", "prompt": "已发货，看物流到哪了"}})
    await work(app, None, fp="2")
    tasks = app.tasks.list()
    assert len(tasks) == 1 and tasks[0]["schedule_key"] == "interval@2h" and tasks[0]["prompt"] == "已发货，看物流到哪了"  # 就地更新
    # 用户自己建过的同一对象：后台不新建也不改
    u = app.tasks.create("盯着耳机快递", "看耳机物流", "daily@09:00", object_key="京东耳机")
    r = app.tasks.track("跟进耳机", "看物流", "interval@4h", done_when="签收", object_key="京东 耳机")
    assert r == {"job_id": u["job_id"], "title": "盯着耳机快递", "object_key": "京东耳机", "existing": True}
    assert app.tasks.get(u["job_id"])["prompt"] == "看耳机物流"
    # 自建的跟进任务 + 目标合计上限 5（用户决定 D-PRO-09，取代 F-03 的「不设上限」）：已有 1 个，再建 4 个成，第 6 个拒；已有的照常就地更新
    for i in range(4):
        assert app.tasks.track(f"跟进 {i}", "看看", "daily@20:00", done_when="办完", object_key=f"事情{i}")["created"]
    assert app.tasks.assistant_active() == 5
    with pytest.raises(ValueError, match="上限"):
        app.tasks.track("跟进 超出", "看看", "daily@20:00", done_when="办完", object_key="事情超出")
    assert app.tasks.track("跟进 0 改", "看看", "daily@21:00", done_when="办完", object_key="事情0")["updated"]
    # 缺结束条件 / 对象、频率太密都拒
    for kw in ({"done_when": "", "object_key": "a1"}, {"done_when": "签收", "object_key": ""}):
        with pytest.raises(ValueError):
            app.tasks.track("t", "p", "daily@20:00", **kw)
    with pytest.raises(ValueError, match="最密 5 分钟"):
        app.tasks.track("t", "p", "interval@2m", done_when="签收", object_key="密")
    app.tasks.delete(app.tasks.tracking_for("事情1", "跟进 1")["job_id"])  # 收掉一件，腾出位子
    assert app.tasks.track("t", "p", "interval@10m", done_when="签收", object_key="不算密")["created"]  # 急事可以看得勤（F-05：下限放宽到 5 分钟）


async def test_plan_step_follow_links_goal(app, fake_llm):
    """目标计划步骤 / 挂到用户目标的工单：跟进任务挂在那个目标上，目标时间线记一行。"""
    g = app.goals.create("杭州出差", "下周三去杭州")
    fake_llm.responder = responder({"title": "杭州行程清单", "format": "md", "summary": "整理了去程回程。", "content": "# 杭州行程\n- 去程\n- 回程",
                                    "follow": {"title": "出发前确认车次", "prompt": "出发前看一眼去程车次有没有变", "schedule_key": "runonce@2099-01-01T08:00",
                                               "done_when": "出发了", "object_key": "杭州出差 去程车次"}})
    w = await work(app, None, brief={**BRIEF, "goal_id": g["goal_id"], "title": "杭州行程"})
    assert w["status"] == "succeeded", w.get("error")
    t = app.tasks.list()[0]
    assert t["goal_id"] == g["goal_id"] and t["created_by"] == "assistant"
    assert any(u["title"] == "开始跟进：出发前确认车次" for u in app.goals.get(g["goal_id"])["updates"])


async def test_delivery_audience_add_goes_through_guard(app):
    c = ctx("delivery", origin="handoff", session_id="main")  # 交回后台结果的那一轮；主动消息那一轮拿不到 cron.add（test_one_way_to_call）
    r = await call(app, "add", c, title="跟进猫抓板", prompt="看物流", schedule_key="interval@4h")
    assert "done_when" in r["error"]
    r = await call(app, "add", c, title="跟进猫抓板", prompt="看物流", schedule_key="interval@4h", done_when="已签收", object_key="猫抓板", until="2099-01-01")
    assert r["created"] and r["delivers_to"] == "主聊天" and r["until"].startswith("2099-01-01T23:59")
    r2 = await call(app, "add", c, title="跟进猫抓板快递", prompt="看物流", schedule_key="interval@4h", done_when="已签收", object_key="猫抓板")
    assert r2["job_id"] == r["job_id"] and r2.get("updated") and len(app.tasks.list()) == 1
    assert json.loads(app.tasks.get(r["job_id"])["source"])["audience"] == "delivery"


# ---------- 结束条件：条件达成 → 送达后再结束 ----------
async def test_done_when_met_delivers_then_finishes(app, fake_llm):
    r = app.tasks.track("跟进猫抓板快递", "看猫抓板物流", "interval@4h", done_when="物流显示已签收", object_key="猫抓板")
    jid = r["job_id"]
    fake_llm.push("商家还没发货，我接着帮你看着。")
    run = await run_task(app, jid, trigger='manual')  # 立即运行：读到最新状态，送到主聊天
    msg = fake_llm.calls[-1]["messages"][-1]["content"]
    assert "物流显示已签收" in msg and "cron.finish" in msg
    assert "现在是 " in msg and "没有截止时间" in msg and "查不到" in msg  # 没给截止就没有截止（F-05）；读不到不算满足
    assert "cron.finish" in schema_names(fake_llm.calls[-1]["tools"])  # 有结束条件：cron 组预先加载
    assert run["status"] == "succeeded" and app.tasks.get(jid)["enabled"] == 1
    n = len(app.session_store.history("main"))
    fake_llm.push(tool_call("cron.finish", reason="物流显示 11-12 已签收"), "猫抓板已经签收了，这单我就不再跟了。")
    run = await run_task(app, jid, trigger='scheduled')
    assert run["status"] == "succeeded" and run["message_id"]
    main = app.session_store.history("main")
    assert len(main) == n + 1 and "签收" in main[-1]["content"]  # 最后结果照常送达
    t = app.tasks.get(jid)
    assert t["enabled"] == DONE and t["finished_reason"] == "condition_met" and t["next_run_at"] is None and t["finish_requested"] is None
    assert jid not in {x["job_id"] for x in app.tasks.due(now() + 86400 * 30)}
    rpc = Rpc(app, background=asyncio.ensure_future)
    row = next(x for x in (await rpc.call("tasks.list", {}))["tasks"] if x["job_id"] == jid)  # 列表里留着，显示已完成
    assert row["state"] == "done" and row["finished_reason"] == "condition_met" and row["enabled"] is False
    with pytest.raises(RpcError) as e:
        await rpc.call("tasks.update", {"job_id": jid, "enabled": True})
    assert e.value.code == "bad_request"


async def test_finish_requested_but_delivery_failed_does_not_finish(app, fake_llm):
    r = app.tasks.track("跟进猫抓板快递", "看猫抓板物流", "interval@4h", done_when="物流显示已签收", object_key="猫抓板")
    fake_llm.push(tool_call("cron.finish", reason="已签收"), "")  # 没写出结果：记 failed，不结束
    run = await run_task(app, r['job_id'], trigger='scheduled')
    t = app.tasks.get(r["job_id"])
    assert run["status"] == "failed" and t["enabled"] == 1 and t["finished_reason"] is None and t["finish_requested"] is None


async def test_deadline_stops_task(app, fake_llm):
    r = app.tasks.track("跟进退款", "看退款到没到", "daily@20:00", done_when="退款到账", object_key="退款", until_at=now() + 3600)
    jid = r["job_id"]
    fake_llm.push("还没到账。")
    await run_task(app, jid, trigger='scheduled')  # 下次 20:00 可能在截止之后 → 这次收尾就结束；否则留给调度器
    if app.tasks.get(jid)["enabled"] == 1:
        app.tasks.expire(now() + 7200)
    t = app.tasks.get(jid)
    assert t["enabled"] == DONE and t["finished_reason"] == "deadline"
    # 调度器 tick：到期的直接结束，不再跑
    r2 = app.tasks.track("跟进发票", "看发票", "daily@20:00", done_when="收到发票", object_key="发票", until_at=now() + 60)
    sch = mk(app, Scheduler)
    sch.claim = lambda at=None: [x for x in Scheduler.claim(sch, at) if app.db.one("SELECT job_id FROM task_runs WHERE run_id=?", (x,))["job_id"] == r2["job_id"]]
    assert await sch.tick(now() + 3600 * 30) == 0
    assert app.tasks.get(r2["job_id"])["finished_reason"] == "deadline" and app.tasks.runs(r2["job_id"]) == []


# ---------- 定时任务运行中只能动自己 ----------
async def test_worker_can_only_touch_itself(app, fake_llm):
    mine = app.tasks.track("跟进猫抓板快递", "看物流", "interval@4h", done_when="已签收", object_key="猫抓板")["job_id"]
    other = app.tasks.create("每日简报", "写简报", "daily@08:00")["job_id"]
    fake_llm.push(tool_call("cron.update", job_id=other, enabled=False), tool_call("cron.remove", job_id=other),
                  tool_call("cron.update", job_id=mine, schedule_key="interval@8h"), "还在路上，改成隔 8 小时看一次。")
    await run_task(app, mine, trigger='scheduled')
    assert app.tasks.get(other)["enabled"] == 1  # 别的任务没被动
    assert app.tasks.get(mine)["schedule_key"] == "interval@8h"
    c = ctx("worker", origin="schedule", job_id=mine)
    assert "只能调整这个任务自己" in (await call(app, "update", c, job_id=other, enabled=False))["error"]
    assert "只能调整这个任务自己" in (await call(app, "remove", c, job_id=other))["error"]
    assert "cron.finish" not in schema_names(app.tools.openai_schemas(audience="chat"))  # finish 只给 worker
    assert "error" in await call(app, "finish", ctx("worker", origin="schedule"), reason="x")  # 没有 job_id
    # 运行中删自己：不当场删，这次结果送达后结束
    n = len(app.session_store.history("main"))
    fake_llm.push(tool_call("cron.remove", job_id=mine), "已经签收了，这单不再跟。")
    run = await run_task(app, mine, trigger='scheduled')
    assert run["message_id"] and len(app.session_store.history("main")) == n + 1
    t = app.tasks.get(mine)
    assert t["enabled"] == DONE and t["finished_reason"] == "condition_met"


async def test_chat_add_with_done_when_and_until(app, fake_llm):
    fake_llm.push(tool_call("cron.add", title="跟进耳机快递", prompt="看耳机物流", schedule_key="interval@4h", done_when="显示已签收",
                            until="2099-01-01T18:00", object_key="耳机"), "设好了，到件后我就不跟了。")
    turn = await app.agent.run_turn("帮我盯着耳机快递，到了就别管了", session_id="main")
    out = json.loads(turn["tool_calls"][0]["content"])
    t = app.tasks.get(out["job_id"])
    assert t["done_when"] == "显示已签收" and t["created_by"] == "user" and out["until"].startswith("2099-01-01T18:00")
    fake_llm.push(tool_call("cron.list"), "列好了")
    turn = await app.agent.run_turn("现在有哪些任务", session_id="main")
    listed = json.loads(turn["tool_calls"][0]["content"])["tasks"][0]
    assert listed["done_when"] == "显示已签收" and listed["object_key"] == "耳机"
