# 用户的话只处理一次、顺序对、不丢不重（docs/design/chat-queue.md）：
#   - 先入库再回执；端上带的 client_message_id 就是 message_id，重发不再开一轮（T-001）；
#   - 回合在跑时排着的话这一轮看不到，轮到时挪到历史末尾（T-020；排队列表的拖动 / 编辑 / 立即发送见 test_chat_queue_list.py）；
#   - 点选项卡 / 重启说明的「接着做」也走同一个排队；排队记录带附件、灵感上下文、首屏原文；删掉排着的消息连记录一起删（T-020）；
#   - 送进手机任务的那句补一个 turn_done{steered}，重启恢复不再当成被打断（T-022）；
#   - 压缩报错这句话也不丢（T-026）。
# 跑：uv run pytest tests/test_chat_queue.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import re
import time

import pytest

from conftest import chat_rows, hold_turn
from pam.phone import phone_card, phone_use
from pam.base import tail
from pam.model.llm import LLMError
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext


def rpc(app) -> tuple[Rpc, list]:
    jobs: list = []
    return Rpc(app, background=lambda c: jobs.append(asyncio.ensure_future(c)) or jobs[-1]), jobs


async def idle(app, sid="main", timeout=10.0):
    end = time.monotonic() + timeout
    while app.agent.busy(sid) or app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE session_id=? AND status IN ('queued','running')", (sid,)):
        assert time.monotonic() < end, "等不到会话空闲"
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)


def gate(fake_llm) -> asyncio.Event:
    """第一次聊天模型调用挂住，直到 release.set()：模拟这一轮正在跑。"""
    release = asyncio.Event()

    async def hook(messages):
        if fake_llm.calls[-1]["role"] == "chat" and sum(1 for c in fake_llm.calls if c["role"] == "chat") == 1:
            await release.wait()
    fake_llm.hook = hook
    return release


async def until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < end
        await asyncio.sleep(0.01)


def chats(fake_llm) -> list[list[dict]]:
    return [chat_rows(c["messages"]) for c in fake_llm.calls if c["role"] == "chat"]


def said(rows) -> list[str]:
    """模型看到的对话正文（去掉用户消息前的 [u…] [时间] 标注）。"""
    return [re.sub(r"^\[u\w+\] \[[^\]]*\]\n", "", m["content"]) for m in rows
            if m["role"] in ("user", "assistant") and isinstance(m.get("content"), str)]


def events(app, typ: str) -> list[dict]:
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (typ,))]


# ---------- T-020：排着的话只处理一次，轮到时排在历史末尾 ----------
async def test_queued_message_hidden_from_running_turn_then_answered_last(app, fake_llm):
    release = gate(fake_llm)
    fake_llm.push("第一句的回复", "第二句的回复")
    r, _ = rpc(app)
    a = await r.call("chat.stream", {"text": "第一句"})
    await until(lambda: any(c["role"] == "chat" for c in fake_llm.calls))
    b = await r.call("chat.stream", {"text": "第二句"})
    assert b["queued"] is True and "queued" not in a
    start = next(e for e in events(app, "delta.message_start") if e.get("message_id") == b["message_id"])
    assert start["queued"] is True  # 端上可以放进排队列表
    release.set()
    await idle(app)
    turns = chats(fake_llm)
    assert len(turns) == 2  # 每句各回一次
    assert not any("第二句" in t for t in said(turns[0]))  # 正在跑的那一轮看不到排着的话
    second = said(turns[1])
    assert second.index("第一句的回复") < second.index("第二句")  # 轮到时挪到历史末尾：最后一条是这句话，不是自己的回复
    replies = {m["reply_to"]: m["content"] for m in app.session_store.history("main") if m["role"] == "assistant"}
    assert replies == {a["message_id"]: "第一句的回复", b["message_id"]: "第二句的回复"}
    users = [m["content"] for m in app.session_store.history("main") if m["role"] == "user"]
    assert users == ["第一句", "第二句"]
    assert any(e.get("dequeued") and e["message_id"] == b["message_id"] for e in events(app, "delta.message_start"))


# ---------- T-020：选项卡、清单卡、「接着做」也排队 ----------
async def test_option_select_while_busy_queues_instead_of_busy(app, fake_llm):
    opt = app.presentations.create("option", {"prompt": "", "options": [{"text": "接着做"}, {"text": "不用了"}]}, "main")
    busy = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, 'main', busy)
    r, _ = rpc(app)
    try:
        out = await r.call("chat.option.select", {"presentation_id": opt["presentation_id"], "index": 1})
    finally:
        busy.cancel()
        app.agent.turns.finish(holder, "cancelled")
    assert out["queued"] is True and out["text"] == "接着做" and out["state"]["selectedText"] == "接着做"
    row = app.db.one("SELECT status, meta FROM hybrid_inputs WHERE message_id=?", (out["message_id"],))
    assert row["status"] == "queued" and json.loads(row["meta"])["input"] == {"origin": "user", "via": "click", "ref": {"card": opt["presentation_id"], "kind": "option", "index": 1}}
    fake_llm.push("好，接着做。")
    app.agent.queue.open('main')
    await idle(app)
    assert [m["content"] for m in app.session_store.history("main") if m["role"] == "assistant"] == ["好，接着做。"]


# ---------- T-020：排队记录带附件、灵感上下文 ----------
async def test_queue_record_carries_attachments_and_inspiration(app, fake_llm):
    p = app.ws.path("uploads/upl_q1")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("320", encoding="utf-8")
    with app.db.write() as c:
        c.execute("INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("upl_q1", None, "账单.txt", "text/plain", 3, "uploads/upl_q1", time.time()))
    att = app.uploads.resolve(["upl_q1"])[0]
    fake_llm.push("好")
    r, _ = rpc(app)
    sid = (await r.call("chat.stream", {"text": "开个旁聊", "side": True}))["session_id"]  # 灵感上下文只在旁聊里进本轮上下文
    await idle(app, sid)
    busy = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, sid, busy)
    from pam.chat.user_input import untrusted
    mid = app.agent.queue.queue_input(sid, "看看这个\n\n" + untrusted("灵感", "灵感提示：按账单模板整理"), {"attachments": [att], "inspiration_ids": ["insp_1"]}, queued=True)
    start = next(e for e in events(app, "delta.message_start") if e.get("message_id") == mid)
    assert start["attachments"][0]["name"] == "账单.txt"  # 别的设备不刷新也看得到附件（N-D02-05）
    assert start["inspiration_ids"] == ["insp_1"]
    assert "_run" not in json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"])
    busy.cancel()
    app.agent.turns.finish(holder, "cancelled")
    fake_llm.calls.clear()
    fake_llm.push("整理好了")
    await app.agent.queue.open(sid)
    call = next(c for c in fake_llm.calls if c["role"] == "chat")
    assert "灵感提示：按账单模板整理" in json.dumps(call["messages"], ensure_ascii=False)
    texts = said(call["messages"])
    assert not any("观察原文" in t for t in texts) and any(t.startswith("看看这个") for t in texts)  # S-02：首屏推荐就是普通消息，不再另塞一条隐藏输入


async def test_edit_queued_removes_inspiration_with_reference(app, fake_llm):
    fake_llm.push("好")
    r, _ = rpc(app)
    sid = (await r.call("chat.stream", {"text": "开个旁聊", "side": True}))["session_id"]  # 灵感上下文只在旁聊里进本轮上下文
    await idle(app, sid)
    busy = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, sid, busy)
    from pam.chat.user_input import untrusted
    mid = app.agent.queue.queue_input(sid, "看看这个\n\n" + untrusted("灵感", "灵感提示：按账单模板整理"), {}, queued=True)
    await r.call("chat.queue.edit", {"session_id": sid, "message_id": mid, "text": "看看这个，按月汇总"})
    meta = json.loads(app.db.one("SELECT meta FROM hybrid_inputs WHERE message_id=?", (mid,))["meta"])
    assert "_run" not in meta and meta["input"]["via"] == "typed"
    busy.cancel()
    app.agent.turns.finish(holder, "cancelled")
    fake_llm.calls.clear()
    fake_llm.push("好")
    await app.agent.queue.open(sid)
    call = next(c for c in fake_llm.calls if c["role"] == "chat")
    assert "灵感提示：按账单模板整理" not in json.dumps(call["messages"], ensure_ascii=False)
    assert said(call["messages"])[-1].startswith("看看这个，按月汇总")


# ---------- T-020：删掉排着的消息，记录一起删 ----------
async def test_delete_queued_message_drops_queue_record(app, fake_llm):
    busy = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, 'main', busy)
    r, _ = rpc(app)
    out = await r.call("chat.stream", {"text": "这句不要了"})
    await r.call("messages.delete", {"message_id": out["message_id"]})
    assert app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE message_id=?", (out["message_id"],)) is None
    busy.cancel()
    app.agent.turns.finish(holder, "cancelled")
    assert app.agent.queue.open('main') is None  # 轮到时不会按原文写回来
    assert not [m for m in app.session_store.history("main") if m["role"] == "user"]


# ---------- T-001：编号去重、回执不等投递收尾 ----------
async def test_client_message_id_dedups_resend(app, fake_llm):
    fake_llm.push("只回一次")
    r, _ = rpc(app)
    a = await r.call("chat.stream", {"text": "在吗", "client_message_id": "cm_web_0001"})
    b = await r.call("chat.stream", {"text": "在吗", "client_message_id": "cm_web_0001"})
    assert a["message_id"] == b["message_id"] == "cm_web_0001" and b["duplicate"] is True
    await idle(app)
    assert [m["content"] for m in app.session_store.history("main") if m["role"] == "user"] == ["在吗"]
    assert len(chats(fake_llm)) == 1
    with pytest.raises(RpcError) as e:
        await r.call("chat.stream", {"text": "x", "client_message_id": "bad id!"})
    assert e.value.code == "bad_request"


async def test_side_resend_does_not_open_second_side_chat(app, fake_llm):
    r, _ = rpc(app)
    a = await r.call("chat.stream", {"text": "开个旁聊问问", "side": True, "client_message_id": "cm_side_0001"})
    b = await r.call("chat.stream", {"text": "开个旁聊问问", "side": True, "client_message_id": "cm_side_0001"})
    await idle(app, a["session_id"])
    assert b["session_id"] == a["session_id"] and b["duplicate"] and b["title"] == a["title"]
    assert app.db.one("SELECT COUNT(*) AS n FROM sessions WHERE kind='side'")["n"] == 1


async def test_ack_does_not_wait_for_delivery_turn(app, fake_llm):
    holder = hold_turn(app.agent, 'main')

    async def stubborn():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(0.6)  # 投递回合收尾要等线程里的工具
        finally:
            app.agent.turns.finish(holder, "cancelled")  # 同 run_turn：这次运行结束时交还会话

    t = asyncio.ensure_future(stubborn())
    app.agent.turns.bind(holder, t, None, None, visible=None, run=None)
    app.agent._delivering["main"] = True
    fake_llm.push("我在")
    r, _ = rpc(app)
    t0 = time.monotonic()
    out = await r.call("chat.stream", {"text": "在吗", "client_message_id": "cm_fast_0001"})
    assert time.monotonic() - t0 < 0.3 and "queued" not in out  # 先入库就回（N-D01-07）
    assert app.db.one("SELECT content FROM messages WHERE message_id='cm_fast_0001'")["content"] == "在吗"
    await until(lambda: t.done(), 3)
    app.agent._delivering.pop("main", None)
    await idle(app)
    assert [m["content"] for m in app.session_store.history("main") if m["role"] == "assistant"] == ["我在"]


# ---------- T-026：压缩报错不丢这句话 ----------
async def test_compaction_error_keeps_message_and_turn_goes_on(app, fake_llm, monkeypatch):
    from compaction_fakes import set_budget

    async def broken(sid, force=False, background=False, **kw):
        raise LLMError("压缩模型连不上")
    monkeypatch.setattr(app.agent.compaction, "run", broken)
    set_budget(monkeypatch, trigger=500)  # 回合开头只在上下文超过 hard（这里 = 2 × trigger）时才同步压：先塞够
    for i in range(6):
        app.session_store.add_message("main", "user" if i % 2 == 0 else "assistant", "旧话" * 150, created_at=1000.0 + i)
    fake_llm.push("照常回答")
    r, _ = rpc(app)
    out = await r.call("chat.stream", {"text": "别丢了这句"})
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (out["message_id"],))["content"] == "别丢了这句"
    await idle(app)
    assert [m["content"] for m in app.session_store.history("main") if m["role"] == "assistant"][-1:] == ["照常回答"]
    assert any(e.get("error") for e in events(app, "delta.compaction_done"))


# ---------- T-022：手机插话之后状态对得上（M46：话交主模型，由它调 phone.use reply 转进任务） ----------
class _Job:
    def done(self):
        return False


async def test_model_steer_into_task_leaves_normal_turn_and_restart_does_not_fake_interrupt(app, fake_llm, monkeypatch):
    app.modules.set("phone", True)
    phone_use.RUNS.clear()
    phone_card._STEERED.clear()
    monkeypatch.setattr(phone_use, "phone_paired", lambda app: True)
    monkeypatch.setattr(app.bus, "emit_ephemeral", lambda t, p: None)
    sid = app.session_store.new_session("side", title="查订单")
    run = phone_use.Run(token="t1", run_id="prun_q", node_id="phone-1", goal="打开淘宝查订单", ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                        message_id="msg_1", card=("msg_1", "call_1"), app="淘宝", params={})
    run.job = _Job()
    phone_use.RUNS["t1"] = run
    fake_llm.push({"text": "", "tool_calls": [("phone.use", {"action": "reply", "run_id": "prun_q", "text": "点第二个"})]}, "已经转给手机上的任务了")
    r, jobs = rpc(app)
    out = await r.call("chat.stream", {"session_id": sid, "text": "点第二个"})
    await asyncio.gather(*jobs)
    await idle(app, sid)
    done = [e for e in events(app, "delta.turn_done") if e["session_id"] == sid]
    assert done and done[-1]["status"] == "done"  # 这一轮是主模型自己的正常一轮，照常收尾
    hist = await r.call("chat.history", {"session_id": sid})
    assert next(m for m in hist["messages"] if m["message_id"] == out["message_id"])["steer"] == {"target": {"kind": "phone", "id": "prun_q"}, "as": "steer", "state": "queued"}
    phone_use.RUNS.clear()
    assert sid not in app.agent.recovery.recover_turns()  # 重启后不补假的「被打断了」
    assert tail.classify(app.session_store.history(sid)) == tail.NONE


# ---------- Participant 落库身份：Owner 队列写 RPC 不得借用/改写参与者消息 ----------
def _seed_participant(app, *, mid="part_msg_064", sid="main", text="参与者的排队消息", queued=True):
    """按 Participant HTTP 的真实落库形状写合成消息：两张表的 meta 带身份，hybrid_inputs.run 记 origin=participant。"""
    from pam.chat import user_input

    from pam.team import participant

    participant.ensure_schema(app.db)
    core = str(app.keys.host_id)
    invite = participant.create_invite(app.db, sid, core, created_by="mem_owner")
    guest = participant.redeem(app.db, invite["token"], "合成访客", owner_core=core)
    prepared = user_input.prepare(text, via=user_input.TYPED, origin=user_input.OUTSIDE, meta={
        "origin": "participant", "identity": "participant", "participant_id": guest["participant_id"],
        "display_name": guest["display_name"],
    })
    ack = {"delivery": "queue", "queued": True} if queued else {"delivery": "start"}
    got, snapshot, duplicate = app.agent.queue.intake(
        sid, prepared.text, prepared.meta, message_id=mid, run={"origin": "participant"}, queued=queued, ack=ack)
    assert got == mid and duplicate is False and snapshot == ack
    return mid


def _message_snapshot(app, mid):
    row = app.db.one("SELECT content, meta FROM messages WHERE message_id=?", (mid,))
    return None if row is None else {key: row[key] for key in ("content", "meta")}


def _queued_db_snapshot(app, mid):
    row = app.db.one("SELECT status, text, meta, run FROM hybrid_inputs WHERE message_id=?", (mid,))
    return None if row is None else {key: row[key] for key in ("status", "text", "meta", "run")}


def _side_count(app):
    return app.db.one("SELECT COUNT(*) AS n FROM sessions WHERE kind='side'")["n"]


async def test_participant_queued_to_side_forbidden_and_unchanged(app, fake_llm):
    r, _ = rpc(app)
    mid = _seed_participant(app, mid="part_to_side_064", text="参与者的排队任务")
    msg_before, queued_before, db_before = _message_snapshot(app, mid), dict(app.agent.queue.queued_row(mid)), _queued_db_snapshot(app, mid)
    items_before, sides_before, calls_before = app.agent.queue.queue_items("main"), _side_count(app), len(fake_llm.calls)
    with pytest.raises(RpcError) as err:
        await r.call("chat.queue.to_side", {"message_id": mid})
    assert err.value.code == "forbidden"
    assert _side_count(app) == sides_before
    assert _message_snapshot(app, mid) == msg_before
    assert dict(app.agent.queue.queued_row(mid)) == queued_before and _queued_db_snapshot(app, mid) == db_before
    assert app.agent.queue.queue_items("main") == items_before
    assert len(fake_llm.calls) == calls_before


async def test_participant_queued_edit_forbidden_and_unchanged(app, fake_llm):
    r, _ = rpc(app)
    busy = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, "main", busy)
    try:
        mid = _seed_participant(app, mid="part_edit_064", text="参与者原话")
        msg_before, queued_before, db_before = _message_snapshot(app, mid), dict(app.agent.queue.queued_row(mid)), _queued_db_snapshot(app, mid)
        items_before, calls_before = app.agent.queue.queue_items("main"), len(fake_llm.calls)
        with pytest.raises(RpcError) as err:
            await r.call("chat.queue.edit", {"session_id": "main", "message_id": mid, "text": "Owner 改写的正文"})
        assert err.value.code == "forbidden"
        assert _message_snapshot(app, mid) == msg_before
        assert dict(app.agent.queue.queued_row(mid)) == queued_before and _queued_db_snapshot(app, mid) == db_before
        assert app.agent.queue.queue_items("main") == items_before
        assert len(fake_llm.calls) == calls_before
    finally:
        busy.cancel()
        app.agent.turns.finish(holder, "cancelled")


async def test_participant_queued_steer_now_forbidden_and_unchanged(app, fake_llm):
    release = gate(fake_llm)
    fake_llm.push("Owner 回合的回复")
    r, _ = rpc(app)
    await r.call("chat.stream", {"text": "Owner 正在跑"})
    await until(lambda: any(c["role"] == "chat" for c in fake_llm.calls))
    mid = _seed_participant(app, mid="part_steer_064", text="参与者的插话")
    msg_before, queued_before, db_before = _message_snapshot(app, mid), dict(app.agent.queue.queued_row(mid)), _queued_db_snapshot(app, mid)
    items_before, calls_before = app.agent.queue.queue_items("main"), len(fake_llm.calls)
    try:
        with pytest.raises(RpcError) as err:
            await r.call("chat.queue.steer_now", {"message_id": mid})
        assert err.value.code == "forbidden"
        assert _message_snapshot(app, mid) == msg_before
        assert dict(app.agent.queue.queued_row(mid)) == queued_before and _queued_db_snapshot(app, mid) == db_before
        assert app.agent.queue.queue_items("main") == items_before
        assert len(fake_llm.calls) == calls_before
        assert not [e for e in events(app, "chat.steer.updated") if e["message_id"] == mid]
    finally:
        if app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,)):
            await r.call("messages.delete", {"message_id": mid})
        release.set()
        await idle(app)


@pytest.mark.parametrize("state", ["succeeded", "queued", "missing"])
async def test_participant_retry_forbidden_and_unchanged(app, fake_llm, state):
    r, _ = rpc(app)
    mid = _seed_participant(app, mid=f"part_retry_064_{state}", text="参与者要重试的话", queued=(state == "queued"))
    if state == "succeeded":
        with app.db.write() as c:
            c.execute("UPDATE hybrid_inputs SET status='succeeded' WHERE message_id=?", (mid,))
    elif state == "missing":
        with app.db.write() as c:
            c.execute("DELETE FROM hybrid_inputs WHERE message_id=?", (mid,))
    msg_before, db_before = _message_snapshot(app, mid), _queued_db_snapshot(app, mid)
    items_before, calls_before = app.agent.queue.queue_items("main"), len(fake_llm.calls)
    with pytest.raises(RpcError) as err:
        await r.call("chat.retry", {"session_id": "main", "message_id": mid})
    assert err.value.code == "forbidden"
    assert _message_snapshot(app, mid) == msg_before
    assert _queued_db_snapshot(app, mid) == db_before
    assert app.agent.queue.queue_items("main") == items_before
    assert len(fake_llm.calls) == calls_before


async def test_participant_send_now_keeps_participant_origin_without_owner_tools(app, fake_llm):
    r, _ = rpc(app)
    mid = _seed_participant(app, mid="part_send_now_064", text="参与者自己发")
    fake_llm.push("参与者的回复")
    out = await r.call("chat.queue.send_now", {"message_id": mid})
    assert out == {"session_id": "main", "message_id": mid}
    await idle(app)
    calls = [c for c in fake_llm.calls if c["role"] == "chat"]
    assert len(calls) == 1 and calls[0]["tools"] == []
    hist = await r.call("chat.history", {"session_id": "main"})
    sent = next(m for m in hist["messages"] if m["message_id"] == mid)
    guest_id = app.db.one("SELECT participant_id FROM participants WHERE session_id='main'")["participant_id"]
    assert sent["sender"] == {"role": "participant", "participant_id": guest_id, "display_name": "合成访客"}
    assert [m["text"] for m in hist["messages"] if m["role"] == "assistant"][-1] == "参与者的回复"


async def test_participant_queue_reorder_and_delete_still_allowed(app, fake_llm):
    r, _ = rpc(app)
    a = _seed_participant(app, mid="part_order_a_064", text="参与者甲")
    b = _seed_participant(app, mid="part_order_b_064", text="参与者乙")
    res = await r.call("chat.queue.reorder", {"session_id": "main", "message_ids": [b, a]})
    assert [x["message_id"] for x in res["items"]] == [b, a]
    await r.call("messages.delete", {"message_id": b})
    assert app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE message_id=?", (b,)) is None
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (b,)) is None
    assert [x["message_id"] for x in app.agent.queue.queue_items("main")] == [a]


@pytest.fixture(autouse=True)
def _single_slot_dynamic_limit(monkeypatch):
    """这些用例覆盖单槽下的排队 / 顺序语义：把动态并发上限固定为 1（多槽并发由 test_v0642_d1_main_concurrency 覆盖）。"""
    from pam.model import concurrency
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
