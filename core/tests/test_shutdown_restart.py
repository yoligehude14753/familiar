# 正常关停（发版、升级、systemctl restart）统一当成「重启」，重启后 2 小时内自动接着做（R3-17、DEC-07、DEC-141，T-080 / T-081 / T-082）。
# 关停用 shutdown.begin() + 取消在途任务模拟（同 gateway.serve 收尾），重启用同一数据目录再开一个 App（同 test_subagent_restart）。全部假模型、假手机。
# 跑：cd core && uv run pytest -q tests/test_shutdown_restart.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from pam.phone import llm_proxy, phone_tasks, phone_use
from pam.runtime import shutdown
from pam.turn import turn_recovery as recovery_mod
from pam.base import tail
from pam.app import App
from pam.store.db import now
from pam.store.events import DELTA_MESSAGE_START, DELTA_TURN_DONE
from pam.jobs import bg
from pam.base.tool_api import ToolContext
from conftest import agent_tasks, bg_tasks, hybrid_tasks, mk
from conftest import close_app


@pytest.fixture
def restart(app, fake_llm):
    opened = []

    def go() -> App:
        shutdown.reset()  # 新进程
        a = App(app.cfg, llm=fake_llm)
        a.init()
        opened.append(a)
        return a

    yield go
    for a in opened:
        close_app(a)


async def settle(a: App, rounds: int = 6) -> None:
    for _ in range(rounds):
        # 排着的话由 hybrid.background 起（agent.queue.open），也要等它，不然高负载下 0.05 s 内没跑完就误判
        ts = [t for t in a.subagents.tasks.values() if not t.done()] + [t for t in agent_tasks() if not t.done()] + \
            [t for t in hybrid_tasks() if not t.done()]
        if not ts:
            await asyncio.sleep(0.05)
            ts = [t for t in agent_tasks() if not t.done()] + [t for t in hybrid_tasks() if not t.done()]
            if not ts:
                return
        await asyncio.wait_for(asyncio.gather(*ts, return_exceptions=True), 10)


def turn_dones(a: App, sid: str) -> list[dict]:
    rows = a.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (DELTA_TURN_DONE,))
    return [p for p in (json.loads(r["payload"]) for r in rows) if p.get("session_id") == sid]


def notices(a: App, sid: str) -> list[dict]:
    return [r for r in a.session_store.history(sid, limit=80) if r["role"] == "assistant" and json.loads(r["meta"] or "{}").get("interrupted_notice")]


async def block_llm(fake_llm) -> asyncio.Event:
    """模型调用挂着不回（回合停在「正在想」），返回进入了调用的信号。"""
    entered = asyncio.Event()

    async def hook(messages):
        entered.set()
        await asyncio.sleep(3600)

    fake_llm.hook = hook
    return entered


async def shut_down(task: asyncio.Task) -> None:
    """同 gateway.serve 收尾：先立「正在关停」，再取消在途任务。"""
    shutdown.begin()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


# ---------- T-080：关停打断的聊天回合不记成「已取消」、不取队；重启后 2 小时内自动接着做，普通排队留给下一轮 ----------
async def test_shutdown_mid_turn_is_resumed_after_restart_without_consuming_queued(app, fake_llm, restart):
    sid = app.session_store.new_session("side", title="查天气")
    entered = await block_llm(fake_llm)
    t = asyncio.ensure_future(app.agent.run_turn("帮我查一下明天的天气", session_id=sid))
    await asyncio.wait_for(entered.wait(), 5)
    app.agent.queue.queue_input(sid, "顺便看看后天", {})  # 这一轮跑着时他又说了一句：排队
    await shut_down(t)
    assert turn_dones(app, sid) == []  # 不发 turn_done{cancelled}（端上不写「已停止」），留给下次启动
    assert not app.db.all("SELECT 1 FROM messages WHERE session_id=? AND meta LIKE '%stop_report%'", (sid,))  # 不是他停的：没有停止汇报
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE session_id=?", (sid,))["status"] == "queued"  # 关停中不取队
    await asyncio.sleep(0.05)
    assert not app.agent.busy(sid)

    fake_llm.hook = None
    fake_llm.push("明天晴，后天有小雨。")
    a2 = restart()
    assert [d["status"] for d in turn_dones(a2, sid)][0] == "interrupted"  # 之后那条 done 是说明消息自己的
    assert a2.agent.recovery._restart == {sid: "auto"}
    note = notices(a2, sid)
    assert len(note) == 1 and "Familiar 刚才重启了" in note[0]["content"] and "我接着做" in note[0]["content"]
    assert not a2.presentations.for_message(note[0]["message_id"])  # 自动接着做：不出「接着做 / 不用了」
    out = a2.agent.recovery.resume_after_restart()
    assert out["resumed"] == [sid] and out["queued"] == []
    await settle(a2)
    assert a2.db.one("SELECT status FROM hybrid_inputs WHERE session_id=?", (sid,))["status"] == "succeeded"
    assert len(fake_llm.calls) == 3  # 关停前那一次 + 接着做的一次 + 普通排队那句自己的下一轮
    msgs = fake_llm.calls[1]["messages"]
    body = "\n".join(str(m.get("content")) for m in msgs)
    assert "上一轮还没回复用户最后那条消息" in body or "上一轮还没回复就被打断了" in body
    assert "Familiar 刚才重启了，上一轮回复没做完" in body
    assert "顺便看看后天" not in body  # 普通排队行不并进续跑轮，留给下一轮
    queued_body = "\n".join(str(m.get("content")) for m in fake_llm.calls[2]["messages"])
    assert "顺便看看后天" in queued_body
    assert any(r["role"] == "assistant" and "后天有小雨" in r["content"] for r in a2.session_store.history(sid))
    assert [d["status"] for d in turn_dones(a2, sid)][-1] == "done"


async def test_interrupted_long_ago_asks_instead_of_resuming(app, fake_llm, restart):
    sid = app.session_store.new_session("side", title="写周报")
    app.session_store.add_message(sid, "user", "帮我写周报")
    app.session_store.add_message(sid, "assistant", "好，先看看这周的日程：", tool_calls=[
        {"id": "call_c", "type": "function", "function": {"name": "web_search", "arguments": json.dumps({"query": "日程"})}}])
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    with app.db.write() as c:
        c.execute("UPDATE messages SET created_at=created_at-? WHERE session_id=?", (3 * 3600, sid))  # 停机超过 2 小时
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "ask"}
    note = notices(a2, sid)
    assert len(note) == 1 and "要我接着做吗" in note[0]["content"] and "Familiar 刚才重启了" in note[0]["content"]
    assert [o["text"] for o in a2.presentations.for_message(note[0]["message_id"])[0]["data"]["options"]] == ["接着做", "不用了"]
    assert not any("dismiss" in o for o in a2.presentations.for_message(note[0]["message_id"])[0]["data"]["options"])  # 没有「只收起」标记：点「不用了」和点别的选项一样，是他说的一句话
    assert a2.agent.recovery.resume_after_restart()["resumed"] == []
    assert fake_llm.calls == []


async def test_unknown_outbound_action_asks_instead_of_resuming(app, fake_llm, restart):
    sid = app.session_store.new_session("side", title="发邮件")
    app.session_store.add_message(sid, "user", "把报价单发给老王")
    app.session_store.add_message(sid, "assistant", "这就发：", tool_calls=[{"id": "call_m", "type": "function",
                                                                   "function": {"name": "exec", "arguments": json.dumps({"action": "run", "command": "mail -s 报价 a@b.example"})}}])
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "ask"}
    note = notices(a2, sid)
    assert len(note) == 1 and "不确定做没做成" in note[0]["content"] and "要我接着做吗" in note[0]["content"]
    assert a2.db.kv_get(f"resume:{sid}") == tail.ASSISTANT_TOOL_USE


async def test_turn_that_already_wrote_something_asks_before_resuming(app, fake_llm, restart):
    """D-PRO-21：只读的回合自动接着做；这一轮已经做过写入 / 发送类动作（工具已有结果）的，重启后先问「要不要接着做」。"""
    sid = app.session_store.new_session("side", title="整理文件")
    app.session_store.add_message(sid, "user", "把草稿存成文件，再发给老王")
    app.session_store.add_message(sid, "assistant", "先存文件：", tool_calls=[{"id": "call_w", "type": "function", "function": {
        "name": "exec", "arguments": json.dumps({"action": "run", "command": "echo hi > /tmp/draft.txt"})}}])
    app.session_store.add_message(sid, "tool", "ok", tool_call_id="call_w")  # 写入已经做完、有结果；下一步（发给老王）还没开始就被打断
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "ask"}
    assert a2.agent.recovery.resume_after_restart()["resumed"] == []


def _tool_calls(call_id: str, name: str, args: dict) -> list[dict]:
    return [{"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]


def _add_read_rounds(app: App, sid: str, count: int = 26, *, same_ts: bool = False) -> None:
    """同一轮里 count 问 count 答的只读工具调用（每问一答两行，加前面的用户和写入一行超过 50 行）。"""
    ts = now() if same_ts else None
    for i in range(count):
        app.session_store.add_message(sid, "assistant", f"查第 {i + 1} 项：", tool_calls=_tool_calls(
            f"call_r{i}", "web_search", {"query": f"第 {i + 1} 项"}), created_at=ts)
        app.session_store.add_message(sid, "tool", f"第 {i + 1} 项结果", tool_call_id=f"call_r{i}", created_at=ts)


def _add_write_step(app: App, sid: str, cid: str = "call_w") -> None:
    app.session_store.add_message(sid, "assistant", "先存文件：", tool_calls=_tool_calls(
        cid, "exec", {"action": "run", "command": "echo hi > /tmp/draft.txt"}))
    app.session_store.add_message(sid, "tool", "ok", tool_call_id=cid)


async def test_long_turn_with_earlier_write_beyond_window_asks_once_and_does_not_replay(app, fake_llm, restart):
    """同一用户轮先写入，再 26 个只读工具各一问一答超过 50 行：重启决策不能只看最后 50 行，应问且只问一次、不自动重放。"""
    sid = app.session_store.new_session("side", title="先写再查")
    app.session_store.add_message(sid, "user", "先把草稿存成文件，再查 26 个资料")
    _add_write_step(app, sid)
    _add_read_rounds(app, sid)
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "ask"}
    note = notices(a2, sid)
    assert len(note) == 1 and "要我接着做吗" in note[0]["content"]
    opts = a2.presentations.for_message(note[0]["message_id"])
    assert len(opts) == 1 and [o["text"] for o in opts[0]["data"]["options"]] == ["接着做", "不用了"]
    assert a2.agent.recovery.resume_after_restart()["resumed"] == []
    assert fake_llm.calls == []


async def test_long_read_only_turn_beyond_window_auto_resumes_and_notices_once(app, fake_llm, restart):
    """对照：纯只读长轮（用户消息已出 50 行窗）仍应 auto，且说明/确认只补一条。"""
    sid = app.session_store.new_session("side", title="只读长轮")
    app.session_store.add_message(sid, "user", "只查这 26 个资料")
    _add_read_rounds(app, sid)
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "auto"}
    note = notices(a2, sid)
    assert len(note) == 1 and "我接着做" in note[0]["content"]
    assert not a2.presentations.for_message(note[0]["message_id"])
    fake_llm.push("都查完了。")
    out = a2.agent.recovery.resume_after_restart()
    assert out["resumed"] == [sid]
    await settle(a2)


async def test_old_turn_write_does_not_pollute_next_read_only_turn(app, fake_llm, restart):
    """旧轮的写入在最近真实用户边界之前：下一轮纯只读长轮仍应 auto。"""
    sid = app.session_store.new_session("side", title="旧轮写")
    app.session_store.add_message(sid, "user", "先把草稿存成文件")
    _add_write_step(app, sid, "call_old_w")
    app.session_store.add_message(sid, "user", "现在只查 26 个资料")
    _add_read_rounds(app, sid)
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "auto"}
    note = notices(a2, sid)
    assert len(note) == 1 and "我接着做" in note[0]["content"]


async def test_compacted_original_write_in_same_turn_still_asks(app, fake_llm, restart):
    """同一轮已被压缩的原写入动作仍要算进重启决策（不能因 compacted=1 或摘要行而漏掉）；55 个同时间戳只读轮次跨页。"""
    sid = app.session_store.new_session("side", title="压缩后写")
    uid = app.session_store.add_message(sid, "user", "先写文件再查 55 个资料")
    cid = app.session_store.add_message(sid, "assistant", "先存文件：", tool_calls=_tool_calls(
        "call_cw", "exec", {"action": "run", "command": "echo hi > /tmp/draft.txt"}))
    wid = app.session_store.add_message(sid, "tool", "ok", tool_call_id="call_cw")
    with app.db.write() as c:
        c.execute("UPDATE messages SET compacted=1 WHERE message_id IN (?,?,?)", (uid, cid, wid))
    app.session_store.add_message(sid, "user", "[早前对话摘要] 已写文件。", meta={"hidden": True, "compaction": True})
    _add_read_rounds(app, sid, count=55, same_ts=True)
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "ask"}
    note = notices(a2, sid)
    assert len(note) == 1 and "要我接着做吗" in note[0]["content"]


async def test_hidden_compaction_and_same_turn_steer_do_not_hide_write(app, fake_llm, restart):
    """往回找最近真实用户边界时跳过 hidden / compaction / 同轮 steer，不能把它们当边界而漏掉本轮写入。"""
    sid = app.session_store.new_session("side", title="同轮插入")
    app.session_store.add_message(sid, "user", "先写文件，再查两项")
    _add_write_step(app, sid, "call_sw")
    app.session_store.add_message(sid, "user", "轮内隐藏提醒", meta={"hidden": True})
    app.session_store.add_message(sid, "user", "[早前对话摘要] 已写文件。", meta={"hidden": True, "compaction": True})
    app.session_store.add_message(sid, "user", "顺便也看一眼", meta={"steer": {"turn_id": "turn_1", "step": 1, "state": "delivered"}})
    _add_read_rounds(app, sid, count=2)
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "ask"}
    note = notices(a2, sid)
    assert len(note) == 1 and "要我接着做吗" in note[0]["content"]


async def test_malformed_tool_calls_beyond_window_asks(app, fake_llm, restart):
    """窗外有解析坏的 tool_calls：不能跳过当没事，重启决策按 already wrote / parse error 问用户。"""
    sid = app.session_store.new_session("side", title="坏调用")
    app.session_store.add_message(sid, "user", "先做一步再查 26 个资料")
    bad = app.session_store.add_message(sid, "assistant", "查一下：", tool_calls=_tool_calls(
        "call_bad", "web_search", {"query": "x"}))
    with app.db.write() as c:
        c.execute("UPDATE messages SET tool_calls=? WHERE message_id=?", ('[{"id": "call_bad"', bad))
    _add_read_rounds(app, sid)
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "ask"}
    note = notices(a2, sid)
    assert len(note) == 1 and "要我接着做吗" in note[0]["content"]


@pytest.mark.parametrize("bad_calls", [
    [None],
    [{"id": "call_bad", "type": "function", "function": "not-a-dict"}],
])
@pytest.mark.parametrize("followed_by_tool", [False, True])
async def test_malformed_tail_tool_calls_ask_instead_of_crashing_or_auto_resuming(
        app, fake_llm, restart, bad_calls, followed_by_tool):
    """尾端 tool_calls 含 null 或 function 非字典：按未决调用处理，恢复不抛错也不自动续做；坏 assistant 在末尾或后跟 tool 都要覆盖。"""
    sid = app.session_store.new_session("side", title="畸形尾调用")
    app.session_store.add_message(sid, "user", "查一下资料")
    app.session_store.add_message(sid, "assistant", "我查一下：", tool_calls=bad_calls)
    if followed_by_tool:
        app.session_store.add_message(sid, "tool", "结果", tool_call_id="call_bad")
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "ask"}
    assert a2.db.kv_get(f"resume:{sid}") == tail.ASSISTANT_TOOL_USE
    note = notices(a2, sid)
    assert len(note) == 1 and "不确定做没做成" in note[0]["content"] and "要我接着做吗" in note[0]["content"]
    assert a2.agent.recovery.resume_after_restart()["resumed"] == []
    assert fake_llm.calls == []


async def test_queued_input_after_write_does_not_become_turn_start_or_bypass_ask(app, fake_llm, restart):
    """先写工具→排队一句→崩溃：排队行（queued）不是本轮起点，仍按写入问用户；ask 会话不得自动取队绕过，排队消息不丢。"""
    sid = app.session_store.new_session("side", title="写完排队")
    app.session_store.add_message(sid, "user", "先存文件，再查资料")
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_u0", "role": "user",
                                       "text": "先存文件，再查资料", "origin": "chat"})
    _add_write_step(app, sid)
    qmid = app.agent.queue.queue_input(sid, "顺便查一下后天的天气", {}, queued=True)
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (qmid,))["status"] == "queued"
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "ask"}
    note = notices(a2, sid)
    assert len(note) == 1 and "要我接着做吗" in note[0]["content"]
    out = a2.agent.recovery.resume_after_restart()
    assert out["resumed"] == [] and out["queued"] == []
    assert fake_llm.calls == []
    assert a2.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (qmid,))["status"] == "queued"
    assert a2.db.one("SELECT content FROM messages WHERE message_id=?", (qmid,))["content"] == "顺便查一下后天的天气"


async def test_write_before_chat_clear_cut_is_ignored(app, fake_llm, restart):
    """清空对话分界点（chat_clear.cut）之前的旧写入不参与重启决策。"""
    sid = app.session_store.new_session("side", title="清空后只读")
    app.session_store.add_message(sid, "user", "先把草稿存成文件")
    _add_write_step(app, sid, "call_clear_w")
    at = now()
    with app.db.write() as c:
        c.execute("UPDATE sessions SET context=? WHERE session_id=?",
                  (json.dumps({"clear": {"id": "clr_1", "at": at, "t": at, "by": "user"}}), sid))
    app.session_store.add_message(sid, "assistant", "清空后只查一下：", tool_calls=_tool_calls(
        "call_after_cut", "web_search", {"query": "天气"}))
    app.session_store.add_message(sid, "tool", "晴", tool_call_id="call_after_cut")
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "auto"}
    assert notices(a2, sid) == []


async def test_read_only_or_delegated_tool_without_result_still_resumes(app, fake_llm, restart):
    sid = app.session_store.new_session("side", title="看手机")
    app.session_store.add_message(sid, "user", "看看淘宝的物流")
    app.session_store.add_message(sid, "assistant", "让手机去看：", tool_calls=[
        {"id": "call_p", "type": "function", "function": {"name": "phone", "arguments": json.dumps({"action": "use", "goal": "淘宝看物流"})}},
        {"id": "call_s", "type": "function", "function": {"name": "web_search", "arguments": json.dumps({"query": "顺丰"})}}])
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_live", "role": "assistant", "origin": "chat"})
    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "auto"}


async def test_message_steered_into_phone_task_is_not_an_interrupted_turn(app, fake_llm, restart):
    """N-C7-02：送进在做的手机任务的那句话只有 message_start、没有回合，重启后不补假的「被打断了」。"""
    mid = app.agent.queue.queue_input("main", "选第二个", {})
    with app.db.write() as c:
        c.execute("UPDATE hybrid_inputs SET status='succeeded' WHERE message_id=?", (mid,))  # 送进在做的任务
    a2 = restart()
    assert a2.agent.recovery._restart == {} and notices(a2, "main") == []


async def test_queued_messages_without_interrupted_turn_are_picked_up(app, fake_llm, restart):
    """N-D01-05 / N-D30-02：普通（非混合）模式重启后，排着没回的话自动接上，跑到一半的那条改回排队。"""
    a_mid = app.agent.queue.queue_input("main", "第一句", {})
    with app.db.write() as c:
        c.execute("UPDATE hybrid_inputs SET status='running' WHERE message_id=?", (a_mid,))  # 改成处理中还没开跑就退出了
    app.bus.emit(DELTA_TURN_DONE, {"session_id": "main", "status": "done", "error": None, "origin": "chat"})
    fake_llm.push("回第一句。")
    a2 = restart()
    out = a2.agent.recovery.resume_after_restart()
    assert out["queued"] == ["main"] and out["resumed"] == []
    await settle(a2)
    assert a2.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (a_mid,))["status"] == "succeeded"
    assert any("回第一句" in r["content"] for r in a2.session_store.history("main") if r["role"] == "assistant")


async def test_hybrid_local_core_leaves_recovery_to_hybrid(app, fake_llm, restart, monkeypatch):
    """G-C7-10：混合执行的本机 Core 只走 hybrid 自己那一条恢复路，通用恢复不补说明、不起续跑、不碰排队。"""
    sid = app.session_store.new_session("side", title="本机")
    app.session_store.add_message(sid, "user", "整理下载文件夹")
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_u", "role": "user", "text": "整理下载文件夹"})
    with app.db.write() as c:
        c.execute("INSERT INTO hybrid_turns(session_id,state,epoch,updated_at) VALUES(?,?,?,?)", (sid, "running", 1, now()))
    monkeypatch.setattr(type(app.hybrid), "enabled", property(lambda self: True))
    monkeypatch.setattr(type(app.hybrid), "local", property(lambda self: True))
    app.cfg.core_role = "hybrid"
    a2 = restart()
    assert a2.agent.recovery._restart == {} and notices(a2, sid) == []
    assert a2.agent.recovery.resume_after_restart() == {"resumed": [], "queued": [], "background": []}


# ---------- T-080：手机任务、子任务在关停时不当成用户停止 ----------
class Phone:
    def __init__(self):
        self.calls, self.gate = [], asyncio.Event()

    def list(self):
        return [{"node_id": "phone-1", "platform": "android", "online": True,
                 "commands": [{"name": c} for c in ("phone.task", "phone.task.status", "phone.task.cancel")]}]

    def online(self, node_id):
        return True

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((command, params))
        if command == "phone.task":
            await self.gate.wait()
            return {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "到了", "engine": "mika", "steps": 2}}
        return {"ok": True, "result": {"cancelled": True}}

    def sent(self, command):
        return [p for c, p in self.calls if c == command]


@pytest.fixture
def phone_on(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    ph = Phone()
    monkeypatch.setattr(app, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 30)
    # 看得见的对话派出去这一轮就结束（R3-01，不在 _await 里等）：这里测的是仍等结果的调用方（子 agent、工作流、主动核实）
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)
    yield ph
    ph.gate.set()


async def chat_waiting_on_phone(app, ph) -> tuple[asyncio.Task, str]:
    """等结果的这一轮派了手机任务，停在 _await 里等结果。"""
    turn = asyncio.create_task(app.tools.get("phone.use").handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "看快递到哪了"}))
    for _ in range(200):
        if ph.sent("phone.task"):
            break
        await asyncio.sleep(0.01)
    return turn, ph.sent("phone.task")[0]["run_id"]


def run_of(rid: str):
    return next(r for r in phone_use.RUNS.values() if r.run_id == rid)


async def test_shutdown_while_chat_waits_on_phone_does_not_stop_the_phone_task(app, phone_on):
    """N-C7-01：聊天等手机结果时关停，不给手机发停止、卡不作废，账上留着在跑，重启后手机连回来接回。"""
    turn, rid = await chat_waiting_on_phone(app, phone_on)
    run = run_of(rid)
    await shut_down(turn)
    await shut_down(run.job)  # 进程退出时手机那件的等待也被取消
    await asyncio.sleep(0.05)
    await asyncio.gather(*bg_tasks("phone_use."), return_exceptions=True)
    assert phone_on.sent("phone.task.cancel") == [] and run.stopped_by is None
    assert phone_tasks.lookup(app, rid)["status"] == "running"  # 重启后 phone_use.recover 凭它接回


async def test_caller_cancel_outside_shutdown_still_stops_the_phone_task(app, phone_on):
    """不是关停时，等结果的那一轮没了（超时、上一层被停）：手机上那件照旧跟着停，记成调用方停的。"""
    turn, rid = await chat_waiting_on_phone(app, phone_on)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    for _ in range(200):
        if phone_on.sent("phone.task.cancel"):
            break
        await asyncio.sleep(0.01)
    assert phone_on.sent("phone.task.cancel") == [{"run_id": rid}] and run_of(rid).stopped_by == "caller"
    phone_on.gate.set()
    await asyncio.gather(*(r.job for r in phone_use.RUNS.values() if r.job), *bg_tasks("phone_use."), return_exceptions=True)


async def test_shutdown_mid_subagent_keeps_it_running_and_restart_resumes_it(app, fake_llm, restart):
    """G-C7-02：关停打断的子任务不记「已取消、已交回」，下次启动在原会话里接着做、做完交回父会话。"""
    gate = asyncio.Event()

    async def hook(messages):
        if "[子任务]" in str(messages):
            await gate.wait()

    fake_llm.hook = hook
    out = await app.subagents.spawn(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "查一下三家快递的时效", target_node_id=None)
    aid = out["agent_id"]
    await asyncio.sleep(0.1)
    await shut_down(app.subagents.tasks[aid])
    r = app.db.one("SELECT status, delivered FROM subagents WHERE agent_id=?", (aid,))
    assert r["status"] == "running" and r["delivered"] == 0

    fake_llm.hook = None
    fake_llm.responder = lambda messages, role, tools: "三家都查到了。" if role == "subagent" else "快递时效查回来了。"
    a2 = restart()
    assert a2.subagents.recover()["resumed"] == [aid]
    await settle(a2)
    r = a2.db.one("SELECT status, delivered FROM subagents WHERE agent_id=?", (aid,))
    assert r["status"] == "succeeded" and r["delivered"] == 1
    assert any("快递时效查回来了" in m["content"] for m in a2.session_store.history("main"))


async def test_todo_continue_cut_by_shutdown_continues_after_restart(app, fake_llm, restart):
    """G-D10-11：待办续跑被关停打断，「提醒过」的签名清掉，下次启动再续一次。"""
    sid = app.session_store.main_session_id()
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO todos(session_id, items, updated_at) VALUES(?,?,?)",
                  (sid, json.dumps([{"text": "整理发票", "status": "in_progress"}], ensure_ascii=False), now()))
    entered = await block_llm(fake_llm)
    t = asyncio.ensure_future(app.agent.recovery.run_todo_continue(sid))
    await asyncio.wait_for(entered.wait(), 5)
    await shut_down(t)
    assert app.db.kv_get(f"todo_nudged:{sid}") is None and app.db.kv_get(f"bg_turn:{sid}")

    fake_llm.hook = None
    fake_llm.push("发票整理好了。")
    a2 = restart()
    assert a2.db.kv_get(f"bg_turn:{sid}") is None
    assert a2.agent.recovery.resume_after_restart()["background"] == [sid]
    await settle(a2)
    assert "整理发票" in str(fake_llm.calls[-1]["messages"]) and a2.db.kv_get(f"todo_nudged:{sid}")


# ---------- T-081：交回回合真说出去才算交回；出错重试；旧结果标时间 ----------
def finished_sub(app, parent="main", title="查资料", age=60.0) -> str:
    from pam.store.db import new_id

    aid = new_id("sub")
    sid = app.session_store.new_session("subagent", title=title, parent_id=parent, depth=1, context={"agent_id": aid})
    with app.db.write() as c:
        c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,result,model,created_at,finished_at,delivered) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,0)", (aid, parent, sid, 1, title, title, "succeeded", "结论：甲。", "m", now() - age, now() - age))
    return aid


async def test_handoff_cut_by_shutdown_is_handed_back_after_restart(app, fake_llm, restart):
    aid = finished_sub(app)
    entered = await block_llm(fake_llm)
    t = asyncio.ensure_future(app.agent.recovery.run_handoff("main"))
    await asyncio.wait_for(entered.wait(), 5)
    await shut_down(t)
    assert app.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid,))["delivered"] == 0  # 没说出去：退回未交回
    assert app.db.kv_get("bg_turn:main")

    fake_llm.hook = None
    fake_llm.push("资料查回来了：甲。")
    a2 = restart()
    a2.agent.recovery.resume_after_restart()
    await settle(a2)
    assert a2.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid,))["delivered"] == 1
    assert any("资料查回来了" in m["content"] for m in a2.session_store.history("main"))


async def test_handoff_killed_hard_is_reverted_on_restart(app, fake_llm, restart):
    """进程被硬杀：交回的结果已标「已交回」、账还在；重启时退回并重来，半截隐藏输入移出上下文。"""
    aid = finished_sub(app)
    app.subagents.mark_delivered(aid)
    app.db.kv_set("bg_turn:main", json.dumps({"origin": "handoff", "t": now() - 1, "handed": {"subagent": [aid]}}))
    hid = app.session_store.add_message("main", "user", "[后台更新] 半截", meta={"hidden": True, "handoff": aid})
    fake_llm.push("资料查回来了：甲。")
    a2 = restart()
    assert a2.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid,))["delivered"] == 0
    assert a2.db.one("SELECT compacted FROM messages WHERE message_id=?", (hid,))["compacted"] == 1
    assert a2.agent.recovery.resume_after_restart()["background"] == ["main"]
    await settle(a2)
    assert a2.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid,))["delivered"] == 1


async def test_handoff_error_is_retried_without_waiting_for_the_user(app, fake_llm, monkeypatch):
    monkeypatch.setattr(recovery_mod, "HANDOFF_RETRY_S", (0.05, 0.05))
    aid = finished_sub(app)

    def boom(messages, role, tools):
        raise RuntimeError("模型连不上")

    fake_llm.push(boom)
    fake_llm.push("资料查回来了：甲。")
    first = await app.agent.recovery.run_handoff("main")
    assert first["status"] == "error"
    assert app.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid,))["delivered"] == 0
    for _ in range(100):
        if app.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid,))["delivered"] == 1 and not agent_tasks():
            break
        await asyncio.sleep(0.02)
    assert app.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid,))["delivered"] == 1
    assert any("资料查回来了" in m["content"] for m in app.session_store.history("main"))


async def test_old_result_is_marked_with_its_time(app, fake_llm):
    finished_sub(app, age=3 * 3600)
    fake_llm.push("这是早先查到的：甲。")
    await app.agent.recovery.run_handoff("main")
    body = str(fake_llm.calls[-1]["messages"])
    assert "这条结果是" in body and "过了 3 小时" in body and "那时候的情况" in body


async def test_fresh_result_has_no_time_note(app, fake_llm):
    finished_sub(app, age=30)
    fake_llm.push("甲。")
    await app.agent.recovery.run_handoff("main")
    assert "这条结果是" not in str(fake_llm.calls[-1]["messages"])


# ---------- T-080：调度器关停时 loop 圈和定时任务一起等、一起取消 ----------
async def test_scheduler_waits_loops_and_jobs_together(app, monkeypatch):
    from pam.tasking.tasks import Scheduler

    monkeypatch.setattr("pam.tasking.tasks.STOP_GRACE_S", 0.3)
    monkeypatch.setattr("pam.tasking.tasks.STOP_CANCEL_S", 0.3)
    sch, log = mk(app, Scheduler), []

    async def work(name):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            log.append(name)
            raise

    loop_round = bg.spawn(work("loop"), name="loops.round")  # 登记里名字以 loops. 开头的就是 app.loops.running
    job = asyncio.ensure_future(work("job"))
    sch.running.add(job)
    job.add_done_callback(sch.running.discard)
    stop = asyncio.Event()
    stop.set()
    t0 = asyncio.get_running_loop().time()
    await sch.run_forever(stop)
    took = asyncio.get_running_loop().time() - t0
    assert sorted(log) == ["job", "loop"] and took < 0.3 + 0.3 + 0.5  # 同时等，不是 loop 等完再等任务


def test_shutdown_budget_fits_the_hard_limit():
    """各段同时等：浏览器 ≤6 s、调度器 ≤GRACE+CANCEL+1，都在强退线之内。"""
    assert max(6.0, 5.0, shutdown.GRACE_S + shutdown.CANCEL_S + 1) < shutdown.LIMIT_S


async def test_handoff_spawned_in_bg_registry_cut_by_stop_all_is_handed_back_after_restart(app, fake_llm, restart):
    """审查 M46-M49-M56：交回 / 续跑 / 重启后接着做现在由 bg.spawn 登记（旧 Agent._spawn 没登记）：关停时 jm.stop_all 会取消它们。
    取消发生在 shutdown.begin() 之后，和直接 cancel 一样记成「被重启打断」：交回退回未交回、重启后接着交，不记用户停止。"""
    aid = finished_sub(app)
    entered = await block_llm(fake_llm)
    app.agent.recovery.handoff_ready("main")  # 生产路径：bg.spawn(run_handoff, name="agent.handoff")
    await asyncio.wait_for(entered.wait(), 5)
    assert bg_tasks("agent.handoff")
    shutdown.begin()
    left = await bg.current().stop_all(2.0)  # 生产里 current() 就是 app.job_manager.bg；测试里多个 app 并存，取登记 handoff 的那一个
    assert "agent.handoff" not in left and not bg_tasks("agent.handoff")
    assert app.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid,))["delivered"] == 0 and app.db.kv_get("bg_turn:main")
    assert not [p for p in turn_dones(app, "main") if p.get("how")]  # 没有「谁停的」：不是用户停止

    fake_llm.hook = None
    fake_llm.push("资料查回来了：甲。")
    a2 = restart()
    a2.agent.recovery.resume_after_restart()
    await settle(a2)
    assert a2.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid,))["delivered"] == 1


async def test_handoff_ready_skips_during_shutdown_and_when_session_busy(app, fake_llm):
    """Bug 1 & Bug 2 regression:
    1) shutdown.stopping() 时 handoff_ready / run_handoff 不再起新交回回合（避免 db.close 后被取消写库炸 ProgrammingError）；
    2) 会话正忙（busy）时 handoff_ready 不冻结瞬时状态进队列（避免已拒绝的要你批卡在队列里误报），等会话空了只交回最新状态。"""
    aid = finished_sub(app)
    shutdown.begin()
    try:
        app.agent.recovery.handoff_ready("main")
        assert not bg_tasks("agent.handoff")
        assert await app.agent.recovery.run_handoff("main") is None
        assert app.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid,))["delivered"] == 0
    finally:
        shutdown.reset()

    # 会话正忙时：handoff_ready 不起额外 agent.handoff，也不提前把结果标成已交回
    entered, release = asyncio.Event(), asyncio.Event()

    async def gate_hook(messages):
        entered.set()
        await release.wait()

    fake_llm.hook = gate_hook
    fake_llm.push("好的。")
    fake_llm.push("实时状态交回。")
    t_chat = asyncio.create_task(app.agent.queue.submit("先聊一句", session_id="main", origin="chat"))
    await asyncio.wait_for(entered.wait(), 5)
    assert app.agent.busy("main")
    aid2 = finished_sub(app, title="实时状态")
    app.agent.recovery.handoff_ready("main")
    assert not bg_tasks("agent.handoff")
    assert app.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid2,))["delivered"] == 0
    fake_llm.hook = None
    release.set()
    await asyncio.wait_for(t_chat, 5)
    await settle(app)
    assert app.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (aid2,))["delivered"] == 1


@pytest.fixture(autouse=True)
def _single_slot_dynamic_limit(monkeypatch):
    """这些用例覆盖单槽下的排队 / 顺序语义：把动态并发上限固定为 1（多槽并发由 test_v0642_d1_main_concurrency 覆盖）。"""
    from pam.model import concurrency
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
