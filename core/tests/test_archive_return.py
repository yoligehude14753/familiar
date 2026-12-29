# 恢复归档对话时 Familiar 主动说「你归档期间有 N 个结果回来了」（T-154 补）：代码拼好直接写进对话、不起模型回合，
# 每条带简要和端内链接；结果本身照旧留着、下一轮照常读到；链接不进模型上下文；同一批只说一次；他直接发消息恢复、会话正忙时不说。
# 跑：PYTHONPATH=src:../diary/src pytest tests/test_archive_return.py；需要 conftest 的 app / fake_llm 夹具，不连网。
import asyncio
import json

from pam.chat import archive_return
from pam.phone import phone_use
from pam.turn.turn_prompt import PromptBuilder
from pam.store.db import now
from pam.entry.rpc import Rpc
from pam.chat.sessions import on_user_message, set_archived


def rpc_of(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


def archived_side(app, title="归档了"):
    ag = app.agent
    ag.app.session_store.main_session_id()
    sid = ag.app.session_store.new_session("side", title=title)
    ag.app.session_store.add_message(sid, "user", "帮我查一下机票和酒店")
    set_archived(app, sid, True)
    return sid


def add_sub(app, sid, aid, child, title, status, result=None, error=None):
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,result,error,delivered,created_at,finished_at)"
                  " VALUES(?,?,?,1,?,?,?,?,?,0,?,?)", (aid, sid, child, title, title, status, result, error, t, t))


def notes(app, sid):
    return [r for r in app.db.all("SELECT message_id, content, meta FROM messages WHERE session_id=? AND role='assistant'", (sid,))
            if json.loads(r["meta"] or "{}").get("source") == archive_return.SOURCE]


async def test_unarchive_tells_results_without_a_model_turn(app, fake_llm):
    """归档期间回来子任务、浏览器任务、工作流结果：恢复时写一条可见消息，件数、每条的简要和链接都在；不调模型、不弹站外通知；结果仍留着没交回。"""
    ag = app.agent
    sid = archived_side(app)
    add_sub(app, sid, "sub1", "ses_child1", "查机票", "succeeded", result="找到 3 个航班，最便宜的是周五早上 8 点那班，1200 元。")
    add_sub(app, sid, "sub2", "ses_web", "浏览器任务 · 订酒店", "failed", error="网站要登录，没登上")
    with app.db.write() as c:
        c.execute("INSERT INTO wf_runs(run_id,session_id,name,script_sha,script_path,status,result,created_at,ended_at)"
                  " VALUES('wf1',?,'整理行程','x','x','succeeded','\"行程表已经整理好\"',?,?)", (sid, now(), now()))
    await app.workflows._direct_notice(sid, "wf1", "[工作流更新] 工作流「整理行程」跑完了")
    n_calls = len(fake_llm.calls)

    await rpc_of(app).call("session.unarchive", {"session_id": sid})

    assert not ag.app.session_store.session(sid)["archived"]
    assert len(fake_llm.calls) == n_calls  # 不起模型回合
    [m] = notes(app, sid)
    text, meta = m["content"], json.loads(m["meta"])
    assert text.startswith("你归档期间有 3 个结果回来了：")
    assert "子任务「查机票」完成了：找到 3 个航班" in text and "[查看](#/chat?s=ses_child1)" in text
    assert "浏览器任务「订酒店」没做成：网站要登录，没登上" in text and "[查看](#/chat?s=ses_web)" in text
    assert "工作流「整理行程」跑完了：行程表已经整理好" in text and "[查看](#/workflow_run?r=wf1)" in text
    assert meta["route"] == "in_app" and len(meta["archive_results"]) == 3
    # 端上按普通整条消息收到：开始 + 带全文的终态（不开流）+ 回合结束 + 列表刷新；bot_message 不推站外
    for typ in ("delta.message_start", "delta.message_done", "delta.turn_done"):
        assert app.db.one("SELECT 1 AS x FROM events WHERE type=? AND json_extract(payload,'$.session_id')=?", (typ, sid)), typ
    done = app.db.one("SELECT payload FROM events WHERE type='delta.message_done' AND json_extract(payload,'$.message_id')=?", (m["message_id"],))
    assert json.loads(done["payload"])["text"] == text
    bm = app.db.one("SELECT payload FROM events WHERE type='bot_message' AND json_extract(payload,'$.message_id')=?", (m["message_id"],))
    assert json.loads(bm["payload"])["push"] is None
    assert app.db.one("SELECT delivered FROM subagents WHERE agent_id='sub1'")["delivered"] == 0  # 结果留着，下一轮读到

    # 下一轮：子任务结果照常交回给模型，那条说明进上下文时去掉端内链接
    await ag.run_turn("那就订周五那班", session_id=sid)
    msgs = fake_llm.calls[-1]["messages"]
    said = [x["content"] for x in msgs if x["role"] == "assistant" and "归档期间" in (x["content"] or "")]
    assert said and all("#/" not in s and "查看" not in s for s in said)
    assert any("查机票" in str(x["content"]) and "后台更新" in str(x["content"]) for x in msgs if x["role"] == "user")
    updates = [str(x["content"]) for x in msgs if x["role"] == "user" and "[后台更新]" in str(x["content"])]
    assert len(updates) == 2
    assert any("查机票" in s and "1200 元" in s for s in updates)
    assert any("订酒店" in s and "网站要登录，没登上" in s for s in updates)
    # 同一入站水位的另一轮，不能继承交回给本轮的结果。
    boundary = app.db.one("SELECT session_seq FROM messages WHERE message_id=?", (m["message_id"],))["session_seq"]
    sibling = app.session_store.add_message(sid, "user", "另一件事")
    rows = ag.prompt.step_rows(sid, sibling, intake_seq=boundary)
    assert not any(json.loads(row["meta"] or "{}").get("handoff") for row in rows)
    assert app.db.one("SELECT delivered FROM subagents WHERE agent_id='sub1'")["delivered"] == 1


async def test_nothing_came_back_says_nothing(app):
    sid = archived_side(app)
    await rpc_of(app).call("session.unarchive", {"session_id": sid})
    assert not notes(app, sid)


async def test_same_batch_told_once_and_new_ones_counted(app):
    """再归档再恢复、中间没交回：已说过的不再说；又回来的新结果只说新的那一个。"""
    sid = archived_side(app)
    add_sub(app, sid, "sub1", "ses_a", "查机票", "succeeded", result="查到了")
    set_archived(app, sid, False)
    set_archived(app, sid, True)
    set_archived(app, sid, False)
    assert len(notes(app, sid)) == 1
    set_archived(app, sid, True)
    add_sub(app, sid, "sub2", "ses_b", "查酒店", "succeeded", result="也查到了")
    set_archived(app, sid, False)
    ns = notes(app, sid)
    assert len(ns) == 2 and ns[-1]["content"].startswith("你归档期间有 1 个结果回来了") and "查酒店" in ns[-1]["content"]
    assert "查机票" not in ns[-1]["content"]


async def test_background_command_and_phone_results(app, monkeypatch):
    """后台命令：简要取输出最后一行，链接到派它的那句话；手机任务：重启中断的那种说清没做成（没有可跳的消息就不带链接）。"""
    ag = app.agent
    ag.app.session_store.main_session_id()
    sid = ag.app.session_store.new_session("side", title="跑命令")
    u = ag.app.session_store.add_message(sid, "user", "跑一下测试")
    ag.app.session_store.add_message(sid, "assistant", "", tool_calls=[{"id": "call_x", "type": "function", "function": {"name": "pam.exec", "arguments": "{}"}}], reply_to=u)
    ag.app.session_store.add_message(sid, "tool", json.dumps({"status": "running_in_background", "proc_id": "proc_9"}), tool_call_id="call_x")
    set_archived(app, sid, True)
    app.procs.items["proc_9"] = {"proc_id": "proc_9", "session_id": sid, "command": "npm test", "status": "succeeded", "delivered": False,
                                 "finished_at": now(), "result": {"exit_code": 1, "output": "running...\n3 passed, 1 failed\n"}}
    monkeypatch.setattr(phone_use.HANDOFF, "undelivered", lambda s: [{"id": "run_p#restart", "row": {"goal": "在淘宝下单纸巾", "updated_at": now()}}] if s == sid else [])
    try:
        set_archived(app, sid, False)
    finally:
        app.procs.items.pop("proc_9", None)
    [m] = notes(app, sid)
    assert "你归档期间有 2 个结果回来了" in m["content"]
    assert f"后台命令「npm test」出错退出（1）：3 passed, 1 failed [查看](#/chat?s={sid}&m={u})" in m["content"]
    assert "手机任务「在淘宝下单纸巾」没做成，Familiar 重启时中断了。" in m["content"]


async def test_user_message_restore_and_busy_session_say_nothing(app):
    """他直接在归档的对话里发消息（自动恢复）：那一轮会读到结果，不另说；会话正忙（归档自己那一轮还在跑）也不说。"""
    sid = archived_side(app)
    add_sub(app, sid, "sub1", "ses_a", "查机票", "succeeded", result="查到了")
    on_user_message(app, sid)
    assert not app.session_store.session(sid)["archived"] and not notes(app, sid)

    sid2 = archived_side(app, "自己归档自己")
    add_sub(app, sid2, "sub2", "ses_b", "查酒店", "succeeded", result="查到了")
    from conftest import hold_turn

    blocker = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, sid2, blocker)
    try:
        set_archived(app, sid2, False)
    finally:
        app.agent.turns.finish(holder, "cancelled")
        blocker.cancel()
    assert not notes(app, sid2)


def test_app_links_never_reach_the_model():
    rows = [{"role": "assistant", "content": "你归档期间有 1 个结果回来了：\n\n1. 子任务「查」完成了：好 [查看](#/chat?s=ses_1&m=msg_2)", "tool_calls": None, "meta": "{}"},
            {"role": "assistant", "content": "原样 [文档](https://example.com/a)", "tool_calls": None, "meta": "{}"}]
    out = PromptBuilder.to_openai(rows)
    assert out[0]["content"].endswith("完成了：好") and out[1]["content"] == "原样 [文档](https://example.com/a)"
