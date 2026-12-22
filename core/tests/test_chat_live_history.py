# chat-messages：回复写到一半时 chat.history 也返回已推给端、还没入库的气泡（streaming:true），刷新后不丢开头；
# 在途气泡的正文与 stream v2 消息流里已流出的前缀一致，并带流身份（端上据此取 chat.stream.snapshot 续接）；写完后照常只返回入库的
# 跑：uv run pytest tests/test_chat_live_history.py
# 依赖 conftest 的 app / fake_llm；这里替换 fake_llm.chat，让流式停在第二段中间
import asyncio

from pam.model.llm import LLMResult
from pam.entry.rpc import Rpc


async def test_history_includes_live_segments(app, fake_llm):
    gate, half = asyncio.Event(), asyncio.Event()

    async def chat(messages, *, on_text=None, **kw):
        fake_llm.calls.append({"messages": messages, **kw})
        for t in ("做好了，", "周报在这。\n<message_break/>\n", "要不要我"):
            await on_text(t)
        half.set()
        await gate.wait()
        await on_text("顺手发给老板？")
        return LLMResult(text="做好了，周报在这。\n<message_break/>\n要不要我顺手发给老板？", tool_calls=[], model="fake-model", usage={})

    fake_llm.chat = chat
    rpc = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    turn = asyncio.create_task(app.agent.run_turn("写周报", session_id="main"))
    await half.wait()
    mid = await rpc.call("chat.history", {"session_id": "main"})
    a = [m for m in mid["messages"] if m["role"] == "assistant"]
    assert a[0]["text"] == "做好了，周报在这。" and a[0]["streaming"] is False
    for m in a:
        owner = app.streams.owners[m["message_id"]]
        assert m["text"].strip() == "".join(owner.parts.get("text", [])).strip()
        if m["streaming"]:
            assert m["generation"] == owner.identity["generation"] and m["epoch"] == app.epoch
    if len(a) == 2:
        assert a[1]["streaming"] is True and a[1]["segment"] == 1
    gate.set()
    await turn
    done = [m for m in (await rpc.call("chat.history", {"session_id": "main"}))["messages"] if m["role"] == "assistant"]
    assert [m["text"] for m in done] == ["做好了，周报在这。", "要不要我顺手发给老板？"]
    assert [m["message_id"] for m in done][: len(a)] == [m["message_id"] for m in a] and not any("streaming" in m for m in done)
