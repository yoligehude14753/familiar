# 冒烟 444565 两个聊天问题的回归：
# 1) 普通介绍里的「……都在这里」被 claim_guard 当成「文件已经交给你」：整句被删、再补一步，历史里只剩后一句和「上一条回复被截掉了前半句」。
#    R5 起根上没有这套正则了（交付说法交给 chat.vet 的模型对着事实表判），这里保证介绍、教程里的这类句子不被删、不补步。
# 2) 上一轮 turn_done 一到就发下一条：这一轮要正常跑完，不能被吞、不能卡在回复中。
# 跑：cd core && uv run pytest -q tests/test_chat_smoke_regress.py
from __future__ import annotations

import asyncio

from conftest import tool_call
from test_robustness import client, connect  # noqa: F401（client 是 fixture）


def _assistant(app, sid):
    return [m["content"] for m in app.session_store.history(sid, limit=100) if m["role"] == "assistant" and m["content"]]


HZ = "杭州是浙江的省会，西湖、灵隐寺和京杭大运河的终点都在这里，老城一半山水一半街巷。现在它也是阿里和大量互联网公司的落脚地。"


async def test_place_description_not_treated_as_file_claim(app, fake_llm):
    fake_llm.push(HZ, "上一条回复被截掉了前半句，重新完整说一次：")
    await app.agent.run_turn("[冒烟] 用两句话介绍杭州", session_id="main")
    assert _assistant(app, "main") == [HZ]
    chat_calls = [c for c in fake_llm.calls if c["role"] == "chat"]
    assert len(chat_calls) == 1, "不该为一句地名介绍补一步"
    hidden = app.db.all("SELECT 1 FROM messages WHERE session_id='main' AND json_extract(meta,'$.runtime')='claim_guard'")
    assert hidden == []


async def test_no_regex_claim_guard_left(app, fake_llm):
    # 「文件都在下面」「Both versions are here」这类句子不再被代码按词判成交付说法：整句保留、不补步、不调核对（没动手、没挂卡）
    for claim in ("两个版本都在这里了。", "文件都在下面，点开就能看。", "Both versions are here."):
        fake_llm.push(claim)
        await app.agent.run_turn("给我讲讲这个", session_id="main")
        assert _assistant(app, "main")[-1] == claim, claim
    assert not hasattr(app.agent, "_unbacked_claims") and not hasattr(app.agent, "_claim_guard")
    assert len([c for c in fake_llm.calls if c["role"] == "chat"]) == 3


async def test_summary_after_reading_is_not_a_file_claim(app, fake_llm, vet_on):
    # T-02：这一轮只读了他的文件就回答，「要点都在下面」没有东西可交：只读调用不算动手，事实表里没有可核的，不调核对、不删句、不补一步
    said = "这份 PDF 我读完了，要点都在下面：第一，预算比去年多两成。第二，交付推到三月。"
    (app.ws.root / "notes.txt").write_text("预算、交付", encoding="utf-8")
    fake_llm.push(tool_call("file.read", path="notes.txt"), said, "多出来的一步")
    seen = vet_on(consistent=False, reply="不该被用到")
    await app.agent.run_turn("帮我看看这份 PDF 说了什么", session_id="main")
    assert _assistant(app, "main")[-1] == said and not seen
    assert app.db.all("SELECT 1 FROM messages WHERE session_id='main' AND json_extract(meta,'$.runtime')='claim_guard'") == []


async def test_send_right_after_turn_done(client, app, fake_llm):
    w = await connect(client, app)
    fake_llm.push(HZ)
    assert (await w.req("chat.stream", {"text": "[冒烟] 用两句话介绍杭州"}))["ok"]
    await w.until(lambda f: f.get("event") == "delta.turn_done")
    # turn_done 帧一到就发下一条（冒烟第一次跑的节奏），不等 agent.status idle
    fake_llm.push("一行一行写下来的诗。")
    r = await w.req("chat.stream", {"text": "[冒烟] 写一首二十行的诗"})
    assert r["ok"], r
    for _ in range(100):
        if not app.agent.busy("main"):
            break
        await asyncio.sleep(0.05)
    assert "一行一行写下来的诗。" in _assistant(app, "main")
    users = [m["content"] for m in app.session_store.history("main", limit=100) if m["role"] == "user"]
    assert users[-1] == "[冒烟] 写一首二十行的诗"
