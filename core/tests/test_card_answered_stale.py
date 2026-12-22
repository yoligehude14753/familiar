# 答复后卡不失效（2026-11-20 手机实测：用户点了付款卡「同意本次扣款」，气泡已出现，卡上两个按钮仍亮着）。
# 根因：approval.decide 接口只发一条点击消息、决定要等主模型那一轮调工具才落库（实测间隔 10 秒）；接口回执里的卡还是待批，
# 端上按钮在 busy 结束后重新亮起、能再点；模型那一轮没成，卡就永远停在待批。
# 修法：点的那一下决定是确定的，接口自己用 ad.apply（模型工具、命令行同一个出口）落库并推 approval.decided，再发点击消息让模型回一句。
# 用例：1 点卡 → 回执里的卡已决定 + approval.decided 已推，不等模型 2 再点幂等（not_pending、不重复气泡、不重复执行）
#       3 通知上点 4 模型挂了卡也已决定 5 打字答复也走同一出口并推事件 6 两个端同时点只一个算数
# 跑（只能在 daheng 上）：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_card_answered_stale.py" bash ops/release/tools/remote_test.sh core
import asyncio
import json

import pytest
from approval_helpers import idle, row as row_of
from pam.base.rpc_base import RpcError
from _switches import mail_send_on  # noqa: F401  send 走 message.use 发邮件，归「发邮件」模块（默认关）
from test_approval_by_message import by_of, chat_calls, decide_call, outbox, rpc_of, script, send, start_waiting_turn


def decided_events(app, aid, after=0):
    return [e for e in app.bus.since(after, 10000) if e["event"] == "approval.decided" and e["payload"].get("approval_id") == aid and e["payload"].get("status") != "pending"]


def click_messages(app):
    return [m for m in app.db.all("SELECT meta FROM messages WHERE role='user'") if (json.loads(m["meta"] or "{}").get("input") or {}).get("via") == "click"]


async def test_click_decides_before_the_model_runs(app, fake_llm):
    r, aid = await start_waiting_turn(app, fake_llm, "已发给 bob。")
    seq = app.bus.last_seq()
    out = await r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"})
    # 回执里的卡已经是决定后的状态（端上按它置灰），库里、事件流里同样；不等主模型那一轮
    assert out["approval"]["status"] == "approved" and row_of(app, aid)["status"] == "approved"
    assert by_of(app, aid)["via"] == "card"
    ev = decided_events(app, aid, seq)
    assert ev and ev[-1]["payload"]["status"] == "approved" and not ev[-1]["payload"].get("options")
    await idle(app)
    assert outbox(app) == 1  # 等卡的那一轮被叫醒、照批准执行一次


async def test_second_click_is_idempotent(app, fake_llm):
    r, aid = await start_waiting_turn(app, fake_llm, "已发给 bob。")
    await r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"})
    n_msgs = len(click_messages(app))
    with pytest.raises(RpcError) as e:
        await r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"})
    assert e.value.code == "not_pending"
    with pytest.raises(RpcError) as e2:  # 另一端点了相反的按钮：同样只认先到的
        await r.call("approval.decide", {"approval_id": aid, "decision": "deny"})
    assert e2.value.code == "not_pending"
    await idle(app)
    assert len(click_messages(app)) == n_msgs == 0  # 有等待者的卡点下去不发点击气泡（BUG-47b），重发也不会多出来
    assert outbox(app) == 1 and row_of(app, aid)["status"] == "approved"


async def test_notification_click_decides_immediately(app, fake_llm):
    r, aid = await start_waiting_turn(app, fake_llm, "好的。")
    out = await r.call("approval.decide", {"approval_id": aid, "decision": "deny", "via": "notification"})
    assert out["approval"]["status"] == "denied" and row_of(app, aid)["status"] == "denied"
    assert by_of(app, aid)["via"] == "notification" and decided_events(app, aid)
    await idle(app)
    assert outbox(app) == 0


async def test_model_failure_does_not_leave_the_card_pending(app, fake_llm):
    def explode(messages, role, tools):
        raise RuntimeError("模型挂了")

    r, aid = await start_waiting_turn(app, fake_llm, explode)
    out = await r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"})
    assert out["approval"]["status"] == "approved"
    await idle(app)
    assert row_of(app, aid)["status"] == "approved"  # 模型那一轮出错也不影响这张卡的状态
    with pytest.raises(RpcError) as e:
        await r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"})
    assert e.value.code == "not_pending"


async def test_typed_answer_goes_through_the_same_exit(app, fake_llm):
    r, aid = await start_waiting_turn(app, fake_llm, decide_call(app), send(), "已发给 bob。")
    seq = app.bus.last_seq()
    await r.call("chat.stream", {"text": "好，发吧"})
    await idle(app)
    assert row_of(app, aid)["status"] == "approved" and by_of(app, aid)["via"] == "message"
    ev = decided_events(app, aid, seq)
    assert ev and ev[-1]["payload"]["status"] == "approved"  # 打字答复同样推了卡状态更新
    assert outbox(app) == 1
    with pytest.raises(RpcError) as e:  # 打字答复之后再点卡：幂等
        await r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"})
    assert e.value.code == "not_pending"


async def test_two_ends_click_only_first_counts(app, fake_llm):
    r, aid = await start_waiting_turn(app, fake_llm, "好的。")
    res = await asyncio.gather(r.call("approval.decide", {"approval_id": aid, "decision": "allow_once"}),
                               r.call("approval.decide", {"approval_id": aid, "decision": "deny"}), return_exceptions=True)
    ok = [x for x in res if isinstance(x, dict)]
    bad = [x for x in res if isinstance(x, RpcError)]
    assert len(ok) == 1 and len(bad) == 1 and bad[0].code == "not_pending"
    assert ok[0]["approval"]["status"] == row_of(app, aid)["status"]
    await idle(app)
    assert len(click_messages(app)) == 0  # 两个端同时点：只一个算数，且谁都没发点击气泡
