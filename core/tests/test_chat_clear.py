"""清空对话（chat.clear，docs/design/chat-clear.md）：界面和模型上下文从分界点重新开始，旧消息不删、搜得到、能翻回去；
撤销、连清两次、正在回复时清空（先停、排着的接着发）、没办完的卡留着、清空后来的主动消息照常显示、导出带着分界点、不升库版本。"""

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
import asyncio
import json

import pytest

from pam.chat import chat_clear
from pam.store.db import SCHEMA_VERSION, new_id, now
from pam.store.events import CHAT_CLEARED
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from test_chat_queue_list import _answered, _events, _idle, _start
from test_gateway import client  # noqa: F401  （夹具）


def _rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def _msg(app, sid, role, text, at=None, meta=None, mid=None, seq=None):
    """测试里扎一条消息：走正式仓库接口（session_seq / sessions.next_message_seq 一起维护），
    不再用 raw INSERT 留默认 session_seq=0 把顺序打乱。"""
    return app.session_store.add_message(sid, role, text, meta=meta or {}, message_id=mid,
                                         created_at=at or now(), session_seq=seq)


def _context_text(fake_llm) -> str:
    chats = [c for c in fake_llm.calls if any(m["role"] == "system" for m in c["messages"])]
    return json.dumps(chats[-1]["messages"], ensure_ascii=False)


async def _chat(r, app, text):
    await r.call("chat.stream", {"text": text})
    await _idle(app)


async def test_clear_empties_view_and_context_keeps_messages_searchable(app, fake_llm):
    r = _rpc(app)
    await _chat(r, app, "我的猫叫团子")
    _msg(app, "main", "user", "前面聊过：猫叫团子", meta={"hidden": True, "compaction": True})  # 清空前的压缩摘要
    before = app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main'")["n"]
    cleared = _events(app, CHAT_CLEARED)
    res = await r.call("chat.clear", {})
    assert res["session_id"] == "main" and res["clear_id"].startswith("clr") and res["kept"] == []
    assert cleared[-1]["clear_id"] == res["clear_id"] and cleared[-1]["cleared_at"] == res["cleared_at"]
    h = await r.call("chat.history", {})
    assert h["messages"] == [] and h["has_more"] is False and h["cleared_at"] == res["cleared_at"] and h["clear_id"] == res["clear_id"]
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main'")["n"] == before  # 一条没删
    await _chat(r, app, "我们重新开始吧")
    ctx = _context_text(fake_llm)
    assert "重新开始" in ctx and "团子" not in ctx  # 清空前的话和压缩摘要都不进上下文
    users = [m["text"] for m in (await r.call("chat.history", {}))["messages"] if m["role"] == "user"]
    assert users == ["我们重新开始吧"]
    app.modules.set("search", True)
    hits = app.search.query("团子", types=["chat"])
    assert "我的猫叫团子" in json.dumps(hits, ensure_ascii=False)


async def test_history_cleared_mode_and_paging_back(app, fake_llm):
    r = _rpc(app)
    await _chat(r, app, "旧话一")
    old = (await r.call("chat.history", {}))["messages"]
    res = await r.call("chat.clear", {})
    await _chat(r, app, "新话")
    h = await r.call("chat.history", {})
    assert [m["text"] for m in h["messages"] if m["role"] == "user"] == ["新话"] and h["has_more"] is False
    assert not any(m.get("cleared") for m in h["messages"])
    # 搜索点进来：端上带 cleared=true 往回翻，清空前的那些标 cleared
    full = await r.call("chat.history", {"cleared": True})
    texts = [m["text"] for m in full["messages"] if m["role"] == "user"]
    assert texts == ["旧话一", "新话"] and full["cleared_at"] == res["cleared_at"]
    assert all(m.get("cleared") for m in full["messages"] if m["message_id"] in {o["message_id"] for o in old})
    assert not any(m.get("cleared") for m in full["messages"] if m["text"] == "新话")
    # 以清空前那条为 before 往回翻：照常全给（没有分界点的过滤）
    back = await r.call("chat.history", {"before": old[-1]["message_id"]})
    assert [m["text"] for m in back["messages"] if m["role"] == "user"] == ["旧话一"]


async def test_undo_restores_and_double_clear(app, fake_llm):
    r = _rpc(app)
    await _chat(r, app, "第一段")
    a = await r.call("chat.clear", {})
    await _chat(r, app, "第二段")
    b = await r.call("chat.clear", {})
    assert b["cleared_at"] > a["cleared_at"]
    with pytest.raises(RpcError) as e:  # 只能撤销最近这次
        await r.call("chat.clear.undo", {"clear_id": a["clear_id"]})
    assert e.value.code == "not_found"
    u = await r.call("chat.clear.undo", {"clear_id": b["clear_id"]})
    assert u["undone"] is True and u["clear_id"] == a["clear_id"] and u["cleared_at"] == a["cleared_at"]  # 回到第一次清空之后
    assert [m["text"] for m in (await r.call("chat.history", {}))["messages"] if m["role"] == "user"] == ["第二段"]
    u2 = await r.call("chat.clear.undo", {"clear_id": a["clear_id"]})
    assert u2["clear_id"] is None and u2["cleared_at"] is None
    h = await r.call("chat.history", {})
    assert [m["text"] for m in h["messages"] if m["role"] == "user"] == ["第一段", "第二段"] and h["cleared_at"] is None
    with pytest.raises(RpcError) as e:  # 撤销过的再撤一次
        await r.call("chat.clear.undo", {"clear_id": a["clear_id"]})
    assert e.value.code == "not_found"
    await _chat(r, app, "接着聊")
    assert "第一段" in _context_text(fake_llm)  # 撤销后上下文也回来了


async def test_undo_immediately_and_expired(app, fake_llm, monkeypatch):
    r = _rpc(app)
    await _chat(r, app, "说过的话")
    a = await r.call("chat.clear", {})
    u = await r.call("chat.clear.undo", {"clear_id": a["clear_id"]})
    assert u["cleared_at"] is None and chat_clear.state(app.db, "main") is None and u["undo_left_ms"] == 0
    assert (await r.call("chat.history", {}))["undo_left_ms"] == 0
    b = await r.call("chat.clear", {})
    assert 590_000 < b["undo_left_ms"] <= 600_000
    h = await r.call("chat.history", {})  # 刷新、换设备：顶部「已清空 · 撤销」靠这个接着倒数
    assert h["clear_id"] == b["clear_id"] and 0 < h["undo_left_ms"] <= b["undo_left_ms"]
    later = now() + 601
    monkeypatch.setattr(chat_clear, "now", lambda: later)
    assert (await r.call("chat.history", {}))["undo_left_ms"] == 0
    with pytest.raises(RpcError) as e:
        await r.call("chat.clear.undo", {"clear_id": b["clear_id"]})
    assert e.value.code == "expired"


async def test_clear_while_replying_stops_and_queue_continues(app, fake_llm):
    r, gate = await _start(app, fake_llm, first="第一件")
    q = (await r.call("chat.stream", {"text": "排着的那句"}))["message_id"]
    p = await r.call("chat.clear.preview", {})
    assert p["busy"] is True and p["queued"] == 1
    res = await asyncio.wait_for(r.call("chat.clear", {}), 5)
    assert not app.agent.busy("main") or app.agent.queue.waiting_ids("main") == set()
    await _idle(app)
    assert _answered(gate, "第一件", "排着的那句") == ["第一件", "排着的那句"]  # 排着的没丢，清空后接着发
    seen = json.dumps(gate.seen[-1], ensure_ascii=False)
    assert "排着的那句" in seen and "第一件" not in seen  # 它是新对话的开头
    h = await r.call("chat.history", {})
    assert [m["text"] for m in h["messages"] if m["role"] == "user"] == ["排着的那句"]
    row = app.db.one("SELECT created_at FROM messages WHERE message_id=?", (q,))
    assert row["created_at"] * 1000 > res["cleared_at"]


async def test_clear_busy_when_turn_wont_stop(app, fake_llm, monkeypatch):
    r, gate = await _start(app, fake_llm, first="停不下")
    monkeypatch.setattr(app.agent, "cancel", lambda sid, **k: False)
    monkeypatch.setattr(app.hybrid, "cancel_chat", lambda *a, **k: asyncio.sleep(0, result=False))
    monkeypatch.setattr(chat_clear, "_pol", lambda k, d: 0.2 if k == "stop_wait_s" else d)
    with pytest.raises(RpcError) as e:
        await r.call("chat.clear", {})
    assert e.value.code == "busy" and chat_clear.state(app.db, "main") is None
    assert "main" not in app.agent.queue._queue_hold  # 没清成也放开排队
    gate.release()
    await _idle(app)


async def test_clear_brings_nothing_back(app, fake_llm):
    """清空 = 主聊天一条不剩（用户 11-13）：等确认的卡、在跑的事所在的消息都不再带到清空后的界面；卡本身和审批照旧等着。"""
    r = _rpc(app)
    sid = app.session_store.main_session_id()
    host = _msg(app, sid, "assistant", "要我忘掉这条吗", at=now() - 5)
    with app.db.write() as c:
        c.execute("INSERT INTO presentations(presentation_id,kind,data,session_id,message_id,state,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("prs_a", "forget", json.dumps({"status": "pending"}), sid, host, "{}", now()))
        c.execute("INSERT INTO approvals(approval_id,tool,payload,session_id,status,created_at) VALUES('apr_1','pay','{}',?,'pending',?)", (sid, now()))
    p = await r.call("chat.clear.preview", {})
    assert p["open"] == 1 and p["busy"] is False and p["queued"] == 0  # 只数等审批的（照样在审批列表里）
    res = await r.call("chat.clear", {})
    assert res["kept"] == []  # chat.cleared 的 payload 就是这个返回（chat_clear.clear 里同一个 out）
    h = await r.call("chat.history", {})
    assert h["messages"] == [] and not chat_clear.shown(app, host)
    assert app.db.one("SELECT status FROM approvals WHERE approval_id='apr_1'")["status"] == "pending"  # 审批照旧等着
    assert json.loads(app.db.one("SELECT data FROM presentations WHERE presentation_id='prs_a'")["data"])["status"] == "pending"  # 卡本身没动
    full = await r.call("chat.history", {"cleared": True})
    assert host in [m["message_id"] for m in full["messages"]]  # 往回翻 / 搜索照样找得到


async def test_messages_arriving_after_clear_show_up(app, fake_llm):
    r = _rpc(app)
    await _chat(r, app, "早上的话")
    await r.call("chat.clear", {})
    await asyncio.sleep(0.01)
    mid = _msg(app, "main", "assistant", "定时任务做完了：周报已整理", meta={"origin": "task"})
    h = await r.call("chat.history", {})
    assert [m["message_id"] for m in h["messages"]] == [mid]


async def test_todos_put_away_and_back(app, fake_llm):
    r = _rpc(app)
    sid = app.session_store.main_session_id()
    items = [{"content": "查天气", "status": "pending"}]
    with app.db.write() as c:
        c.execute("INSERT INTO todos(session_id,items,updated_at) VALUES(?,?,?)", (sid, json.dumps(items), now()))
    a = await r.call("chat.clear", {})
    assert app.db.one("SELECT 1 AS x FROM todos WHERE session_id=?", (sid,)) is None
    await r.call("chat.clear.undo", {"clear_id": a["clear_id"]})
    assert json.loads(app.db.one("SELECT items FROM todos WHERE session_id=?", (sid,))["items"]) == items


async def test_generic_session_capability(app, fake_llm):
    r = _rpc(app)
    sid = app.session_store.new_session("side", title="旁聊")
    _msg(app, sid, "user", "旁聊里说的")
    res = await r.call("chat.clear", {"session_id": sid})
    assert (await r.call("chat.history", {"session_id": sid}))["messages"] == [] and res["session_id"] == sid
    assert chat_clear.state(app.db, "main") is None  # 只动这个会话
    with pytest.raises(RpcError) as e:
        await r.call("chat.clear", {"session_id": "ses_nope"})
    assert e.value.code == "not_found"
    gid = app.session_store.new_session("subagent", title="子任务")  # 用户看不到的会话不给清
    with pytest.raises(RpcError) as e:
        await r.call("chat.clear", {"session_id": gid})
    assert e.value.code == "bad_request"


async def test_history_before_clear_has_null_cleared_at(app, fake_llm):
    """端据 cleared_at 这个键在不在判断 Core 支不支持清空（旧 Core 没这个键，端上不显示入口）。"""
    h = await _rpc(app).call("chat.history", {})
    assert "cleared_at" in h and h["cleared_at"] is None and h["clear_id"] is None


async def test_no_schema_bump_and_old_reader_ignores_boundary(app, fake_llm):
    r = _rpc(app)
    await _chat(r, app, "说过")
    await r.call("chat.clear", {})
    assert app.db.one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
    ctx = json.loads(app.db.one("SELECT context FROM sessions WHERE session_id='main'")["context"])
    assert set(ctx["clear"]) >= {"id", "at", "t"}  # 只在已有的 JSON 列里多一个键，旧版 Core 不认识就不管


async def test_side_fork_after_clear_takes_only_new_messages(app, fake_llm):
    r = _rpc(app)
    await _chat(r, app, "清空前的事")
    await r.call("chat.clear", {})
    await _chat(r, app, "清空后的事")
    from pam.chat import sidechat

    res = sidechat.fork(app, "main")
    texts = [x["content"] for x in app.db.all("SELECT content FROM messages WHERE session_id=? AND role='user'", (res["session_id"],))]
    assert "清空后的事" in " ".join(texts) and "清空前的事" not in " ".join(texts)


@pytest.mark.parametrize("mode", ["page", "before"])
async def test_history_snapshot_does_not_mix_old_and_new_clear(app, fake_llm, monkeypatch, mode):
    """双连接回归：在旧 SELECT context FROM sessions 读回后，独立写连接立刻提交新清空和新消息；
    第一页 / 指定 before 锚点两种请求的第一次回执必须整份来自旧快照，第二次整份来自新状态，不能混用。"""
    import sqlite3

    sid = app.session_store.main_session_id()
    with app.db.write() as c:
        row = c.execute("SELECT context FROM sessions WHERE session_id=?", (sid,)).fetchone()
        ctx = json.loads(row[0] or "{}") if row else {}
        ctx["clear"] = {"id": "old", "at": 0.5, "t": now() - 700}
        c.execute("UPDATE sessions SET context=? WHERE session_id=?", (json.dumps(ctx), sid))
    _msg(app, sid, "user", "m1", at=1, mid="m1")
    _msg(app, sid, "assistant", "m2", at=2, mid="m2")
    params = {"session_id": sid}
    if mode == "before":
        _msg(app, sid, "user", "anchor", at=5, mid="anchor", seq=10)  # 留出 3..9 给期间插入的消息
        params["before"] = "anchor"
    fired = []
    real_one = app.db.one

    def one(sql, args=()):
        row = real_one(sql, args)
        if not fired and "SELECT context FROM sessions" in " ".join(sql.split()):
            fired.append(sql)
            conn = sqlite3.connect(app.db.path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                r = conn.execute("SELECT context FROM sessions WHERE session_id=?", (sid,)).fetchone()
                ctx = json.loads(r[0] or "{}")
                ctx["clear"] = {"id": "new", "at": 2.5, "t": now()}
                conn.execute("UPDATE sessions SET context=? WHERE session_id=?", (json.dumps(ctx), sid))
                if params.get("before") == "anchor":
                    anchor_seq = int(conn.execute("SELECT session_seq FROM messages WHERE message_id='anchor'").fetchone()[0])
                    seq = anchor_seq - 1  # 这条按 created_at 排在 anchor 之前
                else:
                    seq = int(conn.execute("SELECT COALESCE(MAX(session_seq),0)+1 FROM messages WHERE session_id=?", (sid,)).fetchone()[0])
                conn.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at,session_seq) VALUES(?,?,?,?,?,?,?)",
                             ("m3", sid, "user", "m3", "{}", 3, seq))
                conn.execute("UPDATE sessions SET next_message_seq=MAX(COALESCE(next_message_seq,1),?) WHERE session_id=?",
                             (seq + 1, sid))
                conn.execute("COMMIT")
            finally:
                conn.close()
        return row

    monkeypatch.setattr(app.db, "one", one)
    r = _rpc(app)
    first = await r.call("chat.history", dict(params))
    assert fired, "注入点没有执行：chat.history 没有读旧 SELECT context FROM sessions"
    assert [m["text"] for m in first["messages"]] == ["m1", "m2"]
    assert first["cleared_at"] == 500 and first["clear_id"] == "old" and first["undo_left_ms"] == 0
    second = await r.call("chat.history", dict(params))
    assert [m["text"] for m in second["messages"]] == ["m3"]
    assert second["cleared_at"] == 2500 and second["clear_id"] == "new" and second["undo_left_ms"] > 0


@pytest.mark.cfg(modules={"data_controls": True})
async def test_export_carries_boundary(client, app):  # noqa: F811
    import io
    import sqlite3
    import zipfile

    from test_gateway import connect, login

    app.modules.set("data_controls", True)
    app.session_store.main_session_id()
    _msg(app, "main", "user", "导出前的话", at=now() - 1)
    res = await chat_clear.clear(app, "main")
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)
    e = (await w.req("data.export", {}))["result"]
    body = await (await client.get(e["url"], headers={"Authorization": f"Bearer {tok}"})).read()
    p = app.cfg.data_dir / "x.db"
    p.write_bytes(zipfile.ZipFile(io.BytesIO(body)).read("pam.db"))
    c = sqlite3.connect(p)
    ctx = json.loads(c.execute("SELECT context FROM sessions WHERE session_id='main'").fetchone()[0])
    c.close()
    assert ctx["clear"]["id"] == res["clear_id"]  # 导出带着分界点，导回来还是清空后的样子


async def test_clear_keeps_no_phone_cards_even_live_ones(app, fake_llm):
    """清空 = 主聊天一条不剩（用户 11-13）：连在跑 / 排队的手机卡所在的消息也不带回，卡本身在后台照常跑。"""
    from pam.phone import phone_use
    from pam.base.tool_api import ToolContext

    r = _rpc(app)
    sid = app.session_store.main_session_id()
    hosts = {}
    for status in ("done", "failed", "stopped", "lost", "queued"):
        mid = _msg(app, sid, "assistant", status, at=now() - 5)
        hosts[status] = mid
        run = phone_use.Run(token=status, run_id=status, node_id="phone-1", goal=status,
                            ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=mid, card=(mid, status), params={})
        if status in ("done", "failed", "stopped"):
            run.result = {"status": status}
        elif status == "queued":
            run.phase = phone_use.QUEUED
        phone_use.RUNS[status] = run
    assert (await r.call("chat.clear.preview", {}))["open"] == 0  # 没有等审批的；在跑/排队的手机卡不再算
    assert (await r.call("chat.clear", {}))["kept"] == []  # 一张都不带回
    assert (await r.call("chat.history", {}))["messages"] == []  # 清空后主聊天空的
    full = await r.call("chat.history", {"cleared": True})
    assert hosts["queued"] in [m["message_id"] for m in full["messages"]]  # 往回翻照样找得到


async def test_tool_only_phone_card_keeps_real_timestamp_in_cleared_history(app, fake_llm):
    """清空后主聊天不留它；但往回翻（cleared）时，只有工具调用的那条仍是真实时间、不是 1970。"""
    from pam.phone import phone_use
    from pam.base.tool_api import ToolContext

    r = _rpc(app)
    sid = app.session_store.main_session_id()
    at = now() - 5
    mid = _msg(app, sid, "assistant", "", at=at)
    calls = [{"id": "call_phone", "type": "function", "function": {"name": "phone.use", "arguments": "{}"}}]
    with app.db.write() as c:
        c.execute("UPDATE messages SET tool_calls=? WHERE message_id=?", (json.dumps(calls), mid))
    run = phone_use.Run(token="live", run_id="live", node_id="phone-1", goal="排队", ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                        message_id=mid, card=(mid, "call_phone"), phase=phone_use.QUEUED, params={})
    phone_use.RUNS[run.token] = run
    await r.call("chat.clear", {})
    assert (await r.call("chat.history", {}))["messages"] == []  # 清空后不留
    full = (await r.call("chat.history", {"cleared": True}))["messages"]
    assert len(full) == 1 and full[0]["created_at"] == int(at * 1000)  # 往回翻仍是真实时间


async def _history_texts(r) -> list[str]:
    return [m.get("content") or m.get("text") or "" for m in (await r.call("chat.history", {}))["messages"]]


async def test_phone_result_after_clear_lands_in_chat_after_boundary(app, fake_llm):
    """清空只清历史：清空时还在跑的手机任务，办完后结果作为分界点之后的新消息出现在原会话。"""
    from pam.phone import phone_use
    from pam.base.tool_api import ToolContext

    r = _rpc(app)
    sid = app.session_store.main_session_id()
    mid = _msg(app, sid, "assistant", "我去手机上办", at=now() - 5)
    run = phone_use.Run(token="bgp", run_id="bgp", node_id="phone-1", goal="订咖啡", ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=mid, params={})
    phone_use.RUNS["bgp"] = run
    await r.call("chat.clear", {})
    assert (await r.call("chat.history", {}))["messages"] == []
    run.result = {"status": "done", "answer": "咖啡已经下单"}
    run.seq = 1
    phone_use._deliver_later(app, run)
    await _idle(app)
    msgs = (await r.call("chat.history", {}))["messages"]
    assert msgs and all(m["role"] == "assistant" for m in msgs)  # 只有交回后说的话，旧的一条没回来
    assert mid not in [m["message_id"] for m in msgs]
    assert "订咖啡" in _context_text(fake_llm)  # 模型读到了那件任务的结果
    assert run.delivered == 1


async def test_browser_subagent_result_after_clear_lands_in_chat(app, fake_llm):
    """浏览器任务（子任务）同理：清空后跑完，交回的话出现在分界点之后。"""
    r = _rpc(app)
    sid = app.session_store.main_session_id()
    _msg(app, sid, "assistant", "浏览器去查了", at=now() - 5)
    await r.call("chat.clear", {})
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,result,error,delivered,created_at,finished_at)"
                  " VALUES('bsub',?,'ses_b',1,'浏览器任务 · 查票','查票','succeeded','票有三张',NULL,0,?,?)", (sid, t, t))
    app.agent.recovery.handoff_ready(sid)
    await _idle(app)
    msgs = (await r.call("chat.history", {}))["messages"]
    assert msgs and msgs[-1]["role"] == "assistant"
    assert "查票" in _context_text(fake_llm)
    assert app.db.one("SELECT delivered FROM subagents WHERE agent_id='bsub'")["delivered"] == 1


async def test_running_background_work_stays_in_run_center_after_clear(app, fake_llm):
    """清空后主聊天空了，但在跑的手机任务、工作流在运行中心（runs.status）里都还有对应项。"""
    from pam.phone import phone_use
    from pam.base.tool_api import ToolContext

    r = _rpc(app)
    sid = app.session_store.main_session_id()
    run = phone_use.Run(token="rc1", run_id="rc1", node_id="phone-1", goal="订咖啡", ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    run.job = asyncio.ensure_future(asyncio.sleep(30))  # 在跑 = 有没做完的任务（没有就算「丢了」，不列）
    phone_use.RUNS["rc1"] = run
    with app.db.write() as c:
        c.execute("INSERT INTO wf_runs(run_id,session_id,name,script_sha,script_path,status,created_at,started_at) VALUES('wfrc',?,'整理行程','x','x','running',?,?)",
                  (sid, now(), now()))
    phone_use._book(app, run)  # 手机任务自己登记（_enlist 的那一步）；工作流登记走它自己的 _book
    app.workflows._book("wfrc")
    await r.call("chat.clear", {})
    from pam.jobs import run_center

    kinds = {(x["kind"], x["key"]) for x in run_center.delegated_rows(app)}  # 运行中心里交办的那几类（读登记表）
    run.job.cancel()
    assert ("phone", "rc1") in kinds and ("workflow", "wfrc") in kinds


@pytest.fixture(autouse=True)
def _single_slot_dynamic_limit(monkeypatch):
    """这些用例覆盖单槽下的排队 / 顺序语义：把动态并发上限固定为 1（多槽并发由 test_v0642_d1_main_concurrency 覆盖）。"""
    from pam.model import concurrency
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
