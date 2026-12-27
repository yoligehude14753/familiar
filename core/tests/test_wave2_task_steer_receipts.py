# W2-T1：统一 task_steer 的来源消息回执（手机 / 浏览器 / 本地子 agent）、多任务歧义、孤儿结算、delegated 能力字段。
# 跑：cd core && .venv/bin/python -m pytest tests/test_wave2_task_steer_receipts.py -q
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.browser import tools as btools
from pam.browser.agent import BrowserWorker
from pam.browser.lease import BrowserTask
from pam.browser.manager import Entry, get_manager
from pam.entry.rpc import Rpc
from pam.jobs import delegated, task_steer
from pam.phone import phone_card, phone_use
from pam.tools.subagent import _close as subagent_close_tool
from pam.tools.subagent import _send as subagent_send_tool
from pam.turn import reactions as rx


class Job:
    def done(self):
        return False


class PendingTask:
    """占位的运行中 asyncio 任务：只给 Subagents.send / in_flight 判 done()。"""

    def __init__(self):
        self.cancelled = False

    def done(self) -> bool:
        return self.cancelled

    def cancel(self) -> None:
        self.cancelled = True


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("phone", True)
    phone_use.RUNS.clear()
    phone_card._STEERED.clear()

    async def no_phone(*a, **k):
        return None

    monkeypatch.setattr(phone_use, "phone_paired", lambda app: True)
    monkeypatch.setattr(phone_use, "_cancel_on_phone", no_phone)
    monkeypatch.setattr(phone_use, "_reap", no_phone)
    monkeypatch.setattr(app.bus, "emit_ephemeral", lambda t, p=None: None)
    app.emitted = []
    real = app.bus.emit

    def emit(t, p=None, *a, **k):
        if t == "chat.steer.updated":
            app.emitted.append(p)
        return real(t, p, *a, **k)

    monkeypatch.setattr(app.bus, "emit", emit)
    return app


def states(app, mid: str) -> list[str]:
    return [p["steer"]["state"] for p in app.emitted if p["message_id"] == mid]


def steer_of(app, mid: str) -> dict | None:
    row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))
    return json.loads(row["meta"] or "{}").get("steer") if row else None


def add_user(app, sid: str, text: str = "话", **meta) -> str:
    return app.session_store.add_message(sid, "user", text, meta={"origin": "chat", **meta})


def user_ctx(app, sid: str, *mids: str | None) -> ToolContext:
    ctx = ToolContext(session_id=sid, audience="chat", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn["input_source"] = {"origin": "user", "via": "typed"}
    ctx.turn["input_id"] = next((m for m in mids if m), None)
    rest = [m for m in mids[1:] if m]
    if rest:
        ctx.turn["steered_ids"] = rest
    return ctx


def mk_phone(app, sid: str, run_id: str = "prun_r1", started_ago: float = 0.0) -> phone_use.Run:
    run = phone_use.Run(token=f"t-{run_id}", run_id=run_id, node_id="phone-1", goal="打开淘宝查最近一单的订单详情",
                        ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                        message_id="msg_1", card=("msg_1", "call_1"), app="淘宝", params={})
    run.job = Job()
    run.started = time.time() - started_ago
    run.progress.append({"step": 1, "text": "点我的订单", "line": "进了我的订单"})
    phone_use.RUNS[run.token] = run
    return run


def mk_browser(app, sid: str, tid: str = "browser-task:b1", running: bool = True,
               status: str = "running", device_id: str | None = "dev-b", started_ago: float = 0.0) -> Entry:
    task = BrowserTask(task_id=tid, session_id=sid, title="查西湖边酒店", status=status, created_at=time.time() - started_ago)
    e = Entry(task=task, parent_session_id=sid, device_id=device_id)
    if running:
        e.run = asyncio.get_running_loop().create_future()
    get_manager(app).entries[tid] = e
    return e


def put_subagent(app, parent_sid: str, aid: str, sub_sid: str | None = None, *, task: str = "调研竞品",
                 worker_node: str | None = None) -> str:
    sub_sid = sub_sid or f"sub-session-{aid}"
    context = {"agent_id": aid}
    if worker_node:
        context["agent_worker_dispatch"] = {"task_id": f"aw-{aid}", "target_node_id": worker_node, "instruction": "[子任务]\n调研"}
    sub_sid = app.session_store.new_session("subagent", title="竞品调研", parent_id=parent_sid, depth=1, context=context)
    app.subagents.put({"agent_id": aid, "parent_session_id": parent_sid, "session_id": sub_sid, "depth": 1,
                       "title": "竞品调研", "task": task, "status": "running", "model": "stub"})
    app.subagents.tasks[aid] = PendingTask()
    return sub_sid


# ---------- 来源消息解析 ----------

def test_resolve_source_message_unique_ambiguous_and_filtered(on):
    sid = on.session_store.new_session("side", title="来源")
    other = on.session_store.new_session("side", title="别的")
    m1, m2 = add_user(on, sid, "第一句"), add_user(on, sid, "第二句")
    other_m = add_user(on, other, "别会话")
    asst = on.session_store.add_message(sid, "assistant", "回复")

    ctx = user_ctx(on, sid, m1)
    assert task_steer.resolve_source_message(on, ctx) == m1  # 唯一合法：自动取

    ctx.turn["steered_ids"] = [m2, other_m, asst]
    assert task_steer.resolve_source_message(on, ctx) is None  # 多条并入同一轮：歧义，不猜
    assert task_steer.resolve_source_message(on, ctx, m2) == m2  # 明确来源必须在上面的合法集合里
    assert task_steer.resolve_source_message(on, ctx, m1) == m1
    assert task_steer.resolve_source_message(on, ctx, other_m) is None  # 别的会话不算
    assert task_steer.resolve_source_message(on, ctx, asst) is None  # 不是 user 不算
    assert task_steer.resolve_source_message(on, ctx, "msg_missing") is None

    ctx2 = user_ctx(on, sid, m1)
    assert task_steer.resolve_source_message(on, ctx2, other_m) is None
    assert task_steer.resolve_source_message(on, ctx2, m1) == m1


# ---------- mark / delivered / cancel_pending / settle_orphans 只按 meta.steer 查库 ----------

def test_mark_and_delivered_correlate_by_source_message_id(on, monkeypatch):
    sid = on.session_store.new_session("side", title="回执")
    m1, m2 = add_user(on, sid, "第一句"), add_user(on, sid, "第二句")
    ctx = user_ctx(on, sid, m1, m2)
    target = SimpleNamespace(kind="phone", id="prun_x")

    # 多来源且未指明：不记到任何一条上
    assert task_steer.mark(on, ctx, target, "补充", task_steer.STEER, task_steer.QUEUED) is None
    assert steer_of(on, m1) is None and steer_of(on, m2) is None

    out = task_steer.mark(on, ctx, target, "补充", task_steer.STEER, task_steer.QUEUED, source_message_id=m2)
    assert out == {"message_id": m2, "state": "queued", "target": {"kind": "phone", "id": "prun_x"}}
    assert steer_of(on, m2) == {"target": {"kind": "phone", "id": "prun_x"}, "as": "steer", "state": "queued"}
    assert steer_of(on, m1) is None  # 不会记到首条输入上

    m3 = on.session_store.add_message(sid, "user", "给浏览器", meta={
        "origin": "chat", "steer": {"target": {"kind": "browser", "id": "b1"}, "as": "steer", "state": "queued"}})
    m4 = on.session_store.add_message(sid, "user", "又一句给手机", meta={
        "origin": "chat", "steer": {"target": {"kind": "phone", "id": "prun_x"}, "as": "steer", "state": "queued"}})
    hooks = []
    monkeypatch.setitem(task_steer._ON_STATE, "phone", lambda app, tid, mids, state: hooks.append((tid, mids, state)))
    task_steer.delivered(on, "phone", "prun_x", [m2, m3, m4, "msg_missing"])

    assert steer_of(on, m2)["state"] == "delivered" and steer_of(on, m4)["state"] == "delivered"
    assert states(on, m2) == ["queued", "delivered"] and states(on, m4) == ["delivered"]
    assert steer_of(on, m3)["state"] == "queued"  # 对象不是这件手机任务：不动
    assert hooks == [("prun_x", [m2, m3, m4, "msg_missing"], "delivered")]

    task_steer.delivered(on, "phone", "other", [m4])  # target id 不匹配：不翻状态
    assert steer_of(on, m4)["state"] == "delivered"


def test_cancel_pending_queries_db_by_target_without_memory_ledger(on, monkeypatch):
    sid = on.session_store.new_session("side", title="作废")
    m1 = on.session_store.add_message(sid, "user", "排着", meta={
        "origin": "chat", "steer": {"target": {"kind": "phone", "id": "prun_x"}, "as": "steer", "state": "queued"}})
    m2 = on.session_store.add_message(sid, "user", "已送达", meta={
        "origin": "chat", "steer": {"target": {"kind": "phone", "id": "prun_x"}, "as": "steer", "state": "delivered"}})
    m3 = on.session_store.add_message(sid, "user", "浏览器排着", meta={
        "origin": "chat", "steer": {"target": {"kind": "browser", "id": "prun_x"}, "as": "steer", "state": "queued"}})
    m4 = on.session_store.add_message(sid, "user", "别的手机", meta={
        "origin": "chat", "steer": {"target": {"kind": "phone", "id": "prun_y"}, "as": "steer", "state": "queued"}})
    hooks = []
    monkeypatch.setitem(task_steer._ON_STATE, "phone", lambda app, tid, mids, state: hooks.append((tid, mids, state)))

    assert not hasattr(task_steer, "_LEDGER")
    assert task_steer.cancel_pending(on, "phone", "prun_x", task_steer.NEXT_TURN) == 1
    assert steer_of(on, m1)["state"] == "queued_for_next_turn"
    assert steer_of(on, m2)["state"] == "delivered"
    assert steer_of(on, m3)["state"] == "queued" and steer_of(on, m4)["state"] == "queued"
    assert hooks == [("prun_x", None, "queued_for_next_turn")]
    assert task_steer.cancel_pending(on, "phone", "prun_x") == 0  # 已经不在 queued 了


def test_settle_orphans_covers_subagent_and_leaves_turn_and_delivered(on):
    sid = on.session_store.new_session("side", title="孤儿")

    def row(kind: str, state: str, tid: str = "x1") -> str:
        return on.session_store.add_message(sid, "user", "话", meta={
            "origin": "chat", "steer": {"target": {"kind": kind, "id": tid}, "as": "steer", "state": state}})

    ph, br, sa, tn, done = row("phone", "queued"), row("browser", "queued"), row("subagent", "queued"), row("turn", "queued"), row("phone", "delivered")
    assert task_steer.settle_orphans(on) == 3
    assert [steer_of(on, m)["state"] for m in (ph, br, sa, tn, done)] == ["cancelled", "cancelled", "cancelled", "queued", "delivered"]
    assert states(on, ph) == ["cancelled"] and states(on, sa) == ["cancelled"]


# ---------- 手机：收件箱带来源消息 id，取走时按 id 回执 ----------

async def test_phone_reply_source_receipt_ambiguous_and_invalid(on):
    sid = on.session_store.new_session("side", title="手机回执")
    run = mk_phone(on, sid)
    m1, m2 = add_user(on, sid, "第一句"), add_user(on, sid, "第二句")

    # 本轮并入两条用户消息且没指明来源：拒绝转话（结构化 ambiguous），不送进收件箱排成无回执的 queued
    ctx = user_ctx(on, sid, m1, m2)
    out = await phone_use._use(on, ctx, {"action": "reply", "run_id": run.run_id, "text": "改成两桶"})
    assert out.get("code") == "ambiguous" and "source_message_id" in out["error"]
    assert run.inbox.steers == [] and run.inbox.steer_sources == []
    assert steer_of(on, m1) is None and steer_of(on, m2) is None

    # 明确来源：只记 m2，取走时只把 m2 改成 delivered，任务卡那行按同一个 id 索引
    ctx2 = user_ctx(on, sid, m1, m2)
    out = await phone_use._use(on, ctx2, {"action": "reply", "run_id": run.run_id, "text": "再加一句", "source_message_id": m2})
    assert out["receipt"] == "accepted" and run.inbox.steers[-1] == "再加一句" and run.inbox.steer_sources[-1] == m2
    assert steer_of(on, m2)["state"] == "queued" and steer_of(on, m1) is None
    assert phone_card.steered(run)[-1]["id"] == m2 and phone_card.steered(run)[-1]["state"] == "queued"

    phone_use.steer_block(run)
    assert steer_of(on, m2)["state"] == "delivered" and states(on, m2) == ["queued", "delivered"]
    assert steer_of(on, m1) is None
    assert phone_card.steered(run)[-1]["state"] == "delivered"
    assert run.inbox.steers == [] and run.inbox.steer_sources == []

    # 显式给了不属于本轮的 source_message_id：bad_request，不转话、不记账
    ctx3 = user_ctx(on, sid, m1)
    bad = await phone_use._use(on, ctx3, {"action": "reply", "run_id": run.run_id, "text": "不该送进去", "source_message_id": "msg_missing"})
    assert bad.get("code") == "bad_request" and run.inbox.steers == [] and steer_of(on, m1) is None

    # 短标签 [uXXXXXX] 也能唯一解析成完整来源消息
    m3 = add_user(on, sid, "第三句")
    short = await phone_use._use(on, user_ctx(on, sid, m3),
                                 {"action": "reply", "run_id": run.run_id, "text": "短标签", "source_message_id": f"[{rx.label(m3)}]"})
    assert short["receipt"] == "accepted" and run.inbox.steer_sources[-1] == m3
    assert steer_of(on, m3)["state"] == "queued" and steer_of(on, m1) is None


async def test_phone_stop_with_source_cancels_pending_and_marks_stop(on):
    sid = on.session_store.new_session("side", title="手机停下")
    run = mk_phone(on, sid)
    m1, m2 = add_user(on, sid, "先补一句"), add_user(on, sid, "别做了")
    await phone_use._use(on, user_ctx(on, sid, m1), {"action": "reply", "run_id": run.run_id, "text": "先补一句"})
    assert steer_of(on, m1)["state"] == "queued"
    out = await phone_use._use(on, user_ctx(on, sid, m2), {"action": "stop", "run_id": run.run_id, "source_message_id": m2})
    assert out["cancelled"] is True and run.stopped_by == "model"
    assert steer_of(on, m1)["state"] == "cancelled"
    assert steer_of(on, m2) == {"target": {"kind": "phone", "id": run.run_id}, "as": "stop", "state": "delivered"}
    assert run.inbox.steers == [] and run.inbox.steer_sources == []


async def test_phone_stop_without_run_id_rejects_multiple_active_tasks(on):
    sid = on.session_store.new_session("side", title="多任务停止")
    r1, r2 = mk_phone(on, sid, "prun_s1"), mk_phone(on, sid, "prun_s2")
    r2.node_id = "phone-2"
    m = add_user(on, sid, "停掉")
    ctx = user_ctx(on, sid, m)

    out = await phone_use._use(on, ctx, {"action": "stop"})
    assert out["cancelled"] is False and out.get("code") == "ambiguous"
    assert "run_id" in out["error"]
    assert {c["run_id"] for c in out["candidates"]} == {"prun_s1", "prun_s2"}
    assert all(c.get("title") and c.get("goal") and c.get("device") for c in out["candidates"])
    assert r1.stopped_by is None and r2.stopped_by is None  # 没有盲目全停

    # 指明 run_id：只停那一件
    one = await phone_use._use(on, ctx, {"action": "stop", "run_id": "prun_s1"})
    assert one["cancelled"] is True and r1.stopped_by == "model" and r2.stopped_by is None

    # 单件不带 run_id：照旧干净地停掉这一件
    only_sid = on.session_store.new_session("side", title="单任务停止")
    only = mk_phone(on, only_sid, "prun_only")
    single = await phone_use._use(on, user_ctx(on, only_sid, add_user(on, only_sid, "停")), {"action": "stop"})
    assert single["cancelled"] is True and only.stopped_by == "model"

    # 显式 all=True：一次停掉本对话全部在途手机任务
    all_sid = on.session_store.new_session("side", title="全停")
    a1, a2 = mk_phone(on, all_sid, "prun_a1"), mk_phone(on, all_sid, "prun_a2")
    both = await phone_use._use(on, user_ctx(on, all_sid, add_user(on, all_sid, "全停")), {"action": "stop", "all": True})
    assert both["cancelled"] is True and set(both["stopped"]) == {"prun_a1", "prun_a2"}
    assert a1.stopped_by == "model" and a2.stopped_by == "model"


# ---------- 浏览器：steer_queue 带 id + source_message_id，agent 取走按来源 id 回执 ----------

async def test_browser_steer_queue_and_agent_delivery_use_source_ids(on):
    sid = on.session_store.new_session("side", title="浏览器回执")
    e = mk_browser(on, sid)
    m1, m2 = add_user(on, sid, "第一句"), add_user(on, sid, "再看含早的")

    bad = await btools._browse(on, user_ctx(on, sid, m1), {"task_id": e.task.task_id, "task": "不该送", "source_message_id": "missing"})
    assert bad.get("code") == "bad_request" and not e.task.steer_queue

    out = await btools._browse(on, user_ctx(on, sid, m1, m2), {"task_id": e.task.task_id, "task": "再看含早的", "source_message_id": m2})
    assert out["queued"] == 1 and out["steer"]["state"] == "queued" and out.get("reused") is True
    [cmd] = e.task.steer_queue
    assert cmd["id"] and cmd["source_message_id"] == m2 and cmd["command"] == "再看含早的"
    assert steer_of(on, m2)["state"] == "queued" and steer_of(on, m1) is None

    # 多来源、没指定：拒绝送进队列（结构化 ambiguous），不会留下无回执的 queued 行
    out2 = await btools._browse(on, user_ctx(on, sid, m1, m2), {"task_id": e.task.task_id, "task": "再看评分"})
    assert out2.get("code") == "ambiguous" and "source_message_id" in out2["error"]
    assert len(e.task.steer_queue) == 1 and steer_of(on, m1) is None

    # 单来源 + 短标签：第二条进入队列
    m3 = add_user(on, sid, "再看评分")
    out3 = await btools._browse(on, user_ctx(on, sid, m3),
                                {"task_id": e.task.task_id, "task": "再看评分", "source_message_id": f"[{rx.label(m3)}]"})
    assert out3["queued"] == 2 and e.task.steer_queue[-1]["source_message_id"] == m3
    assert steer_of(on, m1) is None and steer_of(on, m2)["state"] == "queued"

    class Log:
        pass

    log = Log()
    log.logs = []
    dummy = SimpleNamespace(_specialist_id=None, _inbox=[], entry=e, msgs=[],
                            log=lambda role, note, meta=None: log.logs.append((role, note, meta)))
    BrowserWorker._take_steer_notes(dummy)
    assert e.task.steer_queue == [] and len(dummy.msgs) == 2
    assert steer_of(on, m2)["state"] == "delivered" and states(on, m2) == ["queued", "delivered"]
    assert steer_of(on, m3)["state"] == "delivered"
    assert steer_of(on, m1) is None
    assert log.logs[0][2]["steer_id"] == cmd["id"] and log.logs[0][2]["source_message_id"] == m2


async def test_browser_stop_source_receipt_and_invalid_source(on):
    sid = on.session_store.new_session("side", title="浏览器停")
    e = mk_browser(on, sid)
    m1, m2 = add_user(on, sid, "再看含早的"), add_user(on, sid, "别查了")
    await btools._browse(on, user_ctx(on, sid, m1), {"task_id": e.task.task_id, "task": "再看含早的"})
    bad = await btools._stop(on, user_ctx(on, sid, m2), {"task_id": e.task.task_id, "source_message_id": "missing"})
    assert bad["cancelled"] is False and bad.get("code") == "bad_request" and e.task.status == "running"
    out = await btools._stop(on, user_ctx(on, sid, m2), {"task_id": e.task.task_id, "source_message_id": m2})
    assert out["cancelled"] is True and out["stopped_by"] == "model"
    assert steer_of(on, m1)["state"] == "cancelled"
    assert steer_of(on, m2) == {"target": {"kind": "browser", "id": e.task.task_id}, "as": "stop", "state": "delivered"}


# ---------- 本地子 agent：send / take_inbox / close 的来源回执 ----------

async def test_subagent_send_records_source_and_take_inbox_delivers(on):
    sid = on.session_store.new_session("side", title="子任务回执")
    sub_sid = put_subagent(on, sid, "sub_r1")
    m1 = add_user(on, sid, "重点看价格")

    ts = task_steer.targets(on, sid)
    assert any(t.kind == "subagent" and t.id == "sub_r1" for t in ts)
    target = task_steer.find(on, sid, "subagent", "sub_r1")
    assert target is not None and target.goal() == "调研竞品" and target.progress()

    ctx = user_ctx(on, sid, m1)
    out = await subagent_send_tool(on, ctx, {"agent_id": "sub_r1", "message": "重点看价格"})
    assert out["status"] == "running"
    assert on.subagents.inbox[sub_sid] == [{"text": "重点看价格", "source_message_id": m1}]
    assert steer_of(on, m1)["state"] == "queued" and states(on, m1) == ["queued"]

    assert on.subagents.take_inbox(sub_sid) == ["重点看价格"]  # 返回正文字符串，同时按来源 id 回执
    assert steer_of(on, m1)["state"] == "delivered" and states(on, m1) == ["queued", "delivered"]
    assert on.subagents.take_inbox(sub_sid) == []

    # 目标自己的 steer 也能把来源 id 带进收件箱
    ctx2 = user_ctx(on, sid, m1)
    assert await target.steer("再补一句", source_message_id=m1) == task_steer.QUEUED
    assert on.subagents.inbox[sub_sid][-1]["source_message_id"] == m1


async def test_subagent_send_multi_source_invalid_and_worker_refusal(on):
    sid = on.session_store.new_session("side", title="子任务歧义")
    sub_sid = put_subagent(on, sid, "sub_r2")
    m1, m2 = add_user(on, sid, "第一句"), add_user(on, sid, "第二句")

    # 多条来源、不指明：拒绝进收件箱（结构化 ambiguous），不猜回执，也不留下无回执的 queued
    out = await subagent_send_tool(on, user_ctx(on, sid, m1, m2), {"agent_id": "sub_r2", "message": "一句"})
    assert out.get("code") == "ambiguous" and "source_message_id" in out["error"]
    assert on.subagents.inbox.get(sub_sid) is None
    assert steer_of(on, m1) is None and steer_of(on, m2) is None

    # 无效显式来源：bad_request，不进收件箱
    bad = await subagent_send_tool(on, user_ctx(on, sid, m1), {"agent_id": "sub_r2", "message": "不该进", "source_message_id": "missing"})
    assert bad.get("code") == "bad_request" and not on.subagents.inbox.get(sub_sid)

    ctx = user_ctx(on, sid, m1, m2)
    out = await subagent_send_tool(on, ctx, {"agent_id": "sub_r2", "message": "给第二句", "source_message_id": m2})
    assert out["status"] == "running" and on.subagents.inbox[sub_sid][-1]["source_message_id"] == m2
    assert steer_of(on, m2)["state"] == "queued" and steer_of(on, m1) is None
    on.subagents.take_inbox(sub_sid)
    assert steer_of(on, m2)["state"] == "delivered"

    # Agent Computer worker：运行中不可追加指示，不算可补充目标，delegated 行如实标 device_id / steerable
    w_sid = on.session_store.new_session("side", title="worker 任务")
    put_subagent(on, w_sid, "sub_worker", worker_node="mac-9")
    assert not any(t.id == "sub_worker" for t in task_steer.targets(on, w_sid))
    wm = add_user(on, w_sid, "补一句")
    wout = on.subagents.send(user_ctx(on, w_sid, wm), "sub_worker", "补一句")
    assert "不支持追加指示" in wout["error"]
    rows = {r["key"]: r for r in delegated.items(on, w_sid)}
    assert rows["sub_worker"]["steerable"] is False and rows["sub_worker"]["device_id"] == "mac-9"
    assert steer_of(on, wm) is None


async def test_subagent_send_to_finished_resumes_and_marks_delivered(on, monkeypatch):
    sid = on.session_store.new_session("side", title="子任务续跑回执")
    sub_sid = put_subagent(on, sid, "sub_finished")
    with on.db.write() as c:
        c.execute("UPDATE subagents SET status='succeeded', result='初稿', delivered=1 WHERE agent_id='sub_finished'")
    on.subagents.tasks.pop("sub_finished", None)
    started = []
    monkeypatch.setattr(on.subagents, "_start",
                        lambda aid, ctx, text, meta=None, hidden=False, clock=None: started.append((aid, text)))
    m1 = add_user(on, sid, "接着补充价格")
    out = await subagent_send_tool(on, user_ctx(on, sid, m1), {"agent_id": "sub_finished", "message": "接着补充价格"})
    assert out["status"] == "running"
    assert started and started[0][0] == "sub_finished" and "[补充指示]" in started[0][1] and "接着补充价格" in started[0][1]
    assert steer_of(on, m1) == {"target": {"kind": "subagent", "id": "sub_finished"},
                                "as": "steer", "state": "delivered"}
    assert states(on, m1) == ["delivered"]


async def test_subagent_close_cancels_queued_and_marks_stop_receipt(on):
    sid = on.session_store.new_session("side", title="子任务关闭")
    sub_sid = put_subagent(on, sid, "sub_r3")
    m1, m2 = add_user(on, sid, "补一句"), add_user(on, sid, "不要了")
    on.subagents.send(user_ctx(on, sid, m1), "sub_r3", "补一句")
    assert steer_of(on, m1)["state"] == "queued"

    out = await subagent_close_tool(on, user_ctx(on, sid, m2), {"agent_id": "sub_r3", "reason": "不要了", "source_message_id": m2})
    assert out["status"] == "cancelled"
    assert on.db.one("SELECT status FROM subagents WHERE agent_id='sub_r3'")["status"] == "cancelled"
    assert on.subagents.inbox.get(sub_sid) is None
    assert steer_of(on, m1)["state"] == "cancelled"
    assert steer_of(on, m2) == {"target": {"kind": "subagent", "id": "sub_r3"}, "as": "stop", "state": "delivered"}


# ---------- 多任务清单歧义保护 & delegated 能力字段 ----------

async def test_context_text_lists_capabilities_and_requires_explicit_task_id(on):
    sid = on.session_store.new_session("side", title="多任务")
    phone = mk_phone(on, sid, "prun_m1", started_ago=200)
    e = mk_browser(on, sid, "browser-task:m1", started_ago=100, status="awaiting_user_input")
    e.task.report = {"question_id": "q_1", "summary": "要选哪个酒店"}
    put_subagent(on, sid, "sub_m1")

    ts = task_steer.targets(on, sid)
    assert {(t.kind, t.id) for t in ts} == {("phone", "prun_m1"), ("browser", "browser-task:m1"), ("subagent", "sub_m1")}
    text = task_steer.context_text(on, sid)
    assert "默认对象" not in text and "请指明任务 id" in text
    assert "prun_m1" in text and "browser-task:m1" in text and "sub_m1" in text
    assert "能力：" in text and "可补充" in text and "可停止" in text
    assert "问题编号 q_1" in text and "要选哪个酒店" in text
    focused = task_steer.context_text(on, sid, focus_id="prun_m1")
    assert "本次指定" in focused

    only = on.session_store.new_session("side", title="单任务")
    mk_phone(on, only, "prun_only")
    one = task_steer.context_text(on, only)
    assert "prun_only" in one and "请指明任务 id" not in one and "默认对象" not in one


async def test_delegated_items_expose_steerable_progress_asking_and_device_id(on):
    sid = on.session_store.new_session("side", title="交办能力")
    phone = mk_phone(on, sid, "prun_d1")
    e = mk_browser(on, sid, "browser-task:d1", status="awaiting_user_input", device_id="dev-b")
    e.task.report = {"question_id": "q_2", "summary": "选哪个房型"}
    put_subagent(on, sid, "sub_d1")
    put_subagent(on, sid, "sub_w1", worker_node="mac-9")

    rows = {r["key"]: r for r in delegated.items(on, sid)}
    ph = rows["prun_d1"]
    assert ph["kind"] == "phone" and ph["steerable"] is True and ph["device_id"] == "phone-1"
    assert isinstance(ph["progress"], str) and ph["progress"] and ph["asking"] is None

    br = rows["browser-task:d1"]
    assert br["kind"] == "browser" and br["steerable"] is True and br["device_id"] == "dev-b"
    assert br["progress"] and br["asking"] and br["asking"]["ask_id"] == "q_2" and br["asking"]["question"] == "选哪个房型" and br["asking"]["options"] == []

    sub = rows["sub_d1"]
    assert sub["kind"] == "subagent" and sub["steerable"] is True and sub["device_id"] is None
    assert sub["progress"] == "running" and sub["asking"] is None

    worker = rows["sub_w1"]
    assert worker["steerable"] is False and worker["device_id"] == "mac-9"

    out = await Rpc(on, background=lambda c: None).call("chat.delegated", {"session_id": sid}, None)
    assert set(out) == {"items"} and {x["key"] for x in out["items"]} == set(rows)
    assert all({"steerable", "progress", "asking", "device_id"} <= set(x) for x in out["items"])


# ---------- 来源消息短标签 + 混合模式父会话（source_session） ----------

def test_resolve_source_message_short_tag_ambiguity_and_hybrid_source_session(on):
    sid = on.session_store.new_session("side", title="混合父会话")
    other = on.session_store.new_session("side", title="别的会话")
    m1, m2 = add_user(on, sid, "第一句"), add_user(on, sid, "第二句")
    other_m = add_user(on, other, "别会话")

    ctx = user_ctx(on, sid, m1, m2)
    assert task_steer.resolve_source_message(on, ctx, rx.label(m1)) == m1
    assert task_steer.resolve_source_message(on, ctx, f"[{rx.label(m2)}]") == m2
    assert task_steer.resolve_source_message(on, ctx, m2[-6:]) == m2
    assert task_steer.resolve_source_message(on, ctx, f"[{rx.label(other_m)}]") is None
    # 没指明时仍按多条歧义拒掉
    mid, err = task_steer.resolve_source_message_for_steer(on, ctx)
    assert mid is None and err and err["code"] == "ambiguous" and "source_message_id" in err["error"]
    assert {c["message_id"] for c in err["candidates"]} == {m1, m2}

    # 短标签在本轮两条消息上撞车（同末 6 位）：仍算歧义，不猜
    c1 = on.session_store.add_message(sid, "user", "撞车一", message_id="msg_aaaaaa111111", meta={"origin": "chat"})
    c2 = on.session_store.add_message(sid, "user", "撞车二", message_id="msg_bbbbbb111111", meta={"origin": "chat"})
    collide = user_ctx(on, sid, c1, c2)
    assert task_steer.resolve_source_message(on, collide, "[u111111]") is None
    c_mid, c_err = task_steer.resolve_source_message_for_steer(on, collide, "[u111111]")
    assert c_mid is None and c_err and c_err["code"] == "ambiguous"

    # 混合模式远端：影子会话执行，但来源消息与回执事件都在 source_session 父会话
    shadow_sid = "rc:mac:shadow-1"
    shadow = ToolContext(session_id=shadow_sid, audience="chat", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    shadow.turn["input_source"] = {"origin": "user", "via": "typed"}
    shadow.turn["input_id"] = m1
    shadow.turn["steered_ids"] = [m2]
    shadow.turn["source_session"] = sid
    assert task_steer.resolve_source_message(on, shadow, m1) == m1
    assert task_steer.resolve_source_message(on, shadow, f"[{rx.label(m2)}]") == m2
    assert task_steer.resolve_source_message(on, shadow, other_m) is None

    target = SimpleNamespace(kind="phone", id="prun_hy")
    out = task_steer.mark(on, shadow, target, "补充", task_steer.STEER, task_steer.QUEUED, source_message_id=m1)
    assert out == {"message_id": m1, "state": "queued", "target": {"kind": "phone", "id": "prun_hy"}}
    assert steer_of(on, m1)["state"] == "queued"
    assert on.emitted[-1]["session_id"] == sid and on.emitted[-1]["message_id"] == m1
