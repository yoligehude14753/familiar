# 停下 / 被打断时入库的半截回复，正文尾巴不能留 [[ 这类写了一半的标签
import asyncio

import pytest


async def _interrupt_after(app, fake_llm, written: str, how: str) -> str:
    started = asyncio.Event()

    async def chat(messages, *, on_text=None, **kw):
        for i in range(0, len(written), 4):
            await on_text(written[i:i + 4])
        started.set()
        await asyncio.sleep(10)

    fake_llm.chat = chat
    t = asyncio.create_task(app.agent.run_turn("说吧", session_id="main"))
    await started.wait()
    await asyncio.sleep(0.05)
    app.agent.cancel("main", how=how)  # 停止只有一个入口（kv stop:<sid> + 轮询已删）：句柄 cancel_event + turns.stop_how
    assert (await asyncio.wait_for(t, 5))["status"] == "cancelled"
    row = app.db.one("SELECT content, meta FROM messages WHERE session_id='main' AND role='assistant' ORDER BY created_at DESC LIMIT 1")
    return row["content"]


@pytest.mark.parametrize("tail", ["[[", "[[s", "[[so", "[[soul", "[[ soul ", "[[soul:ha", "[[reply:", "[[reply:abc"])
async def test_interrupted_text_keeps_no_open_tag(app, fake_llm, tail):
    content = await _interrupt_after(app, fake_llm, "先问你一句，不想答就跳过。\n\n" + tail, "user")
    assert content == "先问你一句，不想答就跳过。"


async def test_interrupted_text_keeps_real_brackets(app, fake_llm):
    content = await _interrupt_after(app, fake_llm, "数组写成 a[0]，二维是 a[[0]]，再看", "user")
    assert content == "数组写成 a[0]，二维是 a[[0]]，再看"
