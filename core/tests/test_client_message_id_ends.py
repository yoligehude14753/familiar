# 各端发消息带 client_message_id（R-06）：Android 通知回复 / 快速对话、iPhone「问 Familiar」「记一下」、分享扩展、web 聊天都用 chat.stream + 编号，
# 回执丢了重发同一个编号，Core 不再多一条消息、不再多开一轮。这里按各端实际生成的编号格式验证，并记下「不带编号会重复」这件事为什么必须在端上补。
# 跑：uv run pytest tests/test_client_message_id_ends.py
import asyncio
import time

import pytest

from pam.entry.chat_rpc import CLIENT_MID
from pam.entry.rpc import Rpc

# 各端生成编号的格式：Android ChatLogic.newCmid = "cm_" + UUID（通知回复、快速对话、聊天页）；iOS AskFamiliar.newMessageID = "ask_" + 32 位十六进制；
# iOS 分享扩展 ShareItem.messageID = "share_" + 32 位十六进制；web chat.ts newCmid（cm_ 开头）
ENDS = {
    "android": "cm_0b6f1c2e-5a0d-4b86-9d0f-2f6c1a7e9d11",
    "ios_ask": "ask_" + "0123456789abcdef0123456789abcdef",
    "ios_share": "share_" + "fedcba9876543210fedcba9876543210",
}


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


async def idle(app, sid="main", timeout=10.0):
    end = time.monotonic() + timeout
    while app.agent.busy(sid) or app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE session_id=? AND status IN ('queued','running')", (sid,)):
        assert time.monotonic() < end, "等不到会话空闲"
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)


def users(app):
    return [m for m in app.session_store.history("main") if m["role"] == "user"]


def chats(fake_llm):
    return [c for c in fake_llm.calls if c["role"] == "chat"]


@pytest.mark.parametrize("end", sorted(ENDS))
def test_every_end_format_is_accepted_by_core(end):
    assert CLIENT_MID.fullmatch(ENDS[end]), f"{end} 的编号不合 Core 的规则"


@pytest.mark.parametrize("end", sorted(ENDS))
async def test_lost_ack_resend_is_not_a_second_message(app, fake_llm, end):
    """回执丢了（超时 / 断线）：端上重发同一个编号。这一轮已经答完了再重发也一样：不多一条用户消息、不多一轮、不多一条回复。"""
    fake_llm.push("在的")
    r = rpc(app)
    first = await r.call("chat.stream", {"text": "在吗", "client_message_id": ENDS[end]})
    assert first["message_id"] == ENDS[end]
    await idle(app)
    n_replies = len([m for m in app.session_store.history("main") if m["role"] == "assistant"])
    again = await r.call("chat.stream", {"text": "在吗", "client_message_id": ENDS[end]})  # 重发
    assert again["message_id"] == ENDS[end] and again["duplicate"] is True
    await idle(app)
    assert [m["content"] for m in users(app)] == ["在吗"]
    assert len(chats(fake_llm)) == 1
    assert len([m for m in app.session_store.history("main") if m["role"] == "assistant"]) == n_replies


async def test_notification_reply_resend_with_quote(app, fake_llm):
    """通知里回复（带 reply_to）超时后重发同一个编号：只留一条、引用不变。"""
    fake_llm.push("第一句的回答", "第二句的回答")
    r = rpc(app)
    await r.call("chat.stream", {"text": "第一句", "client_message_id": ENDS["ios_ask"]})
    await idle(app)
    am = next(m for m in app.session_store.history("main") if m["role"] == "assistant")["message_id"]
    params = {"text": "好的，晚点聊", "reply_to": am, "client_message_id": ENDS["android"]}
    a = await r.call("chat.stream", params)
    await idle(app)
    b = await r.call("chat.stream", params)  # 通知回复 10 秒没等到回执，等重连后再发一遍
    assert a["message_id"] == b["message_id"] == ENDS["android"] and b["duplicate"] is True
    await idle(app)
    assert [m["content"] for m in users(app)] == ["第一句", "好的，晚点聊"]
    assert len(chats(fake_llm)) == 2  # 没有为重发多开第三轮


async def test_resend_after_history_check_finds_the_message_by_cmid(app, fake_llm):
    """通知回复的「确认」路径：chat.history 里有那条、message_id 就是端上发的编号（NotificationActions.findSentIn 按它找）。"""
    fake_llm.push("好")
    r = rpc(app)
    await r.call("chat.stream", {"text": "同一句话", "client_message_id": ENDS["android"]})
    await idle(app)
    await r.call("chat.stream", {"text": "同一句话", "client_message_id": "cm_" + "1" * 36})  # 另一次（用户真的又发了一遍）
    await idle(app)
    h = (await r.call("chat.history", {"limit": 10}))["messages"]
    assert [m["message_id"] for m in h if m["role"] == "user"] == [ENDS["android"], "cm_" + "1" * 36]  # 同文字两条，靠编号分得开


async def test_without_cmid_a_resend_is_a_duplicate(app, fake_llm):
    """不带编号的发送 Core 没法去重（这正是 R-06 要端上补编号的原因）：同一句发两次 = 两条消息。"""
    fake_llm.push("一", "二")
    r = rpc(app)
    await r.call("chat.stream", {"text": "在吗"})
    await idle(app)
    await r.call("chat.stream", {"text": "在吗"})
    await idle(app)
    assert [m["content"] for m in users(app)] == ["在吗", "在吗"]


async def test_same_cmid_from_another_entry_returns_the_original_message(app, fake_llm):
    """同一个编号换个入口再来（比如重发时带了 side）：回原来那条的回执，不在别处另开一份。"""
    fake_llm.push("好")
    r = rpc(app)
    a = await r.call("chat.stream", {"text": "主聊天", "client_message_id": ENDS["android"]})
    await idle(app)
    b = await r.call("chat.stream", {"text": "主聊天", "side": True, "client_message_id": ENDS["android"]})
    assert b["duplicate"] is True and b["session_id"] == a["session_id"]
    assert app.db.one("SELECT COUNT(*) AS n FROM sessions WHERE kind='side'")["n"] == 0
