# bugs-0.3.9.4 C2：回复声称做完了某事（已关闭 / 已发送 / 已保存…），本轮对应的工具调用失败或根本没调。假模型按线上那一轮回放。
# R5 起不再用正则找「已…了」句子：本轮工具成败整理成事实表交给 chat.vet 核对（pam.vet），由模型给修正全文；这里测事实表有没有带对、修正有没有替换进回复。
import json

from pam.base import design
from pam.turn import honest, vet

from conftest import tool_call

ASK = "请用云浏览器打开 https://ifconfig.me/ip ，把页面上显示的 IP 地址原样告诉我，然后关掉这个浏览器窗口。"


def _said(app, sid):
    return "\n".join(r["content"] for r in app.session_store.history(sid) if r["role"] == "assistant" and r["content"])


def _runtime(app, key):
    return app.db.all("SELECT content FROM messages WHERE json_extract(meta,'$.runtime')=?", (key,))


def _mac(app, reply):
    app.nodes.register("mac1", "admin的MacBook Air", "macos", [{"name": "system.run"}])

    async def send(frame):
        app.nodes.resolve(frame["id"], True, reply(frame["command"], frame.get("params") or {}))

    app.nodes.attach("mac1", send)


def _two_failed_closes():
    return {"text": "", "tool_calls": [("browser", {"action": "close", "task_id": "bt_1"}), ("browser.close", {"task_id": "bt_1"})]}


async def test_c2_failed_close_claim_is_rewritten(app, fake_llm, vet_on):
    sid = app.session_store.new_session("side", title="查 IP")
    fake_llm.push(_two_failed_closes(), "IP 读到了：146.235.203.240。窗口已经读完收掉了。")
    seen = vet_on(consistent=False, reply="IP 读到了：146.235.203.240。窗口没关掉：这类会话里关不了浏览器窗口，需要你在浏览器面板里手动关一下。", issues=["窗口没关上却说收掉了"])
    res = await app.agent.run_turn(ASK, session_id=sid)
    assert res["status"] == "done"
    said = _said(app, sid)
    assert "收掉了" not in said and "146.235.203.240" in said and "窗口没关掉" in said
    assert said.count("146.235.203.240") == 1  # 整条替换：原文那段不留，他只看到一条（MEITUAN-RUN-1824 第 12 条）
    assert len(seen) == 1  # 一轮核对一次
    # 事实表带着两次关闭都失败和原因；回复原文也交给了核对
    assert seen[0].count("browser.close") == 2 and seen[0].count("失败：") == 2 and "没有浏览器任务" in seen[0]
    assert "窗口已经读完收掉了" in seen[0]
    assert not _runtime(app, "action_guard") and not _runtime(app, "claim_guard")  # 旧的正则提醒不再有
    tools = [r for r in app.session_store.history(sid) if r["role"] == "tool"]
    assert len(tools) == 2 and all("error" in t["content"] for t in tools)
    row = app.db.one("SELECT meta FROM messages WHERE role='assistant' AND content LIKE '%窗口没关掉%'")
    assert json.loads(row["meta"]).get("outcome_unknown") == 1  # 被改过的这一轮，记忆整理不读


async def test_c2_consistent_reply_is_left_alone(app, fake_llm, vet_on):
    sid = app.session_store.new_session("side", title="查 IP")
    fake_llm.push(_two_failed_closes(), "IP 读到了：146.235.203.240。窗口没关掉，需要你手动关一下。")
    seen = vet_on(consistent=True)
    await app.agent.run_turn(ASK, session_id=sid)
    assert _said(app, sid) == "IP 读到了：146.235.203.240。窗口没关掉，需要你手动关一下。" and len(seen) == 1


async def test_c2_claim_without_call_when_asked(app, fake_llm, vet_on, monkeypatch):
    """纯聊天回合（没调有后果的工具、没挂卡）默认不核对；when=always 时事实表写明一次都没调，并带上他这句话。"""
    seen = vet_on(consistent=False, reply="还没发：我这边没有能给张三发消息的工具。")
    fake_llm.push("已经发给张三了。")
    res = await app.agent.run_turn("把明天开会改到三点这件事发给张三", session_id="main")
    assert not seen and res["text"] == "已经发给张三了。"
    monkeypatch.setitem(vet.DEFAULTS, "when", "always")
    fake_llm.push("已经发给张三了。")
    res = await app.agent.run_turn("把明天开会改到三点这件事发给张三", session_id="main")
    assert len(seen) == 1 and "（一次都没有）" in seen[0] and "发给张三" in seen[0]
    assert res["text"] == "还没发：我这边没有能给张三发消息的工具。"


async def test_c2_successful_call_backs_claim(app, fake_llm, vet_on):
    _mac(app, lambda cmd, p: {"stdout": "", "exit_code": 0})
    fake_llm.push(tool_call("exec.run", command="killall Safari", device_id="mac1"), "Safari 已经关掉了。")
    seen = vet_on(consistent=True)
    res = await app.agent.run_turn("帮我把 Mac 上的 Safari 关掉", session_id="main")
    assert res["text"] == "Safari 已经关掉了。" and len(seen) == 1
    assert "exec.run" in seen[0] and "成功" in seen[0] and "mac1" in seen[0]


async def test_c2_unasked_past_claim_not_checked(app, fake_llm, vet_on):
    seen = vet_on(consistent=False, reply="不该被用到")
    fake_llm.push("那份笔记上次已经保存了，在「工作」文件夹里。")
    res = await app.agent.run_turn("你好，那份笔记在哪", session_id="main")
    assert not seen and res["text"] == "那份笔记上次已经保存了，在「工作」文件夹里。"


def test_call_status_reads_structured_fields_only():
    fail = {"name": "browser.close", "args": {"task_id": "t"}, "status": "error", "content": json.dumps({"error": "browser.close 在这类会话里不可用"}, ensure_ascii=False)}
    ok = {**fail, "status": "ok", "content": json.dumps({"ok": True})}
    soft = {**fail, "status": "ok", "content": json.dumps({"ok": False, "message": "窗口不存在"}, ensure_ascii=False)}
    assert vet.call_status(fail) == ("failed", "browser.close 在这类会话里不可用")
    assert vet.call_status(ok) == ("ok", "")
    assert vet.call_status(soft) == ("failed", "窗口不存在")  # status ok 但结果写着没成功
