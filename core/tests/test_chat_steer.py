# 回复进行中再发话（M39，界面上叫「插入」）：默认排队，可选并进当前这一轮（docs/design/chat-queue.md §并入当前这一轮）。
#   - 并入后下一步发给模型的消息里，这条在上一步的工具结果之后、隐藏说明紧跟其后；
#   - 回合结束时没并入的退回排队并被接上（chat.steer.updated queued_for_next_turn）；
#   - 「立即发送」和步首交付抢同一条，只有一方拿到；
#   - 正在跑的不是可见回合时 mode=steer 降成排队，回执 steer.state == rejected；
#   - reply.busy_send 缺省 / 设成 steer：不带 mode 的 chat.stream 回执 delivery 分别是 queue / steer；
#   - 并入后用户停止，这一轮所有行（含并入的消息）一起算被停；并入后重启，不把并入的消息当成新的被打断回合；
#   - 带附件并入；chat.queue.steer_now 空闲时等同发出；删掉待并入的发 cancelled。
# 跑（只能在 daheng 上）：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_chat_steer.py" bash ops/release/tools/remote_test.sh core
import asyncio
import json
import re
import time

import pytest

from conftest import chat_rows, tool_call
from pam.jobs import stop_report
from pam.base import tail
from pam.chat import user_input
from pam.store.events import DELTA_MESSAGE_START
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def rpc(app) -> tuple[Rpc, list]:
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


def chats(fake_llm) -> list[list[dict]]:
    return [chat_rows(c["messages"]) for c in fake_llm.calls if c["role"] == "chat"]


def body(m: dict) -> str:
    return re.sub(r"^\[u\w+\] \[[^\]]*\]\n", "", m["content"]) if isinstance(m.get("content"), str) else ""


def events(app, typ: str) -> list[dict]:
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (typ,))]


def steer_states(app, mid: str) -> list[str]:
    return [e["steer"]["state"] for e in events(app, "chat.steer.updated") if e["message_id"] == mid]


async def running_turn(app, fake_llm, *, first=None, hang=1):
    """起一轮并让第 hang 次聊天模型调用卡住：返回 (rpc, 第一句的回执, release)。"""
    script(fake_llm, first or tool_call("cron.list"), "第二步的回复", "第三步的回复")
    entered, release = hang_at(fake_llm, hang)
    r, _ = rpc(app)
    a = await r.call("chat.stream", {"text": "帮我看看有哪些定时任务"})
    await asyncio.wait_for(entered.wait(), 10)
    return r, a, release


# ---------- 并入：下一步的消息里排在工具结果之后，隐藏说明紧跟其后 ----------
async def test_steer_delivered_before_next_model_step(app, fake_llm):
    r, a, release = await running_turn(app, fake_llm)
    b = await r.call("chat.stream", {"text": "顺便说一声：别加新的", "mode": "steer"})
    assert b["delivery"] == "steer" and "queued" not in b and b["steer"]["state"] == "queued"  # 并进这一轮的话不是「排着」
    turn_id = b["steer"]["target"]["id"]
    assert b["steer"]["target"]["kind"] == "turn" and turn_id == app.agent.turns.runs()["main"]["turn_id"]
    assert [x["delivery"] for x in (await r.call("chat.queue.list", {}))["items"]] == ["steer"]
    release.set()
    await idle(app)
    second = chats(fake_llm)[1]
    roles = [m["role"] for m in second]
    tool_at = max(i for i, m in enumerate(second) if m["role"] == "tool")
    steer_at = next(i for i, m in enumerate(second) if "顺便说一声" in body(m))
    note_at = next(i for i, m in enumerate(second) if body(m).startswith("[运行时] 用户在你做事的过程中又发来了消息"))
    assert tool_at < steer_at < note_at and note_at == steer_at + 1 and roles[steer_at] == "user"
    row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (b["message_id"],))
    assert json.loads(row["meta"])["steer"] == {"turn_id": turn_id, "step": 2, "state": "delivered"}
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (b["message_id"],))["status"] == "succeeded"
    assert chat_calls(fake_llm) == 2  # 并进了这一轮，没有单独再开一轮
    start = next(e for e in events(app, DELTA_MESSAGE_START) if e.get("message_id") == b["message_id"] and e.get("dequeued"))
    assert start["steer"] == {"target": {"kind": "turn", "id": turn_id}, "state": "delivered"}
    assert steer_states(app, b["message_id"]) == ["delivered"]
    assert events(app, "chat.queue.updated")[-1]["items"] == []
    hidden = [m for m in app.session_store.history("main") if (json.loads(m["meta"] or "{}")).get("runtime") == "steer"]
    assert len(hidden) == 1 and "插入" not in hidden[0]["content"] and "插话" not in hidden[0]["content"]  # 给模型的说明只描述事实
    assert json.loads(hidden[0]["meta"])["hidden"] is True


# ---------- 没来得及并入的：回合结束退回排队并被接上 ----------
async def test_unsteered_returns_to_queue_and_runs_next(app, fake_llm):
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    b = await r.call("chat.stream", {"text": "补一句", "mode": "steer"})
    assert b["delivery"] == "steer"
    release.set()
    await idle(app)
    assert steer_states(app, b["message_id"]) == ["queued_for_next_turn"]
    assert chat_calls(fake_llm) == 2  # 这一轮只有一步，没赶上并入：下一轮单独回它
    users = [m for m in app.session_store.history("main") if m["role"] == "user" and not json.loads(m["meta"] or "{}").get("hidden")]
    assert [m["content"] for m in users] == ["帮我看看有哪些定时任务", "补一句"]
    assert "steer" not in json.loads(users[1]["meta"])
    row = app.db.one("SELECT status, meta, run FROM hybrid_inputs WHERE message_id=?", (b["message_id"],))
    assert row["status"] == "succeeded" and "steer" not in json.loads(row["run"])
    assert any(e["message_id"] == b["message_id"] and e.get("dequeued") and "steer" not in e for e in events(app, DELTA_MESSAGE_START))


# ---------- 立即发送和步首交付抢同一条，只有一方拿到 ----------
async def test_claim_race_only_one_side_gets_the_row(app, fake_llm):
    from conftest import hold_turn

    busy = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, 'main', busy)
    q = app.agent.queue
    mid = q.queue_input("main", "抢一下", {}, run={"steer": True, "steer_turn": "turn_x"}, queued=True)
    try:
        got = q.claim_steers("main")
        assert [x["message_id"] for x in got] == [mid]
        assert q.claim_steers("main") == [] and q._take_input("main") is None  # 另一方（收尾接排队）已经拿不到
        mid2 = q.queue_input("main", "反过来", {}, run={"steer": True, "steer_turn": "turn_x"}, queued=True)
        assert q._take_input("main")["message_id"] == mid2  # 先被取走的归取走的一方
        assert q.claim_steers("main") == []
    finally:
        busy.cancel()
        app.agent.turns.finish(holder, "cancelled")


async def test_send_now_on_steer_row_then_step_gate_single_delivery(app, fake_llm):
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    b = await r.call("chat.stream", {"text": "补一句", "mode": "steer"})
    turn = app.agent.turns.task("main")
    out = await r.call("chat.queue.send_now", {"message_id": b["message_id"]})  # 立即发送：排到最前、停掉这一轮
    assert out["message_id"] == b["message_id"]
    release.set()
    await asyncio.wait({turn})
    await idle(app)
    delivered = [m for m in app.session_store.history("main") if m["role"] == "user" and m["content"] == "补一句"]
    assert len(delivered) == 1 and chat_calls(fake_llm) == 2  # 只回一次
    assert [json.loads(e["payload"])["status"] for e in app.db.all("SELECT payload FROM events WHERE type='delta.turn_done' ORDER BY seq")] == ["cancelled", "done"]


# ---------- 并入不了：降成排队，回执 rejected ----------
async def test_steer_rejected_when_running_turn_is_not_visible(app, fake_llm):
    script(fake_llm, "后台交回的回复", "好的。")
    entered, release = hang_at(fake_llm, 1)
    task = asyncio.ensure_future(app.agent.run_turn("[后台更新] 子任务结束", session_id="main", origin="handoff", hidden_input=True))
    await asyncio.wait_for(entered.wait(), 10)
    assert app.agent.busy("main") and not app.agent.visible_busy("main")
    r, _ = rpc(app)
    b = await r.call("chat.stream", {"text": "在吗", "mode": "steer"})
    assert b["delivery"] == "queue" and b["queued"] is True and b["steer"] == {"state": "rejected"}
    assert app.db.one("SELECT meta, run FROM hybrid_inputs WHERE message_id=?", (b["message_id"],))["meta"].count("steer") == 0
    release.set()
    await task
    await idle(app)
    assert chat_calls(fake_llm) == 2


async def test_steer_rejected_when_restart_is_draining(app, fake_llm):
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    app.drain.active = lambda: True
    b = await r.call("chat.stream", {"text": "重启中", "mode": "steer"})
    assert b["delivery"] == "queue" and b["steer"] == {"state": "rejected"}
    release.set()
    await asyncio.wait({app.agent.turns.task("main")})


# ---------- reply.busy_send 缺省 / steer ----------
async def test_default_mode_comes_from_reply_prefs(app, fake_llm):
    r, _ = rpc(app)
    assert (await r.call("reply.prefs.get", {}))["busy_send"] == "queue"
    r2, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    assert a["delivery"] == "start" and "queued" not in a
    b = await r2.call("chat.stream", {"text": "第二句"})
    assert b["delivery"] == "queue" and "steer" not in b
    out = await r2.call("reply.prefs.update", {"busy_send": "steer"})
    assert out["busy_send"] == "steer" and out["choices"] == ["queue", "steer"] and out["default"] == "queue"
    assert app.db.kv_get("reply.busy_send") == "steer"
    c = await r2.call("chat.stream", {"text": "第三句"})
    assert c["delivery"] == "steer" and c["steer"]["state"] == "queued"
    d = await r2.call("chat.stream", {"text": "第四句", "mode": "queue"})  # 显式 mode 优先于设置
    assert d["delivery"] == "queue"
    with pytest.raises(RpcError) as e:
        await r2.call("reply.prefs.update", {"busy_send": "later"})
    assert e.value.code == "bad_request"
    with pytest.raises(RpcError):
        await r2.call("chat.stream", {"text": "x", "mode": "later"})
    release.set()
    await idle(app)


# ---------- interrupt = 立即发送 ----------
async def test_interrupt_mode_stops_current_and_sends(app, fake_llm):
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    turn = app.agent.turns.task("main")
    b = await r.call("chat.stream", {"text": "先看这个", "mode": "interrupt"})
    assert b["delivery"] == "interrupt" and "queued" not in b  # 立即发送：不是排着等下一轮
    release.set()
    await asyncio.wait({turn})
    await idle(app)
    assert [json.loads(e["payload"])["status"] for e in app.db.all("SELECT payload FROM events WHERE type='delta.turn_done' ORDER BY seq")] == ["cancelled", "done"]


# ---------- 并入后用户停止：一起算被停 ----------
async def test_stop_after_steer_stale(app, fake_llm):
    script(fake_llm, tool_call("cron.list"), tool_call("cron.list"), "第二轮回复", "第三轮回复")  # 第 3 次调用挂住后被停，不取走回复
    entered, release = asyncio.Event(), asyncio.Event()
    gate = {"n": 0}

    async def hook(messages):
        if fake_llm.calls[-1]["role"] != "chat":
            return
        gate["n"] += 1
        if gate["n"] == 1:
            entered.set()
            await release.wait()  # 第 1 步模型调用挂住：这时发话，并入在第 2 步首
        if gate["n"] == 3:
            gate["third"] = True
            entered.clear()
            entered.set()
            await asyncio.sleep(3600)  # 第 3 次调用（并入已交付）挂住等被停止

    fake_llm.hook = hook
    r, _ = rpc(app)
    a = await r.call("chat.stream", {"text": "帮我看看定时任务"})
    await asyncio.wait_for(entered.wait(), 10)
    entered.clear()
    b = await r.call("chat.stream", {"text": "顺便查一下", "mode": "steer"})
    assert b["delivery"] == "steer"
    release.set()
    for _ in range(500):
        if gate.get("third"):
            break
        await asyncio.sleep(0.02)
    assert gate.get("third")
    turn = app.agent.turns.task("main")
    await r.call("chat.cancel", {"session_id": "main"})
    await asyncio.wait({turn})
    await idle(app)
    metas = {m["message_id"]: json.loads(m["meta"] or "{}") for m in app.session_store.history("main", include_compacted=True)}
    assert metas[a["message_id"]].get("stopped") and metas[b["message_id"]].get("stopped") and metas[b["message_id"]]["steer"]["state"] == "delivered"
    fake_llm.hook = None
    for text in ("第二句", "第三句"):
        await r.call("chat.stream", {"text": text})
        await idle(app)
    last = chats(fake_llm)[-1]
    seen = [body(m) for m in last]
    assert "第三句" in " ".join(seen) and not any("顺便查一下" in s or "帮我看看定时任务" in s for s in seen)  # 被停止的整轮（含并入的）已过期，不再发给模型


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


def test_tail_skips_steered_messages():
    rows = [{"role": "user", "content": "做点事", "meta": "{}"},
            {"role": "assistant", "content": "", "tool_calls": json.dumps([{"id": "c1", "function": {"name": "x"}}]), "meta": "{}"},
            {"role": "tool", "tool_call_id": "c1", "content": "ok", "meta": "{}"},
            {"role": "user", "content": "再加一件", "meta": json.dumps({"steer": {"state": "delivered"}})},
            {"role": "user", "content": "[运行时] …", "meta": json.dumps({"hidden": True, "runtime": "steer"})}]
    assert tail.classify(rows) == tail.TOOL_RESULT_TAIL
    assert tail.classify(rows[:3] + rows[3:4]) == tail.TOOL_RESULT_TAIL


# ---------- 并入后 Core 重启 ----------
async def test_restart_after_steer_does_not_treat_steered_as_new_interrupted_turn(app, fake_llm):
    store = app.session_store
    store.add_message("main", "user", "做点事", message_id="msg_a1")
    store.add_message("main", "assistant", "", tool_calls=[{"id": "c1", "type": "function", "function": {"name": "cron.list", "arguments": "{}"}}])
    store.add_message("main", "tool", "ok", tool_call_id="c1", name="cron.list")
    store.add_message("main", "user", "再加一件", message_id="msg_s1", meta={"steer": {"turn_id": "t", "step": 2, "state": "delivered"}})
    store.add_message("main", "user", "[运行时] …", meta={"hidden": True, "runtime": "steer"})
    with app.db.write() as c:
        c.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,status,created_at) VALUES(?,?,?,?,'delivered',?)", ("msg_s1", "main", "再加一件", "{}", time.time()))
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": "main", "message_id": "msg_s1", "role": "user", "text": "再加一件", "origin": "chat", "dequeued": True,
                                       "steer": {"target": {"kind": "turn", "id": "t"}, "state": "delivered"}})
    assert tail.classify(app.session_store.history("main")) == tail.TOOL_RESULT_TAIL  # 按那一轮没做完判，不是「用户的话没人回」
    out = app.agent.recovery.recover_turns()
    assert out == ["main"]
    assert app.db.kv_get("resume:main") == tail.TOOL_RESULT_TAIL


# ---------- 带附件并入 ----------
async def test_steer_with_attachment(app, fake_llm):
    p = app.ws.path("uploads/upl_s1")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("320", encoding="utf-8")
    with app.db.write() as c:
        c.execute("INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("upl_s1", None, "账单.txt", "text/plain", 3, "uploads/upl_s1", time.time()))
    r, a, release = await running_turn(app, fake_llm)
    b = await r.call("chat.stream", {"items": [{"type": "text", "text": "看看这个"}, {"type": "file", "file_id": "upl_s1"}], "mode": "steer"})
    assert b["delivery"] == "steer"
    release.set()
    await idle(app)
    start = next(e for e in events(app, DELTA_MESSAGE_START) if e.get("message_id") == b["message_id"] and e.get("dequeued"))
    assert start["attachments"][0]["name"] == "账单.txt" and start["steer"]["state"] == "delivered"
    assert any("看看这个" in body(m) for m in chats(fake_llm)[1]) and chat_calls(fake_llm) == 2


# ---------- chat.queue.steer_now ----------
async def test_steer_now_idle_sends_immediately(app, fake_llm):
    fake_llm.push("收到")
    mid = app.agent.queue.queue_input("main", "先排着", {}, queued=True)
    r, _ = rpc(app)
    out = await r.call("chat.queue.steer_now", {"message_id": mid})
    assert out["delivery"] == "start"
    await idle(app)
    assert [m["content"] for m in app.session_store.history("main") if m["role"] == "assistant"] == ["收到"]
    with pytest.raises(RpcError) as e:
        await r.call("chat.queue.steer_now", {"message_id": mid})
    assert e.value.code == "not_found"


async def test_steer_now_while_running_marks_and_delivers(app, fake_llm):
    r, a, release = await running_turn(app, fake_llm)
    b = await r.call("chat.stream", {"text": "排着的一句"})
    assert b["delivery"] == "queue"
    out = await r.call("chat.queue.steer_now", {"message_id": b["message_id"]})
    assert out["delivery"] == "steer" and out["steer"]["state"] == "queued"
    assert [x["delivery"] for x in (await r.call("chat.queue.list", {}))["items"]] == ["steer"]
    release.set()
    await idle(app)
    assert chat_calls(fake_llm) == 2 and steer_states(app, b["message_id"]) == ["delivered"]


async def test_deleting_pending_steer_emits_cancelled(app, fake_llm):
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    b = await r.call("chat.stream", {"text": "又不要了", "mode": "steer"})
    await r.call("messages.delete", {"message_id": b["message_id"]})
    assert steer_states(app, b["message_id"]) == ["cancelled"]
    release.set()
    await idle(app)
    assert chat_calls(fake_llm) == 1


# ---------- chat.retry 不认并入的话 ----------
async def test_retry_of_steered_message_not_supported(app, fake_llm):
    r, a, release = await running_turn(app, fake_llm)
    b = await r.call("chat.stream", {"text": "顺便", "mode": "steer"})
    release.set()
    await idle(app)
    with pytest.raises(RpcError) as e:
        await r.call("chat.retry", {"session_id": "main", "message_id": b["message_id"]})
    assert e.value.code == "not_supported"


# ---------- 命令行入口 ----------
async def test_cli_run_steered_into_turn(app, fake_llm):
    r, a, release = await running_turn(app, fake_llm)
    pending = asyncio.ensure_future(user_input.run(app, "main", "命令行补一句", via=user_input.CLI, busy_mode="steer"))
    await asyncio.sleep(0.3)
    assert not pending.done()
    release.set()
    out = await asyncio.wait_for(pending, 10)
    await idle(app)
    assert out["session_id"] == "main" and out["message_id"]
    assert any("命令行补一句" in body(m) for m in chats(fake_llm)[1])


async def test_failed_steer_delivery_returns_row_to_queue(app, fake_llm, monkeypatch):
    """认领后 deliver_steered 失败：行退回 pending，不能卡在 delivered 悄悄丢掉。"""
    q = app.agent.queue
    r, a, release = await running_turn(app, fake_llm)
    b = await r.call("chat.stream", {"text": "顺便", "mode": "steer"})
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(q.store, "deliver_steered", boom)
    ctx = type("C", (), {"turn_id": b["steer"]["target"]["id"]})()
    with pytest.raises(RuntimeError):
        q.deliver_steers("main", {"steps": 1, "all_ids": []}, ctx)
    row = q.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (b["message_id"],))
    assert row is None or row["status"] == "queued"
    monkeypatch.undo()
    release.set()
    await idle(app)
# ---------- 收尾抛了存储以外的错：待并入的行也要退回排队 ----------
async def test_close_out_crash_still_releases_pending_steers(app, fake_llm, monkeypatch):
    """审查 M46-M49-M56 F7：_close_out 抛了非存储错误时，release_steers 原来没执行：行带着待并入标记留在排队里，聊天上一直是 queued。"""
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    b = await r.call("chat.stream", {"text": "补一句", "mode": "steer"})
    turn = app.agent.turns.task("main")

    def boom(*args, **kw):
        raise RuntimeError("收尾里炸了一个存储以外的错")

    monkeypatch.setattr(app.agent, "_close_out", boom)
    release.set()
    await asyncio.wait({turn})
    row = app.db.one("SELECT meta, run FROM hybrid_inputs WHERE message_id=?", (b["message_id"],))
    assert "steer" not in json.loads(row["run"]), "待并入标记还留在排队行上"
    assert steer_states(app, b["message_id"]) == ["queued_for_next_turn"]
