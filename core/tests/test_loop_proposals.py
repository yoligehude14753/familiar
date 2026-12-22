# G-04：goal.loop_start 改「提议 + 用户确认后生效」（与 AGENTS.md 提议同一个做法）：模型调用只存提议、出确认卡；点开始才真开，点不用就丢；已经开着的改设置照旧直接生效。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from pam.base.tool_api import ToolContext
from pam.store.db import new_id
from pam.tasking import loop_proposals


async def call(app, **a) -> dict:
    out = await app.tool_executor.exec_tool(new_id("call"), "goal", {"action": "loop_start", **a}, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "msg")
    return {"status": out["status"], **json.loads(out["content"])}


def cards(app) -> list[dict]:
    return [c for c in app.proactive_exits.list() if c["kind"] == loop_proposals.KIND]


def user_goals(app, title: str) -> list[dict]:
    return [g for g in app.goals.list("active", source="user_goal") if g["title"] == title]


async def settle(app, title: str, want: bool = True) -> None:
    for _ in range(100):
        if bool(user_goals(app, title)) == want:
            return
        await asyncio.sleep(0.02)


async def test_proposal_does_not_start_until_confirmed(app):
    out = await call(app, title="盯快递", done_when="已签收", every="interval@1d")
    assert out["status"] == "ok" and out["proposed"] is True
    assert user_goals(app, "盯快递") == []  # 没建目标、没开 loop
    [c] = cards(app)
    assert c["exit"] == "one_step" and c["status"] == "new" and "盯快递" in c["did"] and "已签收" in c["did"] and "interval@1d" in c["did"]
    assert [p["id"] for p in app.loop_proposals.pending()] == [out["proposal_id"]]
    await app.proactive_exits.act(c["item_id"], "confirm")
    await settle(app, "盯快递")
    [g] = user_goals(app, "盯快递")
    row = app.db.one("SELECT loop FROM goals WHERE goal_id=?", (g["goal_id"],))
    assert row["loop"] == "active" and app.loop_proposals.pending() == []
    assert app.loop_proposals.get(out["proposal_id"])["status"] == "accepted"


async def test_declined_proposal_never_starts(app):
    out = await call(app, title="盯快递", done_when="已签收")
    [c] = cards(app)
    await app.proactive_exits.act(c["item_id"], "no")
    await asyncio.sleep(0.1)
    assert user_goals(app, "盯快递") == [] and app.loop_proposals.get(out["proposal_id"])["status"] == "dismissed"


async def test_same_proposal_is_not_asked_twice(app):
    a = await call(app, title="盯快递", done_when="已签收")
    b = await call(app, title="盯快递", done_when="已签收")
    assert a["proposal_id"] == b["proposal_id"] and len(cards(app)) == 1


async def test_bad_arguments_are_reported_now_not_after_the_tap(app):
    assert "done_when" in (await call(app, title="新的一件事"))["error"]
    assert (await call(app, title="x", done_when="y", every="每隔随便"))["status"] == "error"
    assert (await call(app, title="x", done_when="y", until="2000-01-01"))["status"] == "error"
    assert cards(app) == [] and app.loop_proposals.pending() == []


async def test_running_loop_settings_change_applies_directly(app):
    g = app.goals.create("盯快递", "", "")
    app.loops.start(g["goal_id"], done_when="已签收", every="interval@2h", first="2h")
    out = await call(app, goal_id=g["goal_id"], first="now")
    assert "error" not in out and "proposed" not in out and "不要再调" in out["note"]
    assert cards(app) == []


async def test_failed_start_after_confirmation_is_recorded_on_the_card(app):
    g = app.goals.create("盯快递", "", "")
    out = await call(app, goal_id=g["goal_id"], done_when="已签收")
    [c] = cards(app)
    app.goals.delete(g["goal_id"])  # 他点开始之前目标没了
    await app.proactive_exits.act(c["item_id"], "confirm")
    for _ in range(100):
        if app.loop_proposals.get(out["proposal_id"])["status"] != "pending":
            break
        await asyncio.sleep(0.02)
    p = app.loop_proposals.get(out["proposal_id"])
    assert p["status"] == "failed" and p["error"]
    assert app.db.one("SELECT run_state FROM proactive_exits WHERE item_id=?", (c["item_id"],))["run_state"] == "failed"
