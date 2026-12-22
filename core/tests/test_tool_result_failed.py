# 工具结果成败只有一处判定（outcome.failed）：顶层 error 有内容就是失败，不管还带不带别的键。
# 之前只有 {"error"} 单键（和节点类工具）算失败，goal.loop_start / browser.stop / memory.note 无原话
# 返回 {error, 其它键} 被记成成功：工具卡显示成功、停止汇报和幂等账当成做成了，goal.loop_start 还留下孤儿目标。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.base.tool_api import ToolContext
from pam.store.db import new_id
from pam.turn import outcome


@pytest.mark.parametrize("result,bad", [
    ({"error": "x"}, True),
    ({"error": "x", "goal_id": "g1"}, True),  # goal.loop_start
    ({"cancelled": False, "error": "x"}, True),  # browser.stop
    ({"ok": False, "status": "unsourced", "error": "x"}, True),  # memory.note 无原话
    ({"status": "failed", "outbox_id": "o", "error": "x"}, True),  # message.use 发送失败
    ({"error": "", "ok": True}, False),
    ({"error": None, "status": "succeeded"}, False),  # subagent 成功
    ({"error": ""}, True),  # 单键 error 照旧算失败
    ({"ok": True}, False),
    ({"error": "断了", "outcome": "unknown"}, True),
    ("纯文本结果", False),
    (None, False),
])
def test_failed_decision(result, bad):
    assert outcome.failed(result) is bad


async def _call(app, name, args):
    return await app.tool_executor.exec_tool(new_id("call"), name, args, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "msg")


async def test_goal_loop_start_with_bad_schedule_fails_and_leaves_no_orphan_goal(app):
    before = {g["goal_id"] for g in app.goals.list("active", source="user_goal")}
    out = await _call(app, "goal", {"action": "loop_start", "title": "盯快递到签收", "done_when": "已签收", "every": "每隔随便"})
    assert out["status"] == "error", out["content"]
    after = {g["goal_id"] for g in app.goals.list("active", source="user_goal")}
    assert after == before  # 没有留下没 loop 的同名目标


async def test_goal_loop_start_ok_is_a_proposal_until_confirmed(app):
    """G-04：loop_start 成功 = 提议已发出（不是失败），目标和 loop 在用户确认后才建。"""
    out = await _call(app, "goal", {"action": "loop_start", "title": "盯快递", "done_when": "已签收", "every": "interval@1d"})
    assert out["status"] == "ok", out["content"]
    assert not any(g["title"] == "盯快递" for g in app.goals.list("active", source="user_goal"))


async def test_browser_stop_unknown_task_is_error(app):
    out = await _call(app, "browser", {"action": "stop", "task_id": "nope"})
    assert out["status"] == "error", out["content"]


async def test_memory_note_without_quote_is_error(app):
    out = await _call(app, "memory", {"action": "note", "text": "测试偏好：喜欢喝美式", "kind": "preference"})
    assert out["status"] == "error", out["content"]


async def test_failed_message_send_is_a_failed_tool_result(app):
    """没邮箱配置：发送失败，outbox 记一行 failed，结果带 error + status + outbox_id：整体算失败（以前被记成成功，permission_hint、重试账都当它成功了）。"""
    from pam.tools import message as msg

    r = await msg.send(app, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"channel": "email", "to": ["bob@example.com"], "subject": "s", "body": "hi"})
    assert r.get("error") and r["status"] == "failed" and r["outbox_id"]
    assert outcome.failed(r)


# ---- 交叉一致性：工具卡状态 / honest.call_failed / vet.call_status 对同一个结果必须给同一个结论 ----
# 之前 outcome.failed 不认 ok:false 而 honest 认：{ok:false} 在工具卡上 status=ok、vet 却认失败（两套判法）。
SHAPES = [
    ({"ok": False}, True),
    ({"ok": False, "status": "finished", "outcome": "interrupted"}, True),
    ({"error": "x", "id": "i1"}, True),
    ({"error": ""}, True),
    ({"ok": True, "error": ""}, False),
    ({"ok": True}, False),
]


@pytest.mark.parametrize("location", ["local", "node"])
@pytest.mark.parametrize("result,bad", SHAPES)
async def test_card_honest_vet_agree_on_every_result_shape(app, location, result, bad):
    from pam.base.tool_api import Tool
    from pam.turn import honest, vet

    async def h(app_, ctx, args):
        return dict(result)

    app.tools.register(Tool("demo.shape", "测试", {"type": "object", "properties": {}}, h, location=location, approval="never"))
    out = await _call(app, "demo.shape", {})
    card_failed = out["status"] != "ok"
    honest_failed = bool(honest.call_failed(out))
    vet_failed = vet.call_status(out)[0] == "failed"
    assert (card_failed, honest_failed, vet_failed) == (bad, bad, bad), (result, out["status"], out["content"])
