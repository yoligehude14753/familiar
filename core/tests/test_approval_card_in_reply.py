# 出卡契约（CORE-EVIDENCE-A7 / V2-P01）：Tier 2 的审批卡必须进这一轮回复，不能只躺在 approvals 队列里。
#   ① 一轮里动作被拦成待确认 → 回复里带卡，正文说「还没发出去，等你确认」（模型一个字没写也一样）；
#   ② 没有待审卡 → 一个字都不加（零行为变化的自检）；
#   ③ 同时命中 Tier 2 与「问是 / 否就要给一键选项」时走确认卡：不再补一张选项卡（presentations.md / action_policy.md 的仲裁条款）。
# 这些用例断言的是「卡挂到哪条消息上、正文有没有那一句」：不改判据、不认具体业务词。
# 跑：cd core && .venv/bin/python -m pytest tests/test_approval_card_in_reply.py -q
from __future__ import annotations

import asyncio
import time

import pytest
from _switches import mail_ok, mail_send_on  # noqa: F401  message.use 发邮件归「发邮件」模块（默认关）；mail_ok 让发送成功
from conftest import tool_call

from pam.turn import approval_reply, option_agent

SEND = tool_call("message.use", action="send", to="bob@example.com", subject="周报", body="本周周报")
ASK = "草稿写好了，等你确认之后再发。"


async def wait_card(app, timeout: float = 5.0) -> dict:
    """等这一步被拦成待确认（卡已进队列、还在等）：返回那一行。"""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        row = app.db.one("SELECT * FROM approvals WHERE status='pending'")
        if row:
            return row
        await asyncio.sleep(0.02)
    raise AssertionError("没有出卡")


async def gated_turn(app, fake_llm, *said: str, text: str = "帮我给 bob 发一封周报") -> tuple[dict, dict]:
    """跑一轮：模型调发送（被拦成待确认），他在等的时候说了一句话（卡仍是待批，这一步这次没做），这一轮随后收尾。
    said 是卡出来之后模型接着说的（按顺序排在这一轮的模型回答前面）。返回 (这一轮, 那张卡)。"""
    fake_llm.push(SEND, *said)
    run = asyncio.create_task(app.agent.run_turn(text, session_id="main"))
    row = await wait_card(app)
    app.sentinel.user_spoke("main")
    return await asyncio.wait_for(run, 10), row


# ---------- ① 卡随回复一起交出去 ----------
async def test_pending_card_rides_with_the_reply(app, fake_llm):
    """卡在队列里、模型也写了正文：卡挂在这条回复上，这一轮收尾不作废它（否则他点不到）。"""
    turn, row = await gated_turn(app, fake_llm, "草稿写好了。")
    mid = turn["message_ids"][-1]
    assert "草稿写好了。" in turn["text"] and "还没发出去，等你确认" in turn["text"]
    assert [r["approval_id"] for r in approval_reply.for_message(app, mid)] == [row["approval_id"]]  # 卡挂在这一轮的回复上
    after = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (row["approval_id"],))
    assert after["status"] == "pending" and after["detached"] == 1  # 活过这一轮，不是「已作废」的死卡
    assert [r["approval_id"] for r in app.sentinel.list("pending")] == [row["approval_id"]]  # end_turn 没收走
    view = app.sentinel.view(after)
    assert view["card"]["kind"] == "send" and view["message_id"] == mid and view["status"] == "pending"  # 卡面仍完整、可批


async def test_card_and_sentence_land_even_if_the_model_says_nothing(app, fake_llm):
    """这一步全花在等卡上、模型一个字都没写：补一句「还没发出去，等你确认」，卡挂在补出来的那条消息上（回复不再是空的）。"""
    turn, row = await gated_turn(app, fake_llm, "", "")
    assert turn["text"].strip() == "还没发出去，等你确认。"
    assert turn["message_ids"] and "还没发出去，等你确认" in (
        app.db.one("SELECT content FROM messages WHERE message_id=?", (turn["message_ids"][-1],))["content"] or "")
    assert [r["approval_id"] for r in approval_reply.for_message(app, turn["message_ids"][-1])] == [row["approval_id"]]


# ---------- ② 没有待审卡：什么都不加 ----------
async def test_plain_reply_is_left_alone(app, fake_llm):
    fake_llm.push("草稿写好了。")
    turn = await app.agent.run_turn("写一句草稿", session_id="main")
    assert turn["text"] == "草稿写好了。" and len(turn["message_ids"]) == 1
    assert app.db.all("SELECT 1 AS x FROM approvals") == []
    body = app.db.one("SELECT content FROM messages WHERE message_id=?", (turn["message_ids"][-1],))["content"]
    assert body == "草稿写好了。" and "等你确认" not in body


# ---------- ③ 仲裁：Tier 2 走确认卡，不再叠一张选项卡 ----------
async def test_tier2_card_wins_over_the_option_rule(app, fake_llm, monkeypatch):
    """同一轮既命中 Tier 2（对外发送）又命中「问是 / 否要给一键选项」：只出确认卡，不补选项卡。
    对照：同样一句正文、没有待审卡时，补选项那条路照常走（差别在仲裁，不是这条路本来就不通）。"""
    asked: list[tuple] = []

    async def spy(*a, **kw):
        asked.append(a)
        return []

    monkeypatch.setattr(option_agent, "supply", spy)
    turn, _ = await gated_turn(app, fake_llm, ASK)
    await app.agent.settle_options()
    assert asked == []
    assert approval_reply.for_message(app, turn["message_ids"][-1])  # 确认卡在
    assert not [p for m in turn["message_ids"] for p in app.presentations.for_message(m) if p["kind"] == "option"]
    fake_llm.push(ASK)  # 对照：没有待审卡的同一句话
    plain = await app.agent.run_turn("写一句草稿", session_id="main")
    await app.agent.settle_options()
    assert asked and plain["text"] == ASK


# ---------- ④ 活过这一轮不是死卡：他之后点批准，Core 照原调用把事做完 ----------
async def test_approved_after_the_turn_still_runs_the_original_call(app, fake_llm, mail_ok):
    """卡挂到回复上、活过这一轮之后：他点批准，Tasks.resume_approved 按原请求编号执行（不是「批了也不会执行」的死卡）。"""
    _, row = await gated_turn(app, fake_llm, "草稿写好了。")
    app.sentinel.decide(row["approval_id"], "allow_once")
    app.tasks.resume_approved()
    for _ in range(200):
        if app.db.all("SELECT 1 AS x FROM outbox"):
            break
        await asyncio.sleep(0.02)
    assert [r["status"] for r in app.db.all("SELECT status FROM outbox")] == ["sent"]
    after = app.db.one("SELECT status, execution_state FROM approvals WHERE approval_id=?", (row["approval_id"],))
    assert after["status"] == "approved" and after["execution_state"] == "succeeded"


# ---------- 提示词侧的仲裁条款（和代码同一份口径） ----------
def test_arbitration_clauses_are_in_both_blocks():
    from pam import prompts

    pres = prompts.load("blocks/shared/presentations")
    pol = prompts.load("blocks/shared/action_policy")
    assert "仲裁" in pres and "Tier 2" in pres and "Tier 3" in pres
    assert "一律走确认卡" in pres and "压过" in pres and "别再叠一张选项卡" in pres
    assert "这一档优先走确认卡" in pol  # Tier 2：确认卡压过「问是 / 否给一键选项」
    assert "静默优先于「该出卡」" in pol  # Tier 3：静默压过「该出卡」
    sys = prompts.assemble("user_chat", {"identity_name": "Familiar", "user_call_name": "你", "output_cards": True})
    assert "这一档优先走确认卡" in sys and "静默优先于「该出卡」" in sys
