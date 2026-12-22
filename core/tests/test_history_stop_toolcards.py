# 停止后 chat.history 保留这一轮已执行的工具卡（ARCHITECTURE_FEATURE_LEDGER「Core 已知问题」复核，2026-11-06）。
# Muse 的行为：/stop 或 chat.cancel 之后，这一轮已经调过的工具卡和写到一半的正文都留着，半截正文标 interrupted。
from __future__ import annotations

import asyncio

from pam.entry.rpc import Rpc


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


async def _run_and_cancel(app, fake_llm, second_step):
    """第一步调 cron.list，第二步（second_step）卡在模型调用里；此时 chat.cancel 停掉这一轮。"""
    r = rpc(app)
    gate = asyncio.Event()

    async def hook(messages):
        if len(fake_llm.calls) >= 2:  # 第二次模型调用：工具已经执行完、结果已入库
            gate.set()
            await asyncio.sleep(30)

    fake_llm.hook = hook
    fake_llm.push({"text": "", "tool_calls": [("cron.list", {})]}, second_step)
    await r.call("chat.stream", {"text": "查一下定时任务"})
    turn = app.agent.turns.task("main")
    await asyncio.wait_for(gate.wait(), 5)
    await r.call("chat.cancel", {"session_id": "main"})
    await asyncio.wait({turn})
    fake_llm.hook = None
    return (await r.call("chat.history", {}))["messages"]


async def test_cancel_after_tool_keeps_tool_card_without_text(app, fake_llm):
    """工具跑完、还没写出一个字就停：工具卡不丢，挂在停止说明那条消息上。"""
    hist = await _run_and_cancel(app, fake_llm, "本来要写的回答")
    assert hist[-2]["role"] == "user" and hist[-2]["text"] == "查一下定时任务"
    last = hist[-1]
    # 0.3.9.1：做过步骤的轮次停下后有一条「做到哪了」的说明（stop_report），这一轮的工具卡同正常回合一样挂在这条收尾消息上
    assert last["role"] == "assistant" and last["text"].startswith("已停止。停下之前做了 1 步")
    assert [t["name"] for t in last["tools"]] == ["cron.list"] and last["tools"][0]["status"] == "ok"

async def test_cancel_while_tool_running_keeps_tool_card(app, fake_llm):
    """工具还在跑就停：工具步（assistant tool_calls）已入库、结果没入库，卡仍在历史里，标 cancelled「已停止，没拿到结果」，
    不当成成功（K9）；实时也补发 tool_completed(status=cancelled)，和历史一致。跑着的时候拉历史是 running。"""
    from pam.store.events import DELTA_TOOL_COMPLETED
    from pam.base.tool_api import Tool

    r = rpc(app)
    gate = asyncio.Event()

    async def slow(app_, ctx, a):
        gate.set()
        await asyncio.sleep(30)
        return {"ok": True}

    app.tools.register(Tool("demo.slow", "测试用慢工具", {"type": "object", "properties": {}}, slow, approval="never"))
    q = app.bus.subscribe(lambda e: e["event"] == DELTA_TOOL_COMPLETED)
    fake_llm.push({"text": "", "tool_calls": [("demo.slow", {})]}, "不会到这里")
    await r.call("chat.stream", {"text": "慢慢来"})
    turn = app.agent.turns.task("main")
    await asyncio.wait_for(gate.wait(), 5)
    mid = (await r.call("chat.history", {}))["messages"]
    assert [(t["name"], t["status"]) for m in mid for t in m.get("tools") or []] == [("demo.slow", "running")]
    await r.call("chat.cancel", {"session_id": "main"})
    await asyncio.wait({turn})
    hist = (await r.call("chat.history", {}))["messages"]
    last = hist[-1]
    assert last["role"] == "assistant" and "停下时正在做：demo.slow" in last["text"]  # 在途的不是只读工具：停止说明里写出来，工具卡挂在这条上
    assert [(t["name"], t["status"], t["summary"]) for t in last["tools"]] == [("demo.slow", "cancelled", "已停止，没拿到结果")]
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE role='tool' AND name='demo.slow'")
    done = [q.get_nowait()["payload"] for _ in range(q.qsize())]
    assert [(p["name"], p["status"], p["summary"]) for p in done] == [("demo.slow", "cancelled", "已停止，没拿到结果")]


async def test_cancel_mid_text_keeps_tool_card_on_partial(app, fake_llm):
    """两步都调了工具、中间写过一段正文、第三步被停：两张工具卡都在，正文也在。"""
    r = rpc(app)
    gate = asyncio.Event()

    fake_llm.push({"text": "", "tool_calls": [("cron.list", {})]})
    fake_llm.push({"text": "先说一句", "tool_calls": [("cron.list", {})]}, "最后的回答")

    async def hook3(messages):
        if len(fake_llm.calls) >= 3:  # 第三次模型调用前：已有两次工具调用、一段正文
            gate.set()
            await asyncio.sleep(30)

    fake_llm.hook = hook3
    await r.call("chat.stream", {"text": "查一下定时任务"})
    turn = app.agent.turns.task("main")
    await asyncio.wait_for(gate.wait(), 5)
    await r.call("chat.cancel", {"session_id": "main"})
    await asyncio.wait({turn})
    fake_llm.hook = None
    hist = (await r.call("chat.history", {}))["messages"]
    assistant = [m for m in hist if m["role"] == "assistant"]
    assert assistant, hist
    names = [t["name"] for m in assistant for t in m["tools"]]
    assert names == ["cron.list", "cron.list"], hist
    assert any(m["text"] == "先说一句" for m in assistant), hist
