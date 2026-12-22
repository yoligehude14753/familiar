# 0.3.9.1 冒烟 A5 / A8 的 Core 部分：
# A5 被停止的那一轮（输入、半截步骤、停止汇报、隐藏的停止说明）只留给紧接着的下一轮，再往后的回合发给模型前整轮去掉；系统提示要求没做完如实说、失败至少重试一次。
# A8 chat.history：工具步多时放大行数窗口凑够一页，并带 has_more 明说还有没有更早的；before 传合成的 <id>:tools 时按 <id> 翻。全部用假模型，不连真实服务。
import asyncio
import json

from pam.jobs import stop_report
from pam.entry.rpc import Rpc


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def _sent(fake_llm) -> str:
    """最后一次调模型时系统提示以外的消息（系统提示里本来就有「第一次」这类字样）"""
    return json.dumps([m for m in fake_llm.calls[-1]["messages"] if m["role"] != "system"], ensure_ascii=False, default=str)


async def test_stopped_turn_only_in_next_turn_context(app, fake_llm):
    r = rpc(app)
    gate = asyncio.Event()

    async def hook(messages):
        if len(fake_llm.calls) >= 3:
            gate.set()
            await asyncio.sleep(30)

    fake_llm.hook = hook
    fake_llm.push({"text": "", "tool_calls": [("cron.list", {})]}, {"text": "", "tool_calls": [("memory.search", {"queries": ["东京人口"]})]}, "不会到这里")
    await r.call("chat.stream", {"text": "分步查日本前三大城市人口（甲轮）"})
    turn = app.agent.turns.task("main")
    await asyncio.wait_for(gate.wait(), 5)
    await r.call("chat.cancel", {"session_id": "main"})
    await asyncio.wait({turn})
    fake_llm.hook = None
    fake_llm.queue.clear()  # 停在第三次调用里，排好的「不会到这里」没用上
    assert app.db.one("SELECT 1 AS x FROM messages WHERE json_extract(meta,'$.runtime')='stopped'")

    # 紧接着的下一轮：读得到停止说明（用户说「继续」时要知道停在哪），说明里写明只管上面那一个请求
    fake_llm.push("在的")
    await app.agent.run_turn("在吗", session_id="main")
    sent = _sent(fake_llm)
    assert "按了停止" in sent and "这条说明只管上面那一个请求" in sent and "甲轮" in sent

    # 再往后的新回合：被停的那一轮整轮不在上下文里，上一轮的正常往来还在；系统提示要求如实说没做完、失败至少重试一次
    fake_llm.push("前三是东京、大阪、名古屋。")
    await app.agent.run_turn("分步查日本前三大城市人口（乙轮）", session_id="main")
    sent = _sent(fake_llm)
    assert "按了停止" not in sent and "已停止。停下之前" not in sent and "甲轮" not in sent and "东京人口" not in sent
    assert "在吗" in sent and "在的" in sent and "乙轮" in sent
    system = fake_llm.calls[-1]["messages"][0]["content"]
    # 0.3.9.5 提示词瘦身后：重试在 shared/tools，停止汇报并入 shared/approvals
    assert "换来源、换查询再试一次" in system and "不说「刚才被打断了」" in system and "之后他再发同样的请求是新的一轮，从头做完" in system
    # 库里的行不动：端上、承诺扫描照旧按 meta 处理
    assert app.db.one("SELECT 1 AS x FROM messages WHERE json_extract(meta,'$.runtime')='stopped'")
    assert app.db.one("SELECT 1 AS x FROM messages WHERE json_extract(meta,'$.stop_report')")


def _row(mid, role, meta=None, content=""):
    return {"message_id": mid, "role": role, "content": content, "meta": json.dumps(meta or {})}


def test_stale_stopped_rows():
    rows = [
        _row("u0", "user", {"origin": "chat"}), _row("a0", "assistant"),
        _row("u1", "user", {"origin": "chat", "stopped": True}), _row("s1", "assistant"), _row("t1", "tool"),
        _row("h1", "user", {"hidden": True, "handoff": "sub_1"}),  # 步骤间交回：属于这一轮
        _row("p1", "assistant", {"partial": True, "status": "cancelled"}), _row("r1", "assistant", {"stop_report": True}),
        _row("n1", "user", {"hidden": True, "runtime": "stopped"}),
        _row("job", "assistant", {"job_id": "job_1", "source": "task"}),  # 停止之后插进来的定时任务结果：不属于被停的那一轮
        _row("rx", "user", {"hidden": True, "reaction_note": True}),  # 下一轮开口前的表情说明：不算一轮的开头
        _row("u2", "user", {"origin": "chat"}), _row("a2", "assistant"),
        _row("u3", "user", {"origin": "chat"}),
    ]
    ids = lambda rs: [r["message_id"] for r in rs]  # noqa: E731
    assert ids(stop_report.stale_stopped(rows, "u2")) == ids(rows)  # 紧接着的下一轮：整轮都在
    kept = ids(stop_report.stale_stopped(rows, "u3"))
    assert kept == ["u0", "a0", "job", "rx", "u2", "a2", "u3"]
    assert ids(stop_report.stale_stopped(rows[:9], None)) == ids(rows[:9])  # 被停的就是最后一轮
    # 中间隔了一轮主动投递（带 origin 的隐藏输入）：也算过了期
    pro = rows[:9] + [_row("pv", "user", {"hidden": True, "origin": "proactive"}), _row("pa", "assistant"), _row("u4", "user", {"origin": "chat"})]
    assert ids(stop_report.stale_stopped(pro, "u4")) == ["u0", "a0", "pv", "pa", "u4"]
    assert stop_report.stale_stopped(rows[:2], "u0") == rows[:2]


async def test_history_has_more_when_page_short(app):
    ag, r = app.agent, rpc(app)
    sid = ag.app.session_store.main_session_id()
    for i in range(3):
        ag.app.session_store.add_message(sid, "user", f"早先的问题{i}", meta={"origin": "chat"})
        ag.app.session_store.add_message(sid, "assistant", f"早先的回答{i}")
    uid = ag.app.session_store.add_message(sid, "user", "做个小游戏", meta={"origin": "chat"})
    for i in range(45):  # 一轮里大量工具步：行数窗口被它们占满，可见消息很少
        ag.app.session_store.add_message(sid, "assistant", "", tool_calls=[{"id": f"c{i}", "type": "function", "function": {"name": "cron.list", "arguments": "{}"}}], reply_to=uid)
        ag.app.session_store.add_message(sid, "tool", "{}", tool_call_id=f"c{i}", name="cron.list")
    ag.app.session_store.add_message(sid, "assistant", "做好了", reply_to=uid)
    page = await r.call("chat.history", {"session_id": sid, "limit": 5})
    # 以前只取 40 行窗口，这一页只有「做好了」一条、端上按「不满一页」判到顶；现在窗口放大到凑够一页，并明说还有更早的
    assert [m["text"] for m in page["messages"]] == ["早先的回答1", "早先的问题2", "早先的回答2", "做个小游戏", "做好了"] and page["has_more"] is True
    assert len(page["messages"][-1]["tools"]) == 45
    seen, before = [m["text"] for m in page["messages"]], page["messages"][0]["message_id"]
    for _ in range(10):
        page = await r.call("chat.history", {"session_id": sid, "limit": 5, "before": before})
        seen = [m["text"] for m in page["messages"]] + seen
        if not page["has_more"]:
            break
        before = page["messages"][0]["message_id"]
    assert seen == [x for i in range(3) for x in (f"早先的问题{i}", f"早先的回答{i}")] + ["做个小游戏", "做好了"] and not page["has_more"]
    # 合成的工具气泡 id 当游标：按那条用户消息往前翻
    a = await r.call("chat.history", {"session_id": sid, "limit": 5, "before": uid})
    b = await r.call("chat.history", {"session_id": sid, "limit": 5, "before": uid + ":tools"})
    assert a["messages"] == b["messages"] and [m["text"] for m in b["messages"]][-1] == "早先的回答2"


async def test_history_short_session_no_more(app):
    ag, r = app.agent, rpc(app)
    sid = ag.app.session_store.main_session_id()
    ag.app.session_store.add_message(sid, "user", "你好", meta={"origin": "chat"})
    ag.app.session_store.add_message(sid, "assistant", "你好呀")
    page = await r.call("chat.history", {"session_id": sid})
    assert len(page["messages"]) == 2 and page["has_more"] is False
