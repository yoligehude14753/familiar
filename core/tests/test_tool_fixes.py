# 工具层小修：tracking 开关关着不下发、cron.add_artifact_action 规整排程写法、所有工具 schema 严格合法、context.fetch 快照与实现一致。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json
from pathlib import Path

from _switches import tracking_on
from conftest import schema_names

from pam.base.tool_api import ToolContext
from pam.store.db import new_id


async def _call(app, name, args):
    return await app.tool_executor.exec_tool(new_id("call"), name, args, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "msg")


# ---- tracking 开关关着时不给模型 tracking 工具（create 恒报「现在不开追踪项」，下发了只白占一步）----
def _chat_names(app):
    return schema_names(app.tools.openai_schemas(audience="chat", app=app, ctx=ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), lazy=False))


def test_tracking_tool_not_offered_while_switch_off_but_offered_when_on(app, monkeypatch):
    off = _chat_names(app)
    assert not {n for n in off if n.startswith("tracking.")} and "goal.create" in off

    tracking_on(monkeypatch)
    assert "tracking.create" in _chat_names(app)


# ---- cron.add_artifact_action 和 cron.add 一样规整 every:1d 这类近似写法 ----
async def test_cron_add_artifact_action_normalizes_schedule_key(app):
    made = await _call(app, "artifact", {"action": "create_file", "format": "text", "title": "周报", "content": "hi"})
    aid = json.loads(made["content"])["artifact_id"]
    out = await _call(app, "cron", {"action": "add_artifact_action", "artifact_id": aid, "instruction": "更新本周数据", "schedule_key": "every:1d"})
    assert out["status"] == "ok", out["content"]
    assert json.loads(out["content"])["schedule_key"] == "interval@1d"


# ---- context.fetch：快照里工具级 audiences 是各动作的并集（含 side，因为 notifications 给 side），动作级 fetch 只给 subagent / worker / delivery ----
# 实现和快照一致、都没错；这里把「动作级快照 == 真实下发 == 真实执行闸」锁住，别再把工具级并集当成动作级读。
async def test_context_fetch_gate_matches_snapshot_audiences(app):
    snap = json.loads((Path(__file__).parent / "data" / "tool_snapshot_zh.json").read_text(encoding="utf-8"))["tools"]["context"]
    assert set(snap["audiences"]) >= {"side"} and "side" not in snap["actions"]["fetch"]["audiences"]  # 并集有 side，fetch 没有
    t = app.tools._tools["context"]
    for aud in ("chat", "side", "subagent", "worker", "delivery"):
        ctx = ToolContext("main", audience=aud, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
        shown = "fetch" in app.tools.actions_for(t, aud, 0, app, ctx)
        assert shown == (aud in snap["actions"]["fetch"]["audiences"]), aud
        out = await app.tool_executor.exec_tool(new_id("call"), "context", {"action": "fetch", "queries": ["测试"]}, ctx, "msg")
        assert (out["status"] == "ok") == shown, (aud, out["content"][:100])


# ---- goal / tracking 的 update、add_update(add_entry) 遇到不存在的目标 ID：回「目标不存在」，不把 KeyError 抛给模型 ----
async def test_update_and_add_entry_on_unknown_goal_id_say_goal_not_found(app, monkeypatch):
    tracking_on(monkeypatch)
    for name, args in [("tracking.update", {"goal_id": "nope", "momentum": "x"}), ("tracking.add_entry", {"goal_id": "nope", "title": "t"}),
                       ("goal.update", {"goal_id": "nope", "momentum": "x"}), ("goal.add_update", {"goal_id": "nope", "title": "t"})]:
        out = await _call(app, name, args)
        assert out["status"] == "error" and "目标不存在" in out["content"] and "KeyError" not in out["content"], (name, out["content"])


def test_goal_tool_and_brief_do_not_point_to_tracking_create_while_tracking_is_off(app):
    """tracking 默认关：goal 工具说明和工具简介不再引到不存在的 tracking.create（开着时由 tracking 块自己讲）。"""
    desc = {t.name: t for t in app.tools.all()}["goal"].description
    assert "tracking.create" not in desc
    from pam.tools import briefs

    rendered = briefs()
    assert rendered["goal"]
    assert all("tracking.create" not in brief for brief in rendered.values())
