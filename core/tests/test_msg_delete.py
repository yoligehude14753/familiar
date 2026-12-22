# 单条消息删除（msg-delete，pam-muse-ref/msg-delete-brief.md）：messages.delete 删用户 / 助理消息、streaming / not_found / not_deletable、
# chat.history 不再含、补推表不含原文、下一轮模型上下文不含、引用它的 reply_to 变 missing、搜索查不到。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_msg_delete.py
from __future__ import annotations

import asyncio
import json
import time

import pytest

from pam.store.events import MESSAGE_DELETED
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def seed(app, *pairs, sid="main"):
    app.session_store.main_session_id()
    t = time.time() - 1000
    return [app.session_store.add_message(sid, role, text, created_at=t + i) for i, (role, text) in enumerate(pairs)]


def raw_events(app, s0=0):
    return [(r["type"], r["payload"]) for r in app.db.all("SELECT type, payload FROM events WHERE seq>?", (s0,))]


async def test_delete_user_and_assistant(app):
    u, a, u2 = seed(app, ("user", "我的暗号是蓝鲸"), ("assistant", "记住了蓝鲸"), ("user", "下一句"))
    r = rpc(app)
    assert [g for g in app.search.query("蓝鲸")["groups"] if g["type"] == "chat"]
    await r.call("messages.react", {"message_id": a, "emoji": "👍"})
    s0 = app.bus.last_seq()
    assert await r.call("messages.delete", {"message_id": u}) == {"ok": True}
    assert await r.call("messages.delete", {"message_id": a}) == {"ok": True}
    evs = [e["payload"] for e in app.bus.since(s0) if e["event"] == MESSAGE_DELETED]
    assert evs == [{"session_id": "main", "message_id": u}, {"session_id": "main", "message_id": a}]
    ids = [m["message_id"] for m in (await r.call("chat.history", {}))["messages"]]
    assert u not in ids and a not in ids and u2 in ids
    assert not app.db.one("SELECT 1 AS x FROM message_reactions WHERE message_id=?", (a,))
    assert not [g for g in app.search.query("蓝鲸")["groups"] if g["type"] == "chat"]  # FTS 触发器同步删
    with pytest.raises(RpcError) as e:
        await r.call("messages.delete", {"message_id": u})
    assert e.value.code == "not_found"


async def test_not_deletable_and_bad_request(app):
    app.session_store.main_session_id()
    hid = app.session_store.add_message("main", "user", "隐藏说明", meta={"hidden": True})
    tool = app.session_store.add_message("main", "tool", "结果", tool_call_id="c1")
    empty = app.session_store.add_message("main", "assistant", "")
    r = rpc(app)
    for mid in (hid, tool, empty):
        with pytest.raises(RpcError) as e:
            await r.call("messages.delete", {"message_id": mid})
        assert e.value.code == "not_deletable"
    with pytest.raises(RpcError) as e:
        await r.call("messages.delete", {})
    assert e.value.code == "bad_request"
    # 只发了附件、没有文字的用户消息可以删（react-ui：附件也有删除入口）
    att = app.session_store.add_message("main", "user", "", meta={"attachments": [{"file_id": "upl_000000000001", "name": "a.png", "kind": "image"}]})
    assert await r.call("messages.delete", {"message_id": att}) == {"ok": True}


async def test_streaming_rejected(app, fake_llm):
    seed(app, ("user", "前一句"))
    r = rpc(app)
    seen: dict = {}

    async def hook(_):
        fake_llm.hook = None
        sid_turn = app.agent.turns.input_of("main")
        cur = sid_turn[1].get("_cur") or {}
        for key, mid in (("input", sid_turn[0]), ("cur", cur.get("mid"))):
            with pytest.raises(RpcError) as e:
                await r.call("messages.delete", {"message_id": mid})
            seen[key] = e.value.code

    fake_llm.hook = hook
    fake_llm.push("好的")
    out = await r.call("chat.stream", {"text": "在生成"})
    await app.agent.turns.task("main")
    assert seen == {"input": "streaming", "cur": "streaming"}
    assert await r.call("messages.delete", {"message_id": out["message_id"]}) == {"ok": True}  # 回合结束后能删


async def test_replay_and_context_drop_text(app, fake_llm):
    r = rpc(app)
    s0 = app.bus.last_seq()
    fake_llm.push("紫色独角兽密码 7788")
    out = await r.call("chat.stream", {"text": "随便说点"})
    await app.agent.turns.task("main")
    am = [m for m in (await r.call("chat.history", {}))["messages"] if m["role"] == "assistant"][-1]["message_id"]
    fake_llm.push("好")
    q = await r.call("chat.stream", {"text": "引用一下", "reply_to": am})
    await app.agent.turns.task("main")
    assert any("7788" in p for _, p in raw_events(app, s0))
    await r.call("messages.delete", {"message_id": am})
    assert not any("7788" in p for _, p in raw_events(app, s0)), "补推表里还有原文"
    assert app.db.one("SELECT COUNT(*) AS n FROM events WHERE type='message.deleted' AND json_extract(payload,'$.message_id')=?", (am,))["n"] == 1
    mine = [m for m in (await r.call("chat.history", {}))["messages"] if m["message_id"] == q["message_id"]][0]
    assert mine["reply_to"] == {"message_id": am, "role": None, "excerpt": "", "missing": True, "deleted": True}
    fake_llm.push("嗯")
    await r.call("chat.stream", {"text": "继续"})
    await app.agent.turns.task("main")
    sent = [c for c in fake_llm.calls if c["role"] == "chat"][-1]["messages"]
    assert not any("7788" in json.dumps(m, ensure_ascii=False) for m in sent if m["role"] != "system")
    assert out["message_id"]


async def test_delete_assistant_with_tool_calls_drops_tool_rows(app):
    app.session_store.main_session_id()
    a = app.session_store.add_message("main", "assistant", "我查一下", tool_calls=[{"id": "call_9", "type": "function", "function": {"name": "pam__read", "arguments": "{}"}}])
    t = app.session_store.add_message("main", "tool", "文件里写着秘密", tool_call_id="call_9")
    await rpc(app).call("messages.delete", {"message_id": a})
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE message_id IN (?,?)", (a, t))


async def test_delete_reacted_message_drops_reaction_note(app, fake_llm):
    """被点过表情的助理回复：下一轮写进隐藏的表情说明（摘录正文）后再删这条，说明行一起删，之后模型上下文不再有原文。"""
    r = rpc(app)
    fake_llm.push("青柠暗号四五六")
    await r.call("chat.stream", {"text": "说个暗号"})
    await app.agent.turns.task("main")
    am = [m for m in (await r.call("chat.history", {}))["messages"] if m["role"] == "assistant"][-1]["message_id"]
    await r.call("messages.react", {"message_id": am, "emoji": "👍"})
    fake_llm.push("好")
    await r.call("chat.stream", {"text": "下一句"})
    await app.agent.turns.task("main")
    sent = [c for c in fake_llm.calls if c["role"] == "chat"][-1]["messages"]
    note = [m for m in sent if m["role"] == "user" and "青柠暗号" in (m["content"] if isinstance(m["content"], str) else json.dumps(m["content"], ensure_ascii=False))]
    assert note, "前提：表情说明里摘录了正文"
    row = app.db.one("SELECT meta FROM messages WHERE role='user' AND meta LIKE '%reaction_note%'")
    assert json.loads(row["meta"])["reaction_of"] == [am]
    await r.call("messages.delete", {"message_id": am})
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE meta LIKE '%reaction_note%'")
    fake_llm.push("嗯")
    await r.call("chat.stream", {"text": "再来"})
    await app.agent.turns.task("main")
    sent = [c for c in fake_llm.calls if c["role"] == "chat"][-1]["messages"]
    assert not any("青柠暗号" in json.dumps(m, ensure_ascii=False) for m in sent if m["role"] != "system")


async def test_delete_legacy_reaction_note_by_excerpt(app):
    """老数据的表情说明没记 reaction_of：按摘录文字认出并删掉；不相干的说明不动。"""
    a = seed(app, ("assistant", "老数据里的回复正文"))[0]
    n1 = app.session_store.add_message("main", "user", "[表情回应] 上次之后：\n- 你那条“老数据里的回复正文”，用户点了 👍", meta={"hidden": True, "reaction_note": True})
    n2 = app.session_store.add_message("main", "user", "[表情回应] 上次之后：\n- 你那条“别的”，用户点了 👍", meta={"hidden": True, "reaction_note": True})
    await rpc(app).call("messages.delete", {"message_id": a})
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (n1,))
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (n2,))


async def test_delete_reply_drops_tool_steps_of_same_turn(app, fake_llm):
    """真实回合落成「空正文 assistant(tool_calls) + tool + 正文 assistant」：删第二轮的回复，同轮的工具步和结果一起删，
    chat.history 不再出现 tools:tail / :tools 空气泡，第一轮不受影响。"""
    r = rpc(app)
    fake_llm.push("第一轮的回答")
    await r.call("chat.stream", {"text": "第一轮"})
    await app.agent.turns.task("main")
    fake_llm.push({"text": "", "tool_calls": [("cron.list", {})]}, "第二轮查完了")
    await r.call("chat.stream", {"text": "第二轮"})
    await app.agent.turns.task("main")
    hist = (await r.call("chat.history", {}))["messages"]
    second = hist[-1]
    assert second["text"] == "第二轮查完了" and [t["name"] for t in second["tools"]] == ["cron.list"]
    step = app.db.one("SELECT message_id, tool_calls FROM messages WHERE role='assistant' AND content='' AND tool_calls IS NOT NULL")
    cid = json.loads(step["tool_calls"])[0]["id"]
    assert app.db.one("SELECT 1 AS x FROM messages WHERE role='tool' AND tool_call_id=?", (cid,))
    await r.call("messages.delete", {"message_id": second["message_id"]})
    hist = (await r.call("chat.history", {}))["messages"]
    assert not any(m["message_id"] == "tools:tail" or m["message_id"].endswith(":tools") for m in hist)
    assert not any(m["tools"] for m in hist)
    assert [m["text"] for m in hist if m["role"] == "assistant"] == ["第一轮的回答"]
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (step["message_id"],))
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE role='tool' AND tool_call_id=?", (cid,))
    assert not app.db.one("SELECT 1 AS x FROM events WHERE type LIKE 'delta.tool_%' AND json_extract(payload,'$.message_id')=?", (step["message_id"],))


async def test_delete_stopped_partial_drops_tool_steps(app):
    """停止时入库的半截回复（_close_partial，没有 reply_to）排在工具步之后：删它时同轮工具步和结果一起删，不剩 tools:tail；
    后面还有正文回复时，工具步归那条，不跟着删。"""
    r = rpc(app)
    t = time.time() - 1000
    tc = lambda cid: [{"id": cid, "type": "function", "function": {"name": "cron.list", "arguments": "{}"}}]  # noqa: E731
    u = app.session_store.add_message("main", "user", "查一下", created_at=t)
    s = app.session_store.add_message("main", "assistant", "", tool_calls=tc("call_p"), reply_to=u, created_at=t + 1)
    app.session_store.add_message("main", "tool", "结果", tool_call_id="call_p", created_at=t + 2)
    p = app.session_store.add_message("main", "assistant", "写到一半", meta={"partial": True, "status": "cancelled"}, created_at=t + 3)
    assert [m["tools"] for m in (await r.call("chat.history", {}))["messages"] if m["message_id"] == p][0]
    await r.call("messages.delete", {"message_id": p})
    hist = (await r.call("chat.history", {}))["messages"]
    assert not any(m["tools"] for m in hist) and not any(m["message_id"] == "tools:tail" for m in hist)
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE message_id=? OR tool_call_id='call_p'", (s,))
    # 正文回复在工具步前面、后面还有一条有正文的：工具步并进后面那条，删前面这条不动它
    u2 = app.session_store.add_message("main", "user", "再查", created_at=t + 4)
    a1 = app.session_store.add_message("main", "assistant", "先说一句", reply_to=u2, created_at=t + 5)
    s2 = app.session_store.add_message("main", "assistant", "", tool_calls=tc("call_q"), reply_to=u2, created_at=t + 6)
    app.session_store.add_message("main", "tool", "结果2", tool_call_id="call_q", created_at=t + 7)
    a2 = app.session_store.add_message("main", "assistant", "查完了", reply_to=u2, created_at=t + 8)
    await r.call("messages.delete", {"message_id": a1})
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (s2,))
    assert [m["tools"] for m in (await r.call("chat.history", {}))["messages"] if m["message_id"] == a2][0]
