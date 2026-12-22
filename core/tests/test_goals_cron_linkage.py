import asyncio
import json
import time
from datetime import timedelta

import pytest
from conftest import tool_call

from pam.base import design
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.initiative import proactive_settings as ps
from pam.initiative import proactive_ledger as ledger


async def test_goal_cron_linkage_from_chat_and_task_detail_links_back(app, fake_llm):
    rpc = Rpc(app, background=asyncio.ensure_future)
    fake_llm.push(tool_call("goal.create", title="盯着耳机降价", summary="等耳机降到 800 以下", category="money"), "每天早上 8 点告诉你，可以吗？")
    turn = await app.agent.run_turn("帮我盯着耳机价格，每天早上 8 点告诉我", session_id="main")
    gid = json.loads(turn["tool_calls"][0]["content"])["goal_id"]
    fake_llm.push(tool_call("cron.add", title="耳机价格", prompt="看耳机价格，没变不用发", schedule_key="daily@08:00", goal_id=gid), "设好了。")
    turn = await app.agent.run_turn("好", session_id="main")
    jid = json.loads(turn["tool_calls"][0]["content"])["job_id"]
    assert (await rpc.call("goals.get", {"goal_id": gid}))["goals"][0]["task_ids"] == [jid]
    assert next(g for g in (await rpc.call("goals.list", {}))["goals"] if g["goal_id"] == gid)["task_ids"] == [jid]
    assert next(t for t in (await rpc.call("tasks.list", {}))["tasks"] if t["job_id"] == jid)["goal_id"] == gid
    task = (await rpc.call("tasks.runs", {"job_id": jid}))["task"]
    assert (task["goal_id"], task["goal_title"]) == (gid, "盯着耳机降价")
    app.goals.update(gid, title="耳机等到降价")
    assert (await rpc.call("tasks.runs", {"job_id": jid}))["task"]["goal_title"] == "耳机等到降价"

    event_count = len(app.bus.since(0, 100000))
    fake_llm.push(tool_call("cron.update", job_id=jid, enabled=False), "先停了。")
    await app.agent.run_turn("先把耳机那个任务停了", session_id="main")
    assert [e["payload"]["change"] for e in app.bus.since(0, 100000)[event_count:] if e["event"] == "tasks.updated"] == ["updated"]
    assert (await rpc.call("tasks.runs", {"job_id": jid}))["task"]["state"] == "paused"
    fake_llm.push(tool_call("cron.remove", job_id=jid), "删掉了。")
    await app.agent.run_turn("删掉这个任务", session_id="main")
    assert [e for e in app.bus.since(0, 100000) if e["event"] == "tasks.updated"][-1]["payload"]["change"] == "deleted"
    with pytest.raises(RpcError) as exc:
        await rpc.call("tasks.runs", {"job_id": jid})
    assert exc.value.code == "not_found"
    assert (await rpc.call("goals.get", {"goal_id": gid}))["goals"][0]["task_ids"] == []

    jid = app.tasks.create("耳机价格", "看价格", "daily@08:00", goal_id=gid)["job_id"]
    app.goals.delete(gid)
    unlinked = app.tasks.create("喝水", "提醒喝水", "daily@10:00")["job_id"]
    for job_id in (jid, unlinked):
        task = (await rpc.call("tasks.runs", {"job_id": job_id}))["task"]
        assert task["goal_id"] is None and task["goal_title"] is None


def test_studying_excludes_tracking_and_tracking_stays_disabled(app):
    goal = app.goals.create("跑半马")
    app.goals.create("追踪油价", source="assistant_tracking")
    assert [g["goal_id"] for g in app.studying.select_due(force=True)] == [goal["goal_id"]]
    assert design.policy("goals").get("tracking.enabled") is False


def test_studying_skips_pulled_goals_and_caps_per_night(app):
    from pam.conf import familiar_env
    mine = [app.goals.create(f"我的{i}")["goal_id"] for i in range(3)]
    for i in range(5):  # Familiar 接来的目标：source 仍是 user_goal，只有 loop_cfg.origin 不同
        gid = app.goals.create(f"接来{i}")["goal_id"]
        with app.db.write() as c:
            c.execute("UPDATE goals SET loop_cfg=? WHERE goal_id=?", ('{"origin": "agent_history"}', gid))
    assert sorted(g["goal_id"] for g in app.studying.select_due(force=True)) == sorted(mine)
    familiar_env.update(app.cfg.data_dir, {"PAM_STUDY_GOALS_PER_NIGHT": "2"})
    assert len(app.studying.select_due(force=True)) == 2
    familiar_env.update(app.cfg.data_dir, {"PAM_STUDY_GOALS_PER_NIGHT": "0"})
    assert len(app.studying.select_due(force=True)) == 3
