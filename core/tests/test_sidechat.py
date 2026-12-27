# 旁聊（specs/sidechat.md）：标题取首句、chat.stream side 的 ack 与斜杠守卫、sessions.list 过滤与字段、sessions.get、session.fork。
from __future__ import annotations

import json

from pam.chat.sidechat import side_title
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）


def test_side_title_first_sentence():
    assert side_title("> 被引用的话\n> 第二行\n\n这是问题。后面还有") == "这是问题"
    assert side_title("版本 3.5 好不好? 嗯") == "版本 3.5 好不好"
    assert side_title("**粗体** 问题\n第二行") == "粗体 问题"
    assert side_title("Is it done. Yes") == "Is it done"
    assert side_title("") == ""
    assert side_title("字" * 50) == "字" * 40 + "…"


async def test_side_sessions_rpc(client, app, fake_llm):  # noqa: F811
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])

    async def call(m, p=None):
        r = await w.req(m, p, timeout=10)
        assert r["ok"], (m, r.get("error"))
        return r["result"]

    # 新旁聊：ack 带首句标题；斜杠命令不建会话
    n0 = app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"]
    r = await w.req("chat.stream", {"text": "/status", "side": True})
    assert r["error"]["code"] == "bad_request" and app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"] == n0
    fake_llm.push("东京三月挺好")
    side = await call("chat.stream", {"text": "> 主聊天里那句\n\n东京三月去合适吗？顺便看看机票", "side": True})
    assert side["title"] == "东京三月去合适吗"
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == side["session_id"])

    # 列表：主聊天 + 有消息的旁聊；空的目标线程、点子执行、任务运行、子 agent 都不列
    g = app.goals.create("学日语")
    gsid = app.goals.get(g["goal_id"])["thread_session_id"]
    idea_sid = app.session_store.new_session("idea", title="做个提醒")
    app.session_store.add_message(idea_sid, "user", "就这么办")
    app.session_store.new_session("subagent", title="内部")
    ss = (await call("sessions.list"))["sessions"]
    assert ss[0]["session_id"] == "main" and ss[0]["is_primary"] is True
    ids = [s["session_id"] for s in ss]
    assert side["session_id"] in ids and gsid not in ids and idea_sid not in ids
    row = next(s for s in ss if s["session_id"] == side["session_id"])
    assert row["status"] == "idle" and row["listed"] is True and row["kind"] == "side" and row["is_primary"] is False
    assert app.db.one("SELECT title FROM sessions WHERE session_id=?", (gsid,))["title"] == "学日语"  # 不带“目标：”前缀
    assert idea_sid in [s["session_id"] for s in (await call("sessions.list", {"include_hidden": True}))["sessions"]]

    # sessions.get：隐藏会话也能取；不存在 -> not_found 且不带 id
    got = await call("sessions.get", {"session_id": idea_sid})
    assert got["title"] == "做个提醒" and got["listed"] is False and got["kind"] == "idea"
    r = await w.req("sessions.get", {"session_id": "ses_nope"})
    assert r["error"]["code"] == "not_found" and "ses_" not in r["error"]["message"]

    # 空标题的旁聊（语音通话那种）第一条用户消息补标题
    blank = app.session_store.new_session("side", title="")
    fake_llm.push("好")
    await call("chat.stream", {"text": "帮我记一下明天交房租。还有别的", "session_id": blank})
    await w.until(lambda f: f.get("event") == "sessions.updated" and f["payload"]["session_id"] == blank and f["payload"]["change"] == "titled")
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == blank)
    assert (await call("sessions.get", {"session_id": blank}))["title"] == "帮我记一下明天交房租"

    # 分叉：从旁聊的第一条用户消息分出，只复制到锚点；带 forked 标记、来源与标题
    hist = (await call("chat.history", {"session_id": side["session_id"]}))["messages"]
    anchor = hist[0]["message_id"]
    fk = await call("session.fork", {"session_id": side["session_id"], "message_id": anchor})
    assert fk["title"] == "东京三月去合适吗"
    fh = (await call("chat.history", {"session_id": fk["session_id"]}))["messages"]
    assert [m["text"] for m in fh] == [hist[0]["text"]] and fh[0]["forked"] is True and fh[0]["created_at"] == hist[0]["created_at"]
    meta = json.loads(app.db.one("SELECT meta FROM messages WHERE session_id=?", (fk["session_id"],))["meta"])
    assert meta["forked_from"] == {"session_id": side["session_id"], "message_id": anchor}
    fs = await call("sessions.get", {"session_id": fk["session_id"]})
    assert fs["parent_id"] == side["session_id"] and fs["forked_from"] == {"session_id": side["session_id"], "title": "东京三月去合适吗", "main": False}
    assert fs["listed"] is True
    # 分叉旁聊的提示词用 this_chat_forked，不用 this_chat
    system = app.agent.prompt.build_system(fk["session_id"], "", None)
    assert "分出来的" in system and "主对话看不到这里" not in system
    # 复制来的消息不进记忆整理窗口
    rows, _, _ = app.memory.window()
    assert not any(r["message_id"].startswith("msg_") and "forked_from" in (r["meta"] or "") for r in rows)
    # 从主聊天分叉、没有用户消息：标题为空
    app.session_store.add_message("main", "assistant", "早上好")
    fm = await call("session.fork", {"session_id": "main"})
    assert fm["title"] == "" and (await call("sessions.get", {"session_id": fm["session_id"]}))["forked_from"]["main"] is True
    r = await w.req("session.fork", {"session_id": "ses_nope"})
    assert r["error"]["code"] == "not_found"
    # 会话在、锚点消息不在：message_gone（不是 not_found，端上不说「找不到这段聊天」）
    r = await w.req("session.fork", {"session_id": side["session_id"], "message_id": "msg_nope"})
    assert r["error"]["code"] == "message_gone" and "msg_" not in r["error"]["message"]


async def test_new_side_history_readable_from_ack_and_empty_session_is_empty(client, app, fake_llm):  # noqa: F811
    """草稿页（还没有会话）端上不取历史；会话由第一条的 chat.stream 建，ack 回来时已落库，马上取得到。
    已有但还没消息的会话回空列表；不存在的回 not_found（端上靠它认出「这段聊天已删除」，不能改成空列表）。"""
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])

    fake_llm.push("好")
    r = await w.req("chat.stream", {"text": "帮我想想周末去哪", "side": True}, timeout=10)
    sid = r["result"]["session_id"]
    h = await w.req("chat.history", {"session_id": sid}, timeout=10)
    assert h["ok"], h.get("error")
    assert [m["text"] for m in h["result"]["messages"] if m["role"] == "user"] == ["帮我想想周末去哪"]
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == sid)

    empty = app.session_store.new_session("side", title="")
    h = await w.req("chat.history", {"session_id": empty}, timeout=10)
    assert h["ok"] and h["result"]["messages"] == [] and not h["result"].get("has_more")

    h = await w.req("chat.history", {"session_id": "ses_nope"}, timeout=10)
    assert h["error"]["code"] == "not_found"


def test_side_title_preserves_identifier_underscores():
    assert side_title("请回复 SIDE_ISO_TOKEN_1_991") == "请回复 SIDE_ISO_TOKEN_1_991"
    assert side_title("检查 check_ratchets.sh 脚本") == "检查 check_ratchets.sh 脚本"
    assert side_title("_斜体_ 和 __粗体__ 标题") == "斜体 和 粗体 标题"
