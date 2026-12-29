# 回复进行中再发话（M39 / v0.6.4.2 真并发）：
#   - 并发未满：新请求直接入槽并发执行（Steer 不再强行并入旧回合）；
#   - 并发已满：Steer / 立即发送置高优先级待入槽队列，并定向抢占最后一个可预占用户 turn；等它真正收尾释放槽位后才优先启动插入请求；
#   - 点卡 / 有待批卡时的来人消息仍可并入当前可见回合（M65 / 手机任务卡回调依赖）；
#   - 旧合并 API（mark_steer / claim_steers / deliver_steers / release_steers）仍保留给卡点击与重启恢复使用。
from __future__ import annotations

import asyncio
import json
import re
import time

import pytest

from conftest import chat_rows, tool_call
from pam.base import tail
from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.jobs import stop_report
from pam.model import concurrency
from pam.store.events import DELTA_MESSAGE_START


def rpc(app):
    jobs: list = []
    return Rpc(app, background=lambda c: jobs.append(asyncio.ensure_future(c)) or jobs[-1]), jobs


async def idle(app, sid="main", timeout=10.0):
    end = time.monotonic() + timeout
    while app.agent.busy(sid) or app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE session_id=? AND status IN ('queued','running')", (sid,)):
        assert time.monotonic() < end, "等不到会话空闲"
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)


def script(fake_llm, *items):
    left = list(items)
    fake_llm.responder = lambda messages, role, tools: (left.pop(0) if left else "好的。") if role == "chat" else "好的。"


def chat_calls(fake_llm) -> int:
    return sum(1 for c in fake_llm.calls if c["role"] == "chat")


def hang_at(fake_llm, n: int):
    entered, release = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if fake_llm.calls[-1]["role"] == "chat" and chat_calls(fake_llm) == n:
            entered.set()
            await release.wait()

    fake_llm.hook = hook
    return entered, release


def body(m: dict) -> str:
    return re.sub(r"^\[u\w+\] \[[^\]]*\]\n", "", m["content"]) if isinstance(m.get("content"), str) else ""


def events(app, typ: str) -> list[dict]:
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (typ,))]


def assert_single_follow_up(app, fake_llm, mid, text):
    users = [m["message_id"] for m in app.session_store.history("main") if m["role"] == "user" and m["content"] == text]
    assert users == [mid]
    assert chat_calls(fake_llm) == 2
    assert [e["status"] for e in events(app, "delta.turn_done")] == ["cancelled", "done"]


async def select_option(app, r, text):
    card = app.presentations.create("option", {"prompt": "", "options": [{"text": text}, {"text": "不用了"}]}, "main")
    ack = await r.call("chat.option.select", {"presentation_id": card["presentation_id"], "index": 1})
    assert ack["delivery"] == "steer" and ack["steer"]["state"] == "queued"
    assert ack["steer"]["target"] == {"kind": "turn", "id": app.agent.turns.turn_id("main")}
    return ack["message_id"]


async def running_turn(app, fake_llm, *, first=None, hang=1):
    script(fake_llm, first or tool_call("cron.list"), "第二步的回复", "第三步的回复")
    entered, release = hang_at(fake_llm, hang)
    r, _ = rpc(app)
    a = await r.call("chat.stream", {"text": "帮我看看有哪些定时任务"})
    await asyncio.wait_for(entered.wait(), 10)
    return r, a, release


@pytest.fixture
def one_slot(monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)


# ---------- 旧合并 API：步首交付 / 失败回滚 / 竞争 ----------
async def test_mark_and_deliver_steer_into_running_turn(app, fake_llm, one_slot):
    r, a, release = await running_turn(app, fake_llm)
    turn_id = app.agent.turns.runs()["main"]["turn_id"]
    mid = await select_option(app, r, "顺便说一声：别加新的")
    release.set()
    await idle(app)
    assert chat_calls(fake_llm) == 2
    second = chat_rows([c for c in fake_llm.calls if c["role"] == "chat"][1]["messages"])
    tool_at = max(i for i, m in enumerate(second) if m["role"] == "tool")
    steer_at = next(i for i, m in enumerate(second) if "顺便说一声" in body(m))
    assert tool_at < steer_at and second[steer_at]["role"] == "user"
    assert body(second[steer_at + 1]).startswith("[运行时] 用户在你做事的过程中又发来了消息")
    row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))
    assert json.loads(row["meta"])["steer"] == {"turn_id": turn_id, "step": 2, "state": "delivered"}
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,))["status"] == "succeeded"
    start, = [e for e in events(app, DELTA_MESSAGE_START) if e.get("message_id") == mid and e.get("dequeued")]
    assert start["steer"] == {"target": {"kind": "turn", "id": turn_id}, "state": "delivered"}
    assert [e["steer"]["state"] for e in events(app, "chat.steer.updated") if e["message_id"] == mid] == ["delivered"]


async def test_retry_of_steered_message_not_supported(app, fake_llm, one_slot):
    r, _, release = await running_turn(app, fake_llm)
    mid = await select_option(app, r, "顺便查一下")
    release.set()
    await idle(app)
    row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))
    assert json.loads(row["meta"])["steer"]["state"] == "delivered"
    with pytest.raises(RpcError) as exc:
        await r.call("chat.retry", {"session_id": "main", "message_id": mid})
    assert exc.value.code == "not_supported"


async def test_deliver_steers_failure_rolls_back_claim(app, monkeypatch):
    q = app.agent.queue
    mid = q.queue_input("main", "第一条补充", {}, run={"steer": True, "steer_turn": "turn_a"}, queued=False, created_at=100.0)
    other = q.queue_input("main", "别的回合", {}, run={"steer": True, "steer_turn": "turn_b"}, queued=False, created_at=102.0)

    def boom(*a, **k):
        raise RuntimeError("写入隐藏说明失败")

    monkeypatch.setattr(q.store, "add_message", boom)
    ctx = type("C", (), {"turn_id": "turn_a", "turn": {}})()
    with pytest.raises(RuntimeError, match="写入隐藏说明失败"):
        q.deliver_steers("main", {"steps": 1, "all_ids": []}, ctx)
    row = app.db.one("SELECT status, run FROM hybrid_inputs WHERE message_id=?", (mid,))
    run = json.loads(row["run"])
    assert row["status"] == "queued" and "steer" not in run and "steer_turn" not in run
    orun = json.loads(app.db.one("SELECT run FROM hybrid_inputs WHERE message_id=?", (other,))["run"])
    assert orun["steer"] is True and orun["steer_turn"] == "turn_b"


async def test_release_steers_returns_unclaimed_to_queue(app):
    q = app.agent.queue
    mid = q.queue_input("main", "没赶上的话", {}, run={"steer": True, "steer_turn": "turn_b2"}, queued=False)
    assert q.release_steers("main") == [mid]
    row = app.db.one("SELECT run, was_queued FROM hybrid_inputs WHERE message_id=?", (mid,))
    run = json.loads(row["run"])
    assert "steer" not in run and "steer_turn" not in run and row["was_queued"] == 1
    assert [e["steer"]["state"] for e in events(app, "chat.steer.updated") if e["message_id"] == mid] == ["queued_for_next_turn"]


# ---------- 新并发语义：未满直接入槽 / 满额抢占最后一个用户 turn ----------
async def test_steer_when_capacity_available_starts_concurrently(app, fake_llm, monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    b = await r.call("chat.stream", {"text": "第二句", "mode": "steer"})
    assert b["delivery"] == "start" and "queued" not in b and b["admission"] == "start"
    assert app.agent.turns.active_count("main") == 2
    release.set()
    await idle(app)
    assert chat_calls(fake_llm) == 2


async def test_steer_when_full_preempts_last_user_turn_and_runs_after_release(app, fake_llm, one_slot):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def hook(messages):
        if fake_llm.calls[-1]["role"] != "chat":
            return
        if not entered.is_set():
            entered.set()
            await release.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda messages, role, tools: "好的" if role == "chat" else "{}"
    r, _ = rpc(app)
    await r.call("chat.stream", {"text": "第一句"})
    await asyncio.wait_for(entered.wait(), 5)
    holder = app.agent.turns.active_handles("main")[0]
    b = await r.call("chat.stream", {"text": "插进来", "mode": "steer"})
    assert b["delivery"] == "queue" and b["queued"] is True and b["admission"] == "preempt"
    assert b["preempted"] == holder.turn_id and holder.cancelled
    assert app.agent.turns.active_handles("main") == [holder]  # 等被抢占的回合真正释放
    release.set()
    await idle(app)
    assert "插进来" in json.dumps([c["messages"] for c in fake_llm.calls if c["role"] == "chat"][-1], ensure_ascii=False)
    assert_single_follow_up(app, fake_llm, b["message_id"], "插进来")


async def test_steer_rejected_when_no_preemptible_user_turn(app, fake_llm, one_slot):
    script(fake_llm, "后台交回的回复", "好的。")
    entered, release = hang_at(fake_llm, 1)
    task = asyncio.ensure_future(app.agent.run_turn("[后台更新] 子任务结束", session_id="main", origin="handoff", hidden_input=True))
    await asyncio.wait_for(entered.wait(), 10)
    assert app.agent.busy("main") and not app.agent.visible_busy("main")
    r, _ = rpc(app)
    b = await r.call("chat.stream", {"text": "在吗", "mode": "steer"})
    assert b["delivery"] == "queue" and b["queued"] is True and b["steer"] == {"state": "rejected"}
    assert json.loads(app.db.one("SELECT run FROM hybrid_inputs WHERE message_id=?", (b["message_id"],))["run"])["priority"] == "high"
    release.set()
    await task
    await idle(app)
    assert chat_calls(fake_llm) == 2


async def test_interrupt_mode_when_full_queues_high_priority_and_preempts(app, fake_llm, one_slot):
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    holder = app.agent.turns.active_handles("main")[0]
    b = await r.call("chat.stream", {"text": "先看这个", "mode": "interrupt"})
    assert b["delivery"] == "queue" and b["queued"] is True and b["admission"] == "preempt" and b["preempted"] == holder.turn_id
    assert holder.cancelled
    release.set()
    await idle(app)
    assert_single_follow_up(app, fake_llm, b["message_id"], "先看这个")


async def test_reply_busy_send_prefs_still_work(app, fake_llm):
    r, _ = rpc(app)
    assert (await r.call("reply.prefs.get", {}))["busy_send"] == "queue"
    out = await r.call("reply.prefs.update", {"busy_send": "steer"})
    assert out["busy_send"] == "steer" and out["choices"] == ["queue", "steer"] and out["default"] == "queue"
    assert app.db.kv_get("reply.busy_send") == "steer"
    with pytest.raises(RpcError) as exc:
        await r.call("reply.prefs.update", {"busy_send": "later"})
    assert exc.value.code == "bad_request"
    with pytest.raises(RpcError) as exc:
        await r.call("chat.stream", {"text": "非法模式", "mode": "later"})
    assert exc.value.code == "bad_request"
    assert chat_calls(fake_llm) == 0


# ---------- chat.queue.steer_now / send_now 新语义 ----------
async def test_steer_now_idle_sends_immediately(app, fake_llm):
    fake_llm.push("好")
    q = app.agent.queue
    mid = q.queue_input("main", "马上发", {}, queued=True)
    r, _ = rpc(app)
    out = await r.call("chat.queue.steer_now", {"message_id": mid})
    assert out["delivery"] == "start"
    await idle(app)
    assert chat_calls(fake_llm) == 1
    assert [m["content"] for m in app.session_store.history("main") if m["role"] == "assistant"] == ["好"]
    with pytest.raises(RpcError) as exc:
        await r.call("chat.queue.steer_now", {"message_id": mid})
    assert exc.value.code == "not_found"


async def test_steer_now_when_capacity_available_starts_without_preempt(app, fake_llm, monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    holder = app.agent.turns.active_handles("main")[0]
    mid = app.agent.queue.queue_input("main", "排着的一条", {}, queued=True)
    out = await r.call("chat.queue.steer_now", {"message_id": mid})
    assert out["delivery"] == "start" and not holder.cancelled
    assert app.agent.turns.active_count("main") == 2
    release.set()
    await idle(app)


async def test_steer_now_when_full_preempts_last_user_turn(app, fake_llm, one_slot):
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    holder = app.agent.turns.active_handles("main")[0]
    queued = await r.call("chat.stream", {"text": "排着的一条", "mode": "queue"})
    assert queued["delivery"] == "queue" and queued["queued"] is True
    mid = queued["message_id"]
    out = await r.call("chat.queue.steer_now", {"message_id": mid})
    assert out["delivery"] == "queue" and out["queued"] is True and out["admission"] == "preempt"
    assert out.get("preempted") == holder.turn_id and holder.cancelled
    release.set()
    await idle(app)
    assert_single_follow_up(app, fake_llm, mid, "排着的一条")


async def test_send_now_when_full_preempts_last_user_turn(app, fake_llm, one_slot):
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    holder = app.agent.turns.active_handles("main")[0]
    queued = await r.call("chat.stream", {"text": "马上要", "mode": "queue"})
    assert queued["delivery"] == "queue" and queued["queued"] is True
    mid = queued["message_id"]
    res = await r.call("chat.queue.send_now", {"message_id": mid})
    assert res == {"session_id": "main", "message_id": mid}
    assert holder.cancelled
    release.set()
    await idle(app)
    assert_single_follow_up(app, fake_llm, mid, "马上要")
    with pytest.raises(RpcError) as exc:
        await r.call("chat.queue.send_now", {"message_id": mid})
    assert exc.value.code == "not_found"


async def test_close_out_crash_still_releases_pending_steers(app, fake_llm, one_slot, monkeypatch):
    r, first, release = await running_turn(app, fake_llm, first="第一句的回复")
    mid = await select_option(app, r, "补一句")
    close_out = app.agent._close_out

    def crash_once(*args, **kwargs):
        monkeypatch.setattr(app.agent, "_close_out", close_out)
        raise RuntimeError("收尾里炸了一个存储以外的错")

    monkeypatch.setattr(app.agent, "_close_out", crash_once)
    release.set()
    await idle(app)
    rows = app.db.all("SELECT message_id, status, run FROM hybrid_inputs WHERE session_id='main'")
    assert {row["message_id"]: row["status"] for row in rows} == {first["message_id"]: "failed", mid: "succeeded"}
    run = json.loads(next(row["run"] for row in rows if row["message_id"] == mid))
    assert "steer" not in run and "steer_turn" not in run
    assert [e["steer"]["state"] for e in events(app, "chat.steer.updated") if e["message_id"] == mid] == ["queued_for_next_turn"]
    assert [e["status"] for e in events(app, "delta.turn_done")] == ["error", "done"]
    assert chat_calls(fake_llm) == 2


async def test_deleting_pending_steer_emits_cancelled(app):
    q = app.agent.queue
    mid = q.queue_input("main", "又要删了", {}, run={"steer": True, "steer_turn": "turn_x"}, queued=True)
    r, _ = rpc(app)
    await r.call("messages.delete", {"message_id": mid})
    assert any(e["message_id"] == mid and e["steer"]["state"] == "cancelled" for e in events(app, "chat.steer.updated"))


# ---------- 并入后用户停止：整轮（含并入消息）只保留给紧接着的一轮 ----------
async def test_stop_after_steer_stale(app, fake_llm, one_slot):
    script(fake_llm, tool_call("cron.list"), tool_call("cron.list"), "第二轮回复", "第三轮回复")
    entered, release = asyncio.Event(), asyncio.Event()
    gate = {"n": 0}

    async def hook(messages):
        if fake_llm.calls[-1]["role"] != "chat":
            return
        gate["n"] += 1
        if gate["n"] == 1:
            entered.set()
            await release.wait()  # 第 1 步模型调用挂住：这时点卡片并入，在第 2 步首交付
        if gate["n"] == 3:
            gate["third"] = True
            entered.set()
            await asyncio.sleep(3600)  # 第 3 次调用（并入已交付）挂住等被停止

    fake_llm.hook = hook
    r, _ = rpc(app)
    a = await r.call("chat.stream", {"text": "帮我看看定时任务"})
    await asyncio.wait_for(entered.wait(), 10)
    entered.clear()
    mid = await select_option(app, r, "顺便查一下")
    release.set()
    deadline = time.monotonic() + 10
    while not gate.get("third"):
        assert time.monotonic() < deadline
        await asyncio.sleep(0.02)
    turn = app.agent.turns.task("main")
    await r.call("chat.cancel", {"session_id": "main"})
    await asyncio.wait({turn})
    await idle(app)
    metas = {m["message_id"]: json.loads(m["meta"] or "{}") for m in app.session_store.history("main", include_compacted=True)}
    assert metas[a["message_id"]].get("stopped") and metas[a["message_id"]]["stopped"] is True
    assert metas[mid].get("stopped") and metas[mid]["steer"]["state"] == "delivered"
    fake_llm.hook = None
    for text in ("第二句", "第三句"):
        await r.call("chat.stream", {"text": text})
        await idle(app)
    last = chat_rows([c for c in fake_llm.calls if c["role"] == "chat"][-1]["messages"])
    seen = [body(m) for m in last]
    joined = " ".join(seen)
    assert "第三句" in joined
    assert not any("顺便查一下" in s or "帮我看看定时任务" in s for s in seen)


def test_stale_stopped_treats_steer_message_as_part_of_turn():
    def row(i, role, meta=None, content="x"):
        return {"message_id": i, "role": role, "content": content, "meta": json.dumps(meta or {})}

    rows = [row("u1", "user", {"stopped": True}), row("a1", "assistant"), row("t1", "tool"),
            row("s1", "user", {"steer": {"state": "delivered"}, "stopped": True}), row("h1", "user", {"hidden": True, "runtime": "steer"}),
            row("n1", "user", {"hidden": True, "runtime": "stopped"}),
            row("u2", "user"), row("a2", "assistant"), row("u3", "user")]
    kept = [r["message_id"] for r in stop_report.stale_stopped(rows, "u3")]
    assert kept == ["u2", "a2", "u3"]
    # 只有紧接着的下一轮还留着：并进来的这条不会把前面的输入截成两轮
    assert [r["message_id"] for r in stop_report.stale_stopped(rows[:6] + [row("u2", "user")], "u2")] == [r["message_id"] for r in rows[:6]] + ["u2"]


# ---------- 工具结果后追加并入消息和隐藏说明，仍识别为 TOOL_RESULT_TAIL ----------
def test_tail_skips_steered_messages():
    rows = [{"role": "user", "content": "做点事", "meta": "{}"},
            {"role": "assistant", "content": "", "tool_calls": json.dumps([{"id": "c1", "function": {"name": "x"}}]), "meta": "{}"},
            {"role": "tool", "tool_call_id": "c1", "content": "ok", "meta": "{}"},
            {"role": "user", "content": "再加一件", "meta": json.dumps({"steer": {"state": "delivered"}})},
            {"role": "user", "content": "[运行时] …", "meta": json.dumps({"hidden": True, "runtime": "steer"})}]
    assert tail.classify(rows) == tail.TOOL_RESULT_TAIL
    assert tail.classify(rows[:3] + rows[3:4]) == tail.TOOL_RESULT_TAIL


# ---------- 并入后 Core 重启：按原轮没做完判，不把并入消息当成新的被打断回合 ----------
async def test_restart_after_steer_does_not_treat_steered_as_new_interrupted_turn(app):
    store = app.session_store
    store.add_message("main", "user", "做点事", message_id="msg_a1")
    store.add_message("main", "assistant", "", tool_calls=[{"id": "c1", "type": "function", "function": {"name": "cron.list", "arguments": "{}"}}])
    store.add_message("main", "tool", "ok", tool_call_id="c1", name="cron.list")
    store.add_message("main", "user", "再加一件", message_id="msg_s1", meta={"steer": {"turn_id": "t", "step": 2, "state": "delivered"}})
    store.add_message("main", "user", "[运行时] …", meta={"hidden": True, "runtime": "steer"})
    with app.db.write() as c:
        c.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,status,created_at) VALUES(?,?,?,?,'succeeded',?)", ("msg_s1", "main", "再加一件", "{}", time.time()))
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": "main", "message_id": "msg_s1", "role": "user", "text": "再加一件", "origin": "chat", "dequeued": True,
                                       "steer": {"target": {"kind": "turn", "id": "t"}, "state": "delivered"}})
    assert tail.classify(app.session_store.history("main")) == tail.TOOL_RESULT_TAIL
    out = app.agent.recovery.recover_turns()
    assert out == ["main"]
    assert app.db.kv_get("resume:main") == tail.TOOL_RESULT_TAIL


async def test_restart_does_not_resume_succeeded_non_steer_input(app):
    mid = app.session_store.add_message("main", "user", "普通输入")
    with app.db.write() as c:
        c.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,status,created_at) VALUES(?,?,?,?,'succeeded',?)",
                  (mid, "main", "普通输入", "{}", time.time()))
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": "main", "message_id": mid, "role": "user",
                                       "text": "普通输入", "origin": "chat", "dequeued": True})
    assert tail.classify(app.session_store.history("main")) == tail.UNANSWERED_USER
    assert app.agent.recovery.recover_turns() == ["main"]  # 仍要补发中断事件，但不续跑。
    assert app.db.kv_get("resume:main") is None
    assert "main" not in app.agent.recovery._restart
