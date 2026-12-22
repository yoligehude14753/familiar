# 记忆写手（memory_guard.py）：整理、复核、画像重写、关系整理同时只跑一个（同一任务里嵌套不卡住）；
# 画像写回前比对来源文字，等模型期间记忆变了就不写。被忘掉的内容由 forget_block 写入检查挡，不靠代次。
from __future__ import annotations

import asyncio

from conftest import finish, step_of
from test_memory_infer import rpc


async def test_portrait_is_not_written_from_memory_that_changed(app, fake_llm):
    app.ws.write("USER.md", "# USER\n称呼：小林\n")
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 长期事实\n- 用户在北京海淀上班\n- 用户在准备跳槽\n")

    async def hook(m):
        if step_of(m) == "memory_portrait/portrait":
            await rpc(app).call("memory.forget", {"file": "MEMORY.md", "line": 5, "text": "- 用户在准备跳槽"}, None)

    fake_llm.hook = hook
    fake_llm.responder = lambda m, role, t: finish(portrait="你叫小林，在海淀上班，在准备跳槽。")
    assert (await app.portrait.run())["outcome"] == "user_changed"
    assert "跳槽" not in (app.portrait.get() or {}).get("text", "")


async def test_one_writer_at_a_time_and_nesting_in_the_same_task(app):
    g, order = app.memory_guard, []

    async def job(name, inner=False):
        async with g.hold(name):
            order.append(f"{name}+")
            if inner:
                async with g.hold("portrait"):  # 复核里顺手重写画像：同一任务不重复拿
                    order.append("nested")
            await asyncio.sleep(0.05)
            order.append(f"{name}-")

    await asyncio.gather(job("review", inner=True), job("relationships"))
    assert order == ["review+", "nested", "review-", "relationships+", "relationships-"]
