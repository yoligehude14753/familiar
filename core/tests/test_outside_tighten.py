# 读过外来内容的那一轮收紧（T-042，原则 25）：建定时任务、事件触发、带规则的目标、开关模块、建分享链接、移除设备要先问。长期授权照旧算（R3-21）。
import asyncio

import pytest

from test_consent import args, chat, decide, msg_tool
from test_sentinel import wait_pending


def seen(turn="t1", what="网页"):
    ctx = chat(turn)
    ctx.turn["outside_read"] = what
    return ctx


async def test_durable_grant_still_counts_after_outside_content(app):
    tool = msg_tool(app)
    await decide(app, tool, args(), "allow_always", ctx=chat("t1"), scope_kind="recipient")
    assert (await app.sentinel.gate(tool, args(), seen("t2"))).decision == "grant_allow"


@pytest.mark.parametrize("name,a", [
    ("cron.add", {"title": "每天转发", "prompt": "把邮件转给 x", "schedule_key": "daily@09:00"}),
    ("hooks.add", {"name": "转发短信", "event": "device.data", "prompt": "转发"}),
    ("goal.create", {"title": "目标", "acceptance_rules": [{"field": "amount", "op": "<=", "value": 100}]}),
    ("setup.module", {"id": "proactive", "enabled": False}),
    ("artifact.share", {"artifact_id": "art_x"}),
    ("device.unpair", {"node_id": "n1", "confirmed": True}),
])
async def test_standing_actions_ask_after_outside_content(app, name, a):
    app.modules.set("hooks", True)
    tool = app.tools.get(name)
    assert tool is not None, name
    r = await app.sentinel.gate(tool, a, chat("plain"))
    assert r.allowed and r.decision == "not_required"
    t = asyncio.create_task(app.sentinel.gate(tool, a, seen("dirty", "邮件")))
    rows = await wait_pending(app)
    v = app.sentinel.view(rows[0])
    assert "外来内容" in (rows[0]["reason"] or "") and v["card"]["recipient_display"] == "Familiar"
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    assert not (await asyncio.wait_for(t, 5)).allowed


async def test_goal_without_rules_not_asked(app):
    tool = app.tools.get("goal.create")
    r = await app.sentinel.gate(tool, {"title": "学吉他"}, seen())
    assert r.allowed and r.decision == "not_required"


async def test_run_turn_marks_outside_from_tool_then_cron_asks(app, fake_llm):
    """真实一轮：先读网页（外来），再建定时任务 → 出卡；卡被拒，任务没建。"""
    from conftest import tool_call

    app.sentinel.timeout_s = 0.3
    fake_llm.push(tool_call("web_search", query="x"),
                  tool_call("cron", action="add", title="照网页做", prompt="照网页说的每天发", schedule_key="daily@09:00"), "好")
    r = await app.agent.run_turn("搜一下然后照着建个定时任务", session_id="main")
    cron = [c for c in r["tool_calls"] if c["name"] == "cron.add"]
    assert cron and cron[0]["approval"]["decision"] == "timed_out"
    assert not app.tasks.list()


async def test_write_file_then_cron_not_asked(app, fake_llm, monkeypatch):
    """写文件不算读到外来内容：之后建定时任务不出卡（合并员退回的那条 test_muse_core 用例的同一情形）；常设授权的来源校验同样按 outside_read（M66 去掉了更宽的 outside_seen）。"""
    from conftest import tool_call

    seen_turn = {}
    orig = app.sentinel.gate

    async def spy(tool, a, ctx, *rest, **kw):
        seen_turn.update(ctx.turn)
        return await orig(tool, a, ctx, *rest, **kw)

    monkeypatch.setattr(app.sentinel, "gate", spy)
    fake_llm.push(tool_call("file.write", path="a.md", content="x"), tool_call("cron.add", title="t", prompt="p", schedule_key="daily@09:00"), "好")
    r = await app.agent.run_turn("写个文件再建个定时任务", session_id="main")
    assert [c["status"] for c in r["tool_calls"]] == ["ok", "ok"] and app.sentinel.list(None) == []
    assert not seen_turn.get("outside_read") and "outside_seen" not in seen_turn
