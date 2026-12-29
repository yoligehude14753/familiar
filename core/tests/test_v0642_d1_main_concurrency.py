"""v0.6.4.2 D1 主聊天真并发（动态上限 + TurnRegistry 多槽 + StreamV2 多流 + 队列/Steer/抢占 + 历史边界）。

覆盖：并发上限动态跟随 concurrency.model_capacity / 运行时覆盖；TurnRegistry 按 turn_id 多槽、active_count /
active_handles / last_preemptible_handle / intake_seq；finish 水位按请求归属且不计并发兄弟未完成消息；
stream_v2 同会话多条流独立写 / 订阅 / 终态、按 message_id owner token 校验；队列 open 按额度并发领输入、
超限排队、Steer/立即发送满额高优先级抢占最后一个可预占用户 turn 且不越限、异常回滚恢复 queued、
_queue_hold 引用计数、run_input CAS、chat.history 并发工具 running。
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from conftest import hold_turn, tool_call
from pam.base import design
from pam.chat import user_input
from pam.entry.rpc import Rpc
from pam.model import concurrency
from pam.store.events import DELTA_MESSAGE_START, DELTA_MESSAGE_DONE, DELTA_TEXT_APPEND, DELTA_TURN_DONE
from pam.store.stream_v2 import TURN_WRITER
from pam.turn.turn_registry import Busy, main_turn_limit


def rpc(app):
    jobs: list = []
    return Rpc(app, background=lambda c: jobs.append(asyncio.ensure_future(c)) or jobs[-1]), jobs


async def until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < end, "等不到条件成立"
        await asyncio.sleep(0.01)


def qstatus(app, mid):
    return app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,))["status"]


# ---------- 1. 动态并发上限 ----------
def test_dynamic_limit_follows_model_capacity_and_runtime_override(app, monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 3)
    assert main_turn_limit(app) == 3
    assert app.agent.turns.limit("main") == 3
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
    assert main_turn_limit(app) == 1
    # 运行时覆盖优先：临时写 runs.toml 覆盖键
    dd = design.design_dir()
    assert dd is not None
    (dd / "policies").mkdir(parents=True, exist_ok=True)
    path = dd / "policies" / "runs.toml"
    old = path.read_text(encoding="utf-8") if path.exists() else None
    try:
        path.write_text("[runs]\nmain_turns = 4\n", encoding="utf-8")
        monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
        assert main_turn_limit(app) == 4
    finally:
        if old is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(old, encoding="utf-8")


# ---------- 2. TurnRegistry 多槽 + 入站边界 + 归属水位 ----------
async def test_turn_registry_multi_slot_and_preemption_handle(app, monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    turns = app.agent.turns
    sid = app.session_store.new_session("side", title="多槽")
    h1 = turns.claim(sid, "run_1", origin="chat", intake_seq=7)
    assert not isinstance(h1, Busy) and h1.intake_seq == 7
    h2 = turns.claim(sid, "run_2", origin="chat")
    assert not isinstance(h2, Busy)
    over = turns.claim(sid, "run_3", origin="chat")
    assert isinstance(over, Busy) and over.limit == 2
    assert turns.active_count(sid) == 2
    assert [h.turn_id for h in turns.active_handles(sid)] == [h1.turn_id, h2.turn_id]
    assert turns.last_preemptible_handle(sid) == h2
    turns.bind(h1, None, "u1", {}, visible=True, run={"origin": "chat", "turn_id": h1.turn_id})
    turns.bind(h2, None, "u2", {}, visible=True, run={"origin": "chat", "turn_id": h2.turn_id})
    assert turns.cancel(h2, "follow_up") is True
    assert h2.cancelled and not h1.cancelled
    assert turns.last_preemptible_handle(sid) == h1  # 已取消的不是可预占目标
    assert turns.active_count(sid) == 2  # cancel 只置位，真实收尾 finish 才释放槽位
    assert turns.finish(h2, "cancelled") is True
    assert turns.active_count(sid) == 1
    h3 = turns.claim(sid, "run_3", origin="chat")
    assert not isinstance(h3, Busy)
    assert turns.finish(h1, "done") is True and turns.finish(h3, "done") is True
    assert turns.active_count(sid) == 0 and not turns.busy(sid)


async def test_registry_finish_watermark_excludes_active_sibling(app, monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 3)
    turns = app.agent.turns
    st = app.session_store
    sid = st.new_session("side", title="水位并发")
    h1 = turns.claim(sid, "r1", origin="chat")
    h2 = turns.claim(sid, "r2", origin="chat")
    u1 = st.add_message(sid, "user", "第一句")
    a1 = st.add_message(sid, "assistant", "第一答", reply_to=u1)
    u2 = st.add_message(sid, "user", "第二句")
    a2 = st.add_message(sid, "assistant", "第二答", reply_to=u2)
    turns.bind(h1, None, u1, {}, visible=True, run={"origin": "chat", "turn_id": h1.turn_id})
    turns.bind(h2, None, u2, {}, visible=True, run={"origin": "chat", "turn_id": h2.turn_id})
    turns.finish(h1, "done")
    settled = app.db.one("SELECT settled_turn_seq FROM sessions WHERE session_id=?", (sid,))["settled_turn_seq"]
    seqs = {r["message_id"]: r["session_seq"] for r in app.db.all("SELECT message_id, session_seq FROM messages WHERE session_id=?", (sid,))}
    assert settled < seqs[u2], "先完成的 turn 不得把并发兄弟未完成消息计入 settled watermark"
    assert settled >= seqs[a1]
    turns.finish(h2, "done")
    settled2 = app.db.one("SELECT settled_turn_seq FROM sessions WHERE session_id=?", (sid,))["settled_turn_seq"]
    assert settled2 == max(seqs.values())


async def test_intake_seq_captured_at_entry_and_on_handle(app, monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    q = app.agent.queue
    sid = app.session_store.new_session("side", title="入站边界")
    existing = app.session_store.add_message(sid, "user", "旧消息")
    old_seq = app.db.one("SELECT session_seq FROM messages WHERE message_id=?", (existing,))["session_seq"]
    mid, _, _ = q.intake(sid, "新来的", {}, message_id="m_intake_seq")
    run = json.loads(app.db.one("SELECT run FROM hybrid_inputs WHERE message_id=?", (mid,))["run"])
    assert run["intake_seq"] == old_seq
    # handle 也带 intake_seq（claim 显式传 / open 从排队行取）
    h = app.agent.turns.claim(sid, "r_seq", intake_seq=run["intake_seq"])
    assert not isinstance(h, Busy) and h.intake_seq == old_seq
    app.agent.turns.finish(h, "done")


# ---------- 3. stream_v2 同会话多条流独立 ----------
async def test_stream_v2_same_session_independent_multi_stream(app):
    reg = app.agent.streams
    sid = app.session_store.main_session_id()

    def payload(mid, **extra):
        return dict(session_id=sid, message_id=mid, role="assistant", origin="chat", **extra)

    async def as_writer(token, fn):
        reset = TURN_WRITER.set(token)
        try:
            return await fn()
        finally:
            TURN_WRITER.reset(reset)

    start_a = await as_writer("A", lambda: reg.emit(DELTA_MESSAGE_START, payload("m_a", turn_id="u_a")))
    start_b = await as_writer("B", lambda: reg.emit(DELTA_MESSAGE_START, payload("m_b", turn_id="u_b")))
    assert "m_a" in reg.owners and "m_b" in reg.owners
    fa = await as_writer("A", lambda: reg.emit(DELTA_TEXT_APPEND, payload("m_a", text="甲")))
    fb = await as_writer("B", lambda: reg.emit(DELTA_TEXT_APPEND, payload("m_b", text="乙")))
    assert fa["type"] == "stream.frame" and fb["type"] == "stream.frame"
    # A 不能写 B 的消息；B 的流不受 A 任何操作影响
    stolen = await as_writer("A", lambda: reg.emit(DELTA_TEXT_APPEND, payload("m_b", text="抢")))
    assert stolen.get("muted") is True

    saved = {}

    def save_a(c):
        saved["a"] = app.session_store.add_message(sid, "assistant", "甲", message_id="m_a", touch=False, c=c)

    def save_b(c):
        saved["b"] = app.session_store.add_message(sid, "assistant", "乙", message_id="m_b", touch=False, c=c)

    done_a = await as_writer("A", lambda: reg.finish_message(sid, "m_a", save_a, "complete"))
    assert done_a["payload"]["status"] == "complete"
    assert "m_a" not in reg.owners and "m_b" in reg.owners
    still = await as_writer("B", lambda: reg.emit(DELTA_TEXT_APPEND, payload("m_b", text="还在")))
    assert still["type"] == "stream.frame"
    done_b = await as_writer("B", lambda: reg.finish_message(sid, "m_b", save_b, "complete"))
    assert done_b["payload"]["status"] == "complete"
    assert "m_b" not in reg.owners


# ---------- 4. 真并发 / 超限排队 / Steer 抢占 / 异常回滚 ----------
async def test_main_chat_concurrent_turns_up_to_dynamic_limit(app, fake_llm, monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def hook(messages):
        if fake_llm.calls[-1]["role"] != "chat":
            return
        calls.append(messages)
        if len(calls) <= 2:
            if len(calls) == 2:
                entered.set()
            await release.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda messages, role, tools: f"回复{len(calls)}" if role == "chat" else "{}"
    r, _ = rpc(app)
    a = await r.call("chat.stream", {"text": "第一句"})
    b = await r.call("chat.stream", {"text": "第二句"})
    await asyncio.wait_for(entered.wait(), 5)
    assert app.agent.turns.active_count("main") == 2
    assert "queued" not in a and "queued" not in b
    c = await r.call("chat.stream", {"text": "第三句"})
    assert c["queued"] is True and qstatus(app, c["message_id"]) == "queued"
    assert app.agent.turns.active_count("main") == 2  # 超限排队，不突破上限
    release.set()
    await until(lambda: not app.agent.busy("main") and qstatus(app, c["message_id"]) == "succeeded", 10)
    assert len(calls) == 3


@pytest.mark.parametrize("after_date_tool", [False, True])
async def test_consecutive_questions_keep_inflight_turn_out_of_every_model_step(app, fake_llm, monkeypatch, after_date_tool):
    """B 进来时 A 还在想或刚查完日期。A 先收尾，B 的第二步也不能重新读到 A。"""
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    sid = app.session_store.new_session("side", title="连发")
    old = app.session_store.add_message(sid, "user", "之前的问题")
    app.session_store.add_message(sid, "assistant", "之前的回答", reply_to=old)
    first, second = "今天星期几", "画个鹈鹕骑自行车"
    entered, release = [asyncio.Event(), asyncio.Event()], [asyncio.Event(), asyncio.Event()]
    steps = [[], []]

    async def hook(messages):
        if fake_llm.calls[-1]["role"] != "chat":
            return
        prompt = json.dumps(messages, ensure_ascii=False)
        i = int(second in prompt)
        steps[i].append(([s for s in ("之前的回答", first, second, "今天星期二。") if s in prompt],
                         sum(m["role"] == "tool" for m in messages)))
        if len(steps[i]) == (1 if i else 1 + after_date_tool):
            entered[i].set()
            await release[i].wait()

    def respond(messages, role, tools):
        if role != "chat":
            return "{}"
        prompt = json.dumps(messages, ensure_ascii=False)
        if second in prompt:
            if len(steps[1]) == 1:
                return tool_call("artifact.create_file", format="html", title="鹈鹕骑自行车", content="<p>鹈鹕骑自行车</p>")
            return ("今天星期二。" if first in prompt else "") + "鹈鹕画好了。"
        return tool_call("date", action="now") if len(steps[0]) == 1 else "今天星期二。"

    fake_llm.hook, fake_llm.responder = hook, respond
    r, _ = rpc(app)
    try:
        a = await r.call("chat.stream", {"session_id": sid, "text": first})
        await asyncio.wait_for(entered[0].wait(), 5)
        b = await r.call("chat.stream", {"session_id": sid, "text": second})
        await asyncio.wait_for(entered[1].wait(), 5)
        assert app.agent.turns.active_input_ids(sid) == {a["message_id"], b["message_id"]}
        release[0].set()
        await until(lambda: qstatus(app, a["message_id"]) == "succeeded")
        assert app.agent.turns.active_count(sid) == 1
        assert app.agent.status_of(sid)["activity"] == "working"
        assert app.agent.status_of(sid)["turn"]["phase"] != "idle"
    finally:
        for event in release:
            event.set()
    await until(lambda: qstatus(app, b["message_id"]) == "succeeded")

    for seen, question in zip(steps, (first, second)):
        assert seen == [(["之前的回答", question], 0), (["之前的回答", question], 1)]
    rows = app.session_store.history(sid)
    assert [m["name"] for m in rows if m["role"] == "tool"] == ["date.now", "artifact.create_file"]
    assert [(m["reply_to"], m["content"]) for m in rows if m["role"] == "assistant" and m["content"]] == [
        (old, "之前的回答"), (a["message_id"], "今天星期二。"), (b["message_id"], "鹈鹕画好了。")]
    assert app.agent.turns.active_count(sid) == 0
    assert app.agent.status_of(sid)["activity"] == "idle"
    events = [e for e in app.bus.since(0, 10000) if e["payload"].get("session_id") == sid]
    for name, key in (("turn.status", "phase"), ("agent.status", "activity")):
        states = [e["payload"][key] for e in events if e["event"] == name]
        assert states[-1] == "idle" and "idle" not in states[:-1]


async def test_consecutive_turns_with_same_tool_call_id_keep_their_own_results(app, fake_llm, monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    st = app.session_store
    sid = st.new_session("side", title="同号工具")
    a = st.add_message(sid, "user", "今天星期几")
    handle = hold_turn(app.agent, sid, input_message_id=a, state={"all_ids": [a]}, visible=True)
    # A 的调用已提交，写入协程还没把它追加到 all_ids。两个上游请求恰好使用相同工具编号。
    st.add_message(sid, "assistant", "", reply_to=a, tool_calls=[
        {"id": "call_1_0", "type": "function", "function": {"name": "date", "arguments": "{}"}}])
    execute = app.agent.executor.exec_tool

    async def interleave(call_id, name, args, ctx, message_id, *, progress):
        st.add_message(sid, "tool", "日期结果属于前一轮", tool_call_id=call_id, name="date.now")
        return await execute(call_id, name, args, ctx, message_id, progress=progress)

    monkeypatch.setattr(app.agent.executor, "exec_tool", interleave)
    fake_llm.push(tool_call("artifact.create_file", format="html", title="鹈鹕", content="<p>鹈鹕</p>"), "画好了。")
    try:
        await app.agent.run_turn("画个鹈鹕骑自行车", session_id=sid)
    finally:
        app.agent.turns.finish(handle, "done")
    first, second = [c["messages"] for c in fake_llm.calls if c["role"] == "chat"]
    result, = [m["content"] for m in second if m["role"] == "tool"]
    assert "artifact_id" in result
    assert not any(m.get("tool_calls") for m in first)


async def test_steer_when_full_queues_high_priority_preempts_last_user_turn_only(app, fake_llm, monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    entered = [asyncio.Event(), asyncio.Event()]
    release = [asyncio.Event(), asyncio.Event()]
    in_call = 0

    async def hook(messages):
        nonlocal in_call
        if fake_llm.calls[-1]["role"] != "chat":
            return
        idx = in_call
        in_call += 1
        assert idx < 2
        entered[idx].set()
        await release[idx].wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda messages, role, tools: "好的" if role == "chat" else "{}"
    seen_messages = []
    _hook = hook
    async def rec_hook(messages):
        if fake_llm.calls[-1]["role"] == "chat":
            seen_messages.append(messages)
        await _hook(messages)
    fake_llm.hook = rec_hook
    r, _ = rpc(app)
    await r.call("chat.stream", {"text": "一"})
    await asyncio.wait_for(entered[0].wait(), 5)
    await r.call("chat.stream", {"text": "二"})
    await asyncio.wait_for(entered[1].wait(), 5)
    handles = app.agent.turns.active_handles("main")
    assert len(handles) == 2
    first, last = handles[0], handles[-1]
    assert app.agent.turns.last_preemptible_handle("main") == last

    ack = await r.call("chat.stream", {"text": "插进来", "mode": "steer"})
    assert ack["queued"] is True and ack.get("preempted") == last.turn_id
    assert last.cancelled and not first.cancelled
    assert qstatus(app, ack["message_id"]) == "queued"
    assert app.agent.turns.active_count("main") == 2  # 槽位等真正收尾才释放，绝不先清再开
    # 被抢占的 handle 真正收尾释放槽位后，插入请求才启动（绝不先清槽再开新轮突破上限）
    await until(lambda: in_call >= 3, 10)
    assert app.agent.turns.active_count("main") <= 2
    # 第三个模型调用是插入请求，不是排在后面的普通消息
    await until(lambda: len(seen_messages) >= 3, 10)
    assert "插进来" in json.dumps(seen_messages[2], ensure_ascii=False)
    release[0].set(); release[1].set()
    await until(lambda: qstatus(app, ack["message_id"]) == "succeeded", 10)


async def test_open_failure_rolls_back_slot_and_restores_queued(app, monkeypatch):
    q = app.agent.queue
    sid = app.session_store.new_session("side", title="回滚")
    # 队列里放一条，并在它开头让 hybrid.background 抛错
    mid = q.queue_input(sid, "排队的话", {}, message_id="m_open_fail", queued=True)
    real_bg = app.hybrid.background
    called = []

    def boom(coro):
        called.append(coro)
        coro.close()
        raise RuntimeError("spawn failed")

    monkeypatch.setattr(app.hybrid, "background", boom)
    try:
        assert q.open(sid) is None
    finally:
        monkeypatch.setattr(app.hybrid, "background", real_bg)
    assert app.agent.turns.active_count(sid) == 0 and not app.agent.busy(sid)
    assert qstatus(app, mid) == "queued"
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
    assert q.open(sid) is not None
    await until(lambda: qstatus(app, mid) == "succeeded", 5)


async def test_queue_hold_reference_counted(app, monkeypatch):
    q = app.agent.queue
    sid = app.session_store.new_session("side", title="hold")
    q.queue_input(sid, "等清空完", {}, message_id="m_hold", queued=True)
    opens = []
    monkeypatch.setattr(q, "open", lambda s: opens.append(s) or None)
    q.hold_queue(sid, True)
    q.hold_queue(sid, True)
    assert q._take_input(sid) is None
    q.hold_queue(sid, False)
    assert q._take_input(sid) is None  # 第一层 hold 还没释放，不能提前解除全部
    assert opens == []
    q.hold_queue(sid, False)
    assert opens == [sid] and q._take_input(sid)["message_id"] == "m_hold"


async def test_run_input_finally_cas_does_not_overwrite_new_state(app, monkeypatch):
    q = app.agent.queue
    sid = app.session_store.new_session("side", title="cas")
    mid = q.queue_input(sid, "被接管的输入", {}, message_id="m_cas", queued=True)
    row = q._take_input(sid)
    h = app.agent.turns.claim(sid, "r_cas")
    assert not isinstance(h, Busy)
    q._bind_running_turn(mid, h.turn_id)

    async def fake_run_turn(*a, **k):
        # 模拟迟到 / 新状态已经由别的路径结算：CAS 不得把这行覆盖回 failed
        with app.db.write() as c:
            c.execute("UPDATE hybrid_inputs SET status='succeeded', reason_code=NULL WHERE message_id=?", (mid,))
        return {"session_id": sid, "status": "done", "text": ""}

    monkeypatch.setattr(app.agent, "run_turn", fake_run_turn)
    await q.run_input(sid, row, h)
    assert app.db.one("SELECT status, reason_code FROM hybrid_inputs WHERE message_id=?", (mid,)) == {"status": "succeeded", "reason_code": None}


async def test_chat_history_marks_all_concurrent_running_tools(app, monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)
    turns = app.agent.turns
    st = app.session_store
    sid = st.new_session("side", title="并发工具")
    h1 = turns.claim(sid, "run_a", origin="chat")
    h2 = turns.claim(sid, "run_b", origin="chat")
    u1 = st.add_message(sid, "user", "问一")
    u2 = st.add_message(sid, "user", "问二")
    turns.bind(h1, None, u1, {}, visible=True, run={"origin": "chat", "turn_id": h1.turn_id})
    turns.bind(h2, None, u2, {}, visible=True, run={"origin": "chat", "turn_id": h2.turn_id})
    st.add_message(sid, "assistant", "", tool_calls=[{"id": "c1", "type": "function", "function": {"name": "cron.list", "arguments": "{}"}}], reply_to=u1)
    st.add_message(sid, "assistant", "", tool_calls=[{"id": "c2", "type": "function", "function": {"name": "cron.list", "arguments": "{}"}}], reply_to=u2)
    r, _ = rpc(app)
    hist = await r.call("chat.history", {"session_id": sid})
    tools = [t for m in hist["messages"] for t in m.get("tools") or []]
    assert len(tools) == 2 and {t["tool_call_id"] for t in tools} == {"c1", "c2"}
    assert all(t["status"] == "running" for t in tools), tools
    turns.finish(h1, "done"); turns.finish(h2, "done")
